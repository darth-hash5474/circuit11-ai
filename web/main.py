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

from shelf.catalog import Build, catalog, quote, readiness, validate
from shelf.demo import demo_reply
from shelf.llm import LLM, BudgetExceeded, ClaudeLLM, LLMError, SpendLedger
from shelf.tech import ask_tech

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REQUEST_RESERVE_USD = 0.10   # headroom a single AI request needs before it starts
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
               limiter: RateLimiter | None = None) -> FastAPI:
    load_dotenv()
    ledger = budget or SpendLedger.from_env()
    limits = limiter or RateLimiter()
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

    def guard_ai(request: Request) -> JSONResponse | None:
        who = request.client.host if request.client else "unknown"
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
        if request.url.path.startswith("/api/") and request.method == "POST" and request.headers.get("x-agentshelf") != "1":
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

    @app.post("/api/quote")
    def post_quote(body: BuildIn):
        """Validate and price a build. The browser shows the same math; this is the source of truth."""
        build = body.to_build()
        return {"problems": validate(build), "quote": quote(build), "readiness": readiness(build)}

    @app.post("/api/tech")
    def tech(request: Request, body: ChatIn):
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
