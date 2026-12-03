"""Programmatic access: the versioned REST API (/api/v1) and the operator's token routes (/api/tokens).

Two different doors, on purpose:

  /api/tokens   Cookie session, CSRF header, operator only. Create, list and revoke API tokens. Creating
                one needs the authenticator unlock. This is where a person mints access.
  /api/v1/...   Bearer token only. Cookies are never read here, so a browser session can't be tricked into
                calling it, and the CSRF header isn't needed. Every route names the one scope it requires.

The v1 contract (the models below) is deliberately separate from the wizard's internal request shapes, so
the app can change without breaking scripts. The OpenAPI document is generated from this code at
/api/v1/openapi.json; a test fails if the checked-in copy (docs/openapi-v1.json) drifts from it.

Every endpoint body starts with ``authorize``: it is called inside the route (not as a FastAPI dependency)
because the operator lock is a per-request context value, and a dependency runs in a different thread
context than the route that reads it.
"""
import secrets
from types import SimpleNamespace
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from shelf import access
from shelf.accounts import MFA_REQUIRED_MESSAGE, AccountError, clean_build
from shelf.demo import demo_reply
from shelf.execution import (
    CreditsExhausted, DuplicateUsageRequest, ExecutionLimitReached, WorkspaceBudgetExceeded, execute_logged,
)
from shelf.handoff import rule_phrases
from shelf.llm import LLMError
from shelf.publishing import launch_problems
from shelf.tokens import (
    MAX_ACTIVE_TOKENS, OPERATOR_SCOPES, SCOPES, MfaRequired, Principal, TokenError, TokenService, max_ttl_days,
)

API_VERSION = "1.0.0"
BUILD_FIELDS = ("name", "base", "personality", "skills", "knowledge", "guardrails", "integrations")
MAX_APPLY = 25


# --------------------------------------------------------------------------- the v1 contract
class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")      # a typo in a config file is an error, not silently ignored


class KnowledgeItem(Strict):
    type: str = Field(max_length=32)
    label: str = Field(default="", max_length=60)
    text: str = Field(default="", max_length=4000)


class AgentBuild(Strict):
    """What an agent is: its job, personality, skills, knowledge and rules."""
    name: str = Field(default="", max_length=40)
    base: str | None = None
    personality: str | None = None
    skills: list[str] = Field(default_factory=list, max_length=20)
    knowledge: list[KnowledgeItem] = Field(default_factory=list, max_length=20)
    guardrails: list[str] = Field(default_factory=list, max_length=20)
    integrations: list[str] = Field(default_factory=list, max_length=20)


class Agent(BaseModel):
    id: str
    name: str
    build: AgentBuild
    active: bool = Field(description="Read-only. Live status follows the Stripe subscription.")
    workspace_id: int
    billing_status: str
    created_at: float
    updated_at: float


class AgentList(BaseModel):
    agents: list[Agent]


class AgentCreate(Strict):
    build: AgentBuild
    workspace_id: int | None = Field(default=None, description="Defaults to the token owner's own workspace.")


class AgentUpdate(Strict):
    build: AgentBuild


class ApplyEntry(Strict):
    id: str | None = Field(default=None, max_length=64,
                           description="Bind to an existing agent by id. Without it, the agent is found by name.")
    workspace_id: int | None = Field(default=None, description="Defaults to the token owner's own workspace.")
    build: AgentBuild


class ApplyRequest(Strict):
    agents: list[ApplyEntry] = Field(max_length=MAX_APPLY)
    dry_run: bool = Field(default=False, description="Plan only: nothing is written. Needs only agents:read.")


class PlanItem(BaseModel):
    index: int
    action: Literal["create", "update", "noop", "invalid", "conflict", "error"]
    name: str
    id: str | None = None
    workspace_id: int | None = None
    changes: list[str] = Field(default_factory=list, description="Fields that differ from the live agent.")
    message: str | None = None


class ApplyResult(BaseModel):
    dry_run: bool
    ok: bool = Field(description="False if any entry is invalid, ambiguous, or failed to apply.")
    applied: bool = Field(description="True only if the writes were attempted.")
    summary: dict[str, int]
    items: list[PlanItem]


class Msg(Strict):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=1000)


class RunRequest(Strict):
    messages: list[Msg] = Field(min_length=1, max_length=16)
    request_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._:-]{1,128}$",
                                   description="Idempotency key: reusing one returns 409 instead of charging twice.")


class RunResult(BaseModel):
    request_id: str
    exempt: bool = Field(description="True if no credit was charged because the token holds billing:exempt.")
    credits_charged: int = Field(description="Message credits taken from the workspace for this run.")
    reply: str
    answered: bool
    escalate: bool
    escalation_reason: str
    escalation_summary: str


class TokenInfo(BaseModel):
    id: str
    name: str
    scopes: list[str]
    expires_at: float
    operator_access: bool
    billing_exempt: bool


class ErrorBody(BaseModel):
    code: str
    message: str
    fields: list[dict[str, str]] | None = None


class ErrorEnvelope(BaseModel):
    error: ErrorBody


class StatusBody(BaseModel):
    status: str
    action_required: str | None = None


# --------------------------------------------------------------------------- token routes' shapes
class TokenCreateIn(BaseModel):
    name: str = Field(max_length=200)
    scopes: list[str] = Field(max_length=len(SCOPES))
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


def err(status: int, code: str, message: str, headers: dict | None = None, **extra) -> HTTPException:
    return HTTPException(status, detail={"error": {"code": code, "message": message, **extra}}, headers=headers)


def _agent(item: dict) -> dict:
    return {"id": item["id"], "name": item["build"].get("name", ""), "build": item["build"],
            "active": item["active"], "workspace_id": item["workspace_id"],
            "billing_status": item["billing_status"], "created_at": item["created_at"],
            "updated_at": item["updated_at"]}


# --------------------------------------------------------------------------- the router
def register(app: FastAPI, ctx: SimpleNamespace) -> None:
    from web.main import RateLimiter           # imported here: web.main imports this module while it loads

    db, tokens = ctx.db, TokenService(ctx.db)
    use_limits = RateLimiter(per_window=240, window_s=60, per_day=50_000)       # per token
    run_limits = RateLimiter(per_window=20, window_s=60, per_day=2_000)         # per token, AI runs only
    app.state.tokens = tokens

    v1 = FastAPI(title="Circuit11 AI API", version=API_VERSION, docs_url=None, redoc_url=None,
                 openapi_url="/openapi.json", servers=[{"url": "/api/v1"}],
                 description="Programmatic access to agents and runs. Authenticate with an API token: "
                             "`Authorization: Bearer cmt_...`. Create tokens in the operator console.",
                 responses={401: {"model": ErrorEnvelope, "description": "Missing, invalid, expired or revoked token."},
                            403: {"model": ErrorEnvelope, "description": "The token lacks the required scope."},
                            422: {"model": ErrorEnvelope, "description": "The request isn't valid."},
                            429: {"model": ErrorEnvelope, "description": "Too many requests."}})
    app.state.v1_app = v1

    def authorize(request: Request, scope: str | None) -> Principal:
        """Authenticate the bearer token, enforce `scope`, audit the use, and apply the operator lock."""
        access.set_locked_operator(None)
        scheme, _, secret = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not secret.strip():
            raise err(401, "unauthenticated", "Send an API token as 'Authorization: Bearer <token>'.",
                      {"WWW-Authenticate": "Bearer"})
        result = tokens.authenticate(secret.strip())
        if not result.ok:
            if result.token_id:
                tokens.record_denied(result.user_id, result.token_id, result.reason, request.method, request.url.path)
            code, message = {
                "revoked": ("token_revoked", "This token was revoked."),
                "expired": ("token_expired", "This token has expired. Create a new one."),
            }.get(result.reason, ("invalid_token", "This token isn't valid."))
            raise err(401, code, message, {"WWW-Authenticate": "Bearer"})
        principal = result.principal
        if scope is not None and not principal.has(scope):
            tokens.record_denied(principal.user_id, principal.token_id, "insufficient_scope", request.method,
                                 request.url.path, required_scope=scope)
            raise err(403, "insufficient_scope", f"This token needs the '{scope}' scope for that.",
                      required_scope=scope)
        if not use_limits.allow(principal.token_id):
            raise err(429, "rate_limited", "Too many requests. Slow down and retry shortly.",
                      {"Retry-After": str(max(1, int(use_limits.retry_after(principal.token_id))))})
        # The operator's all-workspaces power is off unless this token was explicitly granted it.
        if not principal.operator:
            access.set_locked_operator(principal.user_id)
        # This request has no cookie session, and its only billing identity is this token (Store.billing_exempt).
        access.set_session(None)
        access.set_api_token(principal.user_id, principal.token_id)
        tokens.record_use(principal, scope or "", request.method, request.url.path)
        return principal

    # ----------------------------------------------------------------- errors, in one envelope
    @v1.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        detail = exc.detail
        body = detail if isinstance(detail, dict) and ("error" in detail or "status" in detail) else \
            {"error": {"code": "not_found" if exc.status_code == 404 else "http_error", "message": str(detail)}}
        return JSONResponse(body, status_code=exc.status_code, headers=getattr(exc, "headers", None))

    @v1.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        fields = [{"loc": ".".join(str(p) for p in e["loc"]), "message": str(e["msg"])} for e in exc.errors()]
        return JSONResponse({"error": {"code": "invalid_request", "fields": fields,
                                       "message": "The request body or parameters aren't valid."}}, status_code=422)

    @v1.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        ctx.alerts.server_error(request.method, request.url.path, exc)
        return JSONResponse({"error": {"code": "server_error", "message": "Something went wrong on our side."}},
                            status_code=500)

    def scoped(scope: str | None) -> dict:
        """Document the scope a route needs in the generated OpenAPI."""
        return {"security": [{"bearerAuth": [scope] if scope else []}]}

    # ----------------------------------------------------------------- who am I
    @v1.get("/token", response_model=TokenInfo, operation_id="getToken", tags=["tokens"],
            summary="Describe the token making this call", openapi_extra=scoped(None))
    def whoami(request: Request):
        p = authorize(request, None)
        row = next(t for t in tokens.list(p.user_id) if t["id"] == p.token_id)
        return {"id": p.token_id, "name": p.name, "scopes": sorted(p.scopes), "expires_at": row["expires_at"],
                "operator_access": p.operator, "billing_exempt": p.payment_exempt}

    # ----------------------------------------------------------------- agents
    def agent_or_404(p: Principal, agent_id: str) -> dict:
        item = db.get_assistant(p.user_id, agent_id)
        if not item:
            raise err(404, "agent_not_found", "No agent with that id is visible to this token.")
        return item

    @v1.get("/agents", response_model=AgentList, operation_id="listAgents", tags=["agents"],
            summary="List agents", openapi_extra=scoped("agents:read"))
    def list_agents(request: Request):
        p = authorize(request, "agents:read")
        return {"agents": [_agent(a) for a in db.list_assistants(p.user_id)]}

    @v1.post("/agents", response_model=Agent, status_code=201, operation_id="createAgent", tags=["agents"],
             summary="Create an agent", openapi_extra=scoped("agents:write"))
    def create_agent(request: Request, body: AgentCreate):
        p = authorize(request, "agents:write")
        wid = body.workspace_id
        if wid is not None and not ({"client_owner", "operator"} & db.roles(p.user_id, wid)):
            raise err(404, "workspace_not_found", "No workspace with that id is visible to this token.")
        try:
            return _agent(db.create_assistant(p.user_id, body.build.model_dump(), workspace_id=wid))
        except AccountError as exc:
            raise err(422, "agent_rejected", str(exc)) from None

    @v1.get("/agents/{agent_id}", response_model=Agent, operation_id="getAgent", tags=["agents"],
            summary="Get one agent", openapi_extra=scoped("agents:read"))
    def get_agent(request: Request, agent_id: str):
        return _agent(agent_or_404(authorize(request, "agents:read"), agent_id))

    @v1.put("/agents/{agent_id}", response_model=Agent, operation_id="updateAgent", tags=["agents"],
            summary="Replace an agent's build", openapi_extra=scoped("agents:write"))
    def update_agent(request: Request, agent_id: str, body: AgentUpdate):
        p = authorize(request, "agents:write")
        agent_or_404(p, agent_id)
        try:
            updated = db.update_assistant(p.user_id, agent_id, body.build.model_dump())
        except AccountError as exc:
            raise err(409, "agent_locked", str(exc)) from None
        if not updated:
            raise err(403, "forbidden", "This token's owner can't change that agent.")
        return _agent(updated)

    @v1.delete("/agents/{agent_id}", status_code=204, operation_id="deleteAgent", tags=["agents"],
               summary="Delete an agent", openapi_extra=scoped("agents:write"))
    def delete_agent(request: Request, agent_id: str):
        p = authorize(request, "agents:write")
        agent_or_404(p, agent_id)
        try:
            deleted = db.delete_assistant(p.user_id, agent_id)
        except AccountError as exc:
            raise err(409, "agent_locked", str(exc)) from None
        if not deleted:
            raise err(403, "forbidden", "This token's owner can't delete that agent.")
        return Response(status_code=204)

    # ----------------------------------------------------------------- declarative apply
    def plan_entries(p: Principal, entries: list[ApplyEntry]) -> list[dict]:
        """Decide, for each entry, create / update / noop, without writing anything.

        An agent is found by id when given, else by exact name inside ONE workspace (the entry's, or the
        token owner's own). Names never match across workspaces, so an operator-scoped token can't
        accidentally overwrite a client's agent that happens to share a name."""
        visible = db.list_assistants(p.user_id)
        default_wid = db.workspace_id_for_user(p.user_id)
        items, claimed = [], set()
        for index, entry in enumerate(entries):
            item = {"index": index, "action": "invalid", "name": entry.build.name, "id": entry.id,
                    "workspace_id": entry.workspace_id, "changes": [], "message": None, "_desired": None}
            items.append(item)
            try:
                desired = clean_build(entry.build.model_dump())
            except AccountError as exc:
                item["message"] = str(exc)
                continue
            name = desired["name"].strip()
            if not name:
                item["message"] = "Give the agent a name: apply uses it to find the agent again."
                continue
            existing = None
            if entry.id:
                existing = next((a for a in visible if a["id"] == entry.id), None)
                if not existing:
                    item["message"] = "No agent with that id is visible to this token."
                    continue
                wid = existing["workspace_id"]
                if entry.workspace_id is not None and entry.workspace_id != wid:
                    item["message"] = "That agent isn't in the workspace named in this entry."
                    continue
            else:
                wid = entry.workspace_id if entry.workspace_id is not None else default_wid
                if wid is None or not ({"client_owner", "operator"} & db.roles(p.user_id, wid)):
                    item["message"] = "No workspace is available to create this agent in."
                    continue
                matches = [a for a in visible if a["workspace_id"] == wid and a["build"].get("name") == name]
                if len(matches) > 1:
                    item.update(action="conflict", workspace_id=wid,
                                message=f"{len(matches)} agents in this workspace are named '{name}'. "
                                        "Add an id to say which one you mean.")
                    continue
                existing = matches[0] if matches else None
            key = ("id", existing["id"]) if existing else ("name", wid, name)
            if key in claimed:
                item.update(action="conflict", workspace_id=wid,
                            message="Another entry in this file refers to the same agent.")
                continue
            claimed.add(key)
            item.update(workspace_id=wid, name=name, _desired=desired)
            if not existing:
                item["action"] = "create"
                continue
            item["id"] = existing["id"]
            try:
                current = clean_build(existing["build"])
            except AccountError:
                current = existing["build"]
            item["changes"] = [f for f in BUILD_FIELDS if desired.get(f) != current.get(f)]
            item["action"] = "update" if item["changes"] else "noop"
        return items

    @v1.post("/agents/apply", response_model=ApplyResult, operation_id="applyAgents", tags=["agents"],
             summary="Make these agents exist exactly as written (idempotent)",
             description="Declarative apply. Each entry is matched to an existing agent (by id, else by name in "
                         "one workspace) and created or updated only if it differs, so applying the same file "
                         "twice changes nothing the second time. Nothing is deleted. With `dry_run` it only "
                         "reports the plan and needs just `agents:read`; otherwise it needs `agents:write`. "
                         "If any entry is invalid or ambiguous, nothing is written (422).",
             responses={409: {"model": ApplyResult, "description": "Some writes failed; see each item."},
                        422: {"model": ApplyResult, "description": "Nothing was written: an entry is invalid."}},
             openapi_extra=scoped("agents:write"))
    def apply_agents(request: Request, body: ApplyRequest):
        p = authorize(request, "agents:read" if body.dry_run else "agents:write")
        items = plan_entries(p, body.agents)
        blocked = any(i["action"] in ("invalid", "conflict") for i in items)
        applied = False
        if not body.dry_run and not blocked:
            applied = True
            for item in items:
                if item["action"] not in ("create", "update"):
                    continue
                try:
                    if item["action"] == "create":
                        item["id"] = db.create_assistant(p.user_id, item["_desired"],
                                                         workspace_id=item["workspace_id"])["id"]
                    elif not db.update_assistant(p.user_id, item["id"], item["_desired"]):
                        raise AccountError("This token's owner can't change that agent.")
                except AccountError as exc:
                    item.update(action="error", message=str(exc))
        for item in items:
            item.pop("_desired", None)
        summary: dict[str, int] = {}
        for item in items:
            summary[item["action"]] = summary.get(item["action"], 0) + 1
        failed = any(i["action"] == "error" for i in items)
        result = {"dry_run": body.dry_run, "ok": not blocked and not failed, "applied": applied,
                  "summary": summary, "items": items}
        status = 422 if (blocked and not body.dry_run) else 409 if failed else 200
        return JSONResponse(result, status_code=status)

    # ----------------------------------------------------------------- runs
    @v1.post("/agents/{agent_id}/runs", response_model=RunResult, operation_id="runAgent", tags=["runs"],
             summary="Send messages to an agent and get its reply",
             description="Synchronous and stateless: the reply is returned, and nothing about the conversation is "
                         "stored. Uses one message credit on managed workspaces (refunded if the run fails), unless "
                         "the token holds `billing:exempt`. Spend ceilings and step/token/time limits always apply.",
             responses={402: {"model": StatusBody, "description": "The workspace is out of message credits."},
                        409: {"model": StatusBody, "description": "That request_id was already processed."},
                        429: {"model": StatusBody, "description": "A step, token, time or spend limit was reached."},
                        503: {"model": ErrorEnvelope, "description": "The AI provider isn't available."}},
             openapi_extra=scoped("runs:execute"))
    def run_agent(request: Request, agent_id: str, body: RunRequest):
        p = authorize(request, "runs:execute")
        item = agent_or_404(p, agent_id)
        wid, build = item["workspace_id"], item["build"]
        if body.messages[-1].role != "user":
            raise err(422, "invalid_request", "The last message must be from the user.")
        problems = launch_problems(build)
        if problems:
            raise err(422, "agent_not_ready", " ".join(problems))
        if not run_limits.allow(p.token_id):
            raise err(429, "rate_limited", "Too many runs. Slow down and retry shortly.",
                      {"Retry-After": str(max(1, int(run_limits.retry_after(p.token_id))))})
        if not ctx.ai_available("live_chat"):
            raise err(503, "ai_unavailable", "The AI provider isn't available right now.")
        supplied = body.request_id or secrets.token_urlsafe(18)
        request_id = f"v1run:{agent_id}:{supplied}"
        settings = ctx.inbox.settings(wid) or {}
        full = ctx.inbox.full_build(wid, agent_id) or build
        rules = ctx.inbox.risk_rules_for_agent(agent_id)
        restricted = [", ".join(rule_phrases(r)) for r in rules if r["mode"] == "escalate" and rule_phrases(r)]
        messages = [m.model_dump() for m in body.messages]
        try:
            result = execute_logged(
                db, p.user_id, agent_id, request_id, "live_chat", ctx.user_daily_budget_usd(), ctx.make_llm,
                lambda llm: demo_reply(full, messages, llm, live=True, restricted_topics=restricted,
                                       disclosure=settings.get("ai_disclosure_text", "")),
                ctx.request_reserve_usd(), workspace_id=wid,
            )          # credits are metered by the store, which alone decides exemption (Store.billing_exempt)
        except CreditsExhausted:
            return JSONResponse({"status": "credits_exhausted", "action_required": "upgrade_tier"}, status_code=402)
        except DuplicateUsageRequest:
            return JSONResponse({"status": "request_already_processed"}, status_code=409)
        except ExecutionLimitReached as exc:
            return JSONResponse({"status": exc.status}, status_code=429)
        except WorkspaceBudgetExceeded:
            return JSONResponse({"status": "budget_reached"}, status_code=429)
        except LLMError:
            raise err(503, "ai_unavailable", "The AI provider hit a problem. Try again in a moment.") from None
        billing = db.run_billing(wid, request_id)
        return {"request_id": supplied, "exempt": billing["exempt"], "credits_charged": billing["credits_charged"],
                "reply": result["reply"], "answered": bool(result["answered"]),
                "escalate": bool(result["escalate"]), "escalation_reason": result["escalation_reason"],
                "escalation_summary": result["escalation_summary"]}

    def openapi() -> dict[str, Any]:
        if v1.openapi_schema:
            return v1.openapi_schema
        schema = get_openapi(title=v1.title, version=v1.version, description=v1.description, routes=v1.routes,
                             servers=v1.servers)
        schema.setdefault("components", {}).setdefault("securitySchemes", {})["bearerAuth"] = {
            "type": "http", "scheme": "bearer",
            "description": "An API token (cmt_...) created in the operator console. Each operation lists the "
                           "scope it needs.",
        }
        schema["x-scopes"] = {name: {"description": text, "operator_level": name in OPERATOR_SCOPES}
                              for name, text in SCOPES.items()}
        v1.openapi_schema = schema
        return schema

    v1.openapi = openapi        # type: ignore[method-assign]
    app.mount("/api/v1", v1)

    # ================================================================= operator's token routes (cookie session)
    def operator(request: Request) -> dict:
        user = ctx.require_user(request)
        if not db.is_operator(user["id"]):
            raise HTTPException(404, "Not found.")        # only the operator has tokens; everyone else sees nothing
        return user

    @app.get("/api/tokens/scopes")
    def token_scopes(request: Request):
        operator(request)
        return {"scopes": [{"name": n, "description": d, "operator_level": n in OPERATOR_SCOPES,
                            "max_days": max_ttl_days([n])} for n, d in SCOPES.items()],
                "max_active_tokens": MAX_ACTIVE_TOKENS}

    @app.get("/api/tokens")
    def list_tokens(request: Request):
        user = operator(request)
        return {"tokens": tokens.list(user["id"])}

    @app.post("/api/tokens", status_code=201)
    def create_token(request: Request, body: TokenCreateIn):
        """Creating a token is an operator power: it needs the authenticator unlock. The secret is returned
        once, in this response only."""
        user = operator(request)
        try:
            secret, record = tokens.mint(user["id"], body.name, body.scopes, body.expires_in_days,
                                         operator_unlocked=ctx.operator_unlocked(request))
        except MfaRequired:
            raise HTTPException(403, MFA_REQUIRED_MESSAGE) from None
        except TokenError as exc:
            raise HTTPException(400, str(exc)) from None
        return JSONResponse({"token": secret, **record}, status_code=201, headers={"Cache-Control": "no-store"})

    @app.delete("/api/tokens/{token_id}")
    def revoke_token(request: Request, token_id: str):
        """Revoking is always allowed, even while locked: it only ever removes access."""
        user = operator(request)
        if not tokens.revoke(user["id"], token_id):
            raise HTTPException(404, "That token isn't yours.")
        return {"ok": True}
