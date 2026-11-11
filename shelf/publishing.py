"""Taking an assistant "out of the store": publishing it so real customers can chat with it.

Pipeline (owner side):
  1. The owner confirms by email (one-time code) that they want it live.  [shelf/accounts.py]
  2. The setup must be complete: a job, a personality, and at least one piece of info.
  3. A FROZEN SNAPSHOT of the setup is published. Edits in the workshop don't reach customers
     until the owner presses "update live version".
  4. A public SITE KEY (pk_...) is issued. It isn't secret: it's pasted into the owner's site.
  5. The owner lists WHERE THE CHAT GOES: whole sites, *.wildcard domains, or single pages
     (normalize_site_rule). Browsers on other sites are refused; the page list decides where
     the bubble appears on an allowed site.

Runtime (customer side, see web/main.py /api/public/chat): the key must be live, the
request must come from an allowed website, the assistant must have monthly messages left,
and per-visitor and overall spend limits apply.

Honest limits: the allowed-website check stops other sites' browsers, but a determined person can
fake an Origin header outside a browser. The monthly allowance and spend caps are the real
protection against abuse. Customer questions and replies are kept for 30 days so the owner can
see what people ask (QUESTION_LOG_DAYS), then deleted.
"""
import json
import math
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .catalog import TRIAL_DAYS, Build, validate

FREE_MONTHLY_MESSAGES = 50       # free tier: enough to try it with real customers
PAID_MONTHLY_MESSAGES = 2000     # with an active subscription
MAX_GREETING = 200
MAX_SITE_RULES = 25         # whole sites, *.wildcards, and single pages together
CONSENT_WINDOW_S = 30 * 60       # an email confirmation is good for 30 minutes
# Each live assistant's own daily AI spending limit, so one busy (or abused) website can't use up the
# whole service's daily budget. Roughly 20 replies a day on free, 150 on paid, at current prices.
EXEMPT_MONTHLY_MESSAGES = 10_000_000   # "no monthly limit" for assistants the operator exempts


def exempt_agents() -> set[str]:
    """Assistants the operator keeps free and always on (DESKFLYAI_EXEMPT_AGENTS): a comma list of agent ids or site keys."""
    return {part.strip() for part in os.environ.get("DESKFLYAI_EXEMPT_AGENTS", "").split(",") if part.strip()}


def exempt_daily_usd() -> float:
    """The most one exempt assistant may spend a day. It has its own allowance, so other people's use can't
    take it down, and a runaway visitor can't empty the account."""
    try:
        amount = float(os.environ.get("DESKFLYAI_EXEMPT_DAILY_USD") or 5.0)
    except ValueError:
        return 5.0
    return amount if math.isfinite(amount) and amount > 0 else 5.0


FREE_DAILY_USD = float(os.environ.get("DESKFLYAI_ASSISTANT_DAILY_USD_FREE") or 0.25)
PAID_DAILY_USD = float(os.environ.get("DESKFLYAI_ASSISTANT_DAILY_USD_PAID") or 2.00)
QUESTION_LOG_DAYS = 30           # customer questions are kept this long, then deleted
QUESTION_LOG_SHOWN = 100
STATUSES = ("live", "paused")
SIGHTING_EVERY_S = 60            # a busy site records at most one "seen it" per minute
SIGHTINGS_KEPT = 20              # unlisted sites per assistant, newest first
SIGHTING_DAYS = 90

SCHEMA = """
CREATE TABLE IF NOT EXISTS publications (
    assistant_id TEXT PRIMARY KEY REFERENCES assistants(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    site_key TEXT UNIQUE NOT NULL,
    snapshot_json TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    allowed_origins TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'live',
    published_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS greeting_variants (
    assistant_id TEXT PRIMARY KEY REFERENCES assistants(id) ON DELETE CASCADE,
    greeting_b TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS greeting_stats (
    assistant_id TEXT NOT NULL REFERENCES assistants(id) ON DELETE CASCADE,
    variant TEXT NOT NULL CHECK (variant IN ('a', 'b')),
    day TEXT NOT NULL,
    shown INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (assistant_id, variant, day)
);
CREATE TABLE IF NOT EXISTS chat_questions (
    id INTEGER PRIMARY KEY,
    assistant_id TEXT NOT NULL REFERENCES assistants(id) ON DELETE CASCADE,
    asked_at REAL NOT NULL,
    question TEXT NOT NULL,
    reply TEXT NOT NULL,
    answered INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_questions_by_assistant ON chat_questions(assistant_id, asked_at);
CREATE TABLE IF NOT EXISTS customer_messages (
    id INTEGER PRIMARY KEY,
    assistant_id TEXT NOT NULL REFERENCES assistants(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    name TEXT NOT NULL,
    contact TEXT NOT NULL,
    message TEXT NOT NULL,
    emailed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS publication_spend (
    assistant_id TEXT NOT NULL REFERENCES assistants(id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    usd REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (assistant_id, day)
);
CREATE TABLE IF NOT EXISTS usage_notices (
    assistant_id TEXT NOT NULL REFERENCES assistants(id) ON DELETE CASCADE,
    month TEXT NOT NULL,
    level INTEGER NOT NULL,
    PRIMARY KEY (assistant_id, month, level)
);
CREATE TABLE IF NOT EXISTS widget_sightings (
    assistant_id TEXT NOT NULL REFERENCES assistants(id) ON DELETE CASCADE,
    origin TEXT NOT NULL,
    allowed INTEGER NOT NULL,
    last_seen REAL NOT NULL,
    PRIMARY KEY (assistant_id, origin)
);
CREATE TABLE IF NOT EXISTS publication_usage (
    assistant_id TEXT NOT NULL REFERENCES assistants(id) ON DELETE CASCADE,
    month TEXT NOT NULL,
    messages INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (assistant_id, month)
);
"""

_HOST_RE = re.compile(r"^(localhost|127\.0\.0\.1|(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})$")
_PATH_RE = re.compile(r"^(/[a-z0-9._~!$&'()+,;=:@%-]*)*$")
_ORIGIN_RE = re.compile(r"^https?://[a-z0-9.-]+(:\d{1,5})?$")
_RULE_RE = re.compile(r"^(https?)://(\*\.)?([^/]+)(/.*)?$")


class PublishError(ValueError):
    """Something the owner can fix; the message is safe to show."""


def _month(now: float | None = None) -> str:
    return datetime.fromtimestamp(now or time.time(), timezone.utc).strftime("%Y-%m")


def _day(now: float | None = None) -> str:
    return datetime.fromtimestamp(now or time.time(), timezone.utc).strftime("%Y-%m-%d")


def new_site_key() -> str:
    return "pk_" + secrets.token_urlsafe(18)


def normalize_site_rule(raw: str) -> str:
    """Where the chat bubble may appear. Three shapes, all stored as text:

    'mysalon.com'                -> 'https://mysalon.com'            every page on that site
    '*.mysalon.com'              -> 'https://*.mysalon.com'          every page on mysalon.com and all its subdomains
    'mysalon.com/checkout?x=1'   -> 'https://mysalon.com/checkout'   that page and the pages under it

    '@.mysalon.com' is accepted as another way to write '*.mysalon.com'. Query strings and #fragments are
    dropped, since they don't change which page it is.
    """
    text = (raw or "").strip()
    if not text:
        raise PublishError("Website addresses can't be empty.")
    if "://" not in text:
        text = "https://" + text
    scheme, _, rest = text.partition("://")
    wildcard = rest.startswith(("*.", "@."))
    if wildcard:
        rest = rest[2:]
    try:
        parts = urlsplit(f"{scheme.lower()}://{rest}")
        port = parts.port
    except ValueError:
        raise PublishError(f"'{raw}' isn't a website address.") from None
    host = (parts.hostname or "").lower()
    if parts.username or parts.password or "*" in rest.split("/", 1)[0] or not _HOST_RE.match(host):
        raise PublishError(f"'{raw}' isn't a website address.")
    local = host in ("localhost", "127.0.0.1")
    if parts.scheme not in ("https", "http") or (parts.scheme == "http" and not local):
        raise PublishError(f"'{raw}' must start with https:// (http is only allowed for localhost testing).")
    if wildcard and (local or host.count(".") < 1):
        raise PublishError(f"'{raw}': a * goes in front of your own domain, like *.mysalon.com.")
    path = parts.path.lower()
    if path.endswith("/*"):
        path = path[:-2]
    path = path.rstrip("/")
    if len(path) > 200 or not _PATH_RE.match(path):
        raise PublishError(f"'{raw}' has characters we can't use in a page address.")
    return f"{parts.scheme}://{'*.' if wildcard else ''}{host}" + (f":{port}" if port else "") + path


def clean_site_rules(values: list[str]) -> list[str]:
    rules = list(dict.fromkeys(normalize_site_rule(v) for v in values if (v or "").strip()))
    if len(rules) > MAX_SITE_RULES:
        raise PublishError(f"You can list up to {MAX_SITE_RULES} websites and pages.")
    return rules


def _split_rule(rule: str) -> tuple[str, bool, str, str] | None:
    m = _RULE_RE.match(rule)
    if not m:
        return None
    scheme, star, hostport, path = m.groups()
    return scheme, bool(star), hostport, path or ""


def _rule_covers_origin(rule: str, origin: str) -> bool:
    parts = _split_rule(rule)
    if parts is None:
        return False
    scheme, wildcard, hostport, _ = parts
    want_scheme, _, have = (origin or "").rstrip("/").lower().partition("://")
    if want_scheme != scheme or not have:
        return False
    return have == hostport or (wildcard and have.endswith("." + hostport))


def site_allows(rules: list[str], origin: str | None) -> bool:
    """True if a browser on this origin may talk to the assistant (any rule for that site counts)."""
    return bool(origin) and any(_rule_covers_origin(r, origin) for r in rules)


def pages_for_origin(rules: list[str], origin: str | None) -> list[str] | None:
    """The page paths the bubble should show on for this site, or None for every page.

    Browsers only tell the server which site a request came from, not which page, so the page check
    happens in the widget. That decides where the bubble appears; it isn't a security boundary."""
    paths = [_split_rule(r)[3] for r in rules if _rule_covers_origin(r, origin or "")]
    if not paths or "" in paths:
        return None
    return sorted(set(paths))


def launch_problems(build: dict) -> list[str]:
    """Plain-language reasons a setup isn't ready for real customers (empty list = ready)."""
    problems = [f"Fix this first: {p}" for p in validate(Build(**build))]
    if not build.get("base"):
        problems.append("Choose its job.")
    if not build.get("personality"):
        problems.append("Give it a personality.")
    if not build.get("knowledge"):
        problems.append("Add at least one piece of info about your business, like your hours or prices.")
    return problems


class Publisher:
    """Publishing state, stored alongside accounts in the same SQLite file."""

    def __init__(self, store):
        self.store = store
        with store._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        return self.store._conn()

    def _enc(self, text: str):
        return self.store.cipher.encrypt(text)

    def _dec(self, blob) -> str:
        return self.store.cipher.decrypt(blob) or ""

    @staticmethod
    def _row(r) -> dict:
        return {
            "assistant_id": r["assistant_id"], "site_key": r["site_key"], "version": r["version"],
            "allowed_origins": json.loads(r["allowed_origins"]), "status": r["status"],
            "published_at": r["published_at"], "updated_at": r["updated_at"],
        }

    # ----------------------------------------------------------------- owner side
    def get(self, user_id: int, aid: str) -> dict | None:
        """The publication for an assistant. Callers check workspace access first (user_id kept for audit)."""
        with self._conn() as c:
            r = c.execute("SELECT * FROM publications WHERE assistant_id = ?", (aid,)).fetchone()
        return self._row(r) if r else None

    def has_consent(self, user_id: int, aid: str, now: float | None = None) -> bool:
        """A recent confirmed email code, or an active subscription, means the owner said yes."""
        now = now or time.time()
        with self._conn() as c:
            code = c.execute("SELECT verified_at FROM go_live_codes WHERE assistant_id = ? AND user_id = ?",
                             (aid, user_id)).fetchone()
            paid = c.execute("SELECT 1 FROM assistant_billing WHERE assistant_id = ? AND user_id = ? AND status = 'active'",
                             (aid, user_id)).fetchone()
        return bool(paid) or bool(code and code["verified_at"] and now - code["verified_at"] <= CONSENT_WINDOW_S)

    def publish(self, user_id: int, aid: str, build: dict, allowed_origins: list[str] | None = None) -> dict:
        """First publish or 'update live version'. The caller has already checked ownership."""
        problems = launch_problems(build)
        if problems:
            raise PublishError("Almost ready. " + " ".join(problems))
        current = self.get(user_id, aid)
        if current is None and not self.has_consent(user_id, aid):
            raise PublishError("Please confirm with the code we email you before putting this assistant on a website.")
        origins = clean_site_rules(allowed_origins) if allowed_origins is not None else \
            (current["allowed_origins"] if current else [])
        now, snapshot = time.time(), json.dumps(build)
        with self._conn() as c:
            if current is None:
                # The publication belongs to the assistant's owner, even when an operator publishes it.
                c.execute("INSERT INTO publications (assistant_id, user_id, site_key, snapshot_json, version, "
                          "allowed_origins, status, published_at, updated_at) SELECT id, user_id, ?, ?, 1, ?, 'live', ?, ? "
                          "FROM assistants WHERE id = ?",
                          (new_site_key(), snapshot, json.dumps(origins), now, now, aid))
                c.execute("DELETE FROM go_live_codes WHERE assistant_id = ? AND user_id = ?", (aid, user_id))  # used up
            else:
                c.execute("UPDATE publications SET snapshot_json = ?, version = version + 1, allowed_origins = ?, "
                          "updated_at = ? WHERE assistant_id = ?",
                          (snapshot, json.dumps(origins), now, aid))
        workspace_id = self.store.workspace_id_for_assistant(user_id, aid)
        if workspace_id is not None:
            self.store.log_audit(user_id, workspace_id, "assistant.published", "assistant", aid,
                                 {"version": current["version"] + 1 if current else 1})
        return self.get(user_id, aid)

    def update(self, user_id: int, aid: str, allowed_origins: list[str] | None = None, status: str | None = None) -> dict | None:
        current = self.get(user_id, aid)
        if current is None:
            return None
        sets, args = ["updated_at = ?"], [time.time()]
        if allowed_origins is not None:
            sets.append("allowed_origins = ?")
            args.append(json.dumps(clean_site_rules(allowed_origins)))
        if status is not None:
            if status not in STATUSES:
                raise PublishError("Status must be live or paused.")
            sets.append("status = ?")
            args.append(status)
        with self._conn() as c:
            c.execute(f"UPDATE publications SET {', '.join(sets)} WHERE assistant_id = ?", (*args, aid))
        workspace_id = self.store.workspace_id_for_assistant(user_id, aid)
        if workspace_id is not None:
            self.store.log_audit(user_id, workspace_id, "publication.updated", "assistant", aid,
                                 {"status": status} if status is not None else {})
        return self.get(user_id, aid)

    # ----------------------------------------------------------------- greeting test (A/B)
    def greeting_b(self, aid: str) -> str | None:
        with self._conn() as c:
            r = c.execute("SELECT greeting_b FROM greeting_variants WHERE assistant_id = ?", (aid,)).fetchone()
        return r["greeting_b"] if r else None

    def set_greeting_b(self, user_id: int, aid: str, text: str | None) -> str | None:
        """An alternative greeting to test against the standard one. Empty text ends the test."""
        text = " ".join((text or "").split())
        if len(text) > MAX_GREETING:
            raise PublishError(f"Keep the greeting under {MAX_GREETING} characters.")
        with self._conn() as c:
            if text:
                c.execute("INSERT INTO greeting_variants (assistant_id, greeting_b, updated_at) VALUES (?, ?, ?) "
                          "ON CONFLICT(assistant_id) DO UPDATE SET greeting_b = excluded.greeting_b, "
                          "updated_at = excluded.updated_at", (aid, text, time.time()))
            else:
                c.execute("DELETE FROM greeting_variants WHERE assistant_id = ?", (aid,))
        workspace_id = self.store.workspace_id_for_assistant(user_id, aid)
        if workspace_id is not None:
            self.store.log_audit(user_id, workspace_id, "publication.greeting_test", "assistant", aid,
                                 {"running": bool(text)})
        return text or None

    def record_greeting_shown(self, aid: str, variant: str, now: float | None = None) -> None:
        if variant not in ("a", "b"):
            return
        with self._conn() as c:
            c.execute("INSERT INTO greeting_stats (assistant_id, variant, day, shown) VALUES (?, ?, ?, 1) "
                      "ON CONFLICT(assistant_id, variant, day) DO UPDATE SET shown = shown + 1",
                      (aid, variant, _day(now)))

    def greetings_shown(self, aid: str, since_day: str) -> dict[str, int]:
        with self._conn() as c:
            rows = c.execute("SELECT variant, SUM(shown) AS n FROM greeting_stats WHERE assistant_id = ? AND day >= ? "
                             "GROUP BY variant", (aid, since_day)).fetchall()
        return {r["variant"]: r["n"] for r in rows}

    def rotate_key(self, user_id: int, aid: str) -> dict | None:
        with self._conn() as c:
            cur = c.execute("UPDATE publications SET site_key = ?, updated_at = ? WHERE assistant_id = ?",
                            (new_site_key(), time.time(), aid))
            c.execute("DELETE FROM widget_sightings WHERE assistant_id = ?", (aid,))   # the old code stops working
        workspace_id = self.store.workspace_id_for_assistant(user_id, aid) if cur.rowcount else None
        if workspace_id is not None:
            self.store.log_audit(user_id, workspace_id, "publication.key_rotated", "assistant", aid)
        return self.get(user_id, aid) if cur.rowcount else None

    def unpublish(self, user_id: int, aid: str) -> bool:
        with self._conn() as c:
            cur = c.execute("DELETE FROM publications WHERE assistant_id = ?", (aid,))
            c.execute("DELETE FROM widget_sightings WHERE assistant_id = ?", (aid,))
        workspace_id = self.store.workspace_id_for_assistant(user_id, aid) if cur.rowcount else None
        if workspace_id is not None:
            self.store.log_audit(user_id, workspace_id, "assistant.unpublished", "assistant", aid)
        return cur.rowcount == 1

    def exempt(self, aid: str) -> bool:
        """True for an assistant listed in DESKFLYAI_EXEMPT_AGENTS (by agent id or by its site key)."""
        listed = exempt_agents()
        if not listed:
            return False
        if aid in listed:
            return True
        with self._conn() as c:
            row = c.execute("SELECT site_key FROM publications WHERE assistant_id = ?", (aid,)).fetchone()
        return bool(row and row["site_key"] in listed)

    def trial(self, aid: str, now: float | None = None) -> dict | None:
        """The free trial's state for an unpaid assistant: days left, and whether it has ended. None when paid or exempt."""
        if self.exempt(aid):
            return None
        with self._conn() as c:
            paid = c.execute("SELECT 1 FROM assistant_billing WHERE assistant_id = ? AND status = 'active'", (aid,)).fetchone()
            pub = c.execute("SELECT published_at FROM publications WHERE assistant_id = ?", (aid,)).fetchone()
        if paid or not pub:
            return None
        left = pub["published_at"] + TRIAL_DAYS * 86400 - (now if now is not None else time.time())
        return {"ended": left <= 0, "days_left": max(0, math.ceil(left / 86400))}

    def monthly_limit(self, aid: str, now: float | None = None) -> int:
        if self.exempt(aid):
            return EXEMPT_MONTHLY_MESSAGES
        with self._conn() as c:
            paid = c.execute("SELECT 1 FROM assistant_billing WHERE assistant_id = ? AND status = 'active'", (aid,)).fetchone()
        if paid:
            return PAID_MONTHLY_MESSAGES
        trial = self.trial(aid, now)
        return 0 if trial and trial["ended"] else FREE_MONTHLY_MESSAGES   # the 14-day trial is over: subscribe to continue

    def usage(self, aid: str, now: float | None = None) -> dict:
        with self._conn() as c:
            r = c.execute("SELECT messages FROM publication_usage WHERE assistant_id = ? AND month = ?",
                          (aid, _month(now))).fetchone()
        used, limit = (r["messages"] if r else 0), self.monthly_limit(aid, now)
        return {"used": used, "limit": limit, "left": max(0, limit - used), "trial": self.trial(aid, now)}

    def summary_for_user(self, user_id: int) -> dict:
        """{assistant_id: {"status", "version"}} for the shelf list."""
        with self._conn() as c:
            rows = c.execute("SELECT p.assistant_id, p.status, p.version FROM publications p "
                             "JOIN assistants a ON a.id = p.assistant_id WHERE EXISTS (SELECT 1 FROM active_memberships m "
                             "WHERE m.workspace_id = a.workspace_id AND m.user_id = ?)", (user_id,)).fetchall()
        return {r["assistant_id"]: {"status": r["status"], "version": r["version"], "usage": self.usage(r["assistant_id"])}
                for r in rows}

    # ----------------------------------------------------------------- customer side
    def by_key(self, site_key: str) -> dict | None:
        """The live snapshot for a public key (no owner data beyond what customers need)."""
        if not site_key or not site_key.startswith("pk_") or len(site_key) > 64:
            return None
        with self._conn() as c:
            r = c.execute(
                "SELECT p.*, a.workspace_id FROM publications p "
                "JOIN assistants a ON a.id = p.assistant_id WHERE p.site_key = ?",
                (site_key,),
            ).fetchone()
        if not r:
            return None
        return {**self._row(r), "user_id": r["user_id"], "workspace_id": r["workspace_id"],
                "build": json.loads(r["snapshot_json"])}

    def take_message(self, aid: str, now: float | None = None) -> bool:
        """Atomically count one customer message against this month's allowance."""
        month, limit = _month(now), self.monthly_limit(aid, now)
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            r = c.execute("SELECT messages FROM publication_usage WHERE assistant_id = ? AND month = ?", (aid, month)).fetchone()
            if (r["messages"] if r else 0) >= limit:
                c.execute("ROLLBACK")
                return False
            c.execute("INSERT INTO publication_usage (assistant_id, month, messages) VALUES (?, ?, 1) "
                      "ON CONFLICT(assistant_id, month) DO UPDATE SET messages = messages + 1", (aid, month))
            c.execute("COMMIT")
        return True

    # ----------------------------------------------------------------- is the code on their site?
    def record_sighting(self, aid: str, origin: str | None, allowed: bool, now: float | None = None) -> None:
        """The widget loaded on this site (it asks for the bubble's name and color on every page view).
        That's how the launch panel knows the code was pasted in. Sites that aren't in the owner's
        list are recorded too, so we can say "it's on shop.mysalon.com, but that site isn't in your list"."""
        origin = (origin or "").rstrip("/").lower()
        if len(origin) > 200 or not _ORIGIN_RE.match(origin):
            return
        now = now or time.time()
        with self._conn() as c:
            c.execute("INSERT INTO widget_sightings (assistant_id, origin, allowed, last_seen) VALUES (?, ?, ?, ?) "
                      "ON CONFLICT(assistant_id, origin) DO UPDATE SET allowed = excluded.allowed, "
                      "last_seen = excluded.last_seen WHERE last_seen < ? OR allowed != excluded.allowed",
                      (aid, origin, int(allowed), now, now - SIGHTING_EVERY_S))
            # Anyone can claim any origin outside a browser, so cap the unlisted ones (the owner's real sites
            # can't be pushed out by junk).
            c.execute("DELETE FROM widget_sightings WHERE assistant_id = ? AND (last_seen < ? OR (allowed = 0 AND "
                      "origin NOT IN (SELECT origin FROM widget_sightings WHERE assistant_id = ? AND allowed = 0 "
                      "ORDER BY last_seen DESC LIMIT ?)))",
                      (aid, now - SIGHTING_DAYS * 86400, aid, SIGHTINGS_KEPT))

    def sightings(self, aid: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT origin, allowed, last_seen FROM widget_sightings WHERE assistant_id = ? "
                             "ORDER BY last_seen DESC", (aid,)).fetchall()
        return [{"origin": r["origin"], "allowed": bool(r["allowed"]), "last_seen": r["last_seen"]} for r in rows]

    # ----------------------------------------------------------------- what customers asked
    def log_question(self, aid: str, question: str, reply: str, answered: bool, now: float | None = None) -> None:
        now = now or time.time()
        with self._conn() as c:
            c.execute("DELETE FROM chat_questions WHERE asked_at < ?", (now - QUESTION_LOG_DAYS * 86400,))
            c.execute("INSERT INTO chat_questions (assistant_id, asked_at, question, reply, answered) VALUES (?, ?, ?, ?, ?)",
                      (aid, now, self._enc(question.strip()[:500]), self._enc(reply.strip()[:600]), int(bool(answered))))

    def questions(self, aid: str, now: float | None = None) -> dict:
        since = (now or time.time()) - QUESTION_LOG_DAYS * 86400
        with self._conn() as c:
            c.execute("DELETE FROM chat_questions WHERE asked_at < ?", (since,))
            rows = c.execute("SELECT id, asked_at, question, reply, answered FROM chat_questions WHERE assistant_id = ? "
                             "ORDER BY asked_at DESC, id DESC LIMIT ?", (aid, QUESTION_LOG_SHOWN)).fetchall()
            total, missed = c.execute("SELECT COUNT(*), COALESCE(SUM(1 - answered), 0) FROM chat_questions "
                                      "WHERE assistant_id = ?", (aid,)).fetchone()
        return {"days": QUESTION_LOG_DAYS, "total": total, "unanswered": missed,
                "items": [{**dict(r), "question": self._dec(r["question"]), "reply": self._dec(r["reply"]),
                           "answered": bool(r["answered"])} for r in rows]}

    # ----------------------------------------------------------------- messages customers leave
    def save_customer_message(self, aid: str, name: str, contact: str, message: str, emailed: bool,
                              now: float | None = None) -> None:
        now = now or time.time()
        with self._conn() as c:
            c.execute("DELETE FROM customer_messages WHERE created_at < ?", (now - QUESTION_LOG_DAYS * 86400,))
            c.execute("INSERT INTO customer_messages (assistant_id, created_at, name, contact, message, emailed) "
                      "VALUES (?, ?, ?, ?, ?, ?)", (aid, now, self._enc(name), self._enc(contact), self._enc(message),
                                                    int(emailed)))

    def customer_messages(self, aid: str, now: float | None = None) -> list[dict]:
        since = (now or time.time()) - QUESTION_LOG_DAYS * 86400
        with self._conn() as c:
            c.execute("DELETE FROM customer_messages WHERE created_at < ?", (since,))
            rows = c.execute("SELECT id, created_at, name, contact, message, emailed FROM customer_messages "
                             "WHERE assistant_id = ? ORDER BY created_at DESC, id DESC LIMIT ?",
                             (aid, QUESTION_LOG_SHOWN)).fetchall()
        return [{**dict(r), "name": self._dec(r["name"]), "contact": self._dec(r["contact"]),
                 "message": self._dec(r["message"]), "emailed": bool(r["emailed"])} for r in rows]

    def clear_customer_messages(self, aid: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM customer_messages WHERE assistant_id = ?", (aid,))

    def clear_questions(self, aid: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM chat_questions WHERE assistant_id = ?", (aid,))

    # ----------------------------------------------------------------- running-low emails
    def usage_notice_due(self, aid: str, now: float | None = None) -> int | None:
        """80 or 100 if this assistant just reached that share of its monthly messages and the owner hasn't
        been told yet this month. Claims the notice, so it's only ever returned once per month."""
        u = self.usage(aid, now)
        if u["limit"] == 0:   # trial over: nothing to count
            return None
        level = 100 if u["used"] >= u["limit"] else 80 if u["used"] >= 0.8 * u["limit"] else None
        if level is None:
            return None
        with self._conn() as c:
            claimed = c.execute("INSERT OR IGNORE INTO usage_notices (assistant_id, month, level) VALUES (?, ?, ?)",
                                (aid, _month(now), level)).rowcount
            if level == 100:   # reaching 100% also counts as the 80% notice
                c.execute("INSERT OR IGNORE INTO usage_notices (assistant_id, month, level) VALUES (?, ?, 80)",
                          (aid, _month(now)))
        return level if claimed else None

    # ----------------------------------------------------------------- per-assistant daily spending
    def daily_cap_usd(self, aid: str) -> float:
        if self.exempt(aid):
            return exempt_daily_usd()
        return PAID_DAILY_USD if self.monthly_limit(aid) == PAID_MONTHLY_MESSAGES else FREE_DAILY_USD

    def spent_today(self, aid: str, now: float | None = None) -> float:
        with self._conn() as c:
            r = c.execute("SELECT usd FROM publication_spend WHERE assistant_id = ? AND day = ?",
                          (aid, _day(now))).fetchone()
        return r["usd"] if r else 0.0

    def over_daily_cap(self, aid: str, now: float | None = None) -> bool:
        return self.spent_today(aid, now) >= self.daily_cap_usd(aid)

    def add_spend(self, aid: str, usd: float, now: float | None = None) -> None:
        day = _day(now)
        with self._conn() as c:
            c.execute("DELETE FROM publication_spend WHERE day < ?", (_day((now or time.time()) - 7 * 86400),))
            c.execute("INSERT INTO publication_spend (assistant_id, day, usd) VALUES (?, ?, ?) "
                      "ON CONFLICT(assistant_id, day) DO UPDATE SET usd = usd + excluded.usd", (aid, day, max(0.0, usd)))

    def refund_message(self, aid: str, now: float | None = None) -> None:
        with self._conn() as c:
            c.execute("UPDATE publication_usage SET messages = MAX(0, messages - 1) WHERE assistant_id = ? AND month = ?",
                      (aid, _month(now)))
