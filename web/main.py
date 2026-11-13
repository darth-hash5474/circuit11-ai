"""Circuit11 AI web app: the workshop page plus a small JSON API.

    uvicorn web.main:app --reload        then open http://127.0.0.1:8000

AI endpoints (the Tech and the Demo Booth) cost money per message, so every request passes:
a custom header (blocks cross-site requests), size limits, a per-visitor rate limit, and the
daily spend cap. No key or no budget -> 503 with fallback=true; the page then uses its
simulated replies.
"""
import hashlib
import json
import logging
import math
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Callable, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from shelf.accounts import MFA_REQUIRED_MESSAGE, AccountError, Store, normalize_email
from shelf.sso import check_token as sso_check
from web.industries import INDUSTRIES
from shelf.catalog import Build, PRICING, TERMS, TRIAL_DAYS, can_hand_off, catalog, quote, readiness, term_charge, validate
from shelf.demo import demo_reply
from shelf.emailer import EmailDeliveryError, resend_configured, send_email, send_go_live_code
from shelf.execution import (
    CreditsExhausted, DuplicateUsageRequest, ExecutionLimitReached, WorkspaceBudgetExceeded,
    execute_logged,
)
from shelf.llm import (
    LLM, BudgetExceeded, ClaudeLLM, GeminiLLM, LLMError, SpendLedger, agent_key, model_for_task, provider, request_reserve_usd,
)
from shelf.evals import Evals
from shelf.handoff import looks_like_contact, rule_phrases
from shelf.hours import describe as describe_hours
from shelf.inbox import Inbox, InboxError
from shelf import sitecheck
from shelf.install_guides import PLATFORMS, install_email, platform
from shelf.notify import Maintenance, Notifier
from shelf.plans import managed_plan
from shelf.publishing import (FREE_MONTHLY_MESSAGES, PAID_MONTHLY_MESSAGES, PublishError, Publisher, launch_problems,
                             pages_for_origin, site_allows)
from shelf.runtime import ChatRuntime
from shelf.vault import VaultAgents
from shelf.trades import SAMPLE, TRADES, trade_build
from shelf.scenarios import SCENARIOS, offline_reply, scenario_build, starter_from_scenario
from shelf.tech import ask_tech

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SESSION_COOKIE = "shelf_session"
access_log = logging.getLogger("deskflyai.access")
if not access_log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    access_log.addHandler(_handler)
    access_log.setLevel(logging.INFO)
    access_log.propagate = False
ON_BREAK = "The setup helper isn't available right now. You can keep building, and the test drive will use practice replies."


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Git-ignored .env in the project root (KEY=VALUE lines). Real env vars win.
    DESKFLYAI_SKIP_DOTENV=1 turns this off (the test suite sets it so tests never see real keys)."""
    if os.environ.get("DESKFLYAI_SKIP_DOTENV") == "1" or not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip().strip('"').strip("'")
            if key and value and key not in os.environ:
                os.environ[key] = value


# --------------------------------------------------------------------------- request shapes
class KnowledgeIn(BaseModel):
    type: str = Field(max_length=32)
    label: str = Field(default="", max_length=60)
    text: str = Field(default="", max_length=4000)


class BuildIn(BaseModel):
    name: str = Field(default="", max_length=40)
    base: str | None = None
    personality: str | None = None
    skills: list[str] = Field(default_factory=list, max_length=20)
    knowledge: list[KnowledgeIn] = Field(default_factory=list, max_length=20)
    guardrails: list[str] = Field(default_factory=list, max_length=20)
    integrations: list[str] = Field(default_factory=list, max_length=20)

    def to_build(self) -> Build:
        return Build(**{**self.model_dump(), "knowledge": [k.model_dump() for k in self.knowledge]})


class Msg(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=1000)


class AuthIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=200)


class MembershipIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    role: Literal["operator", "client_owner", "client_reviewer"]


class DeleteAccountIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class MfaBeginIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class MfaCodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=20)


class ForgotIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class ResetIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class VerifyIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)


class GoLiveCodeIn(BaseModel):
    code: str = Field(min_length=1, max_length=100)
    term: Literal["monthly", "quarterly", "semiannual", "yearly"] = "monthly"


class CheckoutIn(BaseModel):
    assistant_id: str = Field(min_length=1, max_length=64)
    term: Literal["monthly", "quarterly", "semiannual", "yearly"] = "monthly"


class WaitlistIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    integration_id: Literal["calendar", "payments", "other"]


class AssistantIn(BaseModel):
    build: BuildIn | None = None
    active: bool | None = None

    def build_dict(self) -> dict | None:
        if self.build is None:
            return None
        data = self.build.model_dump()
        data["knowledge"] = [k.model_dump() for k in self.build.knowledge]
        return data


class ChatIn(BaseModel):
    build: BuildIn
    messages: list[Msg] = Field(min_length=1, max_length=16)
    assistant_id: str | None = Field(default=None, max_length=64)


class PublicChatIn(BaseModel):
    messages: list[Msg] = Field(min_length=1, max_length=16)


class PublishIn(BaseModel):
    allowed_websites: list[str] | None = Field(default=None, max_length=50)


class PublicationUpdateIn(BaseModel):
    allowed_websites: list[str] | None = Field(default=None, max_length=50)
    status: Literal["live", "paused"] | None = None
    greeting_b: str | None = Field(default=None, max_length=400)      # "" ends the greeting test


class TradeSetupIn(BaseModel):
    business: str = Field(min_length=2, max_length=40)
    trade: str = Field(default="Other home service", max_length=40)
    services: str = Field(min_length=3, max_length=600)
    not_services: str = Field(default="", max_length=400)
    towns: str = Field(min_length=2, max_length=400)
    hours: str = Field(min_length=3, max_length=200)
    reply_time: str = Field(default="", max_length=200)
    emergency: str = Field(default="", max_length=400)
    pricing: str = Field(default="", max_length=400)


class FromDemoIn(BaseModel):
    scenario: str = Field(min_length=1, max_length=40)


class InstallEmailIn(BaseModel):
    platform: str = Field(min_length=1, max_length=40)


class InstallDetectIn(BaseModel):
    url: str = Field(min_length=1, max_length=300)


class LaunchIn(BaseModel):
    code: str = Field(min_length=1, max_length=100)
    allowed_websites: list[str] = Field(default_factory=list, max_length=50)


class CustomerMessageIn(BaseModel):
    key: str = Field(min_length=3, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    contact: str = Field(min_length=3, max_length=120)
    message: str = Field(min_length=1, max_length=1000)
    conversation_id: str | None = Field(default=None, max_length=64)
    visitor_token: str | None = Field(default=None, max_length=128)
    variant: Literal["a", "b"] | None = None


class LiveChatIn(BaseModel):
    key: str = Field(min_length=3, max_length=64)
    messages: list[Msg] = Field(min_length=1, max_length=16)
    conversation_id: str | None = Field(default=None, max_length=64)
    visitor_token: str | None = Field(default=None, max_length=128)
    variant: Literal["a", "b"] | None = None        # which greeting the visitor saw (only when a test is running)


class VisitorIn(BaseModel):
    key: str = Field(min_length=3, max_length=64)
    conversation_id: str | None = Field(default=None, max_length=64)
    visitor_token: str | None = Field(default=None, max_length=128)
    variant: Literal["a", "b"] | None = None


class GreetingShownIn(BaseModel):
    key: str = Field(min_length=3, max_length=64)
    variant: Literal["a", "b"]


class VisitorContactIn(VisitorIn):
    contact: str = Field(default="", max_length=120)
    consent: bool = False


# --------------------------------------------------------------------------- per-visitor limits
class RateLimiter:
    """In-memory sliding windows per client: short burst limit + daily limit."""

    def __init__(self, per_window: int = 20, window_s: float = 600, per_day: int = 80):
        self.per_window, self.window_s, self.per_day = per_window, window_s, per_day
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def blocked(self, key: str) -> bool:
        """True if `key` is over a limit, without counting this check as a hit."""
        now = time.time()
        with self._lock:
            hits = [t for t in self._hits.get(key, []) if now - t < 86400]
            recent = sum(1 for t in hits if now - t < self.window_s)
            return recent >= self.per_window or len(hits) >= self.per_day

    def retry_after(self, key: str) -> float:
        """Seconds until `key` may try again (0 when it isn't limited)."""
        now = time.time()
        with self._lock:
            hits = sorted(t for t in self._hits.get(key, []) if now - t < 86400)
        recent = [t for t in hits if now - t < self.window_s]
        waits = [0.0]
        if len(recent) >= self.per_window:
            waits.append(recent[len(recent) - self.per_window] + self.window_s - now)
        if len(hits) >= self.per_day:
            waits.append(hits[len(hits) - self.per_day] + 86400 - now)
        return max(waits)

    def allow(self, key: str) -> bool:
        now = time.time()
        with self._lock:
            hits = [t for t in self._hits.get(key, []) if now - t < 86400]
            recent = sum(1 for t in hits if now - t < self.window_s)
            if recent >= self.per_window or len(hits) >= self.per_day:
                self._hits[key] = hits
                return False
            hits.append(now)
            self._hits[key] = hits
            return True

def create_app(llm_factory: Callable[[], LLM] | None = None, budget: SpendLedger | None = None,
               limiter: RateLimiter | None = None, store: Store | None = None,
               email_sender: Callable[[str, str, str], None] | None = None,
               mailer: Callable[[str, str, str], None] | None = None,
               alert_background: bool = True,
               stripe_client_factory: Callable[[str], object] | None = None,
               background_jobs: bool | None = None) -> FastAPI:
    load_dotenv()
    ledger = budget or SpendLedger.from_env()
    limits = limiter or RateLimiter(per_day=250)
    db = store or Store.from_env()
    if store is None and (os.environ.get("FLY_APP_NAME") or os.environ.get("DESKFLYAI_BACKUPS") == "1"):
        from shelf.backup import start_daily_backups
        start_daily_backups(db.path, db.path.parent / "backups")
    pubs = Publisher(db)
    login_limits = RateLimiter(per_window=10, window_s=900, per_day=100)   # failed logins per IP
    signup_limits = RateLimiter(per_window=5, window_s=3600, per_day=20)   # signups per IP
    go_live_limits = RateLimiter(per_window=5, window_s=600, per_day=20)   # sent code emails per account
    install_email_limits = RateLimiter(per_window=5, window_s=600, per_day=20)   # instruction emails per account
    install_detect_limits = RateLimiter(per_window=10, window_s=600, per_day=60)  # website look-ups per account
    checkout_limits = RateLimiter(per_window=5, window_s=600, per_day=20)
    secret_limits = RateLimiter(per_window=30, window_s=600, per_day=300)
    waitlist_limits = RateLimiter(per_window=5, window_s=3600, per_day=15)
    go_live_verify_limits = RateLimiter(per_window=10, window_s=600, per_day=30)
    demo_site_limits = RateLimiter(per_window=12, window_s=600, per_day=60)
    live_chat_limits = RateLimiter(per_window=15, window_s=600, per_day=60)   # per visitor, per site key
    secure_cookie = (os.environ.get("DESKFLYAI_SECURE_COOKIES") == "1"
                     or urlsplit(os.environ.get("DESKFLYAI_PUBLIC_URL", "")).scheme == "https")
    shared: dict = {}
    app = FastAPI(title="Circuit11 AI", docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        """Anything we didn't plan for: tell the operator by email, show the customer a calm message."""
        alerts.server_error(request.method, request.url.path, exc)
        return JSONResponse({"error": "Something went wrong on our side. Please try again in a moment."}, status_code=500)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    from shelf.publishing import exempt_daily_usd
    exempt_ledger = SpendLedger(ledger.path.with_name("spend-exempt.db"), exempt_daily_usd())   # its own allowance

    def ai_available(task: str = "test_drive", exempt: bool = False) -> bool:
        if llm_factory is None and not agent_key():
            return False
        if llm_factory is None:
            if not model_for_task(task):
                env_name = "DESKFLYAI_MODEL_LIVE" if task == "live_chat" else "DESKFLYAI_MODEL_TEST"
                alerts.notify(f"AI model configuration:{env_name}", "An AI model isn't configured",
                              f"Set {env_name} or the legacy DESKFLYAI_MODEL.")
                return False
        if exempt:   # an exempt assistant only answers to its own allowance, never the shared one
            try:
                exempt_ledger.check(request_reserve_usd())
            except BudgetExceeded:
                alerts.notify(f"exempt-budget:{exempt_ledger.today()}", "An exempt assistant hit its daily allowance",
                              f"An assistant listed in DESKFLYAI_EXEMPT_AGENTS reached its daily limit "
                              f"(${exempt_ledger.limit:.2f}, DESKFLYAI_EXEMPT_DAILY_USD). It resumes at midnight UTC. "
                              "If this much traffic is expected, raise the allowance.")
                return False
            return True
        try:
            ledger.check(request_reserve_usd())
        except BudgetExceeded:
            alerts.notify(f"budget:{ledger.today()}", "Today's AI budget is used up",
                          f"The whole service has spent its daily AI budget (${ledger.limit:.2f}, "
                          "DESKFLYAI_DAILY_BUDGET_USD). Until midnight UTC, the workshop uses practice replies and "
                          "live assistants ask customers to contact the business directly.\n\nIf this is normal "
                          "growth, raise the budget with: fly secrets set DESKFLYAI_DAILY_BUDGET_USD=<amount>")
            return False
        except LLMError as exc:
            alerts.notify("AI budget configuration", "AI request budgeting is misconfigured", str(exc))
            return False
        return True

    def user_daily_budget_usd() -> float:
        try:
            limit = float(os.environ.get("DESKFLYAI_USER_DAILY_BUDGET_USD") or 3.0)
        except ValueError:
            raise LLMError("the account AI budget isn't configured correctly") from None
        if not math.isfinite(limit) or limit < 0:
            raise LLMError("the account AI budget must be a non-negative amount")
        return limit

    def make_llm(exempt: bool = False) -> LLM:
        if llm_factory:
            return llm_factory()
        if provider() == "gemini":
            return GeminiLLM(budget=exempt_ledger if exempt else ledger, key=agent_key())
        if "client" not in shared:
            import anthropic
            shared["client"] = anthropic.Anthropic(api_key=agent_key(), timeout=60.0, max_retries=0)
        return ClaudeLLM(budget=exempt_ledger if exempt else ledger, client=shared["client"])

    def public_url() -> str | None:
        value = os.environ.get("DESKFLYAI_PUBLIC_URL", "").strip().rstrip("/")
        if not value:
            return None
        parsed = urlsplit(value)
        local_http = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if not parsed.netloc or parsed.scheme not in ({"https", "http"} if local_http else {"https"}):
            return None
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            return None
        return value

    def stripe_configured() -> bool:
        key = os.environ.get("STRIPE_SECRET_KEY", "")
        test_mode = key.startswith(("sk_test_", "rk_test_"))     # rk_ = a restricted key, which is the safer choice
        live_mode = key.startswith(("sk_live_", "rk_live_")) and os.environ.get("DESKFLYAI_ENABLE_LIVE_BILLING") == "1"
        return bool((test_mode or live_mode) and os.environ.get("STRIPE_WEBHOOK_SECRET") and public_url())

    AGENT_TAX_CODE = "txcd_10105002"   # AI as a service, business use: what a Circuit11 AI assistant is

    def agent_checkout_extras() -> tuple[dict, dict]:
        """(product_data extras, session extras) for an assistant subscription. Stripe Managed Payments needs a tax
        code on the product; set DESKFLYAI_MANAGED_PAYMENTS=0 to opt out on an account that doesn't have it."""
        if os.environ.get("DESKFLYAI_MANAGED_PAYMENTS", "1") == "0":
            return {}, {"managed_payments": {"enabled": False}}
        return {"tax_code": AGENT_TAX_CODE}, {"managed_payments": {"enabled": True}}

    def trial_terms(billing: dict | None) -> dict:
        """A card-on-file free trial that bills automatically when it ends. Only for a first subscription."""
        if billing and billing.get("stripe_subscription_id"):
            return {}
        return {"trial_period_days": TRIAL_DAYS,
                "trial_settings": {"end_behavior": {"missing_payment_method": "cancel"}}}

    def log_stripe_error(where: str, exc: Exception) -> None:
        """Say why Stripe refused (its own message describes the request, never card or chat data)."""
        access_log.error("STRIPE CALL FAILED where=%s %s status=%s %s", where, type(exc).__name__,
                         getattr(exc, "http_status", "-"), str(getattr(exc, "user_message", None) or exc)[:300])

    def publishable_key() -> str:
        """The pk_ key for the embedded payment form. Empty means: use Stripe's own hosted page instead."""
        key = os.environ.get("STRIPE_PUBLISHABLE_KEY", "").strip()
        secret = os.environ.get("STRIPE_SECRET_KEY", "")
        if not key.startswith(("pk_test_", "pk_live_")):
            return ""
        return key if key.startswith("pk_test_") == secret.startswith(("sk_test_", "rk_test_")) else ""   # modes must match

    def checkout_session_urls(public: str) -> dict:
        """Embedded form on our own /pay page when a publishable key is set; otherwise Stripe's hosted page."""
        if publishable_key():
            return {"ui_mode": "embedded_page", "return_url": f"{public}/app#/shelf?checkout=success",
                    # dark navy, rounded, Circuit11 AI blue: matches the /pay page so the form doesn't look pasted in
                    "branding_settings": {"background_color": "#111a2e", "button_color": "#2f6df6",
                                          "border_style": "rounded", "display_name": "Circuit11 AI"}}
        return {"success_url": f"{public}/app#/shelf?checkout=success",
                "cancel_url": f"{public}/app#/shelf?checkout=cancelled"}

    def billing_configured() -> bool:
        return stripe_configured() and (email_sender is not None or resend_configured())

    def make_stripe_client():
        key = os.environ.get("STRIPE_SECRET_KEY")
        if not key:
            raise HTTPException(503, "Stripe isn't configured yet.")
        if stripe_client_factory:
            return stripe_client_factory(key)
        import stripe
        return stripe.StripeClient(key)

    def send_code(email: str, name: str, code: str, aid: str | None = None) -> None:
        if email_sender:
            email_sender(email, name, code)
        else:
            base = public_url()
            send_go_live_code(email, name, code, f"{base}/app#/golive/{aid}/{code}" if base and aid else "")

    def mail_ready() -> bool:
        return mailer is not None or resend_configured()

    def send_mail(to: str, subject: str, text: str) -> None:
        """Any plain-text email (reset links, customer messages, alerts). Tests inject `mailer`."""
        if mailer:
            mailer(to, subject, text)
        else:
            send_email(to, subject, text)

    def verification_on() -> bool:
        """Email confirmation runs only when DESKFLYAI_EMAIL_VERIFICATION=1 and email can really be sent,
        so a server without email set up never asks people to confirm an address it can't mail."""
        return os.environ.get("DESKFLYAI_EMAIL_VERIFICATION", "0") == "1" and mail_ready()

    def send_alert(subject: str, text: str) -> None:
        to = contact_email()
        if to and mail_ready():
            send_mail(to, subject, text)

    from shelf.alerts import Alerts
    alerts = Alerts(send_alert, background=alert_background)
    app.state.alerts = alerts

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    def current_user(request: Request) -> dict | None:
        return db.user_for(request.cookies.get(SESSION_COOKIE))

    def require_user(request: Request) -> dict:
        user = current_user(request)
        if not user:
            raise HTTPException(401, "Please log in first.")
        return user

    def with_session(payload: dict, token: str, status: int = 200) -> JSONResponse:
        resp = JSONResponse(payload, status_code=status)
        resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", secure=secure_cookie,
                        max_age=30 * 24 * 3600, path="/")
        return resp

    def guard_ai(request: Request, task: str = "test_drive") -> JSONResponse | None:
        who = f"user:{require_user(request)['id']}"
        if not limits.allow(who):
            return JSONResponse({"error": "You're going fast! Give it a few minutes and try again.", "fallback": True},
                                status_code=429)
        if not ai_available(task):
            return JSONResponse({"error": ON_BREAK, "fallback": True}, status_code=503)
        return None

    def ai_request_id(request: Request, endpoint: str, user_id: int | None = None) -> str:
        supplied = request.headers.get("x-request-id")
        if supplied is not None:
            if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", supplied):
                raise HTTPException(400, "The request ID must be 1-128 safe characters.")
            return f"{endpoint}:{user_id or 'anonymous'}:{supplied}"
        return f"{endpoint}:{user_id or 'anonymous'}:{secrets.token_urlsafe(24)}"

    def ai_workspace_id(user_id: int, assistant_id: str | None) -> int | None:
        if assistant_id:
            return db.workspace_id_for_assistant(user_id, assistant_id)
        return db.workspace_id_for_user(user_id)

    def checked_build(body: ChatIn) -> dict:
        build = body.build.to_build()
        problems = validate(build)
        if problems:
            raise HTTPException(422, "; ".join(problems))
        data = body.build.model_dump()
        data["knowledge"] = [k.model_dump() for k in body.build.knowledge]
        return data

    def checked_assistant_id(body: ChatIn, user_id: int) -> str | None:
        if body.assistant_id and not db.get_assistant(user_id, body.assistant_id):
            raise HTTPException(404, "That assistant isn't on your shelf.")
        return body.assistant_id

    def messages_of(body: ChatIn) -> list[dict]:
        if body.messages[-1].role != "user":
            raise HTTPException(422, "the last message must be from the user")
        return [m.model_dump() for m in body.messages]

    # ------------------------------------------------------------- managed service: inbox, evals, runtime
    inbox = Inbox(db, db.cipher)
    evals = Evals(inbox)
    notifier = Notifier(inbox, send_mail if (mailer is not None or resend_configured()) else None,
                        lambda: public_url() or "", immediate=not alert_background)
    eval_limits = RateLimiter(per_window=4, window_s=900, per_day=30)
    app.state.inbox, app.state.evals, app.state.notifier = inbox, evals, notifier

    def run_customer(pub: dict, kind: str, operation):
        """A customer-facing AI reply: reserves a workspace credit, applies limits and spend ceilings.

        An assistant the operator exempted (DESKFLYAI_EXEMPT_AGENTS) skips the credit and the shared budgets, so
        other use of the account can't stop it. It keeps its own daily allowance, and its spend is still logged."""
        if pubs.exempt(pub["assistant_id"]):
            return execute_logged(
                db, None, pub["assistant_id"], f"{kind}:{pub['assistant_id']}:{secrets.token_urlsafe(18)}", kind,
                user_daily_budget_usd(), lambda: make_llm(exempt=True), operation, request_reserve_usd(),
                on_usage=lambda cost: pubs.add_spend(pub["assistant_id"], cost), workspace_id=None,
                meter_credits=False,
            )
        return execute_logged(
            db, pub["user_id"], pub["assistant_id"],
            f"{kind}:{pub['assistant_id']}:{secrets.token_urlsafe(18)}", kind, user_daily_budget_usd(), make_llm,
            operation, request_reserve_usd(), on_usage=lambda cost: pubs.add_spend(pub["assistant_id"], cost),
            workspace_id=pub["workspace_id"],
        )

    def run_internal(wid: int, user_id: int, aid: str | None, kind: str, operation, on_cost=None):
        """Staff-side AI work (summaries, corrections, evals): spend ceilings apply, no customer credit."""
        return execute_logged(
            db, user_id, aid, f"{kind}:{wid}:{secrets.token_urlsafe(18)}", kind, user_daily_budget_usd(), make_llm,
            operation, request_reserve_usd(), on_usage=on_cost, workspace_id=wid, meter_credits=False,
        )

    def run_console_agent(wid: int, user_id: int, aid: str, messages: list[dict]) -> tuple[dict, str]:
        """An agent run started by a signed-in person from the console, using the agent's current setup.

        Metered like any other agent run. Whether the signed-in session is exempt is decided inside the store
        (Store.billing_exempt); nothing in the request can switch it on. Returns the reply and the request id,
        so the caller can read back from the ledger what the run cost."""
        build = inbox.full_build(wid, aid)
        restricted = [", ".join(rule_phrases(r)) for r in inbox.risk_rules_for_agent(aid)
                      if r["mode"] == "escalate" and rule_phrases(r)]
        disclosure = (inbox.settings(wid) or {}).get("ai_disclosure_text", "")
        request_id = f"console_run:{wid}:{secrets.token_urlsafe(18)}"
        result = execute_logged(
            db, user_id, aid, request_id, "live_chat", user_daily_budget_usd(), make_llm,
            lambda llm: demo_reply(build, messages, llm, live=True, restricted_topics=restricted,
                                   disclosure=disclosure),
            request_reserve_usd(), workspace_id=wid,
        )
        return result, request_id

    def business_name(pub: dict) -> str:
        return (inbox.settings(pub["workspace_id"]) or {}).get("name") or public_profile(pub)["name"]

    runtime = ChatRuntime(inbox, pubs, notifier, run_customer, run_internal, ai_available, business_name)

    def start_evals(actor: int, wid: int, aid: str, triggered_by: str) -> int:
        def ai_call(kind, operation, on_cost):
            return run_internal(wid, actor, aid, kind, operation, on_cost)
        return evals.start_run(actor, wid, aid, ai_call, triggered_by, background=alert_background)

    def rerun_stale_evals() -> None:
        if not ai_available("live_chat"):
            return
        for wid, aid in evals.stale_agents():
            owners = db.owner_ids(wid) or {None}
            actor = next(iter(owners))
            if actor is None:
                continue
            try:
                start_evals(actor, wid, aid, "auto")
            except InboxError:
                pass

    def held_reminders() -> None:
        for item in inbox.overdue_held():
            notifier.held_reminder(item["workspace_id"], item["id"], item["name"])
            inbox.mark_sla_notified(item["id"])

    def ticket_reminders() -> None:
        for ticket in inbox.overdue_tickets():
            notifier.ticket_overdue(ticket["workspace_id"], ticket, inbox.settings(ticket["workspace_id"])["name"])
            inbox.mark_ticket_notified(ticket["id"])

    def billing_grace() -> None:
        for wid in inbox.downgrade_after_grace():
            notifier.owner_notice(wid, "Your managed plan was downgraded",
                                  "We couldn't collect payment and the grace period has ended, so your assistant's "
                                  "managed plan was downgraded and it has no message credits. Update your payment "
                                  "method from the billing page to restore it.", f"downgraded:{wid}")

    maintenance = Maintenance(notifier, {
        "retention": (3600, inbox.purge_expired),
        "held_reminders": (300, held_reminders),
        "ticket_reminders": (900, ticket_reminders),
        "billing_grace": (3600, billing_grace),
        "eval_reruns": (300, rerun_stale_evals),
    })
    app.state.maintenance = maintenance
    if background_jobs if background_jobs is not None else store is None:
        maintenance.start()

    def send_invite(email: str, workspace_name: str, request: Request) -> bool:
        if not mail_ready():
            return False
        found_reset = db.create_password_reset(email)
        if not found_reset:
            return False
        _, token = found_reset
        try:
            send_mail(email, f"You're invited to manage {workspace_name} on Circuit11 AI",
                      f"Your AI assistant for {workspace_name} is being set up by the Circuit11 AI team.\n\n"
                      f"Choose a password to sign in (this link works for 30 minutes, once; you can request a new "
                      f"one from the login page):\n{site_base(request)}/app#/reset/{token}\n\n"
                      "Once you're in, open the Team console to review conversations and approve go-live.")
            return True
        except EmailDeliveryError:
            return False

    def managed_checkout(user: dict, wid: int) -> dict:
        plan = managed_plan()
        if not stripe_configured():
            raise HTTPException(503, "Checkout isn't configured yet.")
        if not plan["available"]:
            raise HTTPException(400, "The managed plan price isn't set yet. Please book a setup call.")
        settings = inbox.settings(wid)
        if settings["billing_status"] in ("active", "past_due"):
            raise HTTPException(409, "This workspace already has a plan. Use Manage billing to change it.")
        if not checkout_limits.allow(f"user:{user['id']}"):
            raise HTTPException(429, "Too many checkout attempts. Please wait a few minutes.")
        metadata = {"kind": "managed", "workspace_id": str(wid)}
        items = [{"quantity": 1, "price_data": {
            "currency": PRICING["currency"].lower(), "unit_amount": int(round(plan["monthly_usd"] * 100)),
            "recurring": {"interval": "month"},
            "product_data": {"name": "Circuit11 AI managed assistant plan",
                             "description": f"Set up, tested and maintained. Includes {plan['monthly_credits']} "
                                            "customer messages a month."}}}]
        if plan["setup_fee_usd"] >= 0.5:
            items.append({"quantity": 1, "price_data": {
                "currency": PRICING["currency"].lower(), "unit_amount": int(round(plan["setup_fee_usd"] * 100)),
                "product_data": {"name": "Circuit11 AI one-time setup"}}})
        import stripe
        try:
            session = make_stripe_client().v1.checkout.sessions.create({
                "mode": "subscription", "customer_email": user["email"], "client_reference_id": f"workspace-{wid}",
                "line_items": items, "metadata": metadata, "subscription_data": {"metadata": metadata},
                "success_url": f"{public_url()}/console#/w/{wid}/billing?checkout=success",
                "cancel_url": f"{public_url()}/console#/w/{wid}/billing?checkout=cancelled",
                "managed_payments": {"enabled": False},   # a hand-built managed assistant isn't an automated product
            })
        except stripe.StripeError as exc:
            log_stripe_error("managed_checkout", exc)
            raise HTTPException(502, "Stripe couldn't start checkout. Please try again later.") from None
        if not getattr(session, "url", None):
            raise HTTPException(502, "Stripe returned an incomplete checkout session.")
        db.log_audit(user["id"], wid, "billing.managed_checkout_started", "workspace", str(wid))
        return {"checkout_url": session.url}

    from types import SimpleNamespace
    from web import console as console_routes
    console_routes.register(app, SimpleNamespace(
        db=db, inbox=inbox, evals=evals, notifier=notifier, pubs=pubs, require_user=require_user,
        ai_available=ai_available, run_internal=run_internal, start_evals=start_evals, eval_limits=eval_limits,
        mail_ready=mail_ready, stripe_configured=stripe_configured, make_stripe_client=make_stripe_client,
        public_url=public_url, managed_checkout=managed_checkout, send_invite=send_invite,
        verification_on=verification_on,
        vault=VaultAgents(db, inbox), run_agent=run_console_agent,
        operator_unlocked=lambda request: db.operator_unlocked(request.cookies.get(SESSION_COOKIE)),
    ))

    from web import api_v1
    api_v1.register(app, SimpleNamespace(
        db=db, inbox=inbox, require_user=require_user, make_llm=make_llm, ai_available=ai_available,
        user_daily_budget_usd=user_daily_budget_usd, request_reserve_usd=request_reserve_usd, alerts=alerts,
        operator_unlocked=lambda request: db.operator_unlocked(request.cookies.get(SESSION_COOKIE)),
    ))

    # The product used to live at ai.circuit11.com. Customers' websites still load the widget from there, and their visitors
    # still talk to the API there, so that host KEEPS SERVING the widget, the API, the hosted chat pages and /health.
    # Only the human-facing pages (home, app, console, legal, demos...) redirect to the new address, keeping path and query.
    legacy_hosts = {h.strip().lower() for h in os.environ.get("DESKFLYAI_LEGACY_HOSTS", "deskflyai.com,www.deskflyai.com").split(",") if h.strip()}
    legacy_page_prefixes = ("/app", "/console", "/demos", "/for/", "/privacy", "/terms", "/pay/", "/staff", "/sso", "/waitlist")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        path = request.url.path
        if (request.method in ("GET", "HEAD") and request.headers.get("host", "").split(":")[0].lower() in legacy_hosts
                and (path == "/" or path.startswith(legacy_page_prefixes)) and public_url()):
            target = public_url().rstrip("/") + path + (f"?{request.url.query}" if request.url.query else "")
            return RedirectResponse(target, status_code=301)
        if (request.url.path.startswith("/api/") and request.method in ("POST", "PUT", "PATCH", "DELETE")
                and request.url.path != "/api/stripe/webhook"
                and not request.url.path.startswith("/api/public/")
                and not request.url.path.startswith("/api/v1/")      # bearer-token API: never reads cookies
                and request.headers.get("x-deskflyai") != "1"):
            return JSONResponse({"error": "missing x-deskflyai header"}, status_code=403)
        started = time.monotonic()
        resp = await call_next(request)
        # Structured access log: no query strings (they can carry tokens), no bodies, no message content.
        access_log.info(json.dumps({"method": request.method, "path": request.url.path, "status": resp.status_code,
                                    "ms": int((time.monotonic() - started) * 1000)}))
        if secure_cookie:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        if "Content-Security-Policy" not in resp.headers:   # the /pay page sets its own (it embeds Stripe)
            resp.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
                "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
            )
        return resp

    def home_context() -> dict:
        prices = sorted(b["price_usd"] for b in catalog()["bases"])
        return {"site": public_url() or "", "contact": contact_email(), "from_price": prices[0],
                "to_price": prices[-1], "free_messages": FREE_MONTHLY_MESSAGES, "paid_messages": PAID_MONTHLY_MESSAGES,
                "bases": catalog()["bases"], "offer": next(b for b in catalog()["bases"] if b["id"] == "support"), "scenarios": [{"id": k, **v} for k, v in SCENARIOS.items() if v.get("listed")],
                "pricing": PRICING, "industries": INDUSTRIES, "trades": TRADES, "trial_days": TRIAL_DAYS,
                "terms": [term_charge(next(b for b in catalog()["bases"] if b["id"] == "support")["price_usd"], k) for k in TERMS]}

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        """Signed-in people get the app; everyone else (and search engines) get the public homepage."""
        if current_user(request):
            return templates.TemplateResponse(request, "index.html", {})
        return templates.TemplateResponse(request, "home.html", home_context())

    @app.get("/for/{slug}", response_class=HTMLResponse)
    def industry_page(request: Request, slug: str):
        page = INDUSTRIES.get(slug)
        if not page:
            raise HTTPException(404, "Not found")
        return templates.TemplateResponse(request, "industry.html", {**home_context(), "p": page, "slug": slug, "industries": INDUSTRIES})

    @app.get("/app", response_class=HTMLResponse)
    def app_page(request: Request):
        return templates.TemplateResponse(request, "index.html", {})

    @app.get("/console", response_class=HTMLResponse)
    def console_page(request: Request):
        return templates.TemplateResponse(request, "console.html", {})

    @app.get("/robots.txt")
    def robots(request: Request):
        base = site_base(request)
        return Response("User-agent: *\nAllow: /\nDisallow: /api/\nDisallow: /app\nDisallow: /console\n"
                        "Disallow: /chat/\nDisallow: /waitlist/\n"
                        f"Sitemap: {base}/sitemap.xml\n", media_type="text/plain")

    @app.get("/sitemap.xml")
    def sitemap(request: Request):
        base = site_base(request)
        paths = ["/", *[f"/for/{k}" for k in INDUSTRIES], "/demos", *[f"/demos/{k}" for k, v in SCENARIOS.items() if v.get("listed")], "/privacy", "/terms"]
        urls = "".join(f"<url><loc>{base}{p}</loc></url>" for p in paths)
        return Response('<?xml version="1.0" encoding="UTF-8"?>'
                        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>',
                        media_type="application/xml")

    def contact_email() -> str:
        """Where people can reach us: DESKFLYAI_CONTACT_EMAIL, else the address we send email from."""
        explicit = os.environ.get("DESKFLYAI_CONTACT_EMAIL", "").strip()
        if explicit:
            return explicit
        found_addr = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", os.environ.get("DESKFLYAI_FROM_EMAIL", ""))
        return found_addr.group(0) if found_addr else "hello@circuit11.com"

    @app.get("/privacy", response_class=HTMLResponse)
    def privacy(request: Request):
        return templates.TemplateResponse(request, "privacy.html", {"contact": contact_email()})

    @app.get("/waitlist/unsubscribe", response_class=HTMLResponse)
    def unsubscribe_waitlist(token: str = ""):
        if db.unsubscribe_waitlist(token):
            return HTMLResponse("<main><h1>You're unsubscribed</h1><p>You won't receive a waitlist launch notice for this connection.</p></main>")
        return HTMLResponse("<main><h1>Link not valid</h1><p>This unsubscribe link is no longer valid.</p></main>",
                            status_code=400)

    @app.get("/terms", response_class=HTMLResponse)
    def terms(request: Request):
        return templates.TemplateResponse(request, "terms.html", {"contact": contact_email()})

    @app.get("/demos", response_class=HTMLResponse)
    def demo_sites_index(request: Request):
        scenarios = [{"id": key, **value} for key, value in SCENARIOS.items() if value.get("listed")]
        return templates.TemplateResponse(request, "demo_index.html", {"scenarios": scenarios})

    @app.get("/demos/{scenario_id}", response_class=HTMLResponse)
    def demo_site(request: Request, scenario_id: str):
        scenario = SCENARIOS.get(scenario_id)
        if scenario is None:
            raise HTTPException(404, "That sample business doesn't exist.")
        return templates.TemplateResponse(request, "demo_business.html", {
            "scenario": {"id": scenario_id, **scenario},
        })

    @app.get("/health")
    def health():
        try:
            with db._conn() as c:
                c.execute("SELECT 1").fetchone()
        except Exception:
            return JSONResponse({"ok": False}, status_code=503)
        return {"ok": True}

    @app.get("/api/catalog")
    def get_catalog():
        return catalog()

    @app.get("/api/ai")
    def ai_status():
        return {"available": ai_available()}

    # ------------------------------------------------------------- accounts
    # ------------------------------------------------------------- staff sign-in through circuit11.com
    sso_secret = os.environ.get("DESKFLYAI_SSO_SECRET", "")
    sso_audience = os.environ.get("DESKFLYAI_SSO_AUDIENCE", "deskflyai")
    staff_email = normalize_email(os.environ.get("DESKFLYAI_OPERATOR_EMAIL", ""))
    staff_login_url = os.environ.get("DESKFLYAI_STAFF_LOGIN_URL", "https://circuit11.com/dashboard")
    if sso_secret and (len(sso_secret) < 32 or not staff_email):
        # A misconfigured optional feature must never take the whole site down: leave staff sign-in off and say why.
        logging.getLogger("deskflyai").error(
            "Staff sign-in through circuit11.com is OFF: DESKFLYAI_SSO_SECRET must be 32+ characters and "
            "DESKFLYAI_OPERATOR_EMAIL must be set. The site itself is running normally.")
        sso_secret = ""

    @app.get("/staff")
    def staff_entry():
        """The 'Staff sign-in' link: staff sign in on circuit11.com, then come back through /sso."""
        return RedirectResponse(staff_login_url, status_code=303)

    @app.get("/sso")
    def staff_sso(request: Request, token: str = ""):
        ip = client_ip(request)
        if login_limits.blocked(ip):
            raise HTTPException(429, "Too many tries. Please wait 15 minutes and try again.")
        claims = sso_check(token, sso_secret, sso_audience, staff_email) if sso_secret else None
        if claims is None or not db.use_sso_token(str(claims["jti"]), float(claims["exp"])):
            login_limits.allow(ip)
            return RedirectResponse("/staff", status_code=303)
        value, ttl = db.staff_session(claims["sub"], float(claims["sx"]))
        resp = RedirectResponse("/app", status_code=303)
        resp.set_cookie(SESSION_COOKIE, value, httponly=True, samesite="lax", secure=secure_cookie, max_age=ttl, path="/")
        return resp

    verify_limits = RateLimiter(per_window=5, window_s=3600, per_day=20)   # confirmation emails per account

    def send_verification(request: Request, user_id: int) -> bool:
        """Email the confirmation link. Never raises, so a mail problem can't break signup (they can ask again)."""
        found_verification = db.create_email_verification(user_id)
        if not found_verification:
            return False
        email, token = found_verification
        link = f"{site_base(request)}/app#/verify/{token}"
        try:
            send_mail(email, "Confirm your email for Circuit11 AI",
                      f"Welcome to Circuit11 AI! Please confirm that {email} is your email address.\n\n"
                      f"Open this link (it works for 24 hours, once):\n{link}\n\n"
                      "If you didn't create a Circuit11 AI account, you can ignore this email.")
        except EmailDeliveryError:
            logging.getLogger("deskflyai").warning("A confirmation email couldn't be sent.")
            return False
        return True

    @app.post("/api/auth/signup")
    def signup(request: Request, body: AuthIn):
        if not signup_limits.allow(client_ip(request)):
            raise HTTPException(429, "Too many sign-ups from here. Please try again later.")
        try:
            user_id = db.create_user(body.email, body.password)
        except AccountError as exc:
            raise HTTPException(400, str(exc)) from None
        if verification_on():
            send_verification(request, user_id)
        return with_session({"user": db.get_user(user_id)}, db.create_session(user_id), 201)

    @app.post("/api/auth/login")
    def login(request: Request, body: AuthIn):
        ip = client_ip(request)
        if login_limits.blocked(ip):
            raise HTTPException(429, "Too many tries. Please wait 15 minutes and try again.")
        if sso_secret and normalize_email(body.email) == staff_email:
            raise HTTPException(403, "Staff sign in through circuit11.com. Use the Staff sign-in link.")
        user_id = db.authenticate(body.email, body.password)
        if user_id is None:
            login_limits.allow(ip)  # count the failure
            raise HTTPException(401, "That email and password don't match. Please try again.")
        return with_session({"user": db.get_user(user_id)}, db.create_session(user_id))

    forgot_limits = RateLimiter(per_window=5, window_s=3600, per_day=20)   # reset requests per IP and per email

    @app.post("/api/auth/forgot")
    def forgot_password(request: Request, body: ForgotIn):
        """Always the same answer, so this can't be used to find out who has an account."""
        if not mail_ready():
            raise HTTPException(503, "Password reset isn't available right now. Please contact support.")
        if not (forgot_limits.allow(client_ip(request)) and forgot_limits.allow("email:" + body.email.strip().lower())):
            raise HTTPException(429, "Too many reset requests. Please wait an hour and try again.")
        found_reset = db.create_password_reset(body.email)
        if found_reset:
            email, token = found_reset
            link = f"{site_base(request)}/app#/reset/{token}"
            try:
                send_mail(email, "Reset your Circuit11 AI password",
                          f"Someone (hopefully you) asked to reset the password for {email}.\n\n"
                          f"Choose a new password here (the link works for 30 minutes, once):\n{link}\n\n"
                          "If you didn't ask for this, you can ignore this email. Your password won't change.")
            except EmailDeliveryError:
                raise HTTPException(502, "We couldn't send the email. Please try again in a few minutes.") from None
        return {"ok": True, "message": "If that email has an account, we've sent a reset link. Check your inbox."}

    @app.post("/api/auth/reset")
    def reset_password(request: Request, body: ResetIn):
        ip = client_ip(request)
        if login_limits.blocked(ip):
            raise HTTPException(429, "Too many tries. Please wait 15 minutes and try again.")
        try:
            user_id = db.reset_password(body.token, body.password)
        except AccountError as exc:
            login_limits.allow(ip)
            raise HTTPException(400, str(exc)) from None
        return with_session({"user": db.get_user(user_id)}, db.create_session(user_id))

    @app.get("/api/auth/verify")
    def verify_status(request: Request):
        """Does the shelf need to nag? `enabled` is false when confirmation is switched off on this server."""
        user = require_user(request)
        on = verification_on()
        return {"enabled": on, "verified": (not on) or db.is_email_verified(user["id"]), "email": user["email"]}

    @app.post("/api/auth/verify")
    def confirm_email(request: Request, body: VerifyIn):
        ip = client_ip(request)
        if login_limits.blocked(ip):
            raise HTTPException(429, "Too many tries. Please wait 15 minutes and try again.")
        try:
            db.verify_email(body.token)
        except AccountError as exc:
            login_limits.allow(ip)
            raise HTTPException(400, str(exc)) from None
        return {"ok": True, "message": "Thanks, your email is confirmed."}

    @app.post("/api/auth/verify/resend")
    def resend_verification(request: Request):
        user = require_user(request)
        if not verification_on():
            raise HTTPException(503, "Email confirmation isn't available right now.")
        if db.is_email_verified(user["id"]):
            return {"ok": True, "verified": True, "message": "Your email is already confirmed."}
        if not verify_limits.allow(f"user:{user['id']}"):
            raise HTTPException(429, "Too many requests. Please wait an hour and try again.")
        if not send_verification(request, user["id"]):
            raise HTTPException(502, "We couldn't send the email. Please try again in a few minutes.")
        return {"ok": True, "verified": False, "message": f"We sent a new link to {user['email']}."}

    @app.post("/api/auth/logout")
    def logout(request: Request):
        db.end_session(request.cookies.get(SESSION_COOKIE))
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(SESSION_COOKIE, path="/")
        return resp

    @app.delete("/api/account")
    def delete_account(request: Request, body: DeleteAccountIn):
        """Delete everything. Paid subscriptions are canceled first, so nobody is billed for a deleted account."""
        user = require_user(request)
        ip = client_ip(request)
        if login_limits.blocked(ip):
            raise HTTPException(429, "Too many tries. Please wait 15 minutes and try again.")
        if db.authenticate(user["email"], body.password) != user["id"]:
            login_limits.allow(ip)
            raise HTTPException(400, "That password isn't right, so nothing was deleted.")
        billing = db.open_billing(user["id"])
        if billing["subscriptions"] or billing["checkouts"]:
            import stripe
            client = make_stripe_client()
            for sub_id in billing["subscriptions"]:
                try:
                    client.v1.subscriptions.cancel(sub_id)
                except stripe.InvalidRequestError:
                    pass   # already canceled or gone on Stripe's side
                except stripe.StripeError:
                    raise HTTPException(502, "We couldn't cancel your subscription with Stripe, so nothing was "
                                             "deleted. Please try again in a few minutes.") from None
            for session_id in billing["checkouts"]:
                try:
                    client.v1.checkout.sessions.expire(session_id)
                except stripe.StripeError:
                    pass   # an unfinished checkout that can't be closed will simply expire
        db.delete_user(user["id"])
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(SESSION_COOKIE, path="/")
        return resp

    @app.get("/api/me")
    def me(request: Request):
        return {"user": require_user(request)}

    # ------------------------------------------------------------- operator authenticator
    # Only the platform operator has anything to unlock, so everyone else sees a plain 404.
    def operator_user(request: Request) -> dict:
        user = require_user(request)
        if not db.is_operator(user["id"]):
            raise HTTPException(404, "Not found.")
        return user

    def mfa_attempt(request: Request, action):
        """Run an enroll/unlock step behind the same per-IP guess limit the login uses."""
        ip = client_ip(request)
        if login_limits.blocked(ip):
            raise HTTPException(429, "Too many tries. Please wait 15 minutes and try again.")
        try:
            return action()
        except AccountError as exc:
            login_limits.allow(ip)      # count the failure
            raise HTTPException(400, str(exc)) from None

    @app.get("/api/auth/mfa")
    def mfa_status(request: Request):
        user = operator_user(request)
        return {**db.mfa_status(user["id"]), "required": db.mfa_required(),
                "unlocked": db.operator_unlocked(request.cookies.get(SESSION_COOKIE))}

    @app.post("/api/auth/mfa/begin")
    def mfa_begin(request: Request, body: MfaBeginIn):
        """Step 1 of setup. Re-checks the password, so a stolen session alone can't enroll the thief's phone."""
        user = operator_user(request)
        def action():
            if db.authenticate(user["email"], body.password) != user["id"]:
                raise AccountError("That password isn't right.")
            return db.mfa_begin(user["id"], user["email"])
        return mfa_attempt(request, action)

    @app.post("/api/auth/mfa/confirm")
    def mfa_confirm(request: Request, body: MfaCodeIn):
        """Step 2 of setup: the first code from the app. Returns the recovery codes, which are shown once."""
        user = operator_user(request)
        codes = mfa_attempt(request, lambda: db.mfa_confirm(user["id"], request.cookies.get(SESSION_COOKIE), body.code))
        return {"recovery_codes": codes, "unlocked": True}

    @app.post("/api/auth/mfa/verify")
    def mfa_verify(request: Request, body: MfaCodeIn):
        user = operator_user(request)
        mfa_attempt(request, lambda: db.mfa_verify(user["id"], request.cookies.get(SESSION_COOKIE), body.code))
        return {"unlocked": True}

    @app.get("/api/workspaces")
    def list_workspaces(request: Request):
        return {"workspaces": db.list_workspaces(require_user(request)["id"])}

    @app.get("/api/workspaces/{workspace_id}/members")
    def list_workspace_members(request: Request, workspace_id: int):
        members = db.list_members(require_user(request)["id"], workspace_id)
        if members is None:
            raise HTTPException(404, "That workspace isn't available.")
        return {"members": members}

    @app.post("/api/workspaces/{workspace_id}/members", status_code=201)
    def add_workspace_member(request: Request, workspace_id: int, body: MembershipIn):
        if body.role == "operator" and not db.operator_unlocked(request.cookies.get(SESSION_COOKIE)):
            raise HTTPException(403, MFA_REQUIRED_MESSAGE)     # handing out operator access is an operator power
        try:
            added = db.add_member(require_user(request)["id"], workspace_id, body.email, body.role,
                                  require_verified=verification_on())
        except AccountError as exc:
            raise HTTPException(400, str(exc)) from None
        if not added:
            raise HTTPException(404, "That workspace isn't available.")
        return {"added": True}

    # ------------------------------------------------------------- the shelf
    def found(item: dict | None) -> dict:
        if item is None:
            raise HTTPException(404, "That assistant isn't on your shelf.")
        return item

    def code_limit_message(key: str) -> str:
        wait = go_live_limits.retry_after(key)
        minutes = max(1, math.ceil(wait / 60))
        when = f"about {minutes} minute{'s' if minutes != 1 else ''}" if wait < 3600 else "tomorrow"
        return (f"You've requested several codes recently. Please use the newest code in your email, "
                f"or try again in {when}.")

    def managed_item(user: dict, aid: str) -> dict:
        """Owner/operator only: reviewers can read an assistant but can't publish, bill, or unpublish it."""
        item = found(db.get_assistant(user["id"], aid))
        if not db.can_manage_assistant(user["id"], aid):
            raise HTTPException(403, "Only the workspace owner can do that.")
        return item

    def go_live_gate(item: dict) -> None:
        """Managed workspaces go live only after the onboarding checklist, including the client owner's OK."""
        wid = item.get("workspace_id")
        settings = inbox.settings(wid) if wid else None
        if settings and settings["managed_by_operator"]:
            checklist = evals.checklist(wid, item["id"], db.owner_ids(wid))
            if checklist and not checklist["ready"]:
                missing = [i["label"] for i in checklist["items"] if not i["done"]]
                raise HTTPException(400, "Finish the go-live checklist in the Team console first: " + "; ".join(missing))

    @app.get("/api/assistants")
    def list_assistants(request: Request):
        user = require_user(request)
        websites = pubs.summary_for_user(user["id"])
        return {"assistants": [{**item, "website": websites.get(item["id"])} for item in db.list_assistants(user["id"])]}

    @app.post("/api/assistants", status_code=201)
    def create_assistant(request: Request, body: AssistantIn):
        user = require_user(request)
        try:
            return db.create_assistant(user["id"], body.build_dict())
        except AccountError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.post("/api/assistants/receptionist", status_code=201)
    def create_receptionist(request: Request, body: TradeSetupIn):
        """The one offer: a home-services after-hours receptionist built from a plain-language form."""
        user = require_user(request)
        data = body.model_dump()
        if data["trade"] not in TRADES:
            data["trade"] = "Other home service"
        try:
            return db.create_assistant(user["id"], trade_build(**{**data, "business": data["business"], }))
        except AccountError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.post("/api/assistants/sample", status_code=201)
    def create_sample_receptionist(request: Request):
        """One click: a ready-made sample home-services receptionist, for testing and demos."""
        user = require_user(request)
        try:
            return db.create_assistant(user["id"], trade_build(**SAMPLE))
        except AccountError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.post("/api/assistants/from-demo", status_code=201)
    def create_from_demo(request: Request, body: FromDemoIn):
        """"Build one like this": copy a demo's setup (not its made-up info) onto the owner's shelf."""
        user = require_user(request)
        starter = starter_from_scenario(body.scenario)
        if starter is None:
            raise HTTPException(404, "That sample business doesn't exist.")
        build, hints = starter
        try:
            item = db.create_assistant(user["id"], build)
        except AccountError as exc:
            raise HTTPException(400, str(exc)) from None
        return {**item, "info_hints": hints, "from_demo": SCENARIOS[body.scenario]["business"]}

    @app.get("/api/assistants/{aid}")
    def get_assistant(request: Request, aid: str):
        return found(db.get_assistant(require_user(request)["id"], aid))

    @app.put("/api/assistants/{aid}")
    def update_assistant(request: Request, aid: str, body: AssistantIn):
        user = require_user(request)
        try:
            return found(db.update_assistant(user["id"], aid, body.build_dict(), body.active))
        except AccountError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.post("/api/assistants/{aid}/duplicate", status_code=201)
    def duplicate_assistant(request: Request, aid: str):
        user = require_user(request)
        try:
            return found(db.duplicate_assistant(user["id"], aid))
        except AccountError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.delete("/api/assistants/{aid}")
    def delete_assistant(request: Request, aid: str):
        try:
            deleted = db.delete_assistant(require_user(request)["id"], aid)
        except AccountError as exc:
            raise HTTPException(400, str(exc)) from None
        if not deleted:
            raise HTTPException(404, "That assistant isn't on your shelf.")
        return {"ok": True}

    @app.get("/api/assistants/{assistant_id}/payment")
    def assistant_payment(request: Request, assistant_id: str):
        """Whether this assistant is paid for, how, and whether either way of paying is still open."""
        user = require_user(request)
        if not db.owns_assistant(user["id"], assistant_id):
            raise HTTPException(404, "That assistant isn't on your shelf.")
        return db.payment_state(user["id"], assistant_id)

    @app.post("/api/checkout")
    def create_checkout(request: Request, body: CheckoutIn):
        """Create a subscription checkout for the signed-in user's saved assistant."""
        user = require_user(request)
        if not checkout_limits.allow(f"user:{user['id']}"):
            raise HTTPException(429, "Too many checkout attempts. Please wait a few minutes.")
        if not stripe_configured():
            raise HTTPException(503, "Checkout isn't configured yet.")
        assistant = found(db.get_assistant(user["id"], body.assistant_id))
        if not db.owns_assistant(user["id"], body.assistant_id):
            raise HTTPException(404, "That assistant isn't on your shelf.")
        flags = db.payment_state(user["id"], body.assistant_id)
        if assistant["active"] or not flags["can_pay_web"]:
            raise HTTPException(409, "This assistant is already paid for"
                                + (" through a payment link." if flags["paid_link"] else "."))
        build = Build(**assistant["build"])
        problems = launch_problems(assistant["build"])
        if problems:
            raise HTTPException(400, "Finish setting up this assistant before checkout: " + " ".join(problems))
        charge = term_charge(quote(build)["total_usd"], body.term)
        amount_cents = charge["total_usd"] * 100
        billing = db.billing_for(user["id"], body.assistant_id)
        if billing and billing["status"] == "checkout_pending" and billing["checkout_url"] \
                and billing["checkout_expires_at"] and billing["checkout_expires_at"] > time.time() \
                and billing["amount_cents"] == amount_cents:   # a different term has a different amount: start a new one
            return {"checkout_url": billing["checkout_url"]}
        if amount_cents < 50:
            raise HTTPException(400, "Choose a paid assistant setup before starting checkout.")
        public = public_url()
        if not public:
            raise HTTPException(503, "The site owner needs to configure the public website URL.")
        name = build.name.strip() or "AI assistant"
        base = next((item for item in catalog()["bases"] if item["id"] == build.base), None)
        metadata = {"assistant_id": body.assistant_id, "user_id": str(user["id"])}
        import stripe
        try:
            session = make_stripe_client().v1.checkout.sessions.create({
                "mode": "subscription",
                "customer_email": user["email"],
                "client_reference_id": body.assistant_id,
                "line_items": [{
                    "quantity": 1,
                    "price_data": {
                        "currency": PRICING["currency"].lower(),
                        "unit_amount": amount_cents,
                        "recurring": charge["recurring"],
                        "product_data": {
                            "name": f"Circuit11 AI: {name} ({charge['label']})",
                            "description": base["tagline"] if base else "Custom AI assistant",
                            **agent_checkout_extras()[0],
                        },
                    },
                }],
                "metadata": metadata,
                "subscription_data": {"metadata": metadata, **trial_terms(billing)},
                "payment_method_collection": "always",
                **checkout_session_urls(public),
                **agent_checkout_extras()[1],
            })
        except stripe.StripeError as exc:
            log_stripe_error("assistant_checkout", exc)
            raise HTTPException(502, "Stripe couldn't start checkout. Please try again later.") from None
        session_id = getattr(session, "id", None)
        checkout_url = getattr(session, "url", None) or (f"/pay/{body.assistant_id}" if publishable_key() else None)
        expires_at = getattr(session, "expires_at", None) or (time.time() + 3600)
        if not session_id or not checkout_url:
            raise HTTPException(502, "Stripe returned an incomplete checkout session.")
        db.save_checkout(user["id"], body.assistant_id, session_id, checkout_url, float(expires_at), amount_cents)
        return {"checkout_url": checkout_url}

    @app.post("/api/waitlist", status_code=201)
    def join_waitlist(request: Request, body: WaitlistIn):
        if not waitlist_limits.allow(client_ip(request)):
            raise HTTPException(429, "Too many waitlist requests. Please try again later.")
        user = current_user(request)
        linked_user_id = (
            user["id"] if user and body.email.strip().lower() == user["email"].lower() else None
        )
        try:
            db.request_waitlist(body.email, linked_user_id, body.integration_id)
        except AccountError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"requested": True}

    @app.post("/api/assistants/{aid}/go-live")
    def begin_go_live(request: Request, aid: str):
        user = require_user(request)
        if not billing_configured():
            raise HTTPException(503, "Go-live isn't configured yet. Ask the site owner to finish Stripe and email setup.")
        if go_live_limits.blocked(f"user:{user['id']}"):
            raise HTTPException(429, code_limit_message(f"user:{user['id']}"))
        assistant = managed_item(user, aid)
        if assistant["active"]:
            raise HTTPException(409, "This assistant is already live.")
        build = Build(**assistant["build"])
        problems = validate(build)
        if problems:
            raise HTTPException(400, "Finish setting up this assistant before going live: " + "; ".join(problems))
        code = f"{secrets.randbelow(10**6):06d}"   # short on purpose: 5 tries, 10 minutes, then it is gone
        if not db.issue_go_live_code(user["id"], aid, code):
            raise HTTPException(404, "That assistant isn't on your shelf.")
        try:
            send_code(user["email"], assistant["build"]["name"], code)
        except EmailDeliveryError as exc:
            raise HTTPException(502, str(exc)) from None
        go_live_limits.allow(f"user:{user['id']}")
        return {"sent": True, "expires_in": 600}

    @app.post("/api/assistants/{aid}/go-live/verify")
    def verify_go_live(request: Request, aid: str, body: GoLiveCodeIn):
        user = require_user(request)
        if not billing_configured():
            raise HTTPException(503, "Go-live isn't configured yet. Ask the site owner to finish Stripe and email setup.")
        if not go_live_verify_limits.allow(f"user:{user['id']}"):
            raise HTTPException(429, "Too many code attempts. Please wait a few minutes.")
        assistant = managed_item(user, aid)
        if assistant["active"]:
            raise HTTPException(409, "This assistant is already live.")
        if not db.verify_go_live_code(user["id"], aid, body.code.strip()):
            raise HTTPException(400, "That code is invalid or expired. Request a new one and try again.")

        build = Build(**assistant["build"])
        price = quote(build)
        charge = term_charge(price["total_usd"], body.term)
        amount_cents = charge["total_usd"] * 100
        billing = db.billing_for(user["id"], aid)
        if billing and billing["status"] == "checkout_pending" and billing["checkout_url"] \
                and billing["checkout_expires_at"] and billing["checkout_expires_at"] > time.time() \
                and billing["amount_cents"] == amount_cents:
            return {"checkout_url": billing["checkout_url"]}
        if amount_cents < 50:
            raise HTTPException(400, "Choose a paid assistant setup before starting checkout.")
        public = public_url()
        if not public:
            raise HTTPException(503, "The site owner needs to configure the public website URL.")
        name = build.name.strip() or "AI assistant"
        base = next((item for item in catalog()["bases"] if item["id"] == build.base), None)
        metadata = {"assistant_id": aid, "user_id": str(user["id"])}
        idempotency_key = f"assistant-{aid}-{hashlib.sha256(body.code.strip().encode()).hexdigest()}"
        import stripe
        try:
            client = make_stripe_client()
            session = client.v1.checkout.sessions.create({
                "mode": "subscription",
                "customer_email": user["email"],
                "client_reference_id": aid,
                "line_items": [{
                    "quantity": 1,
                    "price_data": {
                        "currency": PRICING["currency"].lower(),
                        "unit_amount": amount_cents,
                        "recurring": charge["recurring"],
                        "product_data": {
                            "name": f"Circuit11 AI: {name} ({charge['label']})",
                            "description": base["tagline"] if base else "Custom AI assistant",
                            **agent_checkout_extras()[0],
                        },
                    },
                }],
                "metadata": metadata,
                "subscription_data": {"metadata": metadata, **trial_terms(billing)},
                "payment_method_collection": "always",
                **checkout_session_urls(public),
                **agent_checkout_extras()[1],
            }, {"idempotency_key": idempotency_key + "-" + body.term})
        except stripe.StripeError as exc:
            log_stripe_error("go_live_checkout", exc)
            raise HTTPException(502, "Stripe couldn't start checkout. Please try again later.") from None
        session_id = getattr(session, "id", None)
        checkout_url = getattr(session, "url", None) or (f"/pay/{aid}" if publishable_key() else None)
        expires_at = getattr(session, "expires_at", None) or (time.time() + 3600)
        if not session_id or not checkout_url:
            raise HTTPException(502, "Stripe returned an incomplete checkout session.")
        db.save_checkout(user["id"], aid, session_id, checkout_url, float(expires_at), amount_cents)
        return {"checkout_url": checkout_url}

    PAY_CSP = ("default-src 'self'; script-src 'self' https://js.stripe.com; "
               "style-src 'self' 'unsafe-inline'; img-src 'self' data: https://*.stripe.com; "
               "connect-src 'self' https://api.stripe.com https://checkout.stripe.com https://merchant-ui-api.stripe.com; "
               "frame-src https://js.stripe.com https://checkout.stripe.com https://hooks.stripe.com; "
               "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")

    @app.get("/pay/{aid}", response_class=HTMLResponse)
    def pay_page(request: Request, aid: str):
        """Our own checkout page. Stripe's payment form is embedded in it; card details never touch this server."""
        user = current_user(request)
        if user is None:
            return Response(status_code=303, headers={"Location": "/app#/login"})
        item = db.get_assistant(user["id"], aid)
        billing = db.billing_for(user["id"], aid) if item else None
        ready = bool(item and publishable_key() and billing and billing["status"] == "checkout_pending"
                     and billing["checkout_expires_at"] and billing["checkout_expires_at"] > time.time())
        build = Build(**item["build"]) if item else None
        base = next((b for b in catalog()["bases"] if build and b["id"] == build.base), None)
        resp = templates.TemplateResponse(request, "pay.html", {
            "ready": ready, "aid": aid, "key": publishable_key(),
            "name": (build.name.strip() if build else "") or "Your assistant",
            "tagline": base["tagline"] if base else "",
            "amount": f"{(billing['amount_cents'] or 0) / 100:,.0f}" if billing else "",
            "email": user["email"],
            "lines": [line for line in quote(build).get("lines", [])] if build else [],
        }, status_code=200 if ready else 410)
        resp.headers["Content-Security-Policy"] = PAY_CSP
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.post("/api/assistants/{aid}/checkout-secret")
    def checkout_secret(request: Request, aid: str):
        user = require_user(request)
        managed_item(user, aid)
        if not publishable_key():
            raise HTTPException(503, "Embedded checkout isn't configured.")
        if not secret_limits.allow(f"user:{user['id']}"):
            raise HTTPException(429, "Too many attempts. Please wait a few minutes.")
        billing = db.billing_for(user["id"], aid)
        if not billing or billing["status"] != "checkout_pending" or not billing["checkout_session_id"] \
                or not billing["checkout_expires_at"] or billing["checkout_expires_at"] <= time.time():
            raise HTTPException(409, "This checkout has expired. Go back to your shelf and start again.")
        import stripe
        try:
            session = make_stripe_client().v1.checkout.sessions.retrieve(billing["checkout_session_id"])
        except stripe.StripeError as exc:
            log_stripe_error("checkout_secret", exc)
            raise HTTPException(502, "Stripe couldn't load the payment form. Please try again.") from None
        secret = getattr(session, "client_secret", None)
        if getattr(session, "status", None) != "open" or not secret:
            raise HTTPException(409, "This checkout is no longer open. Go back to your shelf and start again.")
        return {"client_secret": secret}

    @app.get("/api/assistants/{aid}/billing-details")
    def billing_details(request: Request, aid: str):
        """What the billing panel shows: plan, next charge, card on file, recent invoices. Best effort from Stripe."""
        user = require_user(request)
        item = managed_item(user, aid)
        billing = db.billing_for(user["id"], aid) or {}
        out = {"name": item["build"].get("name") or "Assistant", "status": billing.get("status") or "inactive",
               "amount_cents": billing.get("amount_cents"), "paid_via": billing.get("paid_via"),
               "next_charge": None, "cancel_at_period_end": False, "card": None, "invoices": [],
               "can_manage": bool(billing.get("stripe_customer_id")), "stripe_ok": True}
        if not (stripe_configured() and billing.get("stripe_subscription_id")):
            out["stripe_ok"] = bool(not billing.get("stripe_subscription_id"))
            return out

        def field(obj, key, default=None):
            if isinstance(obj, dict):
                return obj.get(key, default)
            return getattr(obj, key, default)

        client = make_stripe_client()
        try:
            sub = client.v1.subscriptions.retrieve(
                billing["stripe_subscription_id"], {"expand": ["default_payment_method"]})
            end = field(sub, "current_period_end")
            if end is None:
                items = field(field(sub, "items"), "data") or []
                end = field(items[0], "current_period_end") if items else None
            out["next_charge"] = end
            out["cancel_at_period_end"] = bool(field(sub, "cancel_at_period_end"))
            card = field(field(sub, "default_payment_method"), "card")
            if card:
                out["card"] = {"brand": field(card, "brand"), "last4": field(card, "last4"),
                               "exp_month": field(card, "exp_month"), "exp_year": field(card, "exp_year")}
            listed = client.v1.invoices.list({"subscription": billing["stripe_subscription_id"], "limit": 6})
            out["invoices"] = [
                {"date": field(inv, "created"), "amount_cents": field(inv, "amount_paid") or field(inv, "total"),
                 "status": field(inv, "status"), "url": field(inv, "hosted_invoice_url")}
                for inv in (field(listed, "data") or [])]
        except Exception as exc:    # the panel still opens with what we know; Stripe's own page is one click away
            log_stripe_error("billing_details", exc)
            out["stripe_ok"] = False
        return out

    @app.post("/api/assistants/{aid}/billing-portal")
    def billing_portal(request: Request, aid: str):
        user = require_user(request)
        if not stripe_configured():
            raise HTTPException(503, "Stripe billing isn't configured yet.")
        managed_item(user, aid)
        billing = db.billing_for(user["id"], aid)
        if not billing or not billing["stripe_customer_id"]:
            raise HTTPException(400, "There isn't a Stripe subscription to manage yet.")
        import stripe
        try:
            session = make_stripe_client().v1.billing_portal.sessions.create({
                "customer": billing["stripe_customer_id"],
                "return_url": f"{public_url()}/app#/shelf",
            })
        except stripe.StripeError:
            raise HTTPException(502, "Stripe couldn't open billing management. Please try again later.") from None
        return {"url": session.url}

    @app.post("/api/stripe/webhook")
    async def stripe_webhook(request: Request):
        """Stripe is the source of truth for access. Signature verified; each event id processed once."""
        secret = os.environ.get("STRIPE_WEBHOOK_SECRET")
        if not secret:
            raise HTTPException(503, "Stripe webhook isn't configured.")
        import stripe
        try:
            event = stripe.Webhook.construct_event(
                await request.body(), request.headers.get("stripe-signature", ""), secret)
        except (ValueError, stripe.SignatureVerificationError):
            raise HTTPException(400, "Invalid Stripe webhook signature.") from None

        def field(value, key, default=None):
            if value is None:
                return default
            return value.get(key, default) if isinstance(value, dict) else getattr(value, key, default)

        def object_id(value):
            return value if isinstance(value, str) else field(value, "id")

        event_id = field(event, "id")
        event_type = field(event, "type", "")
        if event_id and inbox.stripe_event_seen(event_id):
            return {"received": True, "duplicate": True}
        event_created = int(field(event, "created", 0) or 0)
        data = field(field(event, "data", {}), "object", {})
        plan = managed_plan()

        def managed_workspace(metadata) -> int | None:
            if field(metadata, "kind") != "managed":
                return None
            try:
                wid = int(field(metadata, "workspace_id"))
            except (TypeError, ValueError):
                return None
            return wid if inbox.settings(wid) else None

        def invoice_subscription(invoice):
            """Older API versions put the subscription on the invoice; newer ones under parent."""
            details = field(field(invoice, "parent"), "subscription_details") or field(invoice, "subscription_details")
            sub = object_id(field(invoice, "subscription")) or object_id(field(details, "subscription"))
            return sub, (field(details, "metadata") or {})

        def cancel_and_refund(subscription_id, customer_id) -> str:
            """A second payment for something already paid for: stop it renewing and give the money back.
            Returns plain words for the alert. Never raises: money handling must not fail the webhook."""
            done = []
            try:
                client = make_stripe_client()
            except Exception:   # Stripe isn't configured here; the owner has to do it by hand
                return "Stripe isn't available from here, so cancel and refund it by hand in the Stripe dashboard."
            try:
                client.v1.subscriptions.cancel(subscription_id)
                done.append("subscription cancelled")
            except Exception as exc:
                done.append(f"could NOT cancel the subscription ({type(exc).__name__})")
            try:
                charges = client.v1.charges.list({"customer": customer_id, "limit": 1}) if customer_id else None
                latest = (getattr(charges, "data", None) or [None])[0] if charges else None
                if latest is None:
                    done.append("found no charge to refund")
                else:
                    client.v1.refunds.create({"charge": getattr(latest, "id", None) or latest["id"]})
                    done.append("payment refunded")
            except Exception as exc:
                done.append(f"could NOT refund it ({type(exc).__name__})")
            return "; ".join(done) + "."

        def paid_assistant(aid, user_id, customer_id, subscription_id, via, amount_cents):
            """Mark it paid (once). A second payment for the same assistant is cancelled and refunded."""
            result = db.claim_payment(aid, user_id, customer_id, subscription_id, event_created, via, amount_cents)
            if result["outcome"] == "duplicate":
                what = cancel_and_refund(subscription_id, customer_id)
                alerts.notify(f"duplicate:{subscription_id}", "A second payment was blocked",
                              f"Assistant {aid} was already paid for, and a second payment arrived ({via}). {what}\n"
                              f"Subscription: {subscription_id}\nCustomer: {customer_id}")
            elif result["outcome"] == "activated" and result.get("expire_checkout"):
                try:   # the other way of paying must not stay open once this one went through
                    make_stripe_client().v1.checkout.sessions.expire(result["expire_checkout"])
                except Exception:
                    pass   # it expires by itself, and the duplicate guard covers it if it is completed
            return result["outcome"]

        def payment_link_session(session):
            """A purchase made through one of the Stripe payment links. Agent plans switch the assistant on."""
            metadata = field(session, "metadata", {}) or {}
            slug = str(field(metadata, "slug", "") or "")
            session_id = object_id(session)
            details = field(session, "customer_details")
            email = str(field(details, "email") or field(session, "customer_email") or "").strip().lower()
            customer, subscription = object_id(field(session, "customer")), object_id(field(session, "subscription"))
            amount = int(field(session, "amount_total", 0) or 0)
            known = db.link_payment(session_id)
            if known and known["outcome"] in ("activated", "duplicate", "other"):
                return
            if not slug.startswith("agent-"):
                db.record_link_payment(session_id, slug, email, customer, subscription, None, amount, "other",
                                       "Not a self-serve agent plan, so nothing is switched on automatically.")
                if slug == "managed-agent":
                    alerts.notify(f"managed:{session_id}", "New custom agent purchase",
                                  f"{email or 'Someone'} bought the managed custom agent plan. Reach out within 24 hours.")
                return
            if field(session, "payment_status") != "paid" or not subscription:
                db.record_link_payment(session_id, slug, email, customer, subscription, None, amount, "waiting",
                                       "Not paid yet.")
                return
            base = slug[len("agent-"):]
            match = db.match_link_payment(email, base, field(session, "client_reference_id"))
            if isinstance(match, str):
                db.record_link_payment(session_id, slug, email, customer, subscription, None, amount, "unmatched", match)
                alerts.notify(f"unmatched:{session_id}", "A payment link purchase needs matching",
                              f"{email or 'A buyer'} paid for '{slug}' but {match}, so nothing was switched on. "
                              f"Stripe session {session_id}, subscription {subscription}. Switch the assistant on "
                              "by hand, or refund them.")
                return
            aid, user_id = match
            outcome = paid_assistant(aid, user_id, customer, subscription, "link", amount)
            db.record_link_payment(session_id, slug, email, customer, subscription, aid, amount,
                                   "duplicate" if outcome == "duplicate" else "activated",
                                   "Already paid for; this payment was cancelled and refunded." if outcome == "duplicate" else "")
            wid = db.workspace_id_for_assistant(user_id, aid)
            if outcome == "activated" and wid is not None:
                notifier.owner_notice(wid, "Your Circuit11 AI assistant is active",
                                      "We received your payment and switched your assistant on. You can put it on your "
                                      f"website from your shelf: {public_url() or ''}/app#/shelf",
                                      f"link-active:{session_id}")

        if event_type in ("checkout.session.completed", "checkout.session.async_payment_succeeded",
                          "checkout.session.async_payment_failed"):
            if field(data, "mode") != "subscription" and not field(data, "payment_link"):
                inbox.record_stripe_event(event_id, event_type)
                return {"received": True}
            if field(data, "payment_link"):
                if event_type != "checkout.session.async_payment_failed":
                    payment_link_session(data)
                inbox.record_stripe_event(event_id, event_type)
                return {"received": True}
            metadata = field(data, "metadata", {}) or {}
            subscription_id = object_id(field(data, "subscription"))
            if event_type == "checkout.session.async_payment_succeeded" \
                    or field(data, "payment_status") in ("paid", "no_payment_required"):   # no_payment_required: a free trial started
                status = "active"
            elif event_type == "checkout.session.async_payment_failed":
                status = "unpaid"
            else:
                status = "incomplete"
            wid = managed_workspace(metadata)
            if wid is not None:
                inbox.apply_workspace_subscription(wid, object_id(field(data, "customer")), subscription_id,
                                                   status, event_created)
            else:
                aid, uid = field(metadata, "assistant_id"), field(metadata, "user_id")
                try:
                    user_id = int(uid)
                except (TypeError, ValueError):
                    user_id = None
                if aid and user_id and subscription_id:
                    if status == "active":
                        paid_assistant(aid, user_id, object_id(field(data, "customer")), subscription_id, "web",
                                       int(field(data, "amount_total", 0) or 0) or None)
                    else:
                        db.apply_subscription_event(aid, user_id, object_id(field(data, "customer")),
                                                    subscription_id, status, event_created)
        elif event_type in ("customer.subscription.created", "customer.subscription.updated",
                            "customer.subscription.deleted"):
            metadata = field(data, "metadata", {}) or {}
            subscription_id = object_id(field(data, "id"))
            status = "canceled" if event_type.endswith(".deleted") else field(data, "status", "inactive")
            if status == "trialing":
                status = "active"   # a free trial has full access; Stripe charges the card when it ends
            wid = managed_workspace(metadata) or (inbox.workspace_by_subscription(subscription_id)
                                                  if subscription_id else None)
            if wid is not None:
                inbox.apply_workspace_subscription(wid, object_id(field(data, "customer")), subscription_id,
                                                   status, event_created)
            else:
                aid, uid = field(metadata, "assistant_id"), field(metadata, "user_id")
                try:
                    user_id = int(uid)
                except (TypeError, ValueError):
                    user_id = None
                if aid and user_id and subscription_id:
                    db.apply_subscription_event(aid, user_id, object_id(field(data, "customer")),
                                                subscription_id, status, event_created)
                elif subscription_id:   # bought through a payment link: found by its subscription id
                    db.update_subscription_status(subscription_id, status, event_created)
        elif event_type == "customer.subscription.trial_will_end":
            metadata = field(data, "metadata", {}) or {}
            try:
                owner = db.get_user(int(field(metadata, "user_id")))
            except (TypeError, ValueError):
                owner = None
            ends = field(data, "trial_end")
            when = time.strftime("%B %d", time.gmtime(ends)) if ends else "soon"
            if owner:
                try:
                    send_email(owner["email"], "Your Circuit11 AI free trial ends " + when,
                               f"Your free trial of Circuit11 AI ends on {when}. Your card on file will be charged then and "
                               "your assistant keeps answering customers with no interruption.\n\n"
                               f"To change plans, update your card or cancel before then, open Billing: {public_url() or ''}/app\n\n"
                               f"Questions? Reply to this email or write to {contact_email()}.")
                except EmailDeliveryError:
                    alerts.notify(f"trial-email:{event_id}", "A trial-ending email couldn't be sent",
                                  f"Subscription {object_id(data)} for user {owner['id']} ends its trial {when}.")
        elif event_type in ("invoice.paid", "invoice.payment_failed"):
            subscription_id, metadata = invoice_subscription(data)
            wid = managed_workspace(metadata) or (inbox.workspace_by_subscription(subscription_id)
                                                  if subscription_id else None)
            if wid is not None:
                if event_type == "invoice.paid":
                    inbox.apply_workspace_subscription(wid, object_id(field(data, "customer")), subscription_id,
                                                       "active", event_created)
                    inbox.top_up_credits(wid, plan["monthly_credits"], f"invoice:{object_id(data)}")
                else:
                    grace = inbox.payment_failed(wid, plan["grace_days"], event_created)
                    if grace:
                        when = time.strftime("%B %d", time.gmtime(grace))
                        notifier.owner_notice(
                            wid, "Payment failed for your Circuit11 AI plan",
                            f"We couldn't collect your latest payment. Your assistant keeps working until {when}. "
                            f"Please update your payment method:\n{public_url() or ''}/console#/w/{wid}/billing\n\n"
                            "If it isn't updated by then, the plan is downgraded and the assistant stops answering.",
                            f"payment-failed:{object_id(data)}")
            elif subscription_id:
                status = "active" if event_type == "invoice.paid" else "past_due"
                db.update_subscription_status(subscription_id, status, event_created)
        elif event_type == "charge.refunded":
            customer = object_id(field(data, "customer"))
            amount, refunded = int(field(data, "amount", 0) or 0), int(field(data, "amount_refunded", 0) or 0)
            wid = inbox.workspace_by_customer(customer) if customer else None
            if wid is not None:
                inbox.refunded(wid, refunded >= amount > 0, object_id(data) or "")
            alerts.notify(f"refund:{object_id(data)}", "A Stripe charge was refunded",
                          f"Charge {object_id(data)} was refunded ({refunded} of {amount} cents). "
                          + ("A full refund ended the workspace's plan credits." if wid and refunded >= amount
                             else "Check whether any access should change."))
        inbox.record_stripe_event(event_id, event_type)
        return {"received": True}

    @app.post("/api/quote")
    def post_quote(body: BuildIn):
        """Validate and price a build. The browser shows the same math; this is the source of truth."""
        build = body.to_build()
        return {"problems": validate(build), "quote": quote(build), "readiness": readiness(build)}

    @app.post("/api/tech")
    def tech(request: Request, body: ChatIn):
        user = require_user(request)
        build, msgs = checked_build(body), messages_of(body)
        assistant_id = checked_assistant_id(body, user["id"])
        blocked = guard_ai(request, "setup_helper")
        if blocked:
            return blocked
        try:
            return execute_logged(
                db, user["id"], assistant_id, ai_request_id(request, "tech", user["id"]),
                "setup_helper", user_daily_budget_usd(), make_llm,
                lambda llm: ask_tech(msgs, build, llm),
                request_reserve_usd(),
                workspace_id=ai_workspace_id(user["id"], assistant_id),
                meter_credits=False,
            )
        except ExecutionLimitReached as exc:
            return JSONResponse({"status": exc.status}, status_code=429)
        except WorkspaceBudgetExceeded:
            return JSONResponse({"error": "This account has reached its daily AI budget. Try again tomorrow.",
                                 "fallback": True}, status_code=429)
        except DuplicateUsageRequest:
            return JSONResponse({"status": "request_already_processed"}, status_code=409)
        except LLMError as exc:
            return JSONResponse({"error": f"The setup helper couldn't answer ({exc}).", "fallback": True}, status_code=503)

    @app.post("/api/demo")
    def demo(request: Request, body: ChatIn):
        user = require_user(request)
        build, msgs = checked_build(body), messages_of(body)
        assistant_id = checked_assistant_id(body, user["id"])
        if not build["base"]:
            raise HTTPException(422, "choose a job before the test drive")
        if assistant_id:
            item = db.get_assistant(user["id"], assistant_id)
            if item:
                build["custom_rules"] = inbox.agent(item["workspace_id"], assistant_id)["custom_rules"]
        blocked = guard_ai(request)
        if blocked:
            return blocked
        request_id = ai_request_id(request, "demo", user["id"])
        usage = db.test_drive_usage(user["id"])
        reservation = db.reserve_test_drive(user["id"], request_id, usage["limit"])
        if reservation == "limited":
            return {
                "limit_reached": True,
                "fallback": True,
                "notice": "You've used today's AI test messages. Practice replies are on until tomorrow, or upgrade for more.",
                "test_drive": usage,
            }
        if reservation != "reserved":
            return JSONResponse({"status": "request_already_processed"}, status_code=409)
        try:
            result = execute_logged(
                db, user["id"], assistant_id, request_id, "test_drive",
                user_daily_budget_usd(), make_llm,
                lambda llm: demo_reply(build, msgs, llm),
                request_reserve_usd(),
                workspace_id=ai_workspace_id(user["id"], assistant_id),
                meter_credits=False,
            )
        except WorkspaceBudgetExceeded:
            db.finish_test_drive(user["id"], request_id, success=False)
            return {
                "limit_reached": True,
                "fallback": True,
                "notice": "AI replies have reached the account's daily spending limit. Practice replies are still available.",
                "test_drive": db.test_drive_usage(user["id"]),
            }
        except DuplicateUsageRequest:
            db.finish_test_drive(user["id"], request_id, success=False)
            return JSONResponse({"status": "request_already_processed"}, status_code=409)
        except ExecutionLimitReached as exc:
            db.finish_test_drive(user["id"], request_id, success=False)
            return JSONResponse({"status": exc.status}, status_code=429)
        except LLMError as exc:
            db.finish_test_drive(user["id"], request_id, success=False)
            return JSONResponse({"error": f"The test drive hit a problem ({exc}).", "fallback": True}, status_code=503)
        db.finish_test_drive(user["id"], request_id, success=True)
        return {**result, "test_drive": db.test_drive_usage(user["id"])}

    @app.post("/api/demo-sites/{scenario_id}/chat")
    def demo_site_chat(request: Request, scenario_id: str, body: PublicChatIn):
        build = scenario_build(scenario_id)
        if build is None:
            raise HTTPException(404, "That sample business doesn't exist.")
        messages = [message.model_dump() for message in body.messages]
        if messages[-1]["role"] != "user":
            raise HTTPException(422, "the last message must be from the user")
        if not demo_site_limits.allow(client_ip(request)):
            return JSONResponse(
                {"error": "This sample assistant has reached its practice limit. Please try again later."},
                status_code=429,
            )
        if not ai_available("demo_site"):
            return {"reply": offline_reply(scenario_id, messages[-1]["content"]), "fallback": True}
        try:
            result = execute_logged(
                db, None, f"demo:{scenario_id}", f"demo-site:{scenario_id}:{secrets.token_urlsafe(24)}",
                "demo_site", 0.0, make_llm,
                lambda llm: demo_reply(build, messages, llm), request_reserve_usd(),
            )
            return {"reply": result["reply"], "fallback": False}
        except ExecutionLimitReached as exc:
            return JSONResponse({"status": exc.status}, status_code=429)
        except LLMError as exc:
            return {
                "reply": offline_reply(scenario_id, messages[-1]["content"]),
                "fallback": True,
                "notice": f"The AI provider isn't available ({exc}); showing a practice reply.",
            }


    # ------------------------------------------------------------- publishing (owner side)
    def site_base(request: Request) -> str:
        return public_url() or f"{request.url.scheme}://{request.url.netloc}"

    def publication_json(request: Request, aid: str, pub: dict) -> dict:
        base = site_base(request)
        return {
            **pub, "greeting_b": pubs.greeting_b(aid),
            "usage": {**pubs.usage(aid), "daily_limit_reached": pubs.over_daily_cap(aid)},
            "embed_snippet": f'<script src="{base}/static/widget.js" data-deskflyai-key="{pub["site_key"]}" async></script>',
            "hosted_url": f"{base}/chat/{pub['site_key']}",
        }

    # ------------------------------------------------------------- launch (free: email confirmation, no Stripe)
    def email_configured() -> bool:
        return email_sender is not None or resend_configured()

    @app.get("/api/assistants/{aid}/launch-check")
    def launch_check(request: Request, aid: str):
        user = require_user(request)
        assistant = found(db.get_assistant(user["id"], aid))
        problems = launch_problems(assistant["build"])
        return {"ready": not problems, "problems": problems, "email_ready": email_configured()}

    @app.post("/api/assistants/{aid}/launch/send-code")
    def launch_send_code(request: Request, aid: str):
        """Step 1 of putting it online: email the owner a one-time code."""
        user = require_user(request)
        if not email_configured():
            raise HTTPException(503, "Email isn't set up on this server yet, so we can't send a confirmation code.")
        limit_key = f"user:{user['id']}"
        if go_live_limits.blocked(limit_key):
            raise HTTPException(429, code_limit_message(limit_key))
        assistant = managed_item(user, aid)
        problems = launch_problems(assistant["build"])
        if problems:
            raise HTTPException(400, "Almost ready. " + " ".join(problems))
        code = f"{secrets.randbelow(10**6):06d}"   # short on purpose: 5 tries, 10 minutes, then it is gone
        if not db.issue_go_live_code(user["id"], aid, code):
            raise HTTPException(404, "That assistant isn't on your shelf.")
        try:
            send_code(user["email"], assistant["build"]["name"], code, aid)
        except EmailDeliveryError as exc:
            raise HTTPException(502, str(exc)) from None
        go_live_limits.allow(limit_key)        # only emails that actually went out count
        return {"sent": True, "to": user["email"], "expires_in": 600}

    @app.post("/api/assistants/{aid}/launch")
    def launch(request: Request, aid: str, body: LaunchIn):
        """Step 2: the code confirms the owner wants it online; then publish the frozen snapshot."""
        user = require_user(request)
        if not go_live_verify_limits.allow(f"user:{user['id']}"):
            raise HTTPException(429, "Too many code attempts. Please wait a few minutes.")
        assistant = managed_item(user, aid)
        go_live_gate(assistant)
        if not db.verify_go_live_code(user["id"], aid, body.code.strip()):
            raise HTTPException(400, "That code is wrong or expired. Request a new one and try again.")
        try:
            pub = pubs.publish(user["id"], aid, inbox.full_build(assistant["workspace_id"], aid), body.allowed_websites)
        except PublishError as exc:
            raise HTTPException(400, str(exc)) from None
        return publication_json(request, aid, pub)

    @app.post("/api/assistants/{aid}/publish")
    def publish(request: Request, aid: str, body: PublishIn):
        """First launch, or "update live version": freezes the current setup for customers."""
        user = require_user(request)
        assistant = managed_item(user, aid)
        go_live_gate(assistant)
        try:
            pub = pubs.publish(user["id"], aid, inbox.full_build(assistant["workspace_id"], aid), body.allowed_websites)
        except PublishError as exc:
            raise HTTPException(400, str(exc)) from None
        return publication_json(request, aid, pub)

    @app.get("/api/assistants/{aid}/publication")
    def get_publication(request: Request, aid: str):
        user = require_user(request)
        found(db.get_assistant(user["id"], aid))
        pub = pubs.get(user["id"], aid)
        return {"published": False} if pub is None else {"published": True, **publication_json(request, aid, pub)}

    @app.get("/api/install/platforms")
    def install_platforms(request: Request):
        """Website builders and their steps for adding the chat bubble (same text as the email)."""
        require_user(request)
        return {"platforms": PLATFORMS}

    @app.post("/api/install/detect")
    def install_detect(request: Request, body: InstallDetectIn):
        """Owners rarely know what their site is built with, so look at the address they give us."""
        user = require_user(request)
        key = f"user:{user['id']}"
        if install_detect_limits.blocked(key):
            raise HTTPException(429, "That's a lot of look-ups. Please try again in a few minutes.")
        install_detect_limits.allow(key)
        try:
            return sitecheck.look_at(body.url)
        except sitecheck.SiteCheckError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.post("/api/assistants/{aid}/install/email")
    def install_instructions_email(request: Request, aid: str, body: InstallEmailIn):
        """"Email me the instructions": the code for this assistant and the steps for the chosen builder,
        sent to the owner's own address (never anyone else's, so this can't be used to send spam)."""
        user = require_user(request)
        managed_item(user, aid)
        if platform(body.platform) is None:
            raise HTTPException(400, "Choose what your website is built with.")
        pub = pubs.get(user["id"], aid)
        if pub is None:
            raise HTTPException(400, "Put this assistant online first, then we can send the instructions.")
        if not mail_ready():
            raise HTTPException(503, "Email isn't set up on this server yet. Use \"I'll paste it in myself\" instead.")
        limit_key = f"user:{user['id']}"
        if install_email_limits.blocked(limit_key):
            raise HTTPException(429, "We've sent several of these recently. Please check your inbox or try again later.")
        info = publication_json(request, aid, pub)
        subject, text = install_email(body.platform, pubs.by_key(pub["site_key"])["build"].get("name", ""),
                                      info["embed_snippet"], f"{site_base(request)}/app#/shelf")
        try:
            send_mail(user["email"], subject, text)
        except EmailDeliveryError as exc:
            raise HTTPException(502, str(exc)) from None
        install_email_limits.allow(limit_key)
        return {"sent": True, "to": user["email"]}

    @app.get("/api/assistants/{aid}/install/check")
    def install_check(request: Request, aid: str):
        """Has the widget loaded on one of the owner's sites? (The launch panel polls this on its own.)"""
        user = require_user(request)
        found(db.get_assistant(user["id"], aid))
        if pubs.get(user["id"], aid) is None:
            raise HTTPException(404, "This assistant isn't on a website yet.")
        seen = pubs.sightings(aid)
        return {"working": any(s["allowed"] for s in seen), "seen": seen}

    @app.put("/api/assistants/{aid}/publication")
    def update_publication(request: Request, aid: str, body: PublicationUpdateIn):
        user = require_user(request)
        managed_item(user, aid)
        try:
            pub = pubs.update(user["id"], aid, body.allowed_websites, body.status)
            if pub is not None and body.greeting_b is not None:
                pubs.set_greeting_b(user["id"], aid, body.greeting_b)
        except PublishError as exc:
            raise HTTPException(400, str(exc)) from None
        if pub is None:
            raise HTTPException(404, "This assistant isn't on a website yet.")
        return publication_json(request, aid, pub)

    @app.get("/api/assistants/{aid}/messages")
    def customer_messages(request: Request, aid: str):
        user = require_user(request)
        item = found(db.get_assistant(user["id"], aid))
        live = pubs.by_key(pubs.get(user["id"], aid)["site_key"]) if pubs.get(user["id"], aid) else None
        return {"days": 30, "items": pubs.customer_messages(aid),
                "enabled": bool(live and can_hand_off(live["build"].get("skills", []))),
                "skill_in_workshop": can_hand_off(item["build"].get("skills", []))}

    @app.delete("/api/assistants/{aid}/messages")
    def clear_customer_messages(request: Request, aid: str):
        user = require_user(request)
        found(db.get_assistant(user["id"], aid))
        if not db.can_manage_assistant(user["id"], aid):
            raise HTTPException(404, "That assistant isn't on your shelf.")
        pubs.clear_customer_messages(aid)
        return {"ok": True}

    @app.get("/api/assistants/{aid}/questions")
    def customer_questions(request: Request, aid: str):
        user = require_user(request)
        found(db.get_assistant(user["id"], aid))
        return pubs.questions(aid)

    @app.delete("/api/assistants/{aid}/questions")
    def clear_customer_questions(request: Request, aid: str):
        user = require_user(request)
        found(db.get_assistant(user["id"], aid))
        if not db.can_manage_assistant(user["id"], aid):
            raise HTTPException(404, "That assistant isn't on your shelf.")
        pubs.clear_questions(aid)
        return {"ok": True}

    @app.post("/api/assistants/{aid}/publication/new-key")
    def rotate_publication_key(request: Request, aid: str):
        """Retire the old key (e.g. it was copied somewhere it shouldn't be). The old snippet stops working."""
        user = require_user(request)
        managed_item(user, aid)
        pub = pubs.rotate_key(user["id"], aid)
        if pub is None:
            raise HTTPException(404, "This assistant isn't on a website yet.")
        return publication_json(request, aid, pub)

    @app.delete("/api/assistants/{aid}/publication")
    def unpublish(request: Request, aid: str):
        """Take it back to the shelf: the key stops working immediately."""
        user = require_user(request)
        managed_item(user, aid)
        if not pubs.unpublish(user["id"], aid):
            raise HTTPException(404, "This assistant isn't on a website yet.")
        return {"ok": True}

    # ------------------------------------------------------------- publishing (customer side)
    def own_origins(request: Request) -> set[str]:
        own = {f"{request.url.scheme}://{request.url.netloc}".lower()}
        if public_url():
            own.add(public_url().rstrip("/").lower())
        return own

    def cors(resp, origin: str | None):
        if origin:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
        return resp

    def live_error(message: str | dict, status: int, origin: str | None = None) -> JSONResponse:
        payload = message if isinstance(message, dict) else {"error": message}
        return cors(JSONResponse(payload, status_code=status), origin)

    def public_profile(pub: dict) -> dict:
        """What customers may see about a published assistant: nothing about the owner or its info."""
        build = pub["build"]
        base = next((b for b in catalog()["bases"] if b["id"] == build.get("base")), None)
        return {
            "name": (build.get("name") or "").strip() or (base["name"] if base else "AI assistant"),
            "job": base["tagline"] if base else "",
            "greeting": base["greeting"] if base else "Hi! How can I help?",
            "color": base["color"] if base else "#2F6FED",
            "status": pub["status"],
            "greeting_b": pubs.greeting_b(pub["assistant_id"]),
            "messages": can_hand_off(build.get("skills", [])),
            **visitor_settings(pub),
        }

    def visitor_settings(pub: dict) -> dict:
        """What the widget needs to be honest: AI disclosure, human hours, consent wording, branding."""
        settings = inbox.settings(pub["workspace_id"]) or {}
        hours = describe_hours(settings.get("business_hours", {}))
        return {
            "disclosure": settings.get("ai_disclosure_text") or "You're chatting with an AI assistant.",
            "human_hours": hours,
            "handoff": True,
            "consent_notice": (f"We'll share this with {settings.get('name') or 'the business'} only so a person can "
                               f"reply about this conversation. It's deleted after {settings.get('retention_days', 30)} "
                               "days, and you can remove it any time."),
            "hide_branding": bool(settings.get("hide_branding")),
        }

    @app.get("/api/public/assistant")
    def public_assistant(request: Request, key: str = ""):
        """Name, greeting, and color for the chat bubble. Only answers the owner's websites."""
        origin = request.headers.get("origin")
        pub = pubs.by_key(key)
        if pub is None:
            return live_error("This assistant isn't available.", 404, origin)
        if not allowed_origin(request, pub):
            pubs.record_sighting(pub["assistant_id"], origin, allowed=False)
            return JSONResponse({"error": "This assistant isn't set up for this website."}, status_code=403)
        own = origin.rstrip("/").lower() in own_origins(request)
        if not own:
            pubs.record_sighting(pub["assistant_id"], origin, allowed=True)
        pages = None if own else pages_for_origin(pub["allowed_origins"], origin)
        return cors(JSONResponse({**public_profile(pub), "pages": pages}), origin)

    @app.get("/chat/{site_key}", response_class=HTMLResponse)
    def hosted_chat(request: Request, site_key: str):
        """A ready-made chat page owners can link to (Instagram bio, Google profile, QR code)."""
        pub = pubs.by_key(site_key)
        if pub is None:
            return templates.TemplateResponse(request, "chat_page.html", {"missing": True}, status_code=404)
        return templates.TemplateResponse(request, "chat_page.html",
                                          {"missing": False, "key": site_key, "profile": public_profile(pub)})

    @app.options("/api/public/chat")
    @app.options("/api/public/message")
    @app.options("/api/public/handoff")
    @app.options("/api/public/contact")
    @app.options("/api/public/conversation")
    def public_chat_preflight(request: Request):
        """Browsers ask before cross-site JSON posts. The real per-site check happens on the POST."""
        resp = cors(Response(status_code=204), request.headers.get("origin"))
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST"
        resp.headers["Access-Control-Allow-Headers"] = "content-type"
        resp.headers["Access-Control-Max-Age"] = "600"
        return resp

    def allowed_origin(request: Request, pub: dict) -> str | None:
        origin = request.headers.get("origin")
        if not origin:
            return None
        return origin if origin.rstrip("/").lower() in own_origins(request) or \
            site_allows(pub["allowed_origins"], origin) else None

    @app.post("/api/public/chat")
    def public_chat(request: Request, body: LiveChatIn):
        """Real customers chatting with a published assistant. No login, no cookies."""
        origin = request.headers.get("origin")
        pub = pubs.by_key(body.key)
        if pub is None:
            return live_error("This assistant isn't available.", 404, origin)
        if not allowed_origin(request, pub):
            # Not one of the owner's websites: no CORS header, so other sites' pages can't read the answer.
            return JSONResponse({"error": "This assistant isn't set up for this website."}, status_code=403)
        if pub["status"] != "live":
            return live_error("This assistant is taking a break right now. Please contact the business directly.", 423, origin)
        messages = [m.model_dump() for m in body.messages][-12:]
        if messages[-1]["role"] != "user":
            return live_error("The last message must be from the customer.", 422, origin)
        if not live_chat_limits.allow(f"{pub['site_key']}:{client_ip(request)}"):
            return live_error("You're sending messages very quickly. Please wait a few minutes.", 429, origin)
        status, payload = runtime.web_chat(pub, messages, body.conversation_id, body.visitor_token, body.variant)
        if status == 200:
            tell_owner_about_usage(pub, request)   # only emails at the 80% / 100% monthly marks
        return cors(JSONResponse(payload, status_code=status), origin)

    visitor_limits = RateLimiter(per_window=60, window_s=600, per_day=600)
    poll_limits = RateLimiter(per_window=150, window_s=600, per_day=2000)   # the widget polls every 8s, only after a handoff

    greeting_limits = RateLimiter(per_window=30, window_s=600, per_day=300)

    @app.post("/api/public/greeting-shown")
    def public_greeting_shown(request: Request, body: GreetingShownIn):
        """The widget reports that a visitor was shown greeting A or B (counted per day, nothing about the visitor)."""
        origin = request.headers.get("origin")
        pub = pubs.by_key(body.key)
        if pub is None or not allowed_origin(request, pub):
            return live_error("This assistant isn't available.", 404, origin)
        if pubs.greeting_b(pub["assistant_id"]) is None and body.variant == "b":
            return cors(JSONResponse({"counted": False}), origin)
        if greeting_limits.allow(f"{pub['site_key']}:{client_ip(request)}"):
            pubs.record_greeting_shown(pub["assistant_id"], body.variant)
        return cors(JSONResponse({"counted": True}), origin)

    @app.options("/api/public/greeting-shown")
    def greeting_preflight(request: Request):
        resp = cors(Response(status_code=204), request.headers.get("origin"))
        resp.headers["Access-Control-Allow-Methods"] = "POST"
        resp.headers["Access-Control-Allow-Headers"] = "content-type"
        resp.headers["Access-Control-Max-Age"] = "600"
        return resp

    @app.post("/api/public/handoff")
    def public_handoff(request: Request, body: VisitorIn):
        """The widget's "Talk to a person" button."""
        origin = request.headers.get("origin")
        pub = pubs.by_key(body.key)
        if pub is None:
            return live_error("This assistant isn't available.", 404, origin)
        if not allowed_origin(request, pub):
            return JSONResponse({"error": "This assistant isn't set up for this website."}, status_code=403)
        if not customer_message_limits.allow(f"handoff:{pub['site_key']}:{client_ip(request)}"):
            return live_error("You've asked for a person already. The team will get back to you.", 429, origin)
        return cors(JSONResponse(runtime.ask_for_person(pub, body.conversation_id, body.visitor_token, body.variant)), origin)

    @app.post("/api/public/contact")
    def public_contact(request: Request, body: VisitorContactIn):
        """Contact details so a person can reply after the customer leaves. Requires explicit consent;
        an empty contact removes what was stored (the customer's opt-out)."""
        origin = request.headers.get("origin")
        pub = pubs.by_key(body.key)
        if pub is None:
            return live_error("This assistant isn't available.", 404, origin)
        if not allowed_origin(request, pub):
            return JSONResponse({"error": "This assistant isn't set up for this website."}, status_code=403)
        conv = inbox.visitor_conversation(pub["assistant_id"], body.conversation_id, body.visitor_token)
        if conv is None:
            return live_error("Start a chat first.", 404, origin)
        if not visitor_limits.allow(f"contact:{client_ip(request)}"):
            return live_error("Please wait a few minutes and try again.", 429, origin)
        contact = body.contact.strip()
        if not contact:
            inbox.forget_contact(conv["id"])
            return cors(JSONResponse({"ok": True, "message": "Your contact details were removed."}), origin)
        if not body.consent:
            return live_error("Please tick the box to agree to be contacted.", 422, origin)
        if not looks_like_contact(contact):
            return live_error("Please enter an email address or phone number.", 422, origin)
        inbox.save_contact(conv["id"], contact)
        return cors(JSONResponse({"ok": True, "message": "Thanks. The team can reach you there about this "
                                                         "conversation."}), origin)

    @app.get("/api/public/conversation")
    def public_conversation(request: Request, key: str = "", conversation_id: str = "", visitor_token: str = "",
                            after: int = 0):
        """The widget polls this while a person has the conversation, to show their replies."""
        origin = request.headers.get("origin")
        pub = pubs.by_key(key)
        if pub is None:
            return live_error("This assistant isn't available.", 404, origin)
        if not allowed_origin(request, pub):
            return JSONResponse({"error": "This assistant isn't set up for this website."}, status_code=403)
        if not poll_limits.allow(f"poll:{client_ip(request)}"):
            return live_error("Please wait a moment.", 429, origin)
        conv = inbox.visitor_conversation(pub["assistant_id"], conversation_id, visitor_token)
        if conv is None:
            return live_error("That conversation isn't available.", 404, origin)
        return cors(JSONResponse({"status": conv["status"], "messages": inbox.visible_since(conv["id"], after)}), origin)

    def tell_owner_about_usage(pub: dict, request: Request) -> None:
        """Email the owner once a month at 80% and at 100% of their customer messages."""
        aid = pub["assistant_id"]
        level = pubs.usage_notice_due(aid)
        owner = db.get_user(pub["user_id"]) if level else None
        if not owner or not mail_ready():
            return
        u = pubs.usage(aid)
        name = public_profile(pub)["name"]
        free = u["limit"] < 2000
        if level == 100:
            subject = f"{name} is out of customer messages this month"
            lead = (f"{name} has answered all {u['limit']} customer messages for this month. Until next month, "
                    "customers who open the chat are asked to contact you directly.")
        else:
            subject = f"{name} has used {u['used']} of {u['limit']} customer messages"
            lead = f"{name} has answered {u['used']} of its {u['limit']} customer messages this month."
        text = (f"{lead}\n\n" + ("Upgrade from your shelf to get 2,000 messages a month: " if free
                                    else "Your shelf: ") + f"{site_base(request)}/app#/shelf\n\n"
                "You're getting this because you have an assistant on your website. We'll only email about this "
                "at most twice a month.")

        def deliver():
            try:
                send_mail(owner["email"], subject, text)
            except EmailDeliveryError:
                pass   # the shelf shows the same warning
        if alert_background:
            threading.Thread(target=deliver, name="usage-email", daemon=True).start()
        else:
            deliver()

    customer_message_limits = RateLimiter(per_window=3, window_s=3600, per_day=10)   # per visitor, per site key

    @app.post("/api/public/message")
    def public_customer_message(request: Request, body: CustomerMessageIn):
        """'Leave a message': a customer's name, contact details, and note, emailed to the owner."""
        origin = request.headers.get("origin")
        pub = pubs.by_key(body.key)
        if pub is None:
            return live_error("This assistant isn't available.", 404, origin)
        if not allowed_origin(request, pub):
            return JSONResponse({"error": "This assistant isn't set up for this website."}, status_code=403)
        if pub["status"] != "live" or not can_hand_off(pub["build"].get("skills", [])):
            return live_error("Messages aren't available here. Please contact the business directly.", 423, origin)
        name, contact, note = body.name.strip(), body.contact.strip(), body.message.strip()
        digits = sum(ch.isdigit() for ch in contact)
        if not name or not note or not (re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", contact) or digits >= 7):
            return live_error("Please add your name, a message, and an email address or phone number.", 422, origin)
        if not customer_message_limits.allow(f"{pub['site_key']}:{client_ip(request)}"):
            return live_error("You've sent a few messages already. The business will get back to you.", 429, origin)
        profile = public_profile(pub)
        recipients = inbox.reviewer_emails(pub["workspace_id"]) or \
            ([db.get_user(pub["user_id"])["email"]] if db.get_user(pub["user_id"]) else [])
        cid = runtime.leave_message(pub, name, contact, note, body.conversation_id, body.visitor_token, body.variant)
        emailed = False
        if recipients and mail_ready():
            for to in recipients:
                try:
                    send_mail(to, f"New message from a customer: {name}",
                              f"Someone left a message with {profile['name']}, your AI assistant.\n\n"
                              f"Name: {name}\nHow to reach them: {contact}\n\nMessage:\n{note}\n\n"
                              f"Reply from your Team console (the conversation is there with the full chat):\n"
                              f"{site_base(request)}/console#/w/{pub['workspace_id']}/c/{cid}\n\n"
                              "Or reply to them directly. Messages are kept according to your retention setting.")
                    emailed = True
                except EmailDeliveryError:
                    pass
        pubs.save_customer_message(pub["assistant_id"], name, contact, note, emailed)

        def draft():
            try:
                runtime.draft_follow_up(pub, cid)
            except Exception as exc:
                alerts.server_error("DRAFT", "/api/public/message", exc)
        if alert_background:
            threading.Thread(target=draft, name="follow-up-draft", daemon=True).start()
        else:
            draft()
        return cors(JSONResponse({"ok": True, "message": "Thanks! Your message was sent. The business will get back to you."}), origin)

    return app


app = create_app()
