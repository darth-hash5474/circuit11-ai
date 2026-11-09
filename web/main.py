"""Cortex Mods web app: the workshop page plus a small JSON API.

    uvicorn web.main:app --reload        then open http://127.0.0.1:8000

AI endpoints (the Tech and the Demo Booth) cost money per message, so every request passes:
a custom header (blocks cross-site requests), size limits, a per-visitor rate limit, and the
daily spend cap. No key or no budget -> 503 with fallback=true; the page then uses its
simulated replies.
"""
import hashlib
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Callable, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from shelf.accounts import AccountError, Store
from shelf.catalog import Build, PRICING, catalog, quote, readiness, validate
from shelf.demo import demo_reply
from shelf.emailer import EmailDeliveryError, resend_configured, send_email, send_go_live_code
from shelf.llm import LLM, BudgetExceeded, ClaudeLLM, LLMError, SpendLedger
from shelf.publishing import PublishError, Publisher, launch_problems
from shelf.scenarios import SCENARIOS, offline_reply, scenario_build, starter_from_scenario
from shelf.tech import ask_tech

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REQUEST_RESERVE_USD = 0.10   # headroom a single AI request needs before it starts
SESSION_COOKIE = "shelf_session"
ON_BREAK = "The setup helper isn't available right now. You can keep building, and the test drive will use practice replies."


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Git-ignored .env in the project root (KEY=VALUE lines). Real env vars win.
    CORTEXMODS_SKIP_DOTENV=1 turns this off (the test suite sets it so tests never see real keys)."""
    if os.environ.get("CORTEXMODS_SKIP_DOTENV") == "1" or not path.is_file():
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


class DeleteAccountIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class ForgotIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class ResetIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class GoLiveCodeIn(BaseModel):
    code: str = Field(min_length=1, max_length=100)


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


class PublicChatIn(BaseModel):
    messages: list[Msg] = Field(min_length=1, max_length=16)


class PublishIn(BaseModel):
    allowed_websites: list[str] | None = Field(default=None, max_length=20)


class PublicationUpdateIn(BaseModel):
    allowed_websites: list[str] | None = Field(default=None, max_length=20)
    status: Literal["live", "paused"] | None = None


class FromDemoIn(BaseModel):
    scenario: str = Field(min_length=1, max_length=40)


class LaunchIn(BaseModel):
    code: str = Field(min_length=1, max_length=100)
    allowed_websites: list[str] = Field(default_factory=list, max_length=20)


class CustomerMessageIn(BaseModel):
    key: str = Field(min_length=3, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    contact: str = Field(min_length=3, max_length=120)
    message: str = Field(min_length=1, max_length=1000)


class LiveChatIn(BaseModel):
    key: str = Field(min_length=3, max_length=64)
    messages: list[Msg] = Field(min_length=1, max_length=16)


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
               stripe_client_factory: Callable[[str], object] | None = None) -> FastAPI:
    load_dotenv()
    ledger = budget or SpendLedger.from_env()
    limits = limiter or RateLimiter()
    db = store or Store.from_env()
    if store is None and (os.environ.get("FLY_APP_NAME") or os.environ.get("CORTEXMODS_BACKUPS") == "1"):
        from shelf.backup import start_daily_backups
        start_daily_backups(db.path, db.path.parent / "backups")
    pubs = Publisher(db)
    login_limits = RateLimiter(per_window=10, window_s=900, per_day=100)   # failed logins per IP
    signup_limits = RateLimiter(per_window=5, window_s=3600, per_day=20)   # signups per IP
    go_live_limits = RateLimiter(per_window=3, window_s=600, per_day=8)
    go_live_verify_limits = RateLimiter(per_window=10, window_s=600, per_day=30)
    demo_site_limits = RateLimiter(per_window=12, window_s=600, per_day=60)
    live_chat_limits = RateLimiter(per_window=15, window_s=600, per_day=60)   # per visitor, per site key
    secure_cookie = (os.environ.get("CORTEXMODS_SECURE_COOKIES") == "1"
                     or urlsplit(os.environ.get("CORTEXMODS_PUBLIC_URL", "")).scheme == "https")
    shared: dict = {}
    app = FastAPI(title="Cortex Mods", docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        """Anything we didn't plan for: tell the operator by email, show the customer a calm message."""
        alerts.server_error(request.method, request.url.path, exc)
        return JSONResponse({"error": "Something went wrong on our side. Please try again in a moment."}, status_code=500)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    def ai_available() -> bool:
        if llm_factory is None and not os.environ.get("ANTHROPIC_API_KEY"):
            return False
        try:
            ledger.check(REQUEST_RESERVE_USD)
        except BudgetExceeded:
            alerts.notify(f"budget:{ledger.today()}", "Today's AI budget is used up",
                          f"The whole service has spent its daily AI budget (${ledger.limit:.2f}, "
                          "CORTEXMODS_DAILY_BUDGET_USD). Until midnight UTC, the workshop uses practice replies and "
                          "live assistants ask customers to contact the business directly.\n\nIf this is normal "
                          "growth, raise the budget with: fly secrets set CORTEXMODS_DAILY_BUDGET_USD=<amount>")
            return False
        return True

    def make_llm() -> LLM:
        if llm_factory:
            return llm_factory()
        if "client" not in shared:
            import anthropic
            shared["client"] = anthropic.Anthropic(timeout=60.0, max_retries=2)
        return ClaudeLLM(budget=ledger, client=shared["client"])

    def public_url() -> str | None:
        value = os.environ.get("CORTEXMODS_PUBLIC_URL", "").strip().rstrip("/")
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
        test_mode = key.startswith("sk_test_")
        live_mode = key.startswith("sk_live_") and os.environ.get("CORTEXMODS_ENABLE_LIVE_BILLING") == "1"
        return bool((test_mode or live_mode) and os.environ.get("STRIPE_WEBHOOK_SECRET") and public_url())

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

    def send_code(email: str, name: str, code: str) -> None:
        if email_sender:
            email_sender(email, name, code)
        else:
            send_go_live_code(email, name, code)

    def mail_ready() -> bool:
        return mailer is not None or resend_configured()

    def send_mail(to: str, subject: str, text: str) -> None:
        """Any plain-text email (reset links, customer messages, alerts). Tests inject `mailer`."""
        if mailer:
            mailer(to, subject, text)
        else:
            send_email(to, subject, text)

    def alert_address() -> str | None:
        return os.environ.get("CORTEXMODS_ALERT_EMAIL", "").strip() or None

    def send_alert(subject: str, text: str) -> None:
        to = alert_address()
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

    def guard_ai(request: Request) -> JSONResponse | None:
        who = f"user:{require_user(request)['id']}"
        if not limits.allow(who):
            return JSONResponse({"error": "You're going fast! Give it a few minutes and try again.", "fallback": True},
                                status_code=429)
        if not ai_available():
            return JSONResponse({"error": ON_BREAK, "fallback": True}, status_code=503)
        return None

    def checked_build(body: ChatIn) -> dict:
        build = body.build.to_build()
        problems = validate(build)
        if problems:
            raise HTTPException(422, "; ".join(problems))
        data = body.build.model_dump()
        data["knowledge"] = [k.model_dump() for k in body.build.knowledge]
        return data

    def messages_of(body: ChatIn) -> list[dict]:
        if body.messages[-1].role != "user":
            raise HTTPException(422, "the last message must be from the user")
        return [m.model_dump() for m in body.messages]

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        if (request.url.path.startswith("/api/") and request.method in ("POST", "PUT", "PATCH", "DELETE")
                and request.url.path != "/api/stripe/webhook"
                and not request.url.path.startswith("/api/public/")
                and request.headers.get("x-cortexmods") != "1"):
            return JSONResponse({"error": "missing x-cortexmods header"}, status_code=403)
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
            "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )
        return resp

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return templates.TemplateResponse(request, "index.html", {})

    def contact_email() -> str:
        """Where people can reach us: CORTEXMODS_CONTACT_EMAIL, else the address we send email from."""
        explicit = os.environ.get("CORTEXMODS_CONTACT_EMAIL", "").strip()
        if explicit:
            return explicit
        found_addr = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", os.environ.get("CORTEXMODS_FROM_EMAIL", ""))
        return found_addr.group(0) if found_addr else "hello@cortexmods.com"

    @app.get("/privacy", response_class=HTMLResponse)
    def privacy(request: Request):
        return templates.TemplateResponse(request, "privacy.html", {"contact": contact_email()})

    @app.get("/terms", response_class=HTMLResponse)
    def terms(request: Request):
        return templates.TemplateResponse(request, "terms.html", {"contact": contact_email()})

    @app.get("/demos", response_class=HTMLResponse)
    def demo_sites_index(request: Request):
        scenarios = [{"id": key, **value} for key, value in SCENARIOS.items()]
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
        return {"ok": True}

    @app.get("/api/catalog")
    def get_catalog():
        return catalog()

    @app.get("/api/ai")
    def ai_status():
        return {"available": ai_available()}

    # ------------------------------------------------------------- accounts
    @app.post("/api/auth/signup")
    def signup(request: Request, body: AuthIn):
        if not signup_limits.allow(client_ip(request)):
            raise HTTPException(429, "Too many sign-ups from here. Please try again later.")
        try:
            user_id = db.create_user(body.email, body.password)
        except AccountError as exc:
            raise HTTPException(400, str(exc)) from None
        return with_session({"user": db.get_user(user_id)}, db.create_session(user_id), 201)

    @app.post("/api/auth/login")
    def login(request: Request, body: AuthIn):
        ip = client_ip(request)
        if login_limits.blocked(ip):
            raise HTTPException(429, "Too many tries. Please wait 15 minutes and try again.")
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
            link = f"{site_base(request)}/#/reset/{token}"
            try:
                send_mail(email, "Reset your Cortex Mods password",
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

    # ------------------------------------------------------------- the shelf
    def found(item: dict | None) -> dict:
        if item is None:
            raise HTTPException(404, "That assistant isn't on your shelf.")
        return item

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

    @app.post("/api/assistants/{aid}/go-live")
    def begin_go_live(request: Request, aid: str):
        user = require_user(request)
        if not billing_configured():
            raise HTTPException(503, "Go-live isn't configured yet. Ask the site owner to finish Stripe and email setup.")
        if not go_live_limits.allow(f"user:{user['id']}"):
            raise HTTPException(429, "Too many go-live requests. Please wait a few minutes.")
        assistant = found(db.get_assistant(user["id"], aid))
        if assistant["active"]:
            raise HTTPException(409, "This assistant is already live.")
        build = Build(**assistant["build"])
        problems = validate(build)
        if problems:
            raise HTTPException(400, "Finish setting up this assistant before going live: " + "; ".join(problems))
        code = secrets.token_urlsafe(24)
        if not db.issue_go_live_code(user["id"], aid, code):
            raise HTTPException(404, "That assistant isn't on your shelf.")
        try:
            send_code(user["email"], assistant["build"]["name"], code)
        except EmailDeliveryError as exc:
            raise HTTPException(502, str(exc)) from None
        return {"sent": True, "expires_in": 600}

    @app.post("/api/assistants/{aid}/go-live/verify")
    def verify_go_live(request: Request, aid: str, body: GoLiveCodeIn):
        user = require_user(request)
        if not billing_configured():
            raise HTTPException(503, "Go-live isn't configured yet. Ask the site owner to finish Stripe and email setup.")
        if not go_live_verify_limits.allow(f"user:{user['id']}"):
            raise HTTPException(429, "Too many code attempts. Please wait a few minutes.")
        assistant = found(db.get_assistant(user["id"], aid))
        if assistant["active"]:
            raise HTTPException(409, "This assistant is already live.")
        if not db.verify_go_live_code(user["id"], aid, body.code.strip()):
            raise HTTPException(400, "That code is invalid or expired. Request a new one and try again.")

        billing = db.billing_for(user["id"], aid)
        if billing and billing["status"] == "checkout_pending" and billing["checkout_url"] \
                and billing["checkout_expires_at"] and billing["checkout_expires_at"] > time.time():
            return {"checkout_url": billing["checkout_url"]}

        build = Build(**assistant["build"])
        price = quote(build)
        amount_cents = int(price["total_usd"] * 100)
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
                        "recurring": {"interval": "month"},
                        "product_data": {
                            "name": f"Cortex Mods: {name}",
                            "description": base["tagline"] if base else "Custom AI assistant",
                        },
                    },
                }],
                "metadata": metadata,
                "subscription_data": {"metadata": metadata},
                "success_url": f"{public}/#/shelf?checkout=success",
                "cancel_url": f"{public}/#/shelf?checkout=cancelled",
            }, {"idempotency_key": idempotency_key})
        except stripe.StripeError:
            raise HTTPException(502, "Stripe couldn't start checkout. Please try again later.") from None
        session_id = getattr(session, "id", None)
        checkout_url = getattr(session, "url", None)
        expires_at = getattr(session, "expires_at", None) or (time.time() + 3600)
        if not session_id or not checkout_url:
            raise HTTPException(502, "Stripe returned an incomplete checkout session.")
        db.save_checkout(user["id"], aid, session_id, checkout_url, float(expires_at), amount_cents)
        return {"checkout_url": checkout_url}

    @app.post("/api/assistants/{aid}/billing-portal")
    def billing_portal(request: Request, aid: str):
        user = require_user(request)
        if not stripe_configured():
            raise HTTPException(503, "Stripe billing isn't configured yet.")
        found(db.get_assistant(user["id"], aid))
        billing = db.billing_for(user["id"], aid)
        if not billing or not billing["stripe_customer_id"]:
            raise HTTPException(400, "There isn't a Stripe subscription to manage yet.")
        import stripe
        try:
            session = make_stripe_client().v1.billing_portal.sessions.create({
                "customer": billing["stripe_customer_id"],
                "return_url": f"{public_url()}/#/shelf",
            })
        except stripe.StripeError:
            raise HTTPException(502, "Stripe couldn't open billing management. Please try again later.") from None
        return {"url": session.url}

    @app.post("/api/stripe/webhook")
    async def stripe_webhook(request: Request):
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
            return value.get(key, default) if isinstance(value, dict) else getattr(value, key, default)

        def object_id(value):
            return value if isinstance(value, str) else field(value, "id")

        event_type = field(event, "type", "")
        event_created = int(field(event, "created", 0) or 0)
        data = field(field(event, "data", {}), "object", {})
        if event_type in ("checkout.session.completed", "checkout.session.async_payment_succeeded",
                          "checkout.session.async_payment_failed"):
            if field(data, "mode") != "subscription":
                return {"received": True}
            metadata = field(data, "metadata", {}) or {}
            aid, uid = field(metadata, "assistant_id"), field(metadata, "user_id")
            subscription_id = object_id(field(data, "subscription"))
            if not aid or not uid or not subscription_id:
                return {"received": True}
            try:
                user_id = int(uid)
            except (TypeError, ValueError):
                return {"received": True}
            if event_type == "checkout.session.async_payment_succeeded" or field(data, "payment_status") == "paid":
                status = "active"
            elif event_type == "checkout.session.async_payment_failed":
                status = "unpaid"
            else:
                status = "incomplete"
            db.apply_subscription_event(aid, user_id, object_id(field(data, "customer")),
                                        subscription_id, status, event_created)
        elif event_type in ("customer.subscription.created", "customer.subscription.updated",
                            "customer.subscription.deleted"):
            metadata = field(data, "metadata", {}) or {}
            aid, uid = field(metadata, "assistant_id"), field(metadata, "user_id")
            subscription_id = object_id(field(data, "id"))
            if not aid or not uid or not subscription_id:
                return {"received": True}
            try:
                user_id = int(uid)
            except (TypeError, ValueError):
                return {"received": True}
            status = "canceled" if event_type.endswith(".deleted") else field(data, "status", "inactive")
            db.apply_subscription_event(aid, user_id, object_id(field(data, "customer")),
                                        subscription_id, status, event_created)
        elif event_type in ("invoice.paid", "invoice.payment_failed"):
            subscription_id = object_id(field(data, "subscription"))
            if subscription_id:
                status = "active" if event_type == "invoice.paid" else "past_due"
                db.update_subscription_status(subscription_id, status, event_created)
        return {"received": True}

    @app.post("/api/quote")
    def post_quote(body: BuildIn):
        """Validate and price a build. The browser shows the same math; this is the source of truth."""
        build = body.to_build()
        return {"problems": validate(build), "quote": quote(build), "readiness": readiness(build)}

    @app.post("/api/tech")
    def tech(request: Request, body: ChatIn):
        require_user(request)
        build, msgs = checked_build(body), messages_of(body)
        blocked = guard_ai(request)
        if blocked:
            return blocked
        try:
            return ask_tech(msgs, build, make_llm())
        except LLMError as exc:
            return JSONResponse({"error": f"The setup helper couldn't answer ({exc}).", "fallback": True}, status_code=503)

    @app.post("/api/demo")
    def demo(request: Request, body: ChatIn):
        require_user(request)
        build, msgs = checked_build(body), messages_of(body)
        if not build["base"]:
            raise HTTPException(422, "choose a job before the test drive")
        blocked = guard_ai(request)
        if blocked:
            return blocked
        try:
            return demo_reply(build, msgs, make_llm())
        except LLMError as exc:
            return JSONResponse({"error": f"The test drive hit a problem ({exc}).", "fallback": True}, status_code=503)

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
        if not ai_available():
            return {"reply": offline_reply(scenario_id, messages[-1]["content"]), "fallback": True}
        try:
            result = demo_reply(build, messages, make_llm())
            return {"reply": result["reply"], "fallback": False}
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
            **pub, "usage": {**pubs.usage(aid), "daily_limit_reached": pubs.over_daily_cap(aid)},
            "embed_snippet": f'<script src="{base}/static/widget.js" data-cortexmods-key="{pub["site_key"]}" async></script>',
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
        if not go_live_limits.allow(f"user:{user['id']}"):
            raise HTTPException(429, "Too many codes requested. Please wait a few minutes.")
        assistant = found(db.get_assistant(user["id"], aid))
        problems = launch_problems(assistant["build"])
        if problems:
            raise HTTPException(400, "Almost ready. " + " ".join(problems))
        code = secrets.token_urlsafe(24)
        if not db.issue_go_live_code(user["id"], aid, code):
            raise HTTPException(404, "That assistant isn't on your shelf.")
        try:
            send_code(user["email"], assistant["build"]["name"], code)
        except EmailDeliveryError as exc:
            raise HTTPException(502, str(exc)) from None
        return {"sent": True, "to": user["email"], "expires_in": 600}

    @app.post("/api/assistants/{aid}/launch")
    def launch(request: Request, aid: str, body: LaunchIn):
        """Step 2: the code confirms the owner wants it online; then publish the frozen snapshot."""
        user = require_user(request)
        if not go_live_verify_limits.allow(f"user:{user['id']}"):
            raise HTTPException(429, "Too many code attempts. Please wait a few minutes.")
        assistant = found(db.get_assistant(user["id"], aid))
        if not db.verify_go_live_code(user["id"], aid, body.code.strip()):
            raise HTTPException(400, "That code is wrong or expired. Request a new one and try again.")
        try:
            pub = pubs.publish(user["id"], aid, assistant["build"], body.allowed_websites)
        except PublishError as exc:
            raise HTTPException(400, str(exc)) from None
        return publication_json(request, aid, pub)

    @app.post("/api/assistants/{aid}/publish")
    def publish(request: Request, aid: str, body: PublishIn):
        """First launch, or "update live version": freezes the current setup for customers."""
        user = require_user(request)
        assistant = found(db.get_assistant(user["id"], aid))
        try:
            pub = pubs.publish(user["id"], aid, assistant["build"], body.allowed_websites)
        except PublishError as exc:
            raise HTTPException(400, str(exc)) from None
        return publication_json(request, aid, pub)

    @app.get("/api/assistants/{aid}/publication")
    def get_publication(request: Request, aid: str):
        user = require_user(request)
        found(db.get_assistant(user["id"], aid))
        pub = pubs.get(user["id"], aid)
        return {"published": False} if pub is None else {"published": True, **publication_json(request, aid, pub)}

    @app.put("/api/assistants/{aid}/publication")
    def update_publication(request: Request, aid: str, body: PublicationUpdateIn):
        user = require_user(request)
        found(db.get_assistant(user["id"], aid))
        try:
            pub = pubs.update(user["id"], aid, body.allowed_websites, body.status)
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
                "enabled": bool(live and "handoff" in live["build"].get("skills", [])),
                "skill_in_workshop": "handoff" in item["build"].get("skills", [])}

    @app.delete("/api/assistants/{aid}/messages")
    def clear_customer_messages(request: Request, aid: str):
        user = require_user(request)
        found(db.get_assistant(user["id"], aid))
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
        pubs.clear_questions(aid)
        return {"ok": True}

    @app.post("/api/assistants/{aid}/publication/new-key")
    def rotate_publication_key(request: Request, aid: str):
        """Retire the old key (e.g. it was copied somewhere it shouldn't be). The old snippet stops working."""
        user = require_user(request)
        found(db.get_assistant(user["id"], aid))
        pub = pubs.rotate_key(user["id"], aid)
        if pub is None:
            raise HTTPException(404, "This assistant isn't on a website yet.")
        return publication_json(request, aid, pub)

    @app.delete("/api/assistants/{aid}/publication")
    def unpublish(request: Request, aid: str):
        """Take it back to the shelf: the key stops working immediately."""
        user = require_user(request)
        found(db.get_assistant(user["id"], aid))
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

    def live_error(message: str, status: int, origin: str | None = None) -> JSONResponse:
        return cors(JSONResponse({"error": message}, status_code=status), origin)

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
            "messages": "handoff" in build.get("skills", []),
        }

    @app.get("/api/public/assistant")
    def public_assistant(request: Request, key: str = ""):
        """Name, greeting, and color for the chat bubble. Only answers the owner's websites."""
        origin = request.headers.get("origin")
        pub = pubs.by_key(key)
        if pub is None:
            return live_error("This assistant isn't available.", 404, origin)
        allowed = set(pub["allowed_origins"]) | own_origins(request)
        if not origin or origin.rstrip("/").lower() not in allowed:
            return JSONResponse({"error": "This assistant isn't set up for this website."}, status_code=403)
        return cors(JSONResponse(public_profile(pub)), origin)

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
    def public_chat_preflight(request: Request):
        """Browsers ask before cross-site JSON posts. The real per-site check happens on the POST."""
        resp = cors(Response(status_code=204), request.headers.get("origin"))
        resp.headers["Access-Control-Allow-Methods"] = "POST"
        resp.headers["Access-Control-Allow-Headers"] = "content-type"
        resp.headers["Access-Control-Max-Age"] = "600"
        return resp

    @app.post("/api/public/chat")
    def public_chat(request: Request, body: LiveChatIn):
        """Real customers chatting with a published assistant. No login, no cookies."""
        origin = request.headers.get("origin")
        pub = pubs.by_key(body.key)
        if pub is None:
            return live_error("This assistant isn't available.", 404, origin)
        allowed = set(pub["allowed_origins"]) | own_origins(request)
        if not origin or origin.rstrip("/").lower() not in allowed:
            # Not one of the owner's websites: no CORS header, so other sites' pages can't read the answer.
            return JSONResponse({"error": "This assistant isn't set up for this website."}, status_code=403)
        if pub["status"] != "live":
            return live_error("This assistant is taking a break right now. Please contact the business directly.", 423, origin)
        messages = [m.model_dump() for m in body.messages][-12:]
        if messages[-1]["role"] != "user":
            return live_error("The last message must be from the customer.", 422, origin)
        if not live_chat_limits.allow(f"{pub['site_key']}:{client_ip(request)}"):
            return live_error("You're sending messages very quickly. Please wait a few minutes.", 429, origin)
        if not ai_available():
            return live_error("The assistant isn't available right now. Please contact the business directly.", 503, origin)
        if pubs.over_daily_cap(pub["assistant_id"]):
            return live_error("The assistant has answered a lot of questions today. Please try again tomorrow, "
                              "or contact the business directly.", 429, origin)
        if not pubs.take_message(pub["assistant_id"]):
            return live_error("The assistant has reached its message limit for this month. "
                              "Please contact the business directly.", 429, origin)
        try:
            llm = make_llm()
            result = demo_reply(pub["build"], messages, llm, live=True)
            pubs.add_spend(pub["assistant_id"], getattr(llm, "last_cost", 0.0))
        except LLMError:
            pubs.refund_message(pub["assistant_id"])
            return live_error("The assistant isn't available right now. Please contact the business directly.", 503, origin)
        pubs.log_question(pub["assistant_id"], messages[-1]["content"], result["reply"], result["answered"])
        tell_owner_about_usage(pub, request)
        offer = "handoff" in pub["build"].get("skills", []) and not result["answered"]
        return cors(JSONResponse({"reply": result["reply"], "offer_message": offer}), origin)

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
                                    else "Your shelf: ") + f"{site_base(request)}/#/shelf\n\n"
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
        allowed = set(pub["allowed_origins"]) | own_origins(request)
        if not origin or origin.rstrip("/").lower() not in allowed:
            return JSONResponse({"error": "This assistant isn't set up for this website."}, status_code=403)
        if pub["status"] != "live" or "handoff" not in pub["build"].get("skills", []):
            return live_error("Messages aren't available here. Please contact the business directly.", 423, origin)
        name, contact, note = body.name.strip(), body.contact.strip(), body.message.strip()
        digits = sum(ch.isdigit() for ch in contact)
        if not name or not note or not (re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", contact) or digits >= 7):
            return live_error("Please add your name, a message, and an email address or phone number.", 422, origin)
        if not customer_message_limits.allow(f"{pub['site_key']}:{client_ip(request)}"):
            return live_error("You've sent a few messages already. The business will get back to you.", 429, origin)
        owner = db.get_user(pub["user_id"])
        profile = public_profile(pub)
        emailed = False
        if owner and mail_ready():
            try:
                send_mail(owner["email"], f"New message from a customer: {name}",
                          f"Someone left a message with {profile['name']}, your AI assistant.\n\n"
                          f"Name: {name}\nHow to reach them: {contact}\n\nMessage:\n{note}\n\n"
                          "Please reply to them directly. You can also see this in Cortex Mods, under Website "
                          "settings for this assistant. Messages are kept for 30 days.")
                emailed = True
            except EmailDeliveryError:
                emailed = False
        pubs.save_customer_message(pub["assistant_id"], name, contact, note, emailed)
        return cors(JSONResponse({"ok": True, "message": "Thanks! Your message was sent. The business will get back to you."}), origin)

    return app


app = create_app()
