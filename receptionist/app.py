"""The receptionist: a chat box for a small business's website that answers from what the business told us and passes
anything it can't handle to the owner as a message. Two parts:

- the public part (widget, chat, leave-a-message), keyed by each business's site key;
- the operator part (set up businesses, copy the embed code, read what visitors said), behind the circuit11.com sign-in."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time
import urllib.parse
from collections import defaultdict, deque
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.concurrency import run_in_threadpool

from . import mailer, sso
from .config import Config, load
from .db import Db
from .llm import ClaudeLLM, LLMError

HERE = Path(__file__).parent
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
PUBLIC_PREFIXES = ("/api/public/",)
PUBLIC_PATHS = {"/widget.js", "/health", "/sso"}
CONV = re.compile(r"^[A-Za-z0-9_-]{8,40}$")
CONTACT = re.compile(r"^(?:[^@\s]+@[^@\s]+\.[A-Za-z]{2,}|[+()\-.\d\s]{7,30})$")
RETENTION_DAYS = 90


def _stable_secret(data_dir: Path) -> str:
    path = data_dir / ".csrf_secret"
    try:
        value = path.read_text().strip()
        if len(value) == 32:
            return value
    except FileNotFoundError:
        pass
    data_dir.mkdir(parents=True, exist_ok=True)
    value = secrets.token_hex(16)
    path.write_text(value)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return value


def make_app(cfg: Config | None = None, db: Db | None = None, llm=None, send_mail=None) -> FastAPI:
    cfg = cfg or load()
    db = db or Db(cfg.data_dir / "receptionist.db")
    send_mail = send_mail or (lambda to, subject, text, reply_to=None: mailer.send(cfg, to, subject, text, reply_to))
    base = cfg.base_path
    token = _stable_secret(cfg.data_dir)
    sso_secret = os.environ.get("SSO_SECRET", "")
    operator_email = os.environ.get("OPERATOR_EMAIL", "").strip().lower()
    login_url = os.environ.get("LOGIN_URL", "https://circuit11.com/dashboard")
    audience = os.environ.get("SSO_AUDIENCE", "receptionist")
    if sso_secret and (len(sso_secret) < 32 or not operator_email):
        raise SystemExit("SSO_SECRET (32+ characters) and OPERATOR_EMAIL must both be set to use dashboard sign-in.")
    allowed_hosts = LOCAL_HOSTS | {h.strip() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()}
    env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"]))
    seen: dict[str, deque] = defaultdict(deque)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def csrf() -> str:
        return hmac.new(token.encode(), b"form", hashlib.sha256).hexdigest()

    def check_csrf(value: str) -> None:
        if not hmac.compare_digest(value, csrf()):
            raise HTTPException(403, "Expired form. Go back, refresh the page and try again.")

    def page(name: str, **ctx) -> HTMLResponse:
        return HTMLResponse(env.get_template(name).render(csrf=csrf(), base=base, cfg=cfg, **ctx))

    def back(url: str, msg: str = "", bad: bool = False) -> RedirectResponse:
        extra = f"?msg={urllib.parse.quote(msg)}&bad={int(bad)}" if msg else ""
        return RedirectResponse(base + url + extra, status_code=303)

    def cors(response: Response) -> Response:
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Access-Control-Allow-Headers"] = "content-type"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        return response

    def visitor_id(request: Request) -> str:
        return request.headers.get("fly-client-ip") or (request.headers.get("x-forwarded-for", "").split(",")[0].strip()) or (request.client.host if request.client else "?")

    def too_fast(request: Request, key: str) -> bool:
        now = time.time()
        q = seen[f"{visitor_id(request)}|{key}"]
        while q and q[0] < now - 600:
            q.popleft()
        if len(q) >= cfg.messages_per_visitor:
            return True
        q.append(now)
        if len(seen) > 5000:          # keep memory bounded
            for k in [k for k, v in seen.items() if not v or v[-1] < now - 600]:
                seen.pop(k, None)
        return False

    def get_llm():
        return llm or ClaudeLLM(cfg.claude_key, cfg.claude_model, db, cfg.daily_model_calls)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        raw_host = request.headers.get("host", "")
        host = "[::1]" if raw_host.startswith("[") else raw_host.rsplit(":", 1)[0]
        path = request.url.path
        public = path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)
        if host not in allowed_hosts and not (public and request.method in ("GET", "POST", "OPTIONS")):
            return HTMLResponse("Not allowed.", status_code=403)      # the public part answers any website; the admin part only its own host
        if not public:
            if sso_secret and sso.read_session(request.cookies.get(sso.COOKIE), sso_secret, operator_email) is None:
                return HTMLResponse(f'<p style="font:16px system-ui;max-width:32em;margin:15vh auto">Sign in through your dashboard: '
                                    f'<a href="{login_url}">{login_url}</a>, then open the receptionist tool.</p>', status_code=401)
            if request.method == "POST":
                origin = request.headers.get("origin")
                if origin and origin != "null" and urllib.parse.urlparse(origin).hostname not in allowed_hosts | {"::1"}:
                    return HTMLResponse("Not allowed.", status_code=403)
        response = await call_next(request)
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if not public:
            response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        return response

    # ------------------------------------------------------------------ public: what the website's visitors use
    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/widget.js")
    def widget():
        return cors(FileResponse(HERE / "static" / "widget.js", media_type="application/javascript",
                                 headers={"Cache-Control": "public, max-age=300"}))

    @app.options("/api/public/{rest:path}")
    def preflight(rest: str):
        return cors(Response(status_code=204))

    @app.get("/api/public/business")
    def public_business(key: str = ""):
        b = db.by_key(key)
        if not b:
            return cors(JSONResponse({"error": "This assistant isn't available."}, status_code=404))
        greeting = b["greeting"] or f"Hi! I'm {b['name']}'s website assistant (an AI). How can I help?"
        return cors(JSONResponse({"name": b["name"], "greeting": greeting}))

    @app.post("/api/public/chat")
    async def public_chat(request: Request):
        try:
            data = await request.json()
        except ValueError:
            data = {}
        b = db.by_key(str(data.get("key", "")))
        message = " ".join(str(data.get("message", "")).split())[:1000]
        if not b or not message:
            return cors(JSONResponse({"error": "That didn't work."}, status_code=400))
        conv = str(data.get("conv", ""))
        conv = conv if CONV.match(conv) else secrets.token_urlsafe(12)
        if too_fast(request, b["site_key"]) or db.usage_today(f"chat:{b['id']}") >= cfg.daily_chats_per_business:
            return cors(JSONResponse({"error": "Lots of messages right now. Please try again in a few minutes, or leave a message for the team.",
                                      "needs_person": True, "conv": conv}, status_code=429))
        db.bump_usage(f"chat:{b['id']}")
        history = db.history(b["id"], conv)
        try:
            out = await run_in_threadpool(get_llm().reply, b, history, message)
        except LLMError as exc:
            return cors(JSONResponse({"error": str(exc), "needs_person": True, "conv": conv}, status_code=503))
        db.add_message(b["id"], conv, "user", message)
        db.add_message(b["id"], conv, "assistant", out["reply"])
        return cors(JSONResponse({"reply": out["reply"], "needs_person": out["needs_person"], "conv": conv}))

    @app.post("/api/public/handoff")
    async def public_handoff(request: Request):
        try:
            data = await request.json()
        except ValueError:
            data = {}
        b = db.by_key(str(data.get("key", "")))
        name = " ".join(str(data.get("name", "")).split())[:100]
        contact = " ".join(str(data.get("contact", "")).split())[:200]
        message = str(data.get("message", "")).strip()[:2000]
        if not b or not message or not CONTACT.match(contact):
            return cors(JSONResponse({"error": "Please add a message and an email address or phone number."}, status_code=400))
        if too_fast(request, b["site_key"] + "|m") or db.usage_today(f"handoff:{b['id']}") >= 30:
            return cors(JSONResponse({"error": "Too many messages right now. Please try again later."}, status_code=429))
        db.bump_usage(f"handoff:{b['id']}")
        conv = str(data.get("conv", ""))
        hid = db.add_handoff(b["id"], conv if CONV.match(conv) else "", name, contact, message)
        lines = [f"Someone left a message through the assistant on your website.", "", f"Name: {name or '(not given)'}", f"Contact: {contact}",
                 "", message]
        recent = db.history(b["id"], conv, 8) if CONV.match(conv) else []
        if recent:
            lines += ["", "The conversation so far:"] + [f"{'Visitor' if m['role'] == 'user' else 'Assistant'}: {m['text']}" for m in recent]
        emailed = False
        try:
            send_mail(b["owner_email"], f"New message for {b['name']} from your website", "\n".join(lines),
                      contact if "@" in contact else None)
            db.mark_emailed(hid)
            emailed = True
        except mailer.MailError:
            pass                       # it is saved; the operator page shows it either way
        return cors(JSONResponse({"ok": True, "emailed": emailed}))

    # ------------------------------------------------------------------ operator: set up businesses
    @app.get("/", response_class=HTMLResponse)
    def home(msg: str = "", bad: int = 0):
        db.delete_old_messages(RETENTION_DAYS)
        return page("home.html", businesses=db.businesses(), msg=msg, bad=bad)

    @app.post("/businesses")
    def create(name: str = Form(...), owner_email: str = Form(...), csrf: str = Form("")):
        check_csrf(csrf)
        if not name.strip() or not CONTACT.match(owner_email.strip()) or "@" not in owner_email:
            return back("/", "Add the business name and the owner's email address.", True)
        bid = db.add_business(name.strip()[:100], owner_email.strip().lower()[:200])
        return back(f"/businesses/{bid}", "Created. Add what the assistant should know, then copy the embed code.")

    def business_or_404(bid: int) -> dict:
        b = db.business(bid)
        if not b:
            raise HTTPException(404)
        return b

    @app.get("/businesses/{bid}", response_class=HTMLResponse)
    def business_page(bid: int, msg: str = "", bad: int = 0):
        b = business_or_404(bid)
        script = f'<script src="{cfg.public_url}{base}/widget.js" data-key="{b["site_key"]}" defer></script>'
        return page("business.html", b=b, script=script, handoffs=db.handoffs(bid), convs=db.recent_conversations(bid), msg=msg, bad=bad)

    @app.post("/businesses/{bid}")
    def save(bid: int, name: str = Form(...), owner_email: str = Form(...), facts: str = Form(""), greeting: str = Form(""),
             active: str = Form(""), csrf: str = Form("")):
        check_csrf(csrf)
        business_or_404(bid)
        if not name.strip() or "@" not in owner_email:
            return back(f"/businesses/{bid}", "The name and a valid owner email are required.", True)
        db.update_business(bid, name=name.strip()[:100], owner_email=owner_email.strip().lower()[:200], facts=facts.strip()[:6000],
                           greeting=" ".join(greeting.split())[:300], active=1 if active else 0)
        return back(f"/businesses/{bid}", "Saved.")

    @app.post("/businesses/{bid}/new-key")
    def new_key(bid: int, csrf: str = Form("")):
        check_csrf(csrf)
        business_or_404(bid)
        db.new_key(bid)
        return back(f"/businesses/{bid}", "New embed code made. The old one has stopped working: paste the new one on the site.")

    @app.post("/businesses/{bid}/delete")
    def delete(bid: int, csrf: str = Form("")):
        check_csrf(csrf)
        business_or_404(bid)
        db.delete_business(bid)
        return back("/", "Deleted, with its conversations and messages.")

    @app.get("/sso")
    def sso_login(request: Request, token: str = ""):
        claims = sso.verify_token(token, sso_secret, audience, operator_email, db) if sso_secret else None
        if not claims:
            return HTMLResponse("That sign-in link expired or was already used. Open the receptionist again from your dashboard.", status_code=401)
        value, ttl = sso.make_session(sso_secret, claims["sub"], claims["sx"])
        response = RedirectResponse(base + "/", status_code=303)
        response.set_cookie(sso.COOKIE, value, max_age=ttl, httponly=True, samesite="lax", path=base or "/",
                            secure=request.url.hostname not in LOCAL_HOSTS)
        return response

    return app


def main() -> None:
    import uvicorn
    host = os.environ.get("HOST", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost") and not os.environ.get("SSO_SECRET"):
        raise SystemExit("Refusing to listen beyond this computer without SSO_SECRET and OPERATOR_EMAIL set.")
    uvicorn.run(make_app(), host=host, port=int(os.environ.get("PORT", "8080")), proxy_headers=True)


