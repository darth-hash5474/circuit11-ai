"""The live conversation runtime: one customer message in, one honest reply out.

Order for each website-chat message:
  1. Store the customer's message in the conversation (encrypted).
  2. If a person already has the conversation, don't call the AI; say a person will reply.
  3. If the customer asks for a person, or a risk rule set to "hand off" matches, escalate.
  4. Otherwise ask the AI (credit reserved, step/token/time limits, spend ceilings).
  5. If the AI escalates, or its draft matches a "hold for approval" rule (live chat can't wait,
     so the draft is held for staff and the customer is told a person will follow up), or it has
     been unsure twice in a row, escalate. Every handoff tells the customer what happens next
     using the workspace's real business hours, never an invented response time.
  6. If the AI provider is down or the budget is used up, escalate with a polite fallback.
"""
from collections.abc import Callable

from .catalog import can_hand_off
from .execution import CreditsExhausted, DuplicateUsageRequest, ExecutionLimitReached, WorkspaceBudgetExceeded
from .handoff import (LOW_CONFIDENCE_LIMIT, find_phone, is_emergency, fallback_summary, match_rules, rule_phrases, summarize,
                      wants_a_person)
from .hours import next_steps_text
from .llm import LLMError

UNAVAILABLE = "The assistant isn't available right now. Please contact the business directly."
WITH_TEAM = ("Thanks, I've added that to your conversation. A person from the team has it and will reply here "
             "or by the contact details you shared.")
RESTRICTED = {"legal", "medical"}


class ChatRuntime:
    def __init__(self, inbox, pubs, notifier, run_customer: Callable, run_internal: Callable,
                 ai_ready: Callable[[str], bool], business_name: Callable[[dict], str]):
        self.inbox = inbox
        self.pubs = pubs
        self.notifier = notifier
        self.run_customer = run_customer      # (pub, kind, operation) -> result; meters credits and spend
        self.run_internal = run_internal      # (wid, user_id, aid, kind, operation) -> result; spend only
        self.ai_ready = ai_ready
        self.business_name = business_name

    # ---------------------------------------------------------------- helpers
    def _hours(self, wid: int) -> dict:
        return (self.inbox.settings(wid) or {}).get("business_hours", {})

    def escalate(self, pub: dict, cid: str, reason: str, ai_summary: str = "", notify: bool = True,
                 use_ai: bool = True) -> tuple[int, bool]:
        """Create the escalation with a short summary for staff and notify reviewers (once)."""
        existing = self.inbox.open_escalation(cid)
        if existing:
            self.inbox.escalate(cid, reason, "")
            return existing["id"], False
        transcript = self.inbox.transcript(cid)
        if ai_summary:
            summary = f"Reason: {reason.replace('_', ' ')}.\nWants: {ai_summary}"
        elif use_ai and reason != "error" and self.ai_ready("formatting"):
            try:
                summary = self.run_internal(pub["workspace_id"], pub["user_id"], pub["assistant_id"],
                                            "handoff_summary", lambda llm: summarize(transcript, reason, llm))
            except Exception:
                summary = fallback_summary(transcript, reason)
        else:
            summary = fallback_summary(transcript, reason)
        eid, created = self.inbox.escalate(cid, reason, summary)
        if created and notify:
            self.notifier.handoff(pub["workspace_id"], cid, eid, reason, summary, self.business_name(pub))
        return eid, created

    def _handoff_reply(self, pub: dict, cid: str, has_contact: bool, lead: str = "") -> str:
        text = next_steps_text(self._hours(pub["workspace_id"]), has_contact)
        return f"{lead} {text}".strip() if lead else text

    def _variant(self, pub: dict, variant: str | None) -> str | None:
        """Greeting A/B only counts while the owner is actually running a test."""
        return variant if variant in ("a", "b") and self.pubs.greeting_b(pub["assistant_id"]) else None

    # ---------------------------------------------------------------- website chat
    def web_chat(self, pub: dict, client_messages: list[dict], cid: str | None, token: str | None,
                 variant: str | None = None) -> tuple[int, dict]:
        aid, wid = pub["assistant_id"], pub["workspace_id"]
        text = client_messages[-1]["content"]
        conv = self.inbox.visitor_conversation(aid, cid, token)
        base: dict = {}
        returning = conv is not None
        if conv is None:
            cid, new_token = self.inbox.start_conversation(wid, aid, "web_chat", pub.get("version"), self._variant(pub, variant))
            conv = {"id": cid, "status": "active", "has_contact": False}
            base["visitor_token"] = new_token
        cid = conv["id"]
        base["conversation_id"] = cid
        self.inbox.add_message(cid, "end_customer", text)
        has_contact = conv["has_contact"]

        def handoff(reply: str, status: int = 200, extra: dict | None = None) -> tuple[int, dict]:
            self.inbox.add_message(cid, "ai", reply, model="system")
            return status, {**base, "reply": reply, "offer_message": False, "handoff": True,
                            "ask_contact": not has_contact, **(extra or {})}

        if conv["status"] in ("needs_human", "human_active"):
            return handoff(WITH_TEAM)
        if wants_a_person(text):
            self.escalate(pub, cid, "customer_request")
            return handoff(self._handoff_reply(pub, cid, has_contact))
        rules = self.inbox.risk_rules_for_agent(aid)
        blocking = [r for r in match_rules(text, rules) if r["mode"] == "escalate"]
        if blocking:
            reason = "restricted_topic" if blocking[0]["category"] in RESTRICTED or blocking[0]["category"] == "custom" \
                else "policy_rule"
            self.escalate(pub, cid, reason)
            return handoff(self._handoff_reply(pub, cid, has_contact, "That's something a person on the team "
                                                                      "needs to answer."))

        def fail(status: int, payload: dict, notify: bool = True) -> tuple[int, dict]:
            """The AI can't answer: keep the question for the team instead of failing silently.

            Provider outages notify reviewers. Capacity limits (credits, monthly allowance, budgets) are
            recorded in the inbox without an email each time, since the owner already gets limit notices.
            Structured statuses ({"status": ...}) are returned exactly as specified."""
            self.escalate(pub, cid, "error", notify=notify, use_ai=False)
            note = self._handoff_reply(pub, cid, has_contact, "I can't answer right now, so I've saved your "
                                                              "question for the team.")
            self.inbox.add_message(cid, "ai", note, model="system")
            if "status" in payload:
                return status, payload
            return status, {**payload, **base, "handoff": True, "ask_contact": not has_contact, "handoff_note": note}

        if not (self.ai_ready("live_chat", True) if self.pubs.exempt(aid) else self.ai_ready("live_chat")):
            return fail(503, {"error": UNAVAILABLE})
        if self.pubs.over_daily_cap(aid):
            return fail(429, {"error": "The assistant has answered a lot of questions today. Please try again "
                                       "tomorrow, or contact the business directly."}, notify=False)
        if not self.pubs.take_message(aid):
            return fail(429, {"error": "The assistant has reached its message limit for this month. "
                                       "Please contact the business directly."}, notify=False)
        history = self.inbox.model_history(cid) if returning else client_messages[-12:]
        restricted = [", ".join(rule_phrases(r)) for r in rules if r["mode"] == "escalate" and rule_phrases(r)]
        settings = self.inbox.settings(wid) or {}
        build = pub["build"]          # the published snapshot (includes custom rules as of publishing)
        from .demo import demo_reply
        try:
            result = self.run_customer(pub, "live_chat", lambda llm: demo_reply(
                build, history, llm, live=True, restricted_topics=restricted,
                disclosure=settings.get("ai_disclosure_text", "")))
        except CreditsExhausted:
            self.pubs.refund_message(aid)
            return fail(402, {"status": "credits_exhausted", "action_required": "upgrade_tier"}, notify=False)
        except ExecutionLimitReached as exc:
            self.pubs.refund_message(aid)
            return fail(429, {"status": exc.status})
        except WorkspaceBudgetExceeded:
            self.pubs.refund_message(aid)
            return fail(429, {"error": "The business's daily AI budget has been reached. Please contact the "
                                       "business directly."}, notify=False)
        except DuplicateUsageRequest:
            self.pubs.refund_message(aid)
            return 409, {**base, "error": "Please send that message again."}
        except LLMError:
            self.pubs.refund_message(aid)
            return fail(503, {"error": UNAVAILABLE})

        reply = result["reply"]
        self.pubs.log_question(aid, text, reply, result["answered"])
        held_hits = [r for r in match_rules(reply, rules) + match_rules(text, rules) if r["mode"] == "hold_for_approval"]
        if held_hits:
            # Live chat can't wait for approval: hold the draft for staff, hand off, tell the customer.
            self.inbox.add_message(cid, "ai", reply, model=result.get("model"), review_status="held",
                                   answered=result["answered"])
            self.escalate(pub, cid, "policy_rule")
            return handoff(self._handoff_reply(pub, cid, has_contact,
                                               "A person on the team needs to confirm the answer to that."))
        self.inbox.add_message(cid, "ai", reply, model=result.get("model"), answered=result["answered"])
        if result["escalate"]:
            self.escalate(pub, cid, result["escalation_reason"] or "policy_rule", result["escalation_summary"])
            return self._with_note(base, reply, pub, cid, has_contact, is_emergency(result["escalation_summary"]))
        if not result["answered"] and self.inbox.unanswered_streak(cid) >= LOW_CONFIDENCE_LIMIT:
            self.escalate(pub, cid, "low_confidence")
            return self._with_note(base, reply, pub, cid, has_contact)
        offer = can_hand_off(pub["build"].get("skills", [])) and not result["answered"]
        return 200, {**base, "reply": reply, "offer_message": offer, "handoff": False}

    def _with_note(self, base, reply, pub, cid, has_contact, emergency: bool = False) -> tuple[int, dict]:
        phone = find_phone([m["content"] for m in self.inbox.transcript(cid) if m["sender"] == "end_customer"])
        if emergency:
            note = (f"The team has been alerted and will call you at {phone} as soon as possible." if phone else
                    "The team has been alerted. Please send a phone number so they can call you.")
        else:
            note = self._handoff_reply(pub, cid, has_contact or bool(phone))
        self.inbox.add_message(cid, "ai", note, model="system")
        return 200, {**base, "reply": reply, "handoff_note": note, "offer_message": False, "handoff": True,
                     "ask_contact": not has_contact}

    def ask_for_person(self, pub: dict, cid: str | None, token: str | None, variant: str | None = None) -> dict:
        """The widget's "Talk to a person" button."""
        conv = self.inbox.visitor_conversation(pub["assistant_id"], cid, token)
        out: dict = {}
        if conv is None:
            cid, new_token = self.inbox.start_conversation(pub["workspace_id"], pub["assistant_id"], "web_chat",
                                                           pub.get("version"), self._variant(pub, variant))
            conv = {"id": cid, "status": "active", "has_contact": False}
            out["visitor_token"] = new_token
        cid = conv["id"]
        self.inbox.add_message(cid, "end_customer", "(Pressed \"Talk to a person\")")
        self.escalate(pub, cid, "customer_request", use_ai=False)
        note = self._handoff_reply(pub, cid, conv["has_contact"])
        self.inbox.add_message(cid, "ai", note, model="system")
        return {**out, "conversation_id": cid, "reply": note, "handoff": True, "ask_contact": not conv["has_contact"]}

    # ---------------------------------------------------------------- offline follow-up (async, reviewable)
    def leave_message(self, pub: dict, name: str, contact: str, note: str, cid: str | None,
                      token: str | None, variant: str | None = None) -> str:
        """A customer's message with contact details (consent given by submitting the form)."""
        conv = self.inbox.visitor_conversation(pub["assistant_id"], cid, token)
        if conv is None:
            cid, _ = self.inbox.start_conversation(pub["workspace_id"], pub["assistant_id"], "offline",
                                                   pub.get("version"), self._variant(pub, variant))
        else:
            cid = conv["id"]
        self.inbox.save_contact(cid, contact)
        self.inbox.add_message(cid, "end_customer", f"{note}\n\n(Left a message as {name})")
        self.escalate(pub, cid, "customer_request", notify=False, use_ai=False)
        return cid

    def draft_follow_up(self, pub: dict, cid: str) -> str | None:
        """Draft an email reply for a customer who left a message. approve_first (or any risk) holds it."""
        wid, aid = pub["workspace_id"], pub["assistant_id"]
        agent = self.inbox.agent(wid, aid)
        if not agent or not (self.ai_ready("live_chat", True) if self.pubs.exempt(aid) else self.ai_ready("live_chat")):
            return None
        rules = self.inbox.risk_rules_for_agent(aid)
        restricted = [", ".join(rule_phrases(r)) for r in rules if r["mode"] == "escalate" and rule_phrases(r)]
        history = self.inbox.model_history(cid)
        if not history:
            return None
        build = pub["build"]
        from .demo import demo_reply
        try:
            result = self.run_customer(pub, "offline_draft", lambda llm: demo_reply(
                build, history, llm, live=True, restricted_topics=restricted,
                disclosure=(self.inbox.settings(wid) or {}).get("ai_disclosure_text", "")))
        except Exception:
            return None
        text = history[-1]["content"]
        risky = (result["escalate"] or not result["answered"]
                 or any(r for r in match_rules(result["reply"], rules) + match_rules(text, rules)))
        contact = self.inbox.contact(cid)
        if agent["delivery_mode"] == "approve_first" or risky or not contact or "@" not in contact:
            self.inbox.add_message(cid, "ai", result["reply"], review_status="held", answered=result["answered"])
            self.inbox.set_status(cid, "held_for_review")
            return "held"
        mid = self.inbox.add_message(cid, "ai", result["reply"], answered=True)
        self.notifier.customer_reply(wid, cid, contact, result["reply"], self.business_name(pub), mid)
        return "sent"
