"""Conversations, handoffs, review queue, corrections, and workspace settings (SQLite).

Every method that a signed-in person can reach takes a workspace id that the web layer has already
checked against the person's membership, and every query filters by that workspace, so an id
from another workspace behaves like "not found".

End-customer content (messages, contact details, summaries, notes) is encrypted with
shelf.crypto before it is stored. Application logs never receive message content.
"""
import hashlib
import json
import secrets
import time

from .catalog import Build, quote
from .crypto import Cipher
from .handoff import ESCALATION_REASONS, is_emergency, RISK_CATEGORIES, RISK_MODES
from .migrations import REPLY_WITHIN_S, TICKET_STAGES
from .hours import clean_hours, parse as parse_hours

OPEN_STATUSES = ("needs_human", "human_active", "held_for_review")
CHANNELS = ("web_chat", "sms", "email", "offline")
DELIVERED = ("none", "approved", "edited")   # review states a customer can see
MAX_NOTIFY = 10
OUTBOX_MAX_ATTEMPTS = 6


class InboxError(ValueError):
    """Something the person can fix; the message is safe to show."""


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def config_hash(build: dict, custom_rules: list[str], rules: list[dict]) -> str:
    """Fingerprint of everything that changes how an assistant answers (for evals and approvals)."""
    material = json.dumps({
        "build": {k: build.get(k) for k in ("base", "personality", "skills", "knowledge", "guardrails")},
        "custom_rules": custom_rules,
        "rules": sorted((r["category"], r["trigger_text"], r["mode"], bool(r["enabled"])) for r in rules),
    }, sort_keys=True)
    return hashlib.sha256(material.encode()).hexdigest()[:16]


class Inbox:
    def __init__(self, store, cipher: Cipher):
        self.store = store
        self.cipher = cipher

    def _conn(self):
        return self.store._conn()

    def _enc(self, text):
        return self.cipher.encrypt(text)

    def _dec(self, blob):
        return self.cipher.decrypt(blob)

    def _audit(self, c, wid, actor, action, entity_type, entity_id, details=None):
        self.store._write_audit(c, wid, actor, action, entity_type, entity_id, details)

    # ================================================================ workspace settings
    def settings(self, wid: int) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM workspaces WHERE id = ?", (wid,)).fetchone()
        if not row:
            return None
        return {
            "id": row["id"], "name": row["name"], "subscription_tier": row["subscription_tier"],
            "managed_by_operator": bool(row["managed_by_operator"]),
            "message_credits_remaining": row["message_credits_remaining"],
            "credits_reset_at": row["credits_reset_at"],
            "retention_days": row["retention_days"],
            "business_hours": parse_hours(row["business_hours"]),
            "ai_disclosure_text": row["ai_disclosure_text"],
            "notify_emails": json.loads(row["notify_emails"] or "[]"),
            "hide_branding": bool(row["hide_branding"]),
            "held_sla_minutes": row["held_sla_minutes"],
            "billing_status": row["billing_status"], "grace_until": row["grace_until"],
            "has_billing": bool(row["stripe_customer_id"]),
        }

    def update_settings(self, actor: int, wid: int, patch: dict) -> dict:
        sets, args, changed = [], [], []
        if "name" in patch and patch["name"] is not None:
            name = str(patch["name"]).strip()[:80]
            if not name:
                raise InboxError("The workspace needs a name.")
            sets.append("name = ?"); args.append(name); changed.append("name")
        if patch.get("retention_days") is not None:
            days = int(patch["retention_days"])
            if not 1 <= days <= 3650:
                raise InboxError("Keep conversations between 1 and 3650 days.")
            sets.append("retention_days = ?"); args.append(days); changed.append("retention_days")
        if "business_hours" in patch and patch["business_hours"] is not None:
            try:
                hours = clean_hours(patch["business_hours"])
            except ValueError as exc:
                raise InboxError(str(exc)) from None
            sets.append("business_hours = ?"); args.append(json.dumps(hours)); changed.append("business_hours")
        if "ai_disclosure_text" in patch and patch["ai_disclosure_text"] is not None:
            text = str(patch["ai_disclosure_text"]).strip()[:300]
            if text and "ai" not in text.lower() and "automated" not in text.lower():
                raise InboxError("The disclosure must say the customer is talking to an AI assistant.")
            sets.append("ai_disclosure_text = ?"); args.append(text); changed.append("ai_disclosure_text")
        if "notify_emails" in patch and patch["notify_emails"] is not None:
            from .accounts import EMAIL_RE, normalize_email
            emails = list(dict.fromkeys(normalize_email(e) for e in patch["notify_emails"] if str(e).strip()))
            if len(emails) > MAX_NOTIFY or any(not EMAIL_RE.match(e) for e in emails):
                raise InboxError(f"List up to {MAX_NOTIFY} valid email addresses.")
            sets.append("notify_emails = ?"); args.append(json.dumps(emails)); changed.append("notify_emails")
        if patch.get("held_sla_minutes") is not None:
            minutes = int(patch["held_sla_minutes"])
            if not 0 <= minutes <= 10080:
                raise InboxError("The reminder time must be between 0 (off) and 10080 minutes.")
            sets.append("held_sla_minutes = ?"); args.append(minutes); changed.append("held_sla_minutes")
        if not sets:
            return self.settings(wid)
        with self._conn() as c:
            c.execute(f"UPDATE workspaces SET {', '.join(sets)} WHERE id = ?", (*args, wid))
            self._audit(c, wid, actor, "workspace.settings_updated", "workspace", str(wid), {"fields": changed})
        return self.settings(wid)

    def set_managed(self, actor: int, wid: int, managed: bool, hide_branding: bool | None = None) -> None:
        with self._conn() as c:
            c.execute("UPDATE workspaces SET managed_by_operator = ? WHERE id = ?", (int(managed), wid))
            if hide_branding is not None:
                c.execute("UPDATE workspaces SET hide_branding = ? WHERE id = ?", (int(hide_branding), wid))
            self._audit(c, wid, actor, "workspace.plan_flags_updated", "workspace", str(wid),
                        {"managed": managed, "hide_branding": hide_branding})

    def reviewer_emails(self, wid: int) -> list[str]:
        """Who hears about handoffs: the configured list, else owners and reviewers (never the operator)."""
        settings = self.settings(wid) or {}
        if settings.get("notify_emails"):
            return settings["notify_emails"]
        with self._conn() as c:
            rows = c.execute(
                "SELECT DISTINCT u.email FROM memberships m JOIN users u ON u.id = m.user_id "
                "WHERE m.workspace_id = ? AND m.role IN ('client_owner', 'client_reviewer') ORDER BY u.email",
                (wid,)).fetchall()
        return [r["email"] for r in rows]

    # ================================================================ agent settings
    def agent(self, wid: int, aid: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT id, build_json, delivery_mode, custom_rules, go_live_approved_at, "
                            "go_live_approved_by, go_live_config_hash, user_id FROM assistants "
                            "WHERE id = ? AND workspace_id = ?", (aid, wid)).fetchone()
        if not row:
            return None
        build = json.loads(row["build_json"])
        return {"id": row["id"], "name": build.get("name") or "", "build": build, "owner_id": row["user_id"],
                "delivery_mode": row["delivery_mode"], "custom_rules": json.loads(row["custom_rules"] or "[]"),
                "go_live_approved_at": row["go_live_approved_at"], "go_live_approved_by": row["go_live_approved_by"],
                "go_live_config_hash": row["go_live_config_hash"]}

    def agents(self, wid: int) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT id FROM assistants WHERE workspace_id = ? ORDER BY created_at", (wid,)).fetchall()
        return [self.agent(wid, r["id"]) for r in rows]

    def agent_config_hash(self, wid: int, aid: str) -> str | None:
        agent = self.agent(wid, aid)
        if not agent:
            return None
        return config_hash(agent["build"], agent["custom_rules"], self.risk_rules(wid, aid) or [])

    def full_build(self, wid: int, aid: str) -> dict | None:
        """The build plus the server-side custom rules: what the assistant actually runs with."""
        agent = self.agent(wid, aid)
        return {**agent["build"], "custom_rules": agent["custom_rules"]} if agent else None

    def set_delivery_mode(self, actor: int, wid: int, aid: str, mode: str) -> None:
        if mode not in ("auto", "approve_first"):
            raise InboxError("Choose auto or approve first.")
        with self._conn() as c:
            changed = c.execute("UPDATE assistants SET delivery_mode = ? WHERE id = ? AND workspace_id = ?",
                                (mode, aid, wid)).rowcount
            if not changed:
                raise InboxError("That assistant isn't in this workspace.")
            self._audit(c, wid, actor, "agent.delivery_mode_updated", "assistant", aid, {"mode": mode})

    def remove_custom_rule(self, actor: int, wid: int, aid: str, index: int) -> list[str]:
        agent = self.agent(wid, aid)
        if not agent:
            raise InboxError("That assistant isn't in this workspace.")
        rules = agent["custom_rules"]
        if not 0 <= index < len(rules):
            raise InboxError("That rule doesn't exist.")
        rules.pop(index)
        with self._conn() as c:
            c.execute("UPDATE assistants SET custom_rules = ?, updated_at = ? WHERE id = ? AND workspace_id = ?",
                      (json.dumps(rules), time.time(), aid, wid))
            self._audit(c, wid, actor, "agent.custom_rule_removed", "assistant", aid, {"index": index})
        return rules

    def approve_go_live(self, actor: int, wid: int, aid: str) -> str:
        digest = self.agent_config_hash(wid, aid)
        if digest is None:
            raise InboxError("That assistant isn't in this workspace.")
        with self._conn() as c:
            c.execute("UPDATE assistants SET go_live_approved_at = ?, go_live_approved_by = ?, go_live_config_hash = ? "
                      "WHERE id = ? AND workspace_id = ?", (time.time(), actor, digest, aid, wid))
            self._audit(c, wid, actor, "agent.go_live_approved", "assistant", aid, {"config": digest})
        return digest

    # ================================================================ risk rules
    def risk_rules(self, wid: int, aid: str) -> list[dict] | None:
        with self._conn() as c:
            if not c.execute("SELECT 1 FROM assistants WHERE id = ? AND workspace_id = ?", (aid, wid)).fetchone():
                return None
            rows = c.execute("SELECT id, category, trigger_text, mode, enabled FROM risk_rules WHERE agent_id = ? "
                             "ORDER BY id", (aid,)).fetchall()
        return [{**dict(r), "enabled": bool(r["enabled"])} for r in rows]

    def risk_rules_for_agent(self, aid: str) -> list[dict]:
        """Runtime lookup for the public chat (the caller resolved the agent from a site key)."""
        with self._conn() as c:
            rows = c.execute("SELECT id, category, trigger_text, mode, enabled FROM risk_rules WHERE agent_id = ? "
                             "AND enabled = 1 ORDER BY id", (aid,)).fetchall()
        return [{**dict(r), "enabled": True} for r in rows]

    def add_risk_rule(self, actor: int, wid: int, aid: str, category: str, trigger_text: str, mode: str) -> dict:
        if category not in RISK_CATEGORIES:
            raise InboxError("Choose a valid category.")
        if mode not in RISK_MODES:
            raise InboxError("Choose 'hand off to a person' or 'hold for approval'.")
        trigger_text = " ".join((trigger_text or "").split())[:300]
        if category == "custom" and not trigger_text:
            raise InboxError("A custom rule needs at least one word or phrase to watch for.")
        if self.risk_rules(wid, aid) is None:
            raise InboxError("That assistant isn't in this workspace.")
        now = time.time()
        with self._conn() as c:
            try:
                rid = c.execute("INSERT INTO risk_rules (agent_id, category, trigger_text, mode, enabled, created_at, "
                                "updated_at) VALUES (?, ?, ?, ?, 1, ?, ?)",
                                (aid, category, trigger_text, mode, now, now)).lastrowid
            except Exception:
                raise InboxError("That rule already exists.") from None
            self._audit(c, wid, actor, "agent.risk_rule_added", "assistant", aid,
                        {"rule_id": rid, "category": category, "mode": mode})
        return {"id": rid, "category": category, "trigger_text": trigger_text, "mode": mode, "enabled": True}

    def update_risk_rule(self, actor: int, wid: int, aid: str, rule_id: int,
                         enabled: bool | None = None, mode: str | None = None) -> bool:
        sets, args = ["updated_at = ?"], [time.time()]
        if enabled is not None:
            sets.append("enabled = ?"); args.append(int(enabled))
        if mode is not None:
            if mode not in RISK_MODES:
                raise InboxError("Choose 'hand off to a person' or 'hold for approval'.")
            sets.append("mode = ?"); args.append(mode)
        with self._conn() as c:
            changed = c.execute(
                f"UPDATE risk_rules SET {', '.join(sets)} WHERE id = ? AND agent_id = ? AND agent_id IN "
                "(SELECT id FROM assistants WHERE workspace_id = ?)", (*args, rule_id, aid, wid)).rowcount
            if changed:
                self._audit(c, wid, actor, "agent.risk_rule_updated", "assistant", aid,
                            {"rule_id": rule_id, "enabled": enabled, "mode": mode})
        return bool(changed)

    def delete_risk_rule(self, actor: int, wid: int, aid: str, rule_id: int) -> bool:
        with self._conn() as c:
            changed = c.execute("DELETE FROM risk_rules WHERE id = ? AND agent_id = ? AND agent_id IN "
                                "(SELECT id FROM assistants WHERE workspace_id = ?)", (rule_id, aid, wid)).rowcount
            if changed:
                self._audit(c, wid, actor, "agent.risk_rule_deleted", "assistant", aid, {"rule_id": rule_id})
        return bool(changed)

    # ================================================================ conversations (runtime)
    def start_conversation(self, wid: int, aid: str, channel: str = "web_chat", version: int | None = None,
                           variant: str | None = None) -> tuple[str, str]:
        if channel not in CHANNELS:
            raise ValueError("unknown channel")
        cid, token, now = "c_" + secrets.token_urlsafe(12), secrets.token_urlsafe(24), time.time()
        with self._conn() as c:
            c.execute("INSERT INTO conversations (id, workspace_id, agent_id, channel, status, ai_disclosed_at, "
                      "created_at, updated_at, visitor_token_hash, version, variant) "
                      "VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)",
                      (cid, wid, aid, channel, now, now, now, _token_hash(token), version,
                       variant if variant in ("a", "b") else None))
        return cid, token

    def visitor_conversation(self, aid: str, cid: str | None, token: str | None) -> dict | None:
        """The conversation for a returning visitor, if the id and secret token both match."""
        if not cid or not token or len(cid) > 64 or len(token) > 128:
            return None
        with self._conn() as c:
            row = c.execute("SELECT id, workspace_id, agent_id, channel, status, visitor_token_hash, "
                            "end_customer_contact IS NOT NULL AS has_contact FROM conversations "
                            "WHERE id = ? AND agent_id = ?", (cid, aid)).fetchone()
        if not row or not secrets.compare_digest(row["visitor_token_hash"] or "", _token_hash(token)):
            return None
        return {"id": row["id"], "workspace_id": row["workspace_id"], "agent_id": row["agent_id"],
                "channel": row["channel"], "status": row["status"], "has_contact": bool(row["has_contact"])}

    def add_message(self, cid: str, sender: str, content: str, model: str | None = None,
                    review_status: str = "none", reviewed_by: int | None = None,
                    answered: bool | None = None) -> int:
        now = time.time()
        with self._conn() as c:
            mid = c.execute("INSERT INTO messages (conversation_id, sender, content, review_status, reviewed_by, "
                            "reviewed_at, model_used, created_at, answered) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (cid, sender, self._enc(content[:4000]), review_status, reviewed_by,
                             now if reviewed_by else None, model, now,
                             None if answered is None else int(answered))).lastrowid
            c.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, cid))
        return mid

    def _messages(self, c, cid: str) -> list[dict]:
        rows = c.execute("SELECT id, sender, content, review_status, reviewed_by, reviewed_at, model_used, rating, "
                         "created_at, delivered_at, answered FROM messages WHERE conversation_id = ? ORDER BY id",
                         (cid,)).fetchall()
        return [{**dict(r), "content": self._dec(r["content"])} for r in rows]

    def transcript(self, cid: str) -> list[dict]:
        with self._conn() as c:
            return self._messages(c, cid)

    def model_history(self, cid: str, limit: int = 12) -> list[dict]:
        """Messages for the model: only what the customer actually saw, alternating roles."""
        out: list[dict] = []
        for m in self.transcript(cid):
            if m["sender"] == "end_customer":
                role, text = "user", m["content"]
            elif m["review_status"] in DELIVERED:
                role = "assistant"
                text = m["content"] if m["sender"] == "ai" else f"(A person from the team replied:) {m['content']}"
            else:
                continue
            if out and out[-1]["role"] == role:
                out[-1]["content"] += "\n\n" + text
            else:
                out.append({"role": role, "content": text})
        out = out[-limit:]
        while out and out[0]["role"] != "user":
            out.pop(0)
        return out

    def unanswered_streak(self, cid: str) -> int:
        """How many of the latest AI replies in a row couldn't answer from the business info."""
        streak = 0
        for m in reversed(self.transcript(cid)):
            if m["sender"] == "end_customer":
                continue
            if m["sender"] == "ai" and m["answered"] == 0:
                streak += 1
            else:
                break
        return streak

    def visible_since(self, cid: str, after_id: int) -> list[dict]:
        """New messages for the visitor's widget: team replies and approved drafts."""
        return [{"id": m["id"], "sender": m["sender"], "content": m["content"]}
                for m in self.transcript(cid)
                if m["id"] > after_id and m["sender"] in ("ai", "human") and m["review_status"] in DELIVERED]

    def set_status(self, cid: str, status: str) -> None:
        with self._conn() as c:
            closed = time.time() if status == "resolved" else None
            c.execute("UPDATE conversations SET status = ?, updated_at = ?, closed_at = ? WHERE id = ?",
                      (status, time.time(), closed, cid))

    def save_contact(self, cid: str, contact: str) -> None:
        """Store a customer's email/phone with the moment they consented to being contacted."""
        now = time.time()
        with self._conn() as c:
            c.execute("UPDATE conversations SET end_customer_contact = ?, consent_at = ?, updated_at = ? WHERE id = ?",
                      (self._enc(contact.strip()[:120]), now, now, cid))

    def forget_contact(self, cid: str) -> None:
        """The customer withdrew consent: remove their contact details from this conversation."""
        with self._conn() as c:
            c.execute("UPDATE conversations SET end_customer_contact = NULL, consent_at = NULL, updated_at = ? "
                      "WHERE id = ?", (time.time(), cid))

    def contact(self, cid: str) -> str | None:
        with self._conn() as c:
            row = c.execute("SELECT end_customer_contact FROM conversations WHERE id = ?", (cid,)).fetchone()
        return self._dec(row["end_customer_contact"]) if row and row["end_customer_contact"] else None

    def open_escalation(self, cid: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT id, reason, status FROM escalations WHERE conversation_id = ? AND status != 'resolved' "
                            "ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
        return dict(row) if row else None

    def escalate(self, cid: str, reason: str, summary: str) -> tuple[int, bool]:
        """Mark the conversation as needing a person. Returns (escalation id, created?)."""
        if reason not in ESCALATION_REASONS:
            reason = "policy_rule"
        existing = self.open_escalation(cid)
        if existing:
            if self._status(cid) == "active":
                self.set_status(cid, "needs_human")
            return existing["id"], False
        now = time.time()
        # A custom request is a ticket of its own kind; the stored reason stays one the table already allows.
        kind = "custom_request" if reason == "custom_request" else "support"
        stored = "customer_request" if kind == "custom_request" else reason
        with self._conn() as c:
            eid = c.execute("INSERT INTO escalations (conversation_id, reason, summary, status, created_at, kind, due_at) "
                            "VALUES (?, ?, ?, 'open', ?, ?, ?)",
                            (cid, stored, self._enc(summary), now, kind, now + REPLY_WITHIN_S)).lastrowid
            c.execute("UPDATE conversations SET status = 'needs_human', updated_at = ? WHERE id = ? "
                      "AND status IN ('active', 'resolved', 'held_for_review')", (now, cid))
        return eid, True

    # ================================================================ tickets
    # Every escalation is a ticket: a pipeline stage, an optional deal value, and a reply-by time. Custom
    # requests (a visitor asking for something built) are the ones that turn into paid work.
    def _ticket(self, r) -> dict:
        now = time.time()
        done = r["status"] == "resolved" or r["stage"] in ("won", "lost")
        return {
            "id": r["id"], "number": f"T-{r['id']}", "workspace_id": r["workspace_id"], "conversation_id": r["conversation_id"], "kind": r["kind"],
            "reason": r["reason"], "summary": self._dec(r["summary"]) or "", "urgent": is_emergency(self._dec(r["summary"]) or ""), "stage": r["stage"],
            "value_usd": r["value_usd"], "status": r["status"], "created_at": r["created_at"],
            "due_at": r["due_at"], "overdue": bool(not done and r["stage"] == "new" and r["due_at"] and now > r["due_at"]),
            "agent_name": json.loads(r["build_json"]).get("name") or "Assistant",
            "contact": self._dec(r["end_customer_contact"]) if r["end_customer_contact"] else None,
        }

    _TICKET_SELECT = ("SELECT e.id, e.conversation_id, e.kind, e.reason, e.summary, e.stage, e.value_usd, e.status, "
                      "e.created_at, e.due_at, c.workspace_id, a.build_json, c.end_customer_contact FROM escalations e "
                      "JOIN conversations c ON c.id = e.conversation_id JOIN assistants a ON a.id = c.agent_id ")

    def tickets(self, wid: int, stage: str | None = None, kind: str | None = None, limit: int = 300) -> list[dict]:
        where, args = ["c.workspace_id = ?"], [wid]
        if stage:
            if stage not in TICKET_STAGES:
                raise InboxError("Unknown ticket stage.")
            where.append("e.stage = ?"); args.append(stage)
        if kind in ("support", "custom_request"):
            where.append("e.kind = ?"); args.append(kind)
        with self._conn() as c:
            rows = c.execute(f"{self._TICKET_SELECT}WHERE {' AND '.join(where)} ORDER BY e.created_at DESC LIMIT ?",
                             (*args, max(1, min(limit, 500)))).fetchall()
        out = [self._ticket(r) for r in rows]
        out.sort(key=lambda t: not t["overdue"])        # overdue first; the rest stay newest first
        return out

    def update_ticket(self, actor: int, wid: int, ticket_id: int, stage: str | None = None,
                      value_usd: float | None = None, clear_value: bool = False) -> dict | None:
        if stage is not None and stage not in TICKET_STAGES:
            raise InboxError("Unknown ticket stage.")
        if value_usd is not None and not (0 <= value_usd <= 10_000_000):
            raise InboxError("The value has to be between $0 and $10,000,000.")
        with self._conn() as c:
            row = c.execute(f"{self._TICKET_SELECT}WHERE e.id = ? AND c.workspace_id = ?", (ticket_id, wid)).fetchone()
            if row is None:
                return None
            if stage is not None:
                c.execute("UPDATE escalations SET stage = ? WHERE id = ?", (stage, ticket_id))
            if clear_value:
                c.execute("UPDATE escalations SET value_usd = NULL WHERE id = ?", (ticket_id,))
            elif value_usd is not None:
                c.execute("UPDATE escalations SET value_usd = ? WHERE id = ?", (round(value_usd, 2), ticket_id))
            self._audit(c, wid, actor, "ticket.updated", "escalation", str(ticket_id),
                        {"stage": stage, "value_usd": None if clear_value else value_usd})
            row = c.execute(f"{self._TICKET_SELECT}WHERE e.id = ?", (ticket_id,)).fetchone()
        return self._ticket(row)

    def performance(self, wid: int, days: int = 30) -> list[dict]:
        """Per assistant, what the chats turned into: tickets, quotes, wins and their value, and how fast the owner
        replied. Also split by live version and by greeting (A/B). Honest counts only: no scores or predictions."""
        now = time.time()
        since = now - max(1, min(days, 365)) * 86400
        out = []
        for agent in self.agents(wid):
            with self._conn() as c:
                rows = c.execute(
                    "SELECT c.id AS cid, c.version, c.variant, e.id AS eid, e.kind, e.stage, e.value_usd, "
                    "e.created_at AS ecreated, (SELECT MIN(m.created_at) FROM messages m WHERE "
                    "m.conversation_id = c.id AND m.sender = 'human' AND m.created_at >= e.created_at) AS first_reply "
                    "FROM conversations c LEFT JOIN escalations e ON e.conversation_id = c.id "
                    "WHERE c.workspace_id = ? AND c.agent_id = ? AND c.created_at >= ?", (wid, agent["id"], since)).fetchall()
            def blank() -> dict:
                return {"chats": 0, "tickets": 0, "custom_requests": 0, "quoted": 0, "won": 0, "lost": 0,
                        "won_value_usd": 0.0, "open_value_usd": 0.0, "replied_in_24h": 0, "reply_due": 0}
            totals, versions, variants = blank(), {}, {}
            seen = set()
            for r in rows:
                buckets = [totals, versions.setdefault(r["version"], blank())]
                if r["variant"]:
                    buckets.append(variants.setdefault(r["variant"], blank()))
                if r["cid"] not in seen:
                    seen.add(r["cid"])
                    for b in buckets:
                        b["chats"] += 1
                if r["eid"] is None:
                    continue
                for b in buckets:
                    b["tickets"] += 1
                    b["custom_requests"] += r["kind"] == "custom_request"
                    b["quoted"] += r["stage"] in ("quoted", "won")
                    b["won"] += r["stage"] == "won"
                    b["lost"] += r["stage"] == "lost"
                    if r["stage"] == "won":
                        b["won_value_usd"] += r["value_usd"] or 0.0
                    elif r["stage"] in ("new", "contacted", "quoted"):
                        b["open_value_usd"] += r["value_usd"] or 0.0
                    replied = r["first_reply"] is not None and r["first_reply"] <= r["ecreated"] + REPLY_WITHIN_S
                    if replied or now > r["ecreated"] + REPLY_WITHIN_S:       # the 24 hours are up, or it was answered
                        b["reply_due"] += 1
                        b["replied_in_24h"] += replied
            out.append({"id": agent["id"], "name": agent["name"] or "Unnamed assistant", "totals": totals,
                        "versions": {str(v): versions[v] for v in sorted(versions, key=lambda x: (x is None, x))
                                     if v is not None},
                        "variants": variants})
        return out

    def ticket_summary(self, wid: int) -> dict:
        """The pipeline at a glance: how many tickets and how much money sit in each stage."""
        stages = {s: {"count": 0, "value_usd": 0.0} for s in TICKET_STAGES}
        overdue = 0
        for t in self.tickets(wid, limit=500):
            stages[t["stage"]]["count"] += 1
            stages[t["stage"]]["value_usd"] += t["value_usd"] or 0.0
            overdue += t["overdue"]
        return {"stages": stages, "overdue": overdue, "open_value_usd": sum(
            stages[s]["value_usd"] for s in ("new", "contacted", "quoted")), "won_value_usd": stages["won"]["value_usd"]}

    def overdue_tickets(self, now: float | None = None) -> list[dict]:
        """Tickets nobody has touched by their reply-by time, not yet reminded about (for the owner's nudge)."""
        with self._conn() as c:
            rows = c.execute(f"{self._TICKET_SELECT}"
                             "WHERE e.stage = 'new' AND e.status != 'resolved' AND e.sla_notified_at IS NULL "
                             "AND e.due_at < ? ORDER BY e.due_at LIMIT 50", (now or time.time(),)).fetchall()
        return [self._ticket(r) for r in rows]

    def mark_ticket_notified(self, ticket_id: int) -> None:
        with self._conn() as c:
            c.execute("UPDATE escalations SET sla_notified_at = ? WHERE id = ?", (time.time(), ticket_id))

    def _status(self, cid: str) -> str | None:
        with self._conn() as c:
            row = c.execute("SELECT status FROM conversations WHERE id = ?", (cid,)).fetchone()
        return row["status"] if row else None

    # ================================================================ reviewer inbox
    def _conversation_row(self, c, wid: int, cid: str):
        return c.execute("SELECT * FROM conversations WHERE id = ? AND workspace_id = ?", (cid, wid)).fetchone()

    def list_conversations(self, wid: int, status: str | None = None, escalated: bool = False,
                           rating: str | None = None, agent_id: str | None = None,
                           since: float | None = None, until: float | None = None, limit: int = 100) -> list[dict]:
        where, args = ["c.workspace_id = ?"], [wid]
        if status == "open":
            where.append("c.status IN ('needs_human', 'human_active', 'held_for_review')")
        elif status:
            where.append("c.status = ?"); args.append(status)
        if escalated:
            where.append("EXISTS (SELECT 1 FROM escalations e WHERE e.conversation_id = c.id)")
        if rating in ("good", "bad"):
            where.append("EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id AND m.rating = ?)")
            args.append(rating)
        if agent_id:
            where.append("c.agent_id = ?"); args.append(agent_id)
        if since:
            where.append("c.updated_at >= ?"); args.append(since)
        if until:
            where.append("c.updated_at < ?"); args.append(until)
        with self._conn() as c:
            rows = c.execute(
                "SELECT c.id, c.agent_id, c.channel, c.status, c.created_at, c.updated_at, "
                "c.end_customer_contact IS NOT NULL AS has_contact, a.build_json, "
                "(SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count, "
                "(SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id AND m.review_status = 'held') AS held, "
                "(SELECT e.reason FROM escalations e WHERE e.conversation_id = c.id ORDER BY e.id DESC LIMIT 1) AS reason, "
                "(SELECT e.kind FROM escalations e WHERE e.conversation_id = c.id ORDER BY e.id DESC LIMIT 1) AS esc_kind, "
                "(SELECT e.summary FROM escalations e WHERE e.conversation_id = c.id ORDER BY e.id DESC LIMIT 1) AS esc_summary, "
                "(SELECT content FROM messages m WHERE m.conversation_id = c.id AND m.sender = 'end_customer' "
                " ORDER BY m.id DESC LIMIT 1) AS last_customer "
                f"FROM conversations c JOIN assistants a ON a.id = c.agent_id WHERE {' AND '.join(where)} "
                "ORDER BY c.updated_at DESC LIMIT ?", (*args, max(1, min(limit, 500)))).fetchall()
        return [{
            "id": r["id"], "agent_id": r["agent_id"], "agent_name": json.loads(r["build_json"]).get("name") or "Assistant",
            "channel": r["channel"], "status": r["status"], "created_at": r["created_at"], "updated_at": r["updated_at"],
            "has_contact": bool(r["has_contact"]), "message_count": r["message_count"], "held": r["held"],
            "reason": r["reason"], "kind": r["esc_kind"], "urgent": is_emergency(self._dec(r["esc_summary"]) or ""),
            "preview": (self._dec(r["last_customer"]) or "")[:140],
        } for r in rows]

    def conversation(self, wid: int, cid: str) -> dict | None:
        with self._conn() as c:
            row = self._conversation_row(c, wid, cid)
            if not row:
                return None
            messages = self._messages(c, cid)
            escalations = c.execute("SELECT id, reason, kind, summary, assigned_to, status, created_at, resolved_at "
                                    "FROM escalations WHERE conversation_id = ? ORDER BY id", (cid,)).fetchall()
            agent = c.execute("SELECT build_json, delivery_mode FROM assistants WHERE id = ?", (row["agent_id"],)).fetchone()
            reviewers = {r["id"]: r["email"] for r in c.execute(
                "SELECT u.id, u.email FROM users u JOIN memberships m ON m.user_id = u.id WHERE m.workspace_id = ?",
                (wid,)).fetchall()}
        return {
            "id": row["id"], "agent_id": row["agent_id"], "channel": row["channel"], "status": row["status"],
            "agent_name": json.loads(agent["build_json"]).get("name") or "Assistant",
            "delivery_mode": agent["delivery_mode"],
            "ai_disclosed_at": row["ai_disclosed_at"], "consent_at": row["consent_at"],
            "contact": self._dec(row["end_customer_contact"]) if row["end_customer_contact"] else None,
            "created_at": row["created_at"], "closed_at": row["closed_at"], "updated_at": row["updated_at"],
            "messages": [{**m, "reviewed_by_email": reviewers.get(m["reviewed_by"])} for m in messages],
            "escalations": [{**dict(e), "summary": self._dec(e["summary"]), "urgent": is_emergency(self._dec(e["summary"]) or "")}
                            for e in escalations],
        }

    def human_reply(self, actor: int, wid: int, cid: str, text: str) -> dict:
        text = (text or "").strip()
        if not text:
            raise InboxError("Write a reply first.")
        with self._conn() as c:
            row = self._conversation_row(c, wid, cid)
        if not row:
            raise InboxError("That conversation isn't in this workspace.")
        mid = self.add_message(cid, "human", text[:4000], reviewed_by=actor)
        with self._conn() as c:
            c.execute("UPDATE conversations SET status = 'human_active', updated_at = ? WHERE id = ? AND status != 'resolved'",
                      (time.time(), cid))
            c.execute("UPDATE escalations SET status = 'assigned', assigned_to = COALESCE(assigned_to, ?) "
                      "WHERE conversation_id = ? AND status = 'open'", (actor, cid))
            self._audit(c, wid, actor, "conversation.human_replied", "conversation", cid, {"message_id": mid})
        return {"message_id": mid, "contact": self.contact(cid)}

    def resolve(self, actor: int, wid: int, cid: str) -> bool:
        now = time.time()
        with self._conn() as c:
            changed = c.execute("UPDATE conversations SET status = 'resolved', closed_at = ?, updated_at = ? "
                                "WHERE id = ? AND workspace_id = ?", (now, now, cid, wid)).rowcount
            if changed:
                c.execute("UPDATE escalations SET status = 'resolved', resolved_at = ? "
                          "WHERE conversation_id = ? AND status != 'resolved'", (now, cid))
                c.execute("UPDATE messages SET review_status = 'rejected', reviewed_by = ?, reviewed_at = ? "
                          "WHERE conversation_id = ? AND review_status = 'held'", (actor, now, cid))
                self._audit(c, wid, actor, "conversation.resolved", "conversation", cid)
        return bool(changed)

    def mark_delivered(self, mid: int) -> None:
        with self._conn() as c:
            c.execute("UPDATE messages SET delivered_at = ? WHERE id = ?", (time.time(), mid))

    # ---------------------------------------------------------------- held replies
    def held(self, wid: int) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT m.id, m.conversation_id, m.content, m.created_at, c.channel, c.agent_id, a.build_json "
                "FROM messages m JOIN conversations c ON c.id = m.conversation_id JOIN assistants a ON a.id = c.agent_id "
                "WHERE c.workspace_id = ? AND m.review_status = 'held' ORDER BY m.created_at", (wid,)).fetchall()
        return [{"id": r["id"], "conversation_id": r["conversation_id"], "draft": self._dec(r["content"]),
                 "created_at": r["created_at"], "channel": r["channel"], "agent_id": r["agent_id"],
                 "agent_name": json.loads(r["build_json"]).get("name") or "Assistant"} for r in rows]

    def _held_row(self, c, wid: int, mid: int):
        return c.execute("SELECT m.id, m.conversation_id, m.content, c.channel FROM messages m "
                         "JOIN conversations c ON c.id = m.conversation_id "
                         "WHERE m.id = ? AND c.workspace_id = ? AND m.review_status = 'held'", (mid, wid)).fetchone()

    def _after_review(self, c, cid: str) -> None:
        still_held = c.execute("SELECT 1 FROM messages WHERE conversation_id = ? AND review_status = 'held'",
                               (cid,)).fetchone()
        if not still_held:
            open_esc = c.execute("SELECT 1 FROM escalations WHERE conversation_id = ? AND status != 'resolved'",
                                 (cid,)).fetchone()
            c.execute("UPDATE conversations SET status = ?, updated_at = ? WHERE id = ? AND status = 'held_for_review'",
                      ("needs_human" if open_esc else "active", time.time(), cid))

    def approve(self, actor: int, wid: int, mid: int, edited_text: str | None = None) -> dict:
        """Send a held draft as is, or after editing. Returns what to deliver."""
        now = time.time()
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = self._held_row(c, wid, mid)
            if not row:
                c.execute("ROLLBACK")
                raise InboxError("That reply is no longer waiting for review.")
            if edited_text is not None and edited_text.strip():
                text = edited_text.strip()[:4000]
                c.execute("UPDATE messages SET content = ?, review_status = 'edited', reviewed_by = ?, reviewed_at = ? "
                          "WHERE id = ?", (self._enc(text), actor, now, mid))
                status = "edited"
            else:
                text = self._dec(row["content"])
                c.execute("UPDATE messages SET review_status = 'approved', reviewed_by = ?, reviewed_at = ? WHERE id = ?",
                          (actor, now, mid))
                status = "approved"
            self._after_review(c, row["conversation_id"])
            self._audit(c, wid, actor, f"review.{status}", "message", str(mid), {"conversation": row["conversation_id"]})
            c.execute("COMMIT")
        return {"conversation_id": row["conversation_id"], "channel": row["channel"], "text": text,
                "contact": self.contact(row["conversation_id"]), "status": status}

    def reject(self, actor: int, wid: int, mid: int) -> str:
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = self._held_row(c, wid, mid)
            if not row:
                c.execute("ROLLBACK")
                raise InboxError("That reply is no longer waiting for review.")
            c.execute("UPDATE messages SET review_status = 'rejected', reviewed_by = ?, reviewed_at = ? WHERE id = ?",
                      (actor, time.time(), mid))
            self._after_review(c, row["conversation_id"])
            self._audit(c, wid, actor, "review.rejected", "message", str(mid), {"conversation": row["conversation_id"]})
            c.execute("COMMIT")
        return row["conversation_id"]

    def overdue_held(self, now: float | None = None) -> list[dict]:
        """Held replies waiting longer than their workspace's reminder time, not yet reminded."""
        now = now or time.time()
        with self._conn() as c:
            rows = c.execute(
                "SELECT m.id, c.workspace_id, w.name, w.held_sla_minutes FROM messages m "
                "JOIN conversations c ON c.id = m.conversation_id JOIN workspaces w ON w.id = c.workspace_id "
                "WHERE m.review_status = 'held' AND m.sla_notified_at IS NULL AND w.held_sla_minutes > 0 "
                "AND m.created_at <= ? - w.held_sla_minutes * 60", (now,)).fetchall()
        return [dict(r) for r in rows]

    def mark_sla_notified(self, mid: int) -> None:
        with self._conn() as c:
            c.execute("UPDATE messages SET sla_notified_at = ? WHERE id = ?", (time.time(), mid))

    # ---------------------------------------------------------------- ratings and corrections
    def message_in_workspace(self, wid: int, mid: int) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT m.id, m.sender, m.content, m.conversation_id, c.agent_id FROM messages m "
                            "JOIN conversations c ON c.id = m.conversation_id WHERE m.id = ? AND c.workspace_id = ?",
                            (mid, wid)).fetchone()
            if not row:
                return None
            prev = c.execute("SELECT content FROM messages WHERE conversation_id = ? AND id < ? AND sender = 'end_customer' "
                             "ORDER BY id DESC LIMIT 1", (row["conversation_id"], mid)).fetchone()
        return {"id": row["id"], "sender": row["sender"], "content": self._dec(row["content"]),
                "conversation_id": row["conversation_id"], "agent_id": row["agent_id"],
                "customer_text": self._dec(prev["content"]) if prev else ""}

    def rate(self, actor: int, wid: int, mid: int, rating: str | None) -> bool:
        if rating not in ("good", "bad", None):
            raise InboxError("Rate a reply as good or bad.")
        with self._conn() as c:
            changed = c.execute("UPDATE messages SET rating = ?, rated_by = ? WHERE id = ? AND sender = 'ai' AND "
                                "conversation_id IN (SELECT id FROM conversations WHERE workspace_id = ?)",
                                (rating, actor, mid, wid)).rowcount
            if changed:
                self._audit(c, wid, actor, "review.rated", "message", str(mid), {"rating": rating})
        return bool(changed)

    def propose_correction(self, actor: int, wid: int, mid: int, note: str, target: str, text: str) -> int:
        if self.message_in_workspace(wid, mid) is None:
            raise InboxError("That message isn't in this workspace.")
        payload = json.dumps({"target": target if target in ("rules", "info") else "rules", "text": text[:300]})
        with self._conn() as c:
            cid = c.execute("INSERT INTO corrections (message_id, reviewer_note, suggested_rule_text, status, proposed_by, "
                            "created_at) VALUES (?, ?, ?, 'proposed', ?, ?)",
                            (mid, self._enc(note[:1000]), self._enc(payload), actor, time.time())).lastrowid
            self._audit(c, wid, actor, "correction.proposed", "correction", str(cid), {"message_id": mid})
        return cid

    def corrections(self, wid: int, status: str | None = None) -> list[dict]:
        args = [wid]
        extra = ""
        if status:
            extra, args = " AND k.status = ?", [wid, status]
        with self._conn() as c:
            rows = c.execute(
                "SELECT k.id, k.message_id, k.reviewer_note, k.suggested_rule_text, k.status, k.created_at, "
                "k.reviewed_at, c.agent_id, c.id AS conversation_id, a.build_json FROM corrections k "
                "JOIN messages m ON m.id = k.message_id JOIN conversations c ON c.id = m.conversation_id "
                "JOIN assistants a ON a.id = c.agent_id "
                f"WHERE c.workspace_id = ?{extra} ORDER BY k.id DESC", args).fetchall()
        out = []
        for r in rows:
            suggestion = json.loads(self._dec(r["suggested_rule_text"]) or "{}")
            out.append({"id": r["id"], "message_id": r["message_id"], "note": self._dec(r["reviewer_note"]),
                        "target": suggestion.get("target", "rules"), "text": suggestion.get("text", ""),
                        "status": r["status"], "created_at": r["created_at"], "reviewed_at": r["reviewed_at"],
                        "agent_id": r["agent_id"], "conversation_id": r["conversation_id"],
                        "agent_name": json.loads(r["build_json"]).get("name") or "Assistant"})
        return out

    def decide_correction(self, actor: int, wid: int, correction_id: int, accept: bool,
                          text: str | None = None, target: str | None = None) -> dict:
        """A person accepts (applying it to the agent's Rules or Info) or rejects a proposal."""
        item = next((k for k in self.corrections(wid) if k["id"] == correction_id), None)
        if not item or item["status"] != "proposed":
            raise InboxError("That correction isn't waiting for a decision.")
        now = time.time()
        if not accept:
            with self._conn() as c:
                c.execute("UPDATE corrections SET status = 'rejected', reviewed_by = ?, reviewed_at = ? WHERE id = ?",
                          (actor, now, correction_id))
                self._audit(c, wid, actor, "correction.rejected", "correction", str(correction_id))
            return {"status": "rejected"}
        text = (text if text is not None else item["text"]).strip()[:300]
        target = target or item["target"]
        if not text:
            raise InboxError("The rule or info can't be empty.")
        agent = self.agent(wid, item["agent_id"])
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            if target == "info":
                build = agent["build"]
                if len(build.get("knowledge", [])) >= 10:
                    c.execute("ROLLBACK")
                    raise InboxError("This assistant already has 10 pieces of info. Merge some first.")
                billed = c.execute("SELECT status, amount_cents FROM assistant_billing WHERE assistant_id = ?",
                                   (agent["id"],)).fetchone()
                new_build = {**build, "knowledge": [*build.get("knowledge", []),
                                                    {"type": "notes", "label": "Correction", "text": text}]}
                if billed and billed["status"] in ("active", "checkout_pending") and billed["amount_cents"] is not None \
                        and int(quote(Build(**new_build))["total_usd"] * 100) != billed["amount_cents"]:
                    c.execute("ROLLBACK")
                    raise InboxError("Adding info would change this assistant's locked monthly price. Add it as a rule.")
                c.execute("UPDATE assistants SET build_json = ?, updated_at = ? WHERE id = ? AND workspace_id = ?",
                          (json.dumps(new_build), now, agent["id"], wid))
            else:
                rules = agent["custom_rules"]
                if len(rules) >= 30:
                    c.execute("ROLLBACK")
                    raise InboxError("This assistant already has 30 custom rules. Remove one first.")
                c.execute("UPDATE assistants SET custom_rules = ?, updated_at = ? WHERE id = ? AND workspace_id = ?",
                          (json.dumps([*rules, text]), now, agent["id"], wid))
            c.execute("UPDATE corrections SET status = 'accepted', reviewed_by = ?, reviewed_at = ?, "
                      "suggested_rule_text = ? WHERE id = ?",
                      (actor, now, self._enc(json.dumps({"target": target, "text": text})), correction_id))
            self._audit(c, wid, actor, "correction.accepted", "assistant", agent["id"],
                        {"correction_id": correction_id, "target": target})
            c.execute("COMMIT")
        return {"status": "accepted", "agent_id": agent["id"], "target": target}

    # ================================================================ onboarding and operator notes
    def manual_checks(self, wid: int, aid: str) -> dict:
        with self._conn() as c:
            rows = c.execute("SELECT o.item, o.checked_at, u.email FROM onboarding_checks o "
                             "LEFT JOIN users u ON u.id = o.checked_by WHERE o.workspace_id = ? AND o.agent_id = ?",
                             (wid, aid)).fetchall()
        return {r["item"]: {"checked_at": r["checked_at"], "by": r["email"]} for r in rows}

    def set_check(self, actor: int, wid: int, aid: str, item: str, checked: bool) -> None:
        with self._conn() as c:
            if checked:
                c.execute("INSERT OR REPLACE INTO onboarding_checks (workspace_id, agent_id, item, checked_by, checked_at) "
                          "VALUES (?, ?, ?, ?, ?)", (wid, aid, item, actor, time.time()))
            else:
                c.execute("DELETE FROM onboarding_checks WHERE workspace_id = ? AND agent_id = ? AND item = ?",
                          (wid, aid, item))
            self._audit(c, wid, actor, "onboarding.checked" if checked else "onboarding.unchecked",
                        "assistant", aid, {"item": item})

    def add_note(self, actor: int, wid: int, body: str) -> int:
        body = (body or "").strip()[:4000]
        if not body:
            raise InboxError("Write a note first.")
        with self._conn() as c:
            return c.execute("INSERT INTO operator_notes (workspace_id, author_id, body, created_at) VALUES (?, ?, ?, ?)",
                             (wid, actor, self._enc(body), time.time())).lastrowid

    def notes(self, wid: int) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT n.id, n.body, n.created_at, u.email FROM operator_notes n "
                             "LEFT JOIN users u ON u.id = n.author_id WHERE n.workspace_id = ? ORDER BY n.id DESC",
                             (wid,)).fetchall()
        return [{"id": r["id"], "body": self._dec(r["body"]), "created_at": r["created_at"], "author": r["email"]}
                for r in rows]

    def delete_note(self, wid: int, note_id: int) -> bool:
        with self._conn() as c:
            return c.execute("DELETE FROM operator_notes WHERE id = ? AND workspace_id = ?",
                             (note_id, wid)).rowcount == 1

    def audit_log(self, wid: int, limit: int = 200) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT a.action, a.entity_type, a.entity_id, a.details_json, a.created_at, u.email "
                             "FROM audit_log a LEFT JOIN users u ON u.id = a.actor_user_id WHERE a.workspace_id = ? "
                             "ORDER BY a.id DESC LIMIT ?", (wid, limit)).fetchall()
        return [{"action": r["action"], "entity_type": r["entity_type"], "entity_id": r["entity_id"],
                 "details": json.loads(r["details_json"]), "created_at": r["created_at"], "actor": r["email"]}
                for r in rows]

    # ================================================================ usage
    def usage(self, wid: int, days: int = 30) -> dict:
        since = time.time() - days * 86400
        with self._conn() as c:
            by_kind = c.execute("SELECT kind, COUNT(*) AS calls, COALESCE(SUM(cost_usd), 0) AS cost FROM api_usage_logs "
                                "WHERE workspace_id = ? AND created_at >= ? GROUP BY kind ORDER BY kind",
                                (wid, since)).fetchall()
            convs = c.execute("SELECT COUNT(*) FROM conversations WHERE workspace_id = ? AND created_at >= ?",
                              (wid, since)).fetchone()[0]
            escalations = c.execute("SELECT COUNT(*) FROM escalations e JOIN conversations c ON c.id = e.conversation_id "
                                    "WHERE c.workspace_id = ? AND e.created_at >= ?", (wid, since)).fetchone()[0]
            ledger = c.execute("SELECT COALESCE(SUM(CASE WHEN reason = 'execution' THEN -delta ELSE 0 END), 0) AS used, "
                               "COALESCE(SUM(CASE WHEN reason = 'refund' THEN delta ELSE 0 END), 0) AS refunded "
                               "FROM credit_ledger WHERE workspace_id = ? AND created_at >= ?", (wid, since)).fetchone()
        return {"days": days, "conversations": convs, "escalations": escalations,
                "credits_used": ledger["used"] - ledger["refunded"],
                "ai": [{"kind": r["kind"], "calls": r["calls"], "cost_usd": round(r["cost"], 4)} for r in by_kind]}

    # ================================================================ outbox (email with retries)
    def enqueue(self, wid: int | None, kind: str, recipient: str, subject: str, body: str,
                dedupe_key: str | None = None) -> bool:
        with self._conn() as c:
            return c.execute("INSERT OR IGNORE INTO notification_outbox (workspace_id, kind, recipient, subject, body, "
                             "dedupe_key, next_attempt_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                             (wid, kind, recipient, subject[:200], self._enc(body), dedupe_key,
                              time.time(), time.time())).rowcount == 1

    def due_notifications(self, limit: int = 20) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT id, kind, recipient, subject, body, attempts FROM notification_outbox "
                             "WHERE sent_at IS NULL AND failed_at IS NULL AND next_attempt_at <= ? ORDER BY id LIMIT ?",
                             (time.time(), limit)).fetchall()
        return [{**dict(r), "body": self._dec(r["body"])} for r in rows]

    def notification_sent(self, nid: int) -> None:
        with self._conn() as c:
            c.execute("UPDATE notification_outbox SET sent_at = ?, attempts = attempts + 1, last_error = NULL WHERE id = ?",
                      (time.time(), nid))

    def notification_failed(self, nid: int, error: str) -> None:
        with self._conn() as c:
            row = c.execute("SELECT attempts FROM notification_outbox WHERE id = ?", (nid,)).fetchone()
            attempts = (row["attempts"] if row else 0) + 1
            if attempts >= OUTBOX_MAX_ATTEMPTS:
                c.execute("UPDATE notification_outbox SET attempts = ?, failed_at = ?, last_error = ? WHERE id = ?",
                          (attempts, time.time(), error[:200], nid))
            else:
                delay = 60 * (2 ** attempts)      # 2, 4, 8, 16, 32 minutes
                c.execute("UPDATE notification_outbox SET attempts = ?, next_attempt_at = ?, last_error = ? WHERE id = ?",
                          (attempts, time.time() + delay, error[:200], nid))

    def notification_stats(self) -> dict:
        with self._conn() as c:
            row = c.execute("SELECT SUM(sent_at IS NULL AND failed_at IS NULL) AS pending, "
                            "SUM(failed_at IS NOT NULL) AS failed FROM notification_outbox").fetchone()
        return {"pending": row["pending"] or 0, "failed": row["failed"] or 0}

    # ================================================================ retention, export, deletion
    def purge_expired(self, now: float | None = None) -> dict:
        """Delete conversations older than each workspace's retention, plus old outbox and trial rows."""
        now = now or time.time()
        with self._conn() as c:
            convs = c.execute("DELETE FROM conversations WHERE id IN (SELECT c.id FROM conversations c "
                              "JOIN workspaces w ON w.id = c.workspace_id "
                              "WHERE c.updated_at < ? - w.retention_days * 86400)", (now,)).rowcount
            c.execute("DELETE FROM notification_outbox WHERE (sent_at IS NOT NULL OR failed_at IS NOT NULL) "
                      "AND created_at < ?", (now - 30 * 86400,))
            c.execute("DELETE FROM trial_sessions WHERE expires_at < ?", (now,))
            for table, column in (("chat_questions", "asked_at"), ("customer_messages", "created_at")):
                c.execute(f"DELETE FROM {table} WHERE id IN (SELECT q.id FROM {table} q "
                          "JOIN assistants a ON a.id = q.assistant_id JOIN workspaces w ON w.id = a.workspace_id "
                          f"WHERE q.{column} < ? - MIN(w.retention_days, 30) * 86400)", (now,))
        return {"conversations": convs}

    def export(self, wid: int) -> dict:
        settings = self.settings(wid)
        with self._conn() as c:
            cids = [r["id"] for r in c.execute("SELECT id FROM conversations WHERE workspace_id = ? ORDER BY created_at",
                                                (wid,)).fetchall()]
            agents = c.execute("SELECT id, build_json, custom_rules, delivery_mode, created_at FROM assistants "
                               "WHERE workspace_id = ?", (wid,)).fetchall()
            evals = c.execute("SELECT e.agent_id, e.question, e.expected_behavior, e.expected_facts, e.pass_criteria, "
                              "e.source FROM eval_cases e JOIN assistants a ON a.id = e.agent_id "
                              "WHERE a.workspace_id = ?", (wid,)).fetchall()
        return {
            "exported_at": time.time(), "workspace": settings,
            "assistants": [{"id": a["id"], "build": json.loads(a["build_json"]),
                            "custom_rules": json.loads(a["custom_rules"] or "[]"), "delivery_mode": a["delivery_mode"],
                            "risk_rules": self.risk_rules(wid, a["id"]), "created_at": a["created_at"]} for a in agents],
            "conversations": [self.conversation(wid, cid) for cid in cids],
            "corrections": self.corrections(wid),
            "eval_cases": [{"agent_id": e["agent_id"], "question": self._dec(e["question"]),
                            "expected_behavior": e["expected_behavior"],
                            "expected_facts": self._dec(e["expected_facts"]),
                            "pass_criteria": self._dec(e["pass_criteria"]), "source": e["source"]} for e in evals],
            "audit_log": self.audit_log(wid, limit=10000),
        }

    def delete_conversation(self, actor: int, wid: int, cid: str) -> bool:
        with self._conn() as c:
            changed = c.execute("DELETE FROM conversations WHERE id = ? AND workspace_id = ?", (cid, wid)).rowcount
            if changed:
                self._audit(c, wid, actor, "data.conversation_deleted", "conversation", cid)
        return bool(changed)

    def erase_contact(self, actor: int, wid: int, contact: str) -> int:
        """Data deletion request: delete every conversation in this workspace with that email/phone."""
        target = "".join((contact or "").lower().split())
        if len(target) < 5:
            raise InboxError("Enter the customer's full email address or phone number.")
        digits = "".join(ch for ch in target if ch.isdigit())
        with self._conn() as c:
            rows = c.execute("SELECT id, end_customer_contact FROM conversations WHERE workspace_id = ? "
                             "AND end_customer_contact IS NOT NULL", (wid,)).fetchall()
            legacy = c.execute("SELECT id, contact FROM customer_messages WHERE assistant_id IN "
                               "(SELECT id FROM assistants WHERE workspace_id = ?)", (wid,)).fetchall()

        def same(stored) -> bool:
            value = "".join((self._dec(stored) or "").lower().split())
            value_digits = "".join(ch for ch in value if ch.isdigit())
            return value == target or (len(digits) >= 7 and value_digits.endswith(digits[-10:]))
        doomed = [r["id"] for r in rows if same(r["end_customer_contact"])]
        legacy_doomed = [r["id"] for r in legacy if same(r["contact"])]
        with self._conn() as c:
            for cid in doomed:
                c.execute("DELETE FROM conversations WHERE id = ? AND workspace_id = ?", (cid, wid))
            for lid in legacy_doomed:
                c.execute("DELETE FROM customer_messages WHERE id = ?", (lid,))
            self._audit(c, wid, actor, "data.contact_erased", "workspace", str(wid), {"conversations": len(doomed)})
        return len(doomed)

    def delete_all_conversations(self, actor: int, wid: int) -> int:
        with self._conn() as c:
            n = c.execute("DELETE FROM conversations WHERE workspace_id = ?", (wid,)).rowcount
            for table in ("chat_questions", "customer_messages"):
                c.execute(f"DELETE FROM {table} WHERE assistant_id IN (SELECT id FROM assistants WHERE workspace_id = ?)",
                          (wid,))
            self._audit(c, wid, actor, "data.all_conversations_deleted", "workspace", str(wid), {"count": n})
        return n

    # ================================================================ managed billing (webhook-driven)
    def stripe_event_seen(self, event_id: str) -> bool:
        with self._conn() as c:
            return c.execute("SELECT 1 FROM stripe_events WHERE event_id = ?", (event_id,)).fetchone() is not None

    def record_stripe_event(self, event_id: str | None, event_type: str) -> None:
        if not event_id:
            return
        with self._conn() as c:
            c.execute("INSERT OR IGNORE INTO stripe_events (event_id, type, processed_at) VALUES (?, ?, ?)",
                      (event_id, event_type[:80], time.time()))

    def workspace_by_subscription(self, subscription_id: str) -> int | None:
        with self._conn() as c:
            row = c.execute("SELECT id FROM workspaces WHERE stripe_subscription_id = ?", (subscription_id,)).fetchone()
        return row["id"] if row else None

    def workspace_by_customer(self, customer_id: str) -> int | None:
        with self._conn() as c:
            row = c.execute("SELECT id FROM workspaces WHERE stripe_customer_id = ?", (customer_id,)).fetchone()
        return row["id"] if row else None

    def billing_ids(self, wid: int) -> dict:
        with self._conn() as c:
            row = c.execute("SELECT stripe_customer_id, stripe_subscription_id FROM workspaces WHERE id = ?",
                            (wid,)).fetchone()
        return dict(row) if row else {}

    def apply_workspace_subscription(self, wid: int, customer_id: str | None, subscription_id: str | None,
                                     status: str, event_created: int) -> bool:
        """Webhook only: Stripe is the source of truth for a managed workspace's plan."""
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT billing_event_created FROM workspaces WHERE id = ?", (wid,)).fetchone()
            if not row:
                c.execute("ROLLBACK")
                return False
            if event_created < row["billing_event_created"]:
                c.execute("COMMIT")
                return True              # older than what we already applied
            tier = "managed" if status in ("active", "past_due", "trialing") else "free"
            c.execute("UPDATE workspaces SET stripe_customer_id = COALESCE(?, stripe_customer_id), "
                      "stripe_subscription_id = COALESCE(?, stripe_subscription_id), billing_status = ?, "
                      "subscription_tier = ?, billing_event_created = ?, "
                      "grace_until = CASE WHEN ? = 'active' THEN NULL ELSE grace_until END WHERE id = ?",
                      (customer_id, subscription_id, status, tier, event_created, status, wid))
            if status in ("canceled", "unpaid", "incomplete_expired"):
                self._zero_credits(c, wid, f"plan-ended:{subscription_id}:{event_created}")
            self._audit(c, wid, None, "billing.workspace_subscription", "workspace", str(wid), {"status": status})
            c.execute("COMMIT")
        return True

    def _owner_for_ledger(self, c, wid: int) -> int | None:
        row = c.execute("SELECT user_id FROM memberships WHERE workspace_id = ? AND role = 'client_owner' "
                        "ORDER BY created_at LIMIT 1", (wid,)).fetchone()
        if row:
            return row["user_id"]
        row = c.execute("SELECT user_id FROM memberships WHERE workspace_id = ? ORDER BY created_at LIMIT 1",
                        (wid,)).fetchone()
        return row["user_id"] if row else None

    def _zero_credits(self, c, wid: int, request_id: str) -> None:
        remaining = c.execute("SELECT message_credits_remaining FROM workspaces WHERE id = ?", (wid,)).fetchone()[0]
        owner = self._owner_for_ledger(c, wid)
        if remaining and owner is not None:
            inserted = c.execute("INSERT OR IGNORE INTO credit_ledger (user_id, workspace_id, delta, reason, request_id, "
                                 "created_at) VALUES (?, ?, ?, 'manual', ?, ?)",
                                 (owner, wid, -remaining, request_id, time.time())).rowcount
            if inserted:
                c.execute("UPDATE workspaces SET message_credits_remaining = 0 WHERE id = ?", (wid,))

    def top_up_credits(self, wid: int, allowance: int, request_id: str, reason: str = "plan_grant",
                       actor: int | None = None) -> int:
        """Top a workspace up to its monthly allowance, once per request id (e.g. a Stripe invoice)."""
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT message_credits_remaining FROM workspaces WHERE id = ?", (wid,)).fetchone()
            owner = self._owner_for_ledger(c, wid)
            if not row or owner is None:
                c.execute("ROLLBACK")
                return 0
            delta = allowance if reason == "manual" else max(0, allowance - row["message_credits_remaining"])
            inserted = c.execute("INSERT OR IGNORE INTO credit_ledger (user_id, workspace_id, delta, reason, request_id, "
                                 "created_at) VALUES (?, ?, ?, ?, ?, ?)",
                                 (actor or owner, wid, delta, reason, request_id, time.time())).rowcount
            if inserted and delta:
                c.execute("UPDATE workspaces SET message_credits_remaining = MAX(0, message_credits_remaining + ?), "
                          "credits_reset_at = ? WHERE id = ?", (delta, time.time(), wid))
            if inserted:
                self._audit(c, wid, actor, "billing.credits_granted", "workspace", str(wid),
                            {"delta": delta, "reason": reason})
            c.execute("COMMIT")
        return delta if inserted else 0

    def payment_failed(self, wid: int, grace_days: int, event_created: int) -> float | None:
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT grace_until, billing_event_created FROM workspaces WHERE id = ?", (wid,)).fetchone()
            if not row:
                c.execute("ROLLBACK")
                return None
            grace = row["grace_until"] or time.time() + grace_days * 86400
            c.execute("UPDATE workspaces SET billing_status = 'past_due', grace_until = ?, "
                      "billing_event_created = MAX(billing_event_created, ?) WHERE id = ?", (grace, event_created, wid))
            self._audit(c, wid, None, "billing.payment_failed", "workspace", str(wid), {"grace_until": grace})
            c.execute("COMMIT")
        return grace

    def downgrade_after_grace(self, now: float | None = None) -> list[int]:
        now = now or time.time()
        with self._conn() as c:
            rows = c.execute("SELECT id FROM workspaces WHERE billing_status = 'past_due' AND grace_until IS NOT NULL "
                             "AND grace_until < ?", (now,)).fetchall()
        done = []
        for r in rows:
            with self._conn() as c:
                c.execute("BEGIN IMMEDIATE")
                c.execute("UPDATE workspaces SET billing_status = 'downgraded', subscription_tier = 'free' WHERE id = ?",
                          (r["id"],))
                self._zero_credits(c, r["id"], f"grace-ended:{r['id']}:{int(now)}")
                self._audit(c, r["id"], None, "billing.downgraded_after_grace", "workspace", str(r["id"]))
                c.execute("COMMIT")
            done.append(r["id"])
        return done

    def refunded(self, wid: int, full: bool, charge_id: str) -> None:
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            if full:
                c.execute("UPDATE workspaces SET billing_status = 'refunded' WHERE id = ?", (wid,))
                self._zero_credits(c, wid, f"refund:{charge_id}")
            self._audit(c, wid, None, "billing.refunded", "workspace", str(wid), {"full": full})
            c.execute("COMMIT")

    # ================================================================ operator overview
    def operator_overview(self, evals) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT w.id, w.name, w.managed_by_operator, w.hide_branding, w.subscription_tier, w.billing_status, "
                "w.grace_until, "
                "w.message_credits_remaining, "
                "(SELECT COUNT(*) FROM assistants a WHERE a.workspace_id = w.id) AS agents, "
                "(SELECT COUNT(*) FROM publications p JOIN assistants a ON a.id = p.assistant_id "
                " WHERE a.workspace_id = w.id AND p.status = 'live') AS live, "
                "(SELECT COUNT(*) FROM escalations e JOIN conversations c ON c.id = e.conversation_id "
                " WHERE c.workspace_id = w.id AND e.status != 'resolved') AS open_escalations, "
                "(SELECT COUNT(*) FROM messages m JOIN conversations c ON c.id = m.conversation_id "
                " WHERE c.workspace_id = w.id AND m.review_status = 'held') AS held, "
                "(SELECT COALESCE(SUM(-delta), 0) FROM credit_ledger l WHERE l.workspace_id = w.id "
                " AND l.reason IN ('execution', 'refund') AND l.created_at >= ?) AS credits_used_30d, "
                "(SELECT u.email FROM memberships m JOIN users u ON u.id = m.user_id WHERE m.workspace_id = w.id "
                " AND m.role = 'client_owner' ORDER BY m.created_at LIMIT 1) AS owner_email "
                "FROM workspaces w ORDER BY w.managed_by_operator DESC, w.name", (time.time() - 30 * 86400,)).fetchall()
            agent_rows = c.execute("SELECT id, workspace_id FROM assistants").fetchall()
        rates: dict[int, list[float]] = {}
        for a in agent_rows:
            latest = evals.latest_run(a["id"])
            if latest and latest["pass_rate"] is not None:
                rates.setdefault(a["workspace_id"], []).append(latest["pass_rate"])
        return [{**dict(r), "managed_by_operator": bool(r["managed_by_operator"]), "hide_branding": bool(r["hide_branding"]),
                 "eval_pass_rate": (round(sum(rates[r["id"]]) / len(rates[r["id"]]), 3) if r["id"] in rates else None)}
                for r in rows]
