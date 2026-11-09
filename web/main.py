"""AgentShelf web app: the workshop page plus a small JSON API.

    uvicorn web.main:app --reload        then open http://127.0.0.1:8000

AI endpoints (the Tech and the Demo Booth) cost money per message, so every request passes:
a custom header (blocks cross-site requests), size limits, a per-visitor rate limit, and the
daily spend cap. No key or no budget -> 503 with fallback=true; the page then uses its
simulated replies.
"""
import os
import threading
import time
from pathlib import Path
from typing import Callable, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from shelf.accounts import AccountError, Store
from shelf.catalog import Build, catalog, quote, readiness, validate
from shelf.demo import demo_reply
from shelf.llm import LLM, BudgetExceeded, ClaudeLLM, LLMError, SpendLedger
from shelf.tech import ask_tech

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REQUEST_RESERVE_USD = 0.10   # headroom a single AI request needs before it starts
SESSION_COOKIE = "shelf_session"
ON_BREAK = "The setup helper isn't available right now. You can keep building, and the test drive will use practice replies."


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Git-ignored .env in the project root (KEY=VALUE lines). Real env vars win."""
    if not path.is_file():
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
               limiter: RateLimiter | None = None, store: Store | None = None) -> FastAPI:
    load_dotenv()
    ledger = budget or SpendLedger.from_env()
    limits = limiter or RateLimiter()
    db = store or Store.from_env()
    login_limits = RateLimiter(per_window=10, window_s=900, per_day=100)   # failed logins per IP
    signup_limits = RateLimiter(per_window=5, window_s=3600, per_day=20)   # signups per IP
    secure_cookie = os.environ.get("AGENTSHELF_SECURE_COOKIES") == "1"
    shared: dict = {}
    app = FastAPI(title="AgentShelf", docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    def ai_available() -> bool:
        if llm_factory is None and not os.environ.get("ANTHROPIC_API_KEY"):
            return False
        try:
            ledger.check(REQUEST_RESERVE_USD)
        except BudgetExceeded:
            return False
        return True

    def make_llm() -> LLM:
        if llm_factory:
            return llm_factory()
        if "client" not in shared:
            import anthropic
            shared["client"] = anthropic.Anthropic(timeout=60.0, max_retries=2)
        return ClaudeLLM(budget=ledger, client=shared["client"])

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
                and request.headers.get("x-agentshelf") != "1"):
            return JSONResponse({"error": "missing x-agentshelf header"}, status_code=403)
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

    @app.post("/api/auth/logout")
    def logout(request: Request):
        db.end_session(request.cookies.get(SESSION_COOKIE))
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
        return {"assistants": db.list_assistants(require_user(request)["id"])}

    @app.post("/api/assistants", status_code=201)
    def create_assistant(request: Request, body: AssistantIn):
        user = require_user(request)
        try:
            return db.create_assistant(user["id"], body.build_dict())
        except AccountError as exc:
            raise HTTPException(400, str(exc)) from None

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
        if not db.delete_assistant(require_user(request)["id"], aid):
            raise HTTPException(404, "That assistant isn't on your shelf.")
        return {"ok": True}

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

    return app


app = create_app()
