"""Team console API: reviewer inbox, review queue, corrections, evals, go-live checklist,
workspace settings and data rights, managed billing, and the operator console.

Authorization: every route resolves the signed-in user's roles in the workspace from the URL on the
server. No membership -> 404 (the workspace looks like it doesn't exist). Wrong role -> 403.
  client_reviewer : inbox, replies, resolve, held replies, ratings, proposing corrections, evals (read)
  client_owner    : everything a reviewer can do, plus settings, rules, evals, go-live approval,
                    corrections decisions, billing, export, and deletion
  operator        : everything, in every workspace, plus /api/operator/* (notes are operator-only)
"""
import json
import time
from types import SimpleNamespace
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from shelf.accounts import MFA_REQUIRED_MESSAGE, AccountError
from shelf.evals import Evals, summarize_case_counts
from shelf.execution import CreditsExhausted, DuplicateUsageRequest, ExecutionLimitReached, WorkspaceBudgetExceeded
from shelf.handoff import propose_correction, redact
from shelf.inbox import InboxError
from shelf.llm import LLMError
from shelf.vault import VaultError, VaultLocked
from shelf.plans import managed_plan

REVIEW = {"client_reviewer", "client_owner", "operator"}
MANAGE = {"client_owner", "operator"}


class SettingsIn(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    retention_days: int | None = None
    business_hours: dict | None = None
    ai_disclosure_text: str | None = Field(default=None, max_length=300)
    notify_emails: list[str] | None = Field(default=None, max_length=10)
    held_sla_minutes: int | None = None


class TicketIn(BaseModel):
    stage: Literal["new", "contacted", "quoted", "won", "lost"] | None = None
    value_usd: float | None = Field(default=None, ge=0, le=10_000_000)
    clear_value: bool = False


class TextIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class ApproveIn(BaseModel):
    text: str | None = Field(default=None, max_length=4000)


class RejectIn(BaseModel):
    escalate: bool = False


class RatingIn(BaseModel):
    rating: Literal["good", "bad"] | None
    note: str = Field(default="", max_length=1000)


class ToEvalIn(BaseModel):
    good: bool
    note: str = Field(default="", max_length=1000)


class DecisionIn(BaseModel):
    accept: bool
    text: str | None = Field(default=None, max_length=300)
    target: Literal["rules", "info"] | None = None


class ModeIn(BaseModel):
    mode: Literal["auto", "approve_first"]


class RiskRuleIn(BaseModel):
    category: Literal["pricing", "refunds", "legal", "medical", "commitments", "custom"]
    trigger_text: str = Field(default="", max_length=300)
    mode: Literal["escalate", "hold_for_approval"]


class RiskRuleUpdateIn(BaseModel):
    enabled: bool | None = None
    mode: Literal["escalate", "hold_for_approval"] | None = None


class CaseIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    expected_behavior: Literal["answer", "refuse", "escalate"]
    pass_criteria: str = Field(default="", max_length=600)
    expected_facts: str = Field(default="", max_length=600)


class EnabledIn(BaseModel):
    enabled: bool


class CheckIn(BaseModel):
    checked: bool


class ContactIn(BaseModel):
    contact: str = Field(min_length=3, max_length=120)


class ConfirmIn(BaseModel):
    confirm: Literal["DELETE"]


class NewClientIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    owner_email: str = Field(min_length=3, max_length=254)


class NoteIn(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


class AgentConfigIn(BaseModel):
    build: dict | None = None
    delivery_mode: Literal["auto", "approve_first"] | None = None


class RunMessageIn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class RunIn(BaseModel):
    messages: list[RunMessageIn] = Field(min_length=1, max_length=40)


class PlanIn(BaseModel):
    managed: bool | None = None
    hide_branding: bool | None = None
    grant_credits: int | None = Field(default=None, ge=1, le=100000)


def register(app: FastAPI, ctx: SimpleNamespace) -> None:
    db, inbox, evals, notifier = ctx.db, ctx.inbox, ctx.evals, ctx.notifier

    def access(request: Request, wid: int, allowed: set[str] = REVIEW) -> tuple[dict, set[str]]:
        user = ctx.require_user(request)
        # Until the authenticator code is entered, db.roles() leaves the operator role out (the store
        # treats a locked operator as an ordinary member), so an operator with no other role here has none.
        roles = db.roles(user["id"], wid)
        if not roles:
            if db.is_operator(user["id"]) and not ctx.operator_unlocked(request):
                raise HTTPException(403, MFA_REQUIRED_MESSAGE)
            raise HTTPException(404, "That workspace isn't available.")
        if not roles & allowed:
            raise HTTPException(403, "Your role in this workspace can't do that.")
        return user, roles

    def operator(request: Request) -> dict:
        user = ctx.require_user(request)
        if not db.is_operator(user["id"]):
            raise HTTPException(404, "Not found.")
        if not ctx.operator_unlocked(request):
            raise HTTPException(403, MFA_REQUIRED_MESSAGE)
        return user

    def agent_or_404(wid: int, aid: str) -> dict:
        agent = inbox.agent(wid, aid)
        if not agent:
            raise HTTPException(404, "That assistant isn't in this workspace.")
        return agent

    def bad(exc: Exception):
        raise HTTPException(400, str(exc)) from None

    # ------------------------------------------------------------------ who am I
    @app.get("/api/console/me")
    def console_me(request: Request):
        user = ctx.require_user(request)
        is_operator = db.is_operator(user["id"])
        return {"user": user, "is_operator": is_operator,
                "operator_locked": is_operator and not ctx.operator_unlocked(request),
                "billing_exempt": db.billing_exempt(user["id"]),
                "mfa": db.mfa_status(user["id"]) if is_operator else None,
                "workspaces": db.list_workspaces(user["id"]), "ai_available": ctx.ai_available("formatting")}

    @app.get("/api/workspaces/{wid}/overview")
    def overview(request: Request, wid: int):
        user, roles = access(request, wid)
        settings = inbox.settings(wid)
        if not roles & MANAGE:
            settings.pop("notify_emails", None)       # reviewers don't need the owner's contact list
        conversations = inbox.list_conversations(wid, status="open", limit=500)
        agents = []
        owners = db.owner_ids(wid)
        for agent in inbox.agents(wid):
            checklist = evals.checklist(wid, agent["id"], owners)
            latest = evals.latest_run(agent["id"])
            agents.append({"id": agent["id"], "name": agent["name"] or "Unnamed assistant",
                           "delivery_mode": agent["delivery_mode"], "published": ctx.pubs.get(user["id"], agent["id"]),
                           "checklist_ready": checklist["ready"], "eval": latest})
        return {"workspace": settings, "roles": sorted(roles),
                "operating_as_operator": "operator" in roles and "client_owner" not in roles,
                "counts": {"open": len(conversations), "held": len(inbox.held(wid)),
                           "proposed_corrections": len(inbox.corrections(wid, "proposed")),
                           "tickets_overdue": inbox.ticket_summary(wid)["overdue"]},
                "agents": agents}

    @app.put("/api/workspaces/{wid}/settings")
    def update_settings(request: Request, wid: int, body: SettingsIn):
        user, _ = access(request, wid, MANAGE)
        try:
            return inbox.update_settings(user["id"], wid, body.model_dump(exclude_unset=True))
        except (InboxError, ValueError) as exc:
            bad(exc)

    @app.post("/api/workspaces/{wid}/test-notification")
    def test_notification(request: Request, wid: int):
        user, _ = access(request, wid, MANAGE)
        recipients = inbox.reviewer_emails(wid)
        if not recipients:
            raise HTTPException(400, "Add a notification email or a reviewer first.")
        if not ctx.mail_ready():
            raise HTTPException(503, "Email isn't set up on this server yet.")
        name = inbox.settings(wid)["name"]
        sent = notifier.owner_notice(wid, f"Test: handoff notifications for {name}",
                                     "This is a test. When a customer needs a person, an email like this one will "
                                     "arrive with a short summary and a link to the conversation.",
                                     f"test:{wid}:{int(time.time())}")
        return {"queued": sent, "recipients": recipients}

    # ------------------------------------------------------------------ inbox
    @app.get("/api/workspaces/{wid}/conversations")
    def list_conversations(request: Request, wid: int, status: str = "", escalated: bool = False,
                           rating: str = "", agent: str = "", since: float | None = None, until: float | None = None):
        access(request, wid)
        if status and status not in ("open", "active", "needs_human", "human_active", "resolved", "held_for_review"):
            raise HTTPException(422, "Unknown status filter.")
        return {"conversations": inbox.list_conversations(wid, status or None, escalated, rating or None,
                                                          agent or None, since, until)}

    # ------------------------------------------------------------------ tickets
    @app.get("/api/workspaces/{wid}/tickets")
    def list_tickets(request: Request, wid: int, stage: str = "", kind: str = ""):
        access(request, wid)
        try:
            return {"tickets": inbox.tickets(wid, stage or None, kind or None), "summary": inbox.ticket_summary(wid)}
        except InboxError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.patch("/api/workspaces/{wid}/tickets/{ticket_id}")
    def update_ticket(request: Request, wid: int, ticket_id: int, body: TicketIn):
        user, _ = access(request, wid)
        try:
            ticket = inbox.update_ticket(user["id"], wid, ticket_id, body.stage, body.value_usd, body.clear_value)
        except InboxError as exc:
            raise HTTPException(422, str(exc)) from None
        if ticket is None:
            raise HTTPException(404, "That ticket isn't in this workspace.")
        return {"ticket": ticket, "summary": inbox.ticket_summary(wid)}

    @app.get("/api/workspaces/{wid}/performance")
    def performance(request: Request, wid: int, days: int = 30):
        access(request, wid)
        days = max(1, min(days, 365))
        since_day = time.strftime("%Y-%m-%d", time.gmtime(time.time() - days * 86400))
        agents = inbox.performance(wid, days)
        for agent in agents:
            shown = ctx.pubs.greetings_shown(agent["id"], since_day)
            for name, bucket in agent["variants"].items():
                bucket["shown"] = shown.get(name, 0)
            for name in ("a", "b"):
                if name in shown and name not in agent["variants"]:
                    agent["variants"][name] = {"chats": 0, "tickets": 0, "won": 0, "won_value_usd": 0.0, "shown": shown[name]}
            agent["greeting_b"] = ctx.pubs.greeting_b(agent["id"])
        return {"days": days, "agents": agents}

    @app.get("/api/workspaces/{wid}/conversations/{cid}")
    def get_conversation(request: Request, wid: int, cid: str):
        access(request, wid)
        conv = inbox.conversation(wid, cid)
        if not conv:
            raise HTTPException(404, "That conversation isn't in this workspace.")
        return conv

    @app.post("/api/workspaces/{wid}/conversations/{cid}/reply")
    def reply(request: Request, wid: int, cid: str, body: TextIn):
        user, _ = access(request, wid)
        try:
            sent = inbox.human_reply(user["id"], wid, cid, body.text)
        except InboxError as exc:
            raise HTTPException(404, str(exc)) from None
        emailed = notifier.customer_reply(wid, cid, sent["contact"], body.text.strip(),
                                          inbox.settings(wid)["name"], sent["message_id"])
        return {"ok": True, "message_id": sent["message_id"], "emailed": emailed,
                "note": None if emailed else ("Shown in the chat if the customer still has it open. "
                                              + ("They left a phone number: call or text them directly."
                                                 if sent["contact"] else "They didn't leave contact details."))}

    @app.post("/api/workspaces/{wid}/conversations/{cid}/resolve")
    def resolve(request: Request, wid: int, cid: str):
        user, _ = access(request, wid)
        if not inbox.resolve(user["id"], wid, cid):
            raise HTTPException(404, "That conversation isn't in this workspace.")
        return {"ok": True}

    @app.delete("/api/workspaces/{wid}/conversations/{cid}")
    def delete_conversation(request: Request, wid: int, cid: str):
        user, _ = access(request, wid, MANAGE)
        if not inbox.delete_conversation(user["id"], wid, cid):
            raise HTTPException(404, "That conversation isn't in this workspace.")
        return {"ok": True}

    # ------------------------------------------------------------------ review queue
    @app.get("/api/workspaces/{wid}/held")
    def held(request: Request, wid: int):
        access(request, wid)
        return {"held": inbox.held(wid)}

    @app.post("/api/workspaces/{wid}/held/{mid}/approve")
    def approve(request: Request, wid: int, mid: int, body: ApproveIn):
        user, _ = access(request, wid)
        try:
            done = inbox.approve(user["id"], wid, mid, body.text)
        except InboxError as exc:
            raise HTTPException(409, str(exc)) from None
        emailed = notifier.customer_reply(wid, done["conversation_id"], done["contact"], done["text"],
                                          inbox.settings(wid)["name"], mid)
        return {"ok": True, "status": done["status"], "emailed": emailed}

    @app.post("/api/workspaces/{wid}/held/{mid}/reject")
    def reject(request: Request, wid: int, mid: int, body: RejectIn):
        user, _ = access(request, wid)
        try:
            cid = inbox.reject(user["id"], wid, mid)
        except InboxError as exc:
            raise HTTPException(409, str(exc)) from None
        if body.escalate:
            eid, created = inbox.escalate(cid, "policy_rule", "A reviewer rejected the AI's draft and asked for a "
                                                             "person to handle this conversation.")
            if created:
                notifier.handoff(wid, cid, eid, "policy_rule", "A reviewer rejected the AI's draft.",
                                 inbox.settings(wid)["name"])
        return {"ok": True}

    # ------------------------------------------------------------------ ratings, corrections
    @app.post("/api/workspaces/{wid}/messages/{mid}/rating")
    def rate(request: Request, wid: int, mid: int, body: RatingIn):
        user, _ = access(request, wid)
        msg = inbox.message_in_workspace(wid, mid)
        if not msg or msg["sender"] != "ai":
            raise HTTPException(404, "That AI reply isn't in this workspace.")
        inbox.rate(user["id"], wid, mid, body.rating)
        correction_id = None
        if body.rating == "bad" and body.note.strip():
            proposal = {"target": "rules", "text": redact(body.note.strip())[:300]}
            if ctx.ai_available("correction"):
                try:
                    proposal = ctx.run_internal(wid, user["id"], msg["agent_id"], "correction",
                                                lambda llm: propose_correction(msg["customer_text"], msg["content"],
                                                                               body.note, llm))
                except Exception:
                    pass     # keep the reviewer's own note as the proposal
            correction_id = inbox.propose_correction(user["id"], wid, mid, body.note.strip(), proposal["target"],
                                                     proposal["text"])
        return {"ok": True, "correction_id": correction_id}

    @app.post("/api/workspaces/{wid}/messages/{mid}/to-eval", status_code=201)
    def to_eval(request: Request, wid: int, mid: int, body: ToEvalIn):
        user, _ = access(request, wid)
        try:
            return {"case_id": evals.add_from_message(user["id"], wid, mid, body.good, body.note)}
        except InboxError as exc:
            bad(exc)

    @app.get("/api/workspaces/{wid}/corrections")
    def corrections(request: Request, wid: int, status: str = ""):
        access(request, wid)
        return {"corrections": inbox.corrections(wid, status or None)}

    @app.post("/api/workspaces/{wid}/corrections/{correction_id}/decision")
    def decide(request: Request, wid: int, correction_id: int, body: DecisionIn):
        user, _ = access(request, wid, MANAGE)
        try:
            return inbox.decide_correction(user["id"], wid, correction_id, body.accept, body.text, body.target)
        except InboxError as exc:
            bad(exc)

    # ------------------------------------------------------------------ agent: rules, delivery, evals, go-live
    @app.get("/api/workspaces/{wid}/agents/{aid}")
    def agent_detail(request: Request, wid: int, aid: str):
        user, roles = access(request, wid)
        agent = agent_or_404(wid, aid)
        cases = evals.cases(wid, aid)
        return {"agent": {k: agent[k] for k in ("id", "name", "delivery_mode", "custom_rules",
                                                "go_live_approved_at", "go_live_config_hash")},
                "build": agent["build"], "risk_rules": inbox.risk_rules(wid, aid),
                "eval_cases": cases, "case_counts": summarize_case_counts(cases),
                "runs": evals.runs(wid, aid), "running": evals.is_running(aid),
                "checklist": evals.checklist(wid, aid, db.owner_ids(wid)),
                "published": ctx.pubs.get(user["id"], aid), "can_manage": bool(roles & MANAGE),
                "can_approve": "client_owner" in roles}

    @app.put("/api/workspaces/{wid}/agents/{aid}/delivery-mode")
    def delivery_mode(request: Request, wid: int, aid: str, body: ModeIn):
        user, _ = access(request, wid, MANAGE)
        agent_or_404(wid, aid)
        inbox.set_delivery_mode(user["id"], wid, aid, body.mode)
        return {"ok": True}

    @app.delete("/api/workspaces/{wid}/agents/{aid}/custom-rules/{index}")
    def remove_custom_rule(request: Request, wid: int, aid: str, index: int):
        user, _ = access(request, wid, MANAGE)
        try:
            return {"custom_rules": inbox.remove_custom_rule(user["id"], wid, aid, index)}
        except InboxError as exc:
            bad(exc)

    @app.post("/api/workspaces/{wid}/agents/{aid}/risk-rules", status_code=201)
    def add_rule(request: Request, wid: int, aid: str, body: RiskRuleIn):
        user, _ = access(request, wid, MANAGE)
        agent_or_404(wid, aid)
        try:
            return inbox.add_risk_rule(user["id"], wid, aid, body.category, body.trigger_text, body.mode)
        except InboxError as exc:
            bad(exc)

    @app.put("/api/workspaces/{wid}/agents/{aid}/risk-rules/{rule_id}")
    def update_rule(request: Request, wid: int, aid: str, rule_id: int, body: RiskRuleUpdateIn):
        user, _ = access(request, wid, MANAGE)
        if not inbox.update_risk_rule(user["id"], wid, aid, rule_id, body.enabled, body.mode):
            raise HTTPException(404, "That rule doesn't exist.")
        return {"ok": True}

    @app.delete("/api/workspaces/{wid}/agents/{aid}/risk-rules/{rule_id}")
    def delete_rule(request: Request, wid: int, aid: str, rule_id: int):
        user, _ = access(request, wid, MANAGE)
        if not inbox.delete_risk_rule(user["id"], wid, aid, rule_id):
            raise HTTPException(404, "That rule doesn't exist.")
        return {"ok": True}

    @app.post("/api/workspaces/{wid}/agents/{aid}/evals/cases", status_code=201)
    def add_case(request: Request, wid: int, aid: str, body: CaseIn):
        user, _ = access(request, wid, MANAGE)
        agent_or_404(wid, aid)
        try:
            return {"case_id": evals.add_case(user["id"], wid, aid, body.question, body.expected_behavior,
                                              body.pass_criteria, body.expected_facts)}
        except InboxError as exc:
            bad(exc)

    @app.post("/api/workspaces/{wid}/agents/{aid}/evals/adversarial")
    def add_pack(request: Request, wid: int, aid: str):
        user, _ = access(request, wid, MANAGE)
        agent_or_404(wid, aid)
        try:
            return {"added": evals.add_adversarial_pack(user["id"], wid, aid)}
        except InboxError as exc:
            bad(exc)

    @app.put("/api/workspaces/{wid}/agents/{aid}/evals/cases/{case_id}")
    def toggle_case(request: Request, wid: int, aid: str, case_id: int, body: EnabledIn):
        user, _ = access(request, wid, MANAGE)
        if not evals.set_case_enabled(user["id"], wid, aid, case_id, body.enabled):
            raise HTTPException(404, "That test question doesn't exist.")
        return {"ok": True}

    @app.delete("/api/workspaces/{wid}/agents/{aid}/evals/cases/{case_id}")
    def delete_case(request: Request, wid: int, aid: str, case_id: int):
        user, _ = access(request, wid, MANAGE)
        if not evals.delete_case(user["id"], wid, aid, case_id):
            raise HTTPException(404, "That test question doesn't exist.")
        return {"ok": True}

    @app.post("/api/workspaces/{wid}/agents/{aid}/evals/run", status_code=202)
    def run_evals(request: Request, wid: int, aid: str):
        user, _ = access(request, wid, MANAGE)
        agent_or_404(wid, aid)
        if not ctx.ai_available("live_chat"):
            raise HTTPException(503, "The AI isn't available right now, so evals can't run.")
        if not ctx.eval_limits.allow(f"workspace:{wid}"):
            raise HTTPException(429, "Evals were run several times recently. Please wait a few minutes.")
        try:
            run_id = ctx.start_evals(user["id"], wid, aid, "manual")
        except InboxError as exc:
            raise HTTPException(409, str(exc)) from None
        return {"run_id": run_id}

    @app.get("/api/workspaces/{wid}/agents/{aid}/evals/runs/{run_id}")
    def run_detail(request: Request, wid: int, aid: str, run_id: int):
        access(request, wid)
        detail = evals.run_detail(wid, aid, run_id)
        if not detail:
            raise HTTPException(404, "That eval run doesn't exist.")
        return detail

    @app.get("/api/workspaces/{wid}/agents/{aid}/checklist")
    def checklist(request: Request, wid: int, aid: str):
        access(request, wid)
        result = evals.checklist(wid, aid, db.owner_ids(wid))
        if result is None:
            raise HTTPException(404, "That assistant isn't in this workspace.")
        return result

    @app.put("/api/workspaces/{wid}/agents/{aid}/checklist/{item}")
    def check_item(request: Request, wid: int, aid: str, item: str, body: CheckIn):
        user, _ = access(request, wid, MANAGE)
        agent_or_404(wid, aid)
        if item not in Evals.MANUAL_ITEMS:
            raise HTTPException(400, "That item is checked automatically.")
        inbox.set_check(user["id"], wid, aid, item, body.checked)
        return evals.checklist(wid, aid, db.owner_ids(wid))

    @app.post("/api/workspaces/{wid}/agents/{aid}/approve-go-live")
    def approve_go_live(request: Request, wid: int, aid: str):
        user, _ = access(request, wid, {"client_owner"})
        agent_or_404(wid, aid)
        digest = inbox.approve_go_live(user["id"], wid, aid)
        return {"ok": True, "config_hash": digest, "checklist": evals.checklist(wid, aid, db.owner_ids(wid))}

    # ------------------------------------------------------------------ usage, audit, data rights
    @app.get("/api/workspaces/{wid}/usage")
    def usage(request: Request, wid: int, days: int = 30):
        access(request, wid)
        return inbox.usage(wid, max(1, min(days, 365)))

    @app.get("/api/workspaces/{wid}/audit")
    def audit(request: Request, wid: int):
        access(request, wid, MANAGE)
        return {"entries": inbox.audit_log(wid)}

    @app.get("/api/workspaces/{wid}/export")
    def export(request: Request, wid: int):
        user, _ = access(request, wid, MANAGE)
        data = inbox.export(wid)
        db.log_audit(user["id"], wid, "data.exported", "workspace", str(wid))
        return JSONResponse(data, headers={"Content-Disposition": f'attachment; filename="deskflyai-workspace-{wid}.json"',
                                           "Cache-Control": "no-store"})

    @app.post("/api/workspaces/{wid}/erase-contact")
    def erase_contact(request: Request, wid: int, body: ContactIn):
        user, _ = access(request, wid, MANAGE)
        try:
            return {"deleted_conversations": inbox.erase_contact(user["id"], wid, body.contact)}
        except InboxError as exc:
            bad(exc)

    @app.post("/api/workspaces/{wid}/delete-conversations")
    def delete_all(request: Request, wid: int, body: ConfirmIn):
        user, _ = access(request, wid, MANAGE)
        return {"deleted": inbox.delete_all_conversations(user["id"], wid)}

    # ------------------------------------------------------------------ managed billing
    @app.get("/api/workspaces/{wid}/billing")
    def billing(request: Request, wid: int):
        user, _ = access(request, wid, MANAGE)
        settings = inbox.settings(wid)
        ids = inbox.billing_ids(wid)
        invoices, invoice_error = [], None
        if ids.get("stripe_customer_id") and ctx.stripe_configured():
            import stripe
            try:
                listing = ctx.make_stripe_client().v1.invoices.list({"customer": ids["stripe_customer_id"], "limit": 12})
                for inv in getattr(listing, "data", []) or []:
                    get = (lambda k, inv=inv: inv.get(k) if isinstance(inv, dict) else getattr(inv, k, None))
                    invoices.append({"number": get("number"), "status": get("status"), "created": get("created"),
                                     "amount_due": get("amount_due"), "amount_paid": get("amount_paid"),
                                     "currency": get("currency"), "url": get("hosted_invoice_url")})
            except stripe.StripeError:
                invoice_error = "Stripe couldn't list invoices right now."
        return {"plan": managed_plan(), "billing_status": settings["billing_status"],
                "grace_until": settings["grace_until"], "tier": settings["subscription_tier"],
                "credits_remaining": settings["message_credits_remaining"], "managed": settings["managed_by_operator"],
                "billing_exempt": db.billing_exempt(user["id"]),
                "invoices": invoices, "invoice_error": invoice_error, "checkout_ready": ctx.stripe_configured(),
                "has_customer": bool(ids.get("stripe_customer_id"))}

    @app.post("/api/workspaces/{wid}/billing/checkout")
    def managed_checkout(request: Request, wid: int):
        user, _ = access(request, wid, {"client_owner"})
        return ctx.managed_checkout(user, wid)

    @app.post("/api/workspaces/{wid}/billing/portal")
    def managed_portal(request: Request, wid: int):
        access(request, wid, {"client_owner"})
        if not ctx.stripe_configured():
            raise HTTPException(503, "Stripe billing isn't configured yet.")
        customer = inbox.billing_ids(wid).get("stripe_customer_id")
        if not customer:
            raise HTTPException(400, "There isn't a plan to manage yet.")
        import stripe
        try:
            session = ctx.make_stripe_client().v1.billing_portal.sessions.create({
                "customer": customer, "return_url": f"{ctx.public_url()}/console#/w/{wid}/billing"})
        except stripe.StripeError:
            raise HTTPException(502, "Stripe couldn't open billing management. Please try again later.") from None
        return {"url": session.url}

    # ------------------------------------------------------------------ operator console
    @app.get("/api/operator/workspaces")
    def operator_workspaces(request: Request):
        operator(request)
        return {"workspaces": inbox.operator_overview(evals), "outbox": inbox.notification_stats()}

    @app.post("/api/operator/workspaces", status_code=201)
    def operator_new_client(request: Request, body: NewClientIn):
        user = operator(request)
        try:
            wid, new_account = db.create_managed_workspace(user["id"], body.name, body.owner_email,
                                                           require_verified=ctx.verification_on())
        except AccountError as exc:
            bad(exc)
        invited = False
        if new_account:
            invited = ctx.send_invite(body.owner_email, body.name, request)
        return {"workspace_id": wid, "new_account": new_account, "invite_sent": invited}

    @app.post("/api/operator/workspaces/{wid}/switch")
    def operator_switch(request: Request, wid: int):
        user = operator(request)
        if not db.roles(user["id"], wid):
            raise HTTPException(404, "That workspace isn't available.")
        db.log_audit(user["id"], wid, "operator.entered_workspace", "workspace", str(wid))
        return {"ok": True}

    @app.put("/api/operator/workspaces/{wid}/plan")
    def operator_plan(request: Request, wid: int, body: PlanIn):
        user = operator(request)
        if inbox.settings(wid) is None:
            raise HTTPException(404, "That workspace isn't available.")
        if body.managed is not None or body.hide_branding is not None:
            current = inbox.settings(wid)
            inbox.set_managed(user["id"], wid, current["managed_by_operator"] if body.managed is None else body.managed,
                              body.hide_branding)
        if body.grant_credits:
            inbox.top_up_credits(wid, body.grant_credits, f"manual:{user['id']}:{time.time()}", reason="manual",
                                 actor=user["id"])
        return inbox.settings(wid)

    @app.post("/api/operator/workspaces/{wid}/assistants", status_code=201)
    def operator_new_assistant(request: Request, wid: int):
        user = operator(request)
        try:
            return db.create_assistant(user["id"], None, workspace_id=wid)
        except AccountError as exc:
            bad(exc)

    @app.get("/api/operator/workspaces/{wid}/notes")
    def notes(request: Request, wid: int):
        operator(request)
        return {"notes": inbox.notes(wid)}

    @app.post("/api/operator/workspaces/{wid}/notes", status_code=201)
    def add_note(request: Request, wid: int, body: NoteIn):
        user = operator(request)
        if inbox.settings(wid) is None:
            raise HTTPException(404, "That workspace isn't available.")
        try:
            return {"id": inbox.add_note(user["id"], wid, body.body)}
        except InboxError as exc:
            bad(exc)

    @app.delete("/api/operator/workspaces/{wid}/notes/{note_id}")
    def delete_note(request: Request, wid: int, note_id: int):
        operator(request)
        if not inbox.delete_note(wid, note_id):
            raise HTTPException(404, "That note doesn't exist.")
        return {"ok": True}

    # ------------------------------------------------------------------ run an agent (metered)
    @app.post("/api/workspaces/{wid}/agents/{aid}/run")
    def run_agent(request: Request, wid: int, aid: str, body: RunIn):
        """Try an agent with its current setup. Uses a message credit like any run, unless the signed-in
        session is an operator session unlocked by the authenticator (the store decides; see billing_exempt)."""
        user, _ = access(request, wid, MANAGE)
        agent_or_404(wid, aid)
        if body.messages[-1].role != "user":
            raise HTTPException(422, "The last message must be from the user.")
        if not ctx.ai_available("live_chat"):
            raise HTTPException(503, "The assistant can't answer right now. Please try again shortly.")
        try:
            result, request_id = ctx.run_agent(wid, user["id"], aid, [m.model_dump() for m in body.messages])
        except CreditsExhausted:
            return JSONResponse({"status": "credits_exhausted", "action_required": "upgrade_tier"}, status_code=402)
        except ExecutionLimitReached as exc:
            return JSONResponse({"status": exc.status}, status_code=429)
        except WorkspaceBudgetExceeded:
            return JSONResponse({"error": "This workspace has reached its daily AI budget."}, status_code=429)
        except DuplicateUsageRequest:
            return JSONResponse({"status": "request_already_processed"}, status_code=409)
        except LLMError as exc:
            raise HTTPException(503, f"The assistant couldn't answer ({exc}).") from None
        return {**result, "billing": db.run_billing(wid, request_id)}

    # ------------------------------------------------------------------ operator: agents in the vault
    # Every route below starts with operator(request): not an operator is a 404, an operator whose session
    # has not entered an authenticator code is a 403 with MFA_REQUIRED_MESSAGE. VaultAgents refuses again.
    def vault_call(user: dict, fn, *args, **kwargs):
        try:
            return fn(user["id"], *args, **kwargs)
        except VaultLocked:
            raise HTTPException(403, MFA_REQUIRED_MESSAGE) from None
        except (VaultError, AccountError, InboxError) as exc:
            bad(exc)

    @app.get("/api/operator/agents")
    def vault_list(request: Request):
        user = operator(request)
        return {"agents": vault_call(user, ctx.vault.list_all)}

    @app.get("/api/operator/agents/{aid}")
    def vault_get(request: Request, aid: str):
        user = operator(request)
        return vault_call(user, ctx.vault.get, aid)

    @app.put("/api/operator/agents/{aid}/config")
    def vault_edit(request: Request, aid: str, body: AgentConfigIn):
        user = operator(request)
        return vault_call(user, ctx.vault.edit, aid, build=body.build, delivery_mode=body.delivery_mode)

    @app.post("/api/operator/agents/{aid}/pause")
    def vault_pause(request: Request, aid: str):
        user = operator(request)
        return vault_call(user, ctx.vault.set_paused, aid, True)

    @app.post("/api/operator/agents/{aid}/resume")
    def vault_resume(request: Request, aid: str):
        user = operator(request)
        return vault_call(user, ctx.vault.set_paused, aid, False)

    @app.post("/api/operator/agents/{aid}/rotate-key")
    def vault_rotate(request: Request, aid: str):
        user = operator(request)
        return vault_call(user, ctx.vault.rotate_key, aid)

    @app.delete("/api/operator/agents/{aid}")
    def vault_delete(request: Request, aid: str, body: ConfirmIn):
        user = operator(request)
        vault_call(user, ctx.vault.delete, aid)
        return {"ok": True}


def as_json(value) -> str:
    return json.dumps(value)
