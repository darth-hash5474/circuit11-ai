"""API tokens and the /api/v1 surface: scopes, expiry, revocation, MFA-gated minting, operator isolation,
credit metering, declarative apply, audit, and the generated OpenAPI document."""
import hashlib
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from shelf import mfa, tokens as tokens_mod
from shelf.accounts import MFA_REQUIRED_MESSAGE, Store
from shelf.catalog import LOCKED_GUARDRAILS
from shelf.llm import FakeLLM, LLMError, SpendLedger
from shelf.tokens import TokenService
from web.main import create_app

H = {"x-cortexmods": "1"}
PW = "correct horse 42"
OP = "operator@example.com"
OWNER = "owner@example.com"
READY = {"name": "Snip", "base": "scheduler", "personality": "friendly", "skills": ["book_meetings", "handoff"],
         "knowledge": [{"type": "faq", "label": "Hours", "text": "Open 9-6 Tue-Sat."}],
         "guardrails": list(LOCKED_GUARDRAILS), "integrations": []}
REPLY = {"reply": "We're open 9-6.", "used_knowledge": [], "skills_used": [], "guardrails_triggered": []}


def build(name="Snip", **over):
    return {**READY, "name": name, **over}


class World:
    def __init__(self, tmp_path):
        self.llm = FakeLLM([])
        self.store = Store(tmp_path / "shelf.db")
        self.app = create_app(llm_factory=lambda: self.llm, budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=50),
                              store=self.store, mailer=lambda to, subject, text: None,
                              alert_background=False, background_jobs=False)
        self.owner = self.signup(OWNER)
        self.owner_id = self.owner.get("/api/me").json()["user"]["id"]
        self.owner_wid = self.store.workspace_id_for_user(self.owner_id)
        self.signup(OP)                       # the configured operator, granted membership in every workspace
        self._unlocked = None

    def signup(self, email) -> TestClient:
        c = TestClient(self.app)
        assert c.post("/api/auth/signup", json={"email": email, "password": PW}, headers=H).status_code == 201
        return c

    def login(self, email=OP) -> TestClient:
        c = TestClient(self.app)
        assert c.post("/api/auth/login", json={"email": email, "password": PW}, headers=H).status_code == 200
        return c

    def locked(self) -> TestClient:
        return self.login()

    def unlocked(self) -> TestClient:
        """An operator session that has entered its authenticator code."""
        op = self.login()
        secret = op.post("/api/auth/mfa/begin", json={"password": PW}, headers=H).json()["secret"]
        assert op.post("/api/auth/mfa/confirm", json={"code": mfa.code_at(secret)}, headers=H).status_code == 200
        return op

    def mint(self, scopes, days=None, client=None, name="ci"):
        client = client or self._unlocked or self.unlocked()
        self._unlocked = client
        body = {"name": name, "scopes": list(scopes)}
        if days is not None:
            body["expires_in_days"] = days
        r = client.post("/api/tokens", json=body, headers=H)
        assert r.status_code == 201, r.text
        return r.json()

    def api(self, secret=None) -> TestClient:
        """A client that only ever sends a bearer token: no cookies, no CSRF header."""
        c = TestClient(self.app)
        if secret:
            c.headers["Authorization"] = f"Bearer {secret}"
        return c

    def agent(self, name="Snip"):
        """An agent in the owner's workspace, created through the owner's own session."""
        r = self.owner.post("/api/assistants", json={"build": build(name)}, headers=H)
        assert r.status_code == 201, r.text
        return r.json()

    def make_managed(self, credits: int, wid: int | None = None):
        with self.store._conn() as c:
            c.execute("UPDATE workspaces SET managed_by_operator = 1, message_credits_remaining = ? WHERE id = ?",
                      (credits, wid or self.owner_wid))

    def credits(self, wid: int | None = None) -> int:
        with self.store._conn() as c:
            return c.execute("SELECT message_credits_remaining FROM workspaces WHERE id = ?",
                             (wid or self.owner_wid,)).fetchone()[0]

    def audit(self, prefix="token."):
        with self.store._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM audit_log WHERE action LIKE ? ORDER BY id",
                                               (prefix + "%",))]


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("CORTEXMODS_OPERATOR_EMAIL", OP)
    monkeypatch.delenv("CORTEXMODS_REQUIRE_OPERATOR_MFA", raising=False)
    monkeypatch.delenv("CORTEXMODS_MFA_WINDOW_S", raising=False)
    monkeypatch.delenv("CORTEXMODS_TOKEN_MAX_DAYS", raising=False)
    monkeypatch.delenv("CORTEXMODS_OPERATOR_TOKEN_MAX_DAYS", raising=False)
    return World(tmp_path)


def code_of(r):
    return r.json()["error"]["code"]


# =========================================================================== minting needs the unlock
def test_a_locked_operator_cannot_create_a_token(world):
    op = world.locked()
    r = op.post("/api/tokens", json={"name": "ci", "scopes": ["agents:read"]}, headers=H)
    assert r.status_code == 403 and r.json()["detail"] == MFA_REQUIRED_MESSAGE
    assert op.get("/api/tokens").json()["tokens"] == []


def test_an_operator_level_scope_cannot_be_minted_while_locked(world):
    op = world.locked()
    for scope in ("operator:access", "billing:exempt"):
        r = op.post("/api/tokens", json={"name": "x", "scopes": [scope]}, headers=H)
        assert r.status_code == 403 and r.json()["detail"] == MFA_REQUIRED_MESSAGE
    assert op.get("/api/tokens").json()["tokens"] == []


def test_the_service_itself_refuses_to_mint_without_the_unlock(world):
    svc = TokenService(world.store)
    user_id = world.locked().get("/api/me").json()["user"]["id"]
    assert world.store.is_operator(user_id)
    with pytest.raises(tokens_mod.MfaRequired):
        svc.mint(user_id, "ci", ["agents:read"], operator_unlocked=False)
    assert svc.mint(user_id, "ci", ["agents:read"], operator_unlocked=True)[0].startswith("cmt_")
    with pytest.raises(tokens_mod.TokenError):
        svc.mint(world.owner_id, "ci", ["agents:read"], operator_unlocked=True)     # not the operator


def test_ordinary_users_and_visitors_cannot_see_or_use_the_token_routes(world):
    assert world.owner.get("/api/tokens").status_code == 404
    assert world.owner.post("/api/tokens", json={"name": "x", "scopes": ["agents:read"]}, headers=H).status_code == 404
    assert TestClient(world.app).get("/api/tokens").status_code == 401


def test_an_unlocked_operator_gets_the_secret_once_and_only_its_hash_is_stored(world):
    made = world.mint(["agents:read", "agents:write"], days=10)
    secret = made["token"]
    assert secret.startswith("cmt_") and made["status"] == "active" and made["scopes"] == ["agents:read", "agents:write"]
    assert made["expires_at"] == pytest.approx(time.time() + 10 * 86400, abs=60)
    listed = world._unlocked.get("/api/tokens").json()["tokens"]
    assert [t["id"] for t in listed] == [made["id"]] and "token" not in listed[0]
    assert secret not in json.dumps(listed)
    with world.store._conn() as c:
        row = c.execute("SELECT * FROM api_tokens").fetchone()
    assert row["token_hash"] == hashlib.sha256(secret.encode()).hexdigest()
    assert secret not in json.dumps([tuple(row)])


def test_expiry_and_scope_rules_are_validated(world):
    op = world.unlocked()
    def post(**body):
        return op.post("/api/tokens", json={"name": "x", "scopes": ["agents:read"], **body}, headers=H)
    assert post(expires_in_days=366).status_code == 400
    assert post(expires_in_days=0).status_code == 422
    assert post(scopes=[]).status_code == 400
    assert post(scopes=["agents:*"]).status_code == 400 and post(scopes=["admin"]).status_code == 400
    assert post(name="   ").status_code == 400
    # Operator-level scopes live shorter.
    assert post(scopes=["operator:access"], expires_in_days=8).status_code == 400
    assert post(scopes=["operator:access"], expires_in_days=7).status_code == 201
    assert post(scopes=["agents:read", "billing:exempt"], expires_in_days=30).status_code == 400
    # Default lifetime when none is given.
    assert post().json()["expires_at"] == pytest.approx(time.time() + 30 * 86400, abs=60)


def test_a_token_can_never_create_tokens(world):
    secret = world.mint(ORDINARY)["token"]
    r = world.api(secret).post("/api/tokens", json={"name": "x", "scopes": ["agents:read"]}, headers=H)
    assert r.status_code == 401                          # /api/tokens wants a cookie session, never a bearer


def test_a_browser_session_cannot_call_the_v1_api(world):
    world.mint(["agents:read"])
    r = world._unlocked.get("/api/v1/agents")            # the operator's unlocked cookie, but no bearer token
    assert r.status_code == 401 and code_of(r) == "unauthenticated"
    assert r.headers["www-authenticate"] == "Bearer"


# =========================================================================== authentication states
def test_missing_malformed_and_unknown_tokens_are_refused(world):
    api = world.api()
    assert code_of(api.get("/api/v1/agents")) == "unauthenticated"
    assert code_of(api.get("/api/v1/agents", headers={"Authorization": "Basic abc"})) == "unauthenticated"
    for bad in ("nonsense", "cmt_zzzzzzzz_" + "a" * 43, "cmt_00000000_" + "a" * 43):
        r = api.get("/api/v1/agents", headers={"Authorization": f"Bearer {bad}"})
        assert r.status_code == 401 and code_of(r) == "invalid_token", bad


def test_a_token_with_a_tampered_secret_is_refused(world):
    secret = world.mint(["agents:read"])["token"]
    forged = secret[:-1] + ("A" if secret[-1] != "A" else "B")
    assert world.api(forged).get("/api/v1/agents").status_code == 401
    assert world.api(secret).get("/api/v1/agents").status_code == 200


def test_an_expired_token_is_refused(world):
    made = world.mint(["agents:read"])
    assert world.api(made["token"]).get("/api/v1/agents").status_code == 200
    with world.store._conn() as c:
        c.execute("UPDATE api_tokens SET expires_at = ? WHERE id = ?", (time.time() - 1, made["id"]))
    r = world.api(made["token"]).get("/api/v1/agents")
    assert r.status_code == 401 and code_of(r) == "token_expired"
    assert world._unlocked.get("/api/tokens").json()["tokens"][0]["status"] == "expired"


def test_a_revoked_token_stops_working_at_once(world):
    made = world.mint(["agents:read"])
    api = world.api(made["token"])
    assert api.get("/api/v1/agents").status_code == 200
    assert world._unlocked.delete(f"/api/tokens/{made['id']}", headers=H).status_code == 200
    r = api.get("/api/v1/agents")
    assert r.status_code == 401 and code_of(r) == "token_revoked"
    assert world._unlocked.delete(f"/api/tokens/{made['id']}", headers=H).status_code == 200      # idempotent
    assert world._unlocked.delete("/api/tokens/deadbeef", headers=H).status_code == 404


def test_revoking_works_even_for_a_locked_session(world):
    made = world.mint(["agents:read"])
    locked = world.locked()
    assert locked.delete(f"/api/tokens/{made['id']}", headers=H).status_code == 200
    assert world.api(made["token"]).get("/api/v1/agents").status_code == 401


def test_a_token_dies_when_its_owner_is_no_longer_the_operator(world):
    secret = world.mint(["agents:read"])["token"]
    with world.store._conn() as c:
        c.execute("DELETE FROM memberships WHERE role = 'operator'")
    r = world.api(secret).get("/api/v1/agents")
    assert r.status_code == 401 and code_of(r) == "invalid_token"


# =========================================================================== the scope gate
ENDPOINTS = [
    # (name, scope needed, how to call it given an agent id)
    ("list", "agents:read", lambda api, aid: api.get("/api/v1/agents")),
    ("get", "agents:read", lambda api, aid: api.get(f"/api/v1/agents/{aid}")),
    ("create", "agents:write", lambda api, aid: api.post("/api/v1/agents", json={"build": build("New")})),
    ("update", "agents:write", lambda api, aid: api.put(f"/api/v1/agents/{aid}", json={"build": build("Renamed")})),
    ("apply", "agents:write", lambda api, aid: api.post("/api/v1/agents/apply",
                                                         json={"agents": [{"build": build("Applied")}]})),
    ("dry-run", "agents:read", lambda api, aid: api.post("/api/v1/agents/apply",
                                                          json={"agents": [{"build": build("Planned")}],
                                                                "dry_run": True})),
    ("run", "runs:execute", lambda api, aid: api.post(f"/api/v1/agents/{aid}/runs",
                                                      json={"messages": [{"role": "user", "content": "hours?"}]})),
    ("delete", "agents:write", lambda api, aid: api.delete(f"/api/v1/agents/{aid}")),
]
ORDINARY = ["agents:read", "agents:write", "runs:execute"]


@pytest.fixture
def own_agent(world):
    """An agent in the operator's OWN workspace, so ordinary (locked) tokens can reach it."""
    secret = world.mint(ORDINARY)["token"]
    r = world.api(secret).post("/api/v1/agents", json={"build": build("Mine")})
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.parametrize("name,scope,call", ENDPOINTS, ids=[e[0] for e in ENDPOINTS])
def test_each_route_allows_exactly_its_scope(world, own_agent, name, scope, call):
    world.llm.replies = [dict(REPLY)]
    allowed = world.api(world.mint([scope], name=f"only-{name}")["token"])
    others = world.api(world.mint([s for s in ORDINARY if s != scope], name=f"all-but-{name}")["token"])
    denied = call(others, own_agent)
    assert denied.status_code == 403 and code_of(denied) == "insufficient_scope", denied.text
    assert denied.json()["error"]["required_scope"] == scope
    assert call(allowed, own_agent).status_code < 300      # delete runs last in the list, so the agent still exists


def test_no_scope_implies_another_and_there_are_no_wildcards(world, own_agent):
    write_only = world.api(world.mint(["agents:write"])["token"])
    assert write_only.get("/api/v1/agents").status_code == 403          # write doesn't include read
    read_only = world.api(world.mint(["agents:read"])["token"])
    assert read_only.post("/api/v1/agents", json={"build": build("X")}).status_code == 403
    assert read_only.delete(f"/api/v1/agents/{own_agent}").status_code == 403
    assert not tokens_mod.scope_allows({"agents:read"}, "agents")
    assert not tokens_mod.scope_allows({"agents:*"}, "agents:read")
    assert not tokens_mod.scope_allows(frozenset(), "agents:read")
    assert tokens_mod.scope_allows({"agents:read"}, "agents:read")


def test_apply_dry_run_needs_only_read_but_a_real_apply_needs_write(world):
    read = world.api(world.mint(["agents:read"])["token"])
    body = {"agents": [{"build": build("Planned")}]}
    assert read.post("/api/v1/agents/apply", json={**body, "dry_run": True}).status_code == 200
    assert read.post("/api/v1/agents/apply", json=body).status_code == 403
    assert read.get("/api/v1/agents").json()["agents"] == []


def test_whoami_needs_no_scope_and_reports_the_grant(world):
    made = world.mint(["runs:execute"])
    info = world.api(made["token"]).get("/api/v1/token").json()
    assert info["scopes"] == ["runs:execute"] and info["operator_access"] is False and info["billing_exempt"] is False
    assert info["id"] == made["id"] and info["expires_at"] == pytest.approx(made["expires_at"])


# =========================================================================== a token never inherits the operator
def test_an_ordinary_token_sees_only_the_operators_own_workspace_even_from_an_unlocked_session(world):
    theirs = world.agent()                                                  # a client's agent
    session = world.unlocked()
    assert session.get(f"/api/workspaces/{world.owner_wid}/overview").status_code == 200     # session IS unlocked
    plain = world.api(world.mint(["agents:read"], client=session)["token"])
    assert plain.get("/api/v1/agents").json()["agents"] == []
    r = plain.get(f"/api/v1/agents/{theirs['id']}")
    assert r.status_code == 404 and code_of(r) == "agent_not_found"


def test_operator_access_scope_lifts_the_lock_only_when_granted(world):
    theirs = world.agent()
    session = world.unlocked()
    wide = world.api(world.mint(["agents:read", "operator:access"], days=7, client=session)["token"])
    assert [a["id"] for a in wide.get("/api/v1/agents").json()["agents"]] == [theirs["id"]]
    assert wide.get(f"/api/v1/agents/{theirs['id']}").status_code == 200
    assert wide.get("/api/v1/token").json()["operator_access"] is True


def test_the_operator_lock_does_not_leak_between_requests(world):
    theirs = world.agent()
    session = world.unlocked()
    wide = world.api(world.mint(["agents:read", "operator:access"], days=7, client=session)["token"])
    plain = world.api(world.mint(["agents:read"], client=session)["token"])
    for _ in range(3):
        assert len(wide.get("/api/v1/agents").json()["agents"]) == 1
        assert plain.get("/api/v1/agents").json()["agents"] == []


def test_a_token_cannot_write_into_a_client_workspace_without_operator_access(world):
    world.agent()
    plain = world.api(world.mint(ORDINARY)["token"])
    r = plain.post("/api/v1/agents", json={"build": build("Sneaky"), "workspace_id": world.owner_wid})
    assert r.status_code == 404 and code_of(r) == "workspace_not_found"
    wide = world.api(world.mint(ORDINARY + ["operator:access"], days=7)["token"])
    r = wide.post("/api/v1/agents", json={"build": build("Allowed"), "workspace_id": world.owner_wid})
    assert r.status_code == 201 and r.json()["workspace_id"] == world.owner_wid


# =========================================================================== runs, credits and the exemption
RUN = {"messages": [{"role": "user", "content": "When are you open?"}]}


def run(api, agent_id, **extra):
    return api.post(f"/api/v1/agents/{agent_id}/runs", json={**RUN, **extra})


def test_a_run_returns_the_reply_and_spends_one_credit_on_a_managed_workspace(world):
    theirs = world.agent()
    world.make_managed(3)
    world.llm.replies = [dict(REPLY)]
    api = world.api(world.mint(["runs:execute", "operator:access"], days=7)["token"])
    r = run(api, theirs["id"], request_id="job-1")
    assert r.status_code == 200, r.text
    assert r.json()["reply"] == "We're open 9-6." and r.json()["request_id"] == "job-1"
    assert world.credits() == 2


def test_an_ordinary_token_does_not_inherit_the_payment_exemption(world):
    """The operator's customer-credit exemption is its own scope. Without billing:exempt the run is charged,
    and with it the run is free, even though both tokens belong to the same operator (whose own unlocked
    session would be exempt through the cookie door, which a bearer request never uses)."""
    theirs = world.agent()
    world.make_managed(1)
    world.llm.replies = [dict(REPLY), dict(REPLY)]
    session = world.unlocked()
    paying = world.api(world.mint(["runs:execute", "operator:access"], days=7, client=session)["token"])
    first = run(paying, theirs["id"], request_id="paid-1")
    assert first.status_code == 200 and world.credits() == 0
    assert first.json()["exempt"] is False and first.json()["credits_charged"] == 1
    assert run(paying, theirs["id"]).status_code == 402
    exempt = world.api(world.mint(["runs:execute", "operator:access", "billing:exempt"], days=7,
                                  client=session)["token"])
    free = run(exempt, theirs["id"], request_id="free-1")
    assert free.status_code == 200 and free.json()["exempt"] is True and free.json()["credits_charged"] == 0
    assert world.credits() == 0                                   # still zero: no credit was needed or taken
    with world.store._conn() as c:
        ledger = c.execute("SELECT delta, exempt, exempt_amount FROM credit_ledger WHERE request_id = ?",
                           ("v1run:%s:free-1" % theirs["id"],)).fetchone()
    assert tuple(ledger) == (0, 1, 1)                             # recorded as an exempt run, balance untouched
    note = next(r for r in world.audit("billing.exempt_run"))
    assert json.loads(note["details_json"])["basis"] == "operator API token with billing:exempt"


def test_billing_exempt_is_decided_in_one_place_and_rereads_the_token_every_time(world):
    from shelf import access
    session = world.unlocked()
    plain = world.mint(["runs:execute"], client=session)
    free = world.mint(["runs:execute", "billing:exempt"], days=7, client=session)
    user_id = session.get("/api/me").json()["user"]["id"]
    now = time.time()
    try:
        access.set_api_token(user_id, plain["id"])
        assert world.store.billing_exempt(user_id) is False                  # no scope, no exemption
        access.set_api_token(user_id, free["id"])
        assert world.store.billing_exempt(user_id) is True
        assert world.store.billing_exempt(world.owner_id) is False           # someone else's id never is
        access.set_api_token(world.owner_id, free["id"])
        assert world.store.billing_exempt(world.owner_id) is False           # not this token's owner
        access.set_api_token(user_id, free["id"])
        assert world.store.billing_exempt(user_id, now=now + 8 * 86400) is False    # expired
        session.delete(f"/api/tokens/{free['id']}", headers=H)
        assert world.store.billing_exempt(user_id) is False                  # revoked, effective immediately
        access.set_api_token(user_id, "deadbeef")
        assert world.store.billing_exempt(user_id) is False                  # unknown token
    finally:
        access.set_api_token(None)


def test_out_of_credits_returns_the_exact_structured_402(world):
    theirs = world.agent()
    world.make_managed(0)
    api = world.api(world.mint(["runs:execute", "operator:access"], days=7)["token"])
    r = run(api, theirs["id"])
    assert r.status_code == 402 and r.json() == {"status": "credits_exhausted", "action_required": "upgrade_tier"}


def test_a_failed_run_refunds_its_credit_and_a_repeat_request_id_is_not_charged_twice(world):
    theirs = world.agent()
    world.make_managed(2)
    api = world.api(world.mint(["runs:execute", "operator:access"], days=7)["token"])
    world.llm.replies = [LLMError("provider down")]
    assert run(api, theirs["id"], request_id="a").status_code == 503
    assert world.credits() == 2                                                      # refunded
    world.llm.replies = [dict(REPLY)]
    assert run(api, theirs["id"], request_id="b").status_code == 200 and world.credits() == 1
    world.llm.replies = [dict(REPLY)]
    again = run(api, theirs["id"], request_id="b")
    assert again.status_code == 409 and again.json() == {"status": "request_already_processed"}
    assert world.credits() == 1


def test_a_run_needs_a_ready_agent_and_a_final_user_message(world, own_agent):
    api = world.api(world.mint(["runs:execute", "agents:write"])["token"])
    blank = api.post("/api/v1/agents", json={"build": {"name": "Blank"}}).json()["id"]
    r = run(api, blank)
    assert r.status_code == 422 and code_of(r) == "agent_not_ready"
    r = api.post(f"/api/v1/agents/{own_agent}/runs", json={"messages": [{"role": "assistant", "content": "hi"}]})
    assert r.status_code == 422


# =========================================================================== agents through the API
def test_agent_crud_round_trip(world):
    api = world.api(world.mint(ORDINARY)["token"])
    made = api.post("/api/v1/agents", json={"build": build("Front desk")})
    assert made.status_code == 201
    agent = made.json()
    assert agent["name"] == "Front desk" and agent["active"] is False and "id" in agent
    assert api.get(f"/api/v1/agents/{agent['id']}").json()["build"]["base"] == "scheduler"
    changed = api.put(f"/api/v1/agents/{agent['id']}", json={"build": build("Front desk", personality="professional")})
    assert changed.status_code == 200 and changed.json()["build"]["personality"] == "professional"
    assert api.delete(f"/api/v1/agents/{agent['id']}").status_code == 204
    assert api.get(f"/api/v1/agents/{agent['id']}").status_code == 404


def test_bad_input_gets_a_clear_422_and_unknown_fields_are_rejected(world):
    api = world.api(world.mint(ORDINARY)["token"])
    r = api.post("/api/v1/agents", json={"build": build("X", base="no-such-job")})
    assert r.status_code == 422 and code_of(r) == "agent_rejected"
    r = api.post("/api/v1/agents", json={"build": {**build("X"), "skils": ["PRIVATE-VALUE-123"]}})     # typo
    assert r.status_code == 422 and code_of(r) == "invalid_request"
    assert any("skils" in f["loc"] for f in r.json()["error"]["fields"])
    assert "PRIVATE-VALUE-123" not in json.dumps(r.json())                                # never echoes the input back


def test_unknown_routes_use_the_same_error_envelope(world):
    r = world.api(world.mint(["agents:read"])["token"]).get("/api/v1/nope")
    assert r.status_code == 404 and code_of(r) == "not_found"


# =========================================================================== declarative apply
def apply(api, *entries, dry_run=False):
    return api.post("/api/v1/agents/apply", json={"agents": [{"build": e} if "build" not in e else e for e in entries],
                                                  "dry_run": dry_run})


def test_apply_creates_then_does_nothing_the_second_time(world):
    api = world.api(world.mint(ORDINARY)["token"])
    first = apply(api, build("Alpha"), build("Beta"))
    assert first.status_code == 200 and first.json()["summary"] == {"create": 2} and first.json()["applied"] is True
    ids = {i["name"]: i["id"] for i in first.json()["items"]}
    snapshot = {a["id"]: a["updated_at"] for a in api.get("/api/v1/agents").json()["agents"]}
    writes_before = len([a for a in world.audit("assistant.")])
    second = apply(api, build("Alpha"), build("Beta"))
    assert second.status_code == 200 and second.json()["summary"] == {"noop": 2}
    assert {i["name"]: i["id"] for i in second.json()["items"]} == ids
    assert {a["id"]: a["updated_at"] for a in api.get("/api/v1/agents").json()["agents"]} == snapshot
    assert len(world.audit("assistant.")) == writes_before                                # not a single write
    assert len(api.get("/api/v1/agents").json()["agents"]) == 2


def test_apply_updates_only_what_changed_and_reports_the_fields(world):
    api = world.api(world.mint(ORDINARY)["token"])
    apply(api, build("Alpha"))
    r = apply(api, build("Alpha", personality="professional"))
    item = r.json()["items"][0]
    assert item["action"] == "update" and item["changes"] == ["personality"]
    assert apply(api, build("Alpha", personality="professional")).json()["summary"] == {"noop": 1}


def test_apply_normalizes_so_locked_guardrails_do_not_cause_endless_updates(world):
    api = world.api(world.mint(ORDINARY)["token"])
    bare = build("Alpha", guardrails=[])                    # the server adds the locked guardrails itself
    assert apply(api, bare).json()["summary"] == {"create": 1}
    assert apply(api, bare).json()["summary"] == {"noop": 1}


def test_dry_run_shows_the_plan_and_writes_nothing(world):
    api = world.api(world.mint(ORDINARY)["token"])
    apply(api, build("Alpha"))
    plan = apply(api, build("Alpha", personality="professional"), build("Gamma"), dry_run=True)
    assert plan.status_code == 200
    body = plan.json()
    assert body["dry_run"] is True and body["applied"] is False and body["summary"] == {"update": 1, "create": 1}
    assert [a["name"] for a in api.get("/api/v1/agents").json()["agents"]] == ["Alpha"]
    assert api.get("/api/v1/agents").json()["agents"][0]["build"]["personality"] == "friendly"


def test_an_invalid_entry_blocks_the_whole_apply(world):
    api = world.api(world.mint(ORDINARY)["token"])
    r = apply(api, build("Good"), build("Bad", base="nope"))
    assert r.status_code == 422 and r.json()["ok"] is False and r.json()["applied"] is False
    assert [i["action"] for i in r.json()["items"]] == ["create", "invalid"]
    assert api.get("/api/v1/agents").json()["agents"] == []                  # the good one was NOT created


def test_duplicate_names_in_one_file_and_ambiguous_live_names_are_conflicts(world):
    api = world.api(world.mint(ORDINARY)["token"])
    r = apply(api, build("Twin"), build("Twin"))
    assert r.status_code == 422 and [i["action"] for i in r.json()["items"]] == ["create", "conflict"]
    api.post("/api/v1/agents", json={"build": build("Twin")})
    api.post("/api/v1/agents", json={"build": build("Twin")})
    r = apply(api, build("Twin"))
    assert r.status_code == 422 and r.json()["items"][0]["action"] == "conflict"
    assert "Add an id" in r.json()["items"][0]["message"]


def test_binding_by_id_lets_you_rename(world):
    api = world.api(world.mint(ORDINARY)["token"])
    agent_id = apply(api, build("Old name")).json()["items"][0]["id"]
    r = apply(api, {"id": agent_id, "build": build("New name")})
    assert r.json()["items"][0]["action"] == "update" and r.json()["items"][0]["changes"] == ["name"]
    assert [a["name"] for a in api.get("/api/v1/agents").json()["agents"]] == ["New name"]
    assert apply(api, {"id": "nope", "build": build("X")}).status_code == 422


def test_apply_never_matches_by_name_across_workspaces(world):
    """A client's agent called 'Snip' must not be overwritten by an operator file that also says 'Snip'."""
    theirs = world.agent("Snip")
    wide = world.api(world.mint(ORDINARY + ["operator:access"], days=7)["token"])
    r = apply(wide, build("Snip", personality="professional"))
    item = r.json()["items"][0]
    assert item["action"] == "create" and item["workspace_id"] != world.owner_wid
    still = world.owner.get(f"/api/assistants/{theirs['id']}").json()
    assert still["build"]["personality"] == "friendly"
    # ... unless the entry names that workspace on purpose.
    aimed = apply(wide, {"workspace_id": world.owner_wid, "build": build("Snip", personality="professional")})
    assert aimed.json()["items"][0]["action"] == "update" and aimed.json()["items"][0]["id"] == theirs["id"]


# =========================================================================== audit
def test_every_use_and_refusal_is_audited_and_the_secret_is_never_logged(world):
    made = world.mint(["agents:read"])
    secret, api = made["token"], world.api(made["token"])
    api.get("/api/v1/agents")
    api.get("/api/v1/token")
    api.post("/api/v1/agents", json={"build": build("X")})                       # refused: scope
    world._unlocked.delete(f"/api/tokens/{made['id']}", headers=H)
    api.get("/api/v1/agents")                                                    # refused: revoked
    rows = world.audit()
    actions = [(r["action"], json.loads(r["details_json"])) for r in rows]
    assert [a for a, _ in actions] == ["token.created", "token.used", "token.used", "token.denied", "token.revoked",
                                       "token.denied"]
    assert actions[1][1]["path"] == "/api/v1/agents" and actions[1][1]["scope"] == "agents:read"
    assert actions[3][1] == {"reason": "insufficient_scope", "method": "POST", "path": "/api/v1/agents",
                             "required_scope": "agents:write"}
    assert actions[5][1]["reason"] == "revoked"
    assert all(r["entity_id"] == made["id"] and r["actor_user_id"] for r in rows)
    with world.store._conn() as c:
        everything = json.dumps([tuple(r) for r in c.execute("SELECT * FROM audit_log")])
    assert secret not in everything and secret[len("cmt_00000000_"):] not in everything
    with world.store._conn() as c:
        assert c.execute("SELECT last_used_at FROM api_tokens").fetchone()[0] is not None


def test_audit_rows_cannot_be_rewritten(world):
    world.mint(["agents:read"])
    with world.store._conn() as c, pytest.raises(Exception, match="append-only"):
        c.execute("DELETE FROM audit_log WHERE action = 'token.created'")


# =========================================================================== the generated OpenAPI
def test_openapi_is_served_publicly_and_documents_every_scope(world):
    spec = TestClient(world.app).get("/api/v1/openapi.json").json()
    assert spec["info"]["title"] == "Cortex Mods API" and spec["servers"] == [{"url": "/api/v1"}]
    assert spec["components"]["securitySchemes"]["bearerAuth"]["scheme"] == "bearer"
    needed = {(m, p): op["security"][0]["bearerAuth"] for p, ops in spec["paths"].items() for m, op in ops.items()}
    assert needed[("get", "/agents")] == ["agents:read"] and needed[("post", "/agents/apply")] == ["agents:write"]
    assert needed[("post", "/agents/{agent_id}/runs")] == ["runs:execute"]
    assert all(op.get("operationId") for ops in spec["paths"].values() for op in ops.values())
    assert set(spec["x-scopes"]) == set(tokens_mod.SCOPES)


def test_the_checked_in_openapi_matches_the_code(world):
    """Regenerate with: python -m scripts.export_openapi"""
    committed = Path(__file__).resolve().parent.parent / "docs" / "openapi-v1.json"
    live = json.dumps(world.app.state.v1_app.openapi(), indent=2, sort_keys=True) + "\n"
    assert committed.read_text() == live, "docs/openapi-v1.json is stale; run `python -m scripts.export_openapi`"


# =========================================================================== plumbing
def test_the_csrf_header_is_not_needed_for_bearer_calls_but_still_guards_the_cookie_routes(world):
    api = world.api(world.mint(ORDINARY)["token"])
    assert api.post("/api/v1/agents", json={"build": build("X")}).status_code == 201     # no x-cortexmods header
    cookie = world._unlocked
    assert cookie.post("/api/tokens", json={"name": "x", "scopes": ["agents:read"]}).status_code == 403


def test_the_token_table_can_be_rolled_back(world):
    world.mint(["agents:read"])
    TokenService.drop_schema(world.store)
    with world.store._conn() as c:
        assert c.execute("SELECT name FROM sqlite_master WHERE name = 'api_tokens'").fetchone() is None
    TokenService(world.store)                                                  # and recreated cleanly
    with world.store._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM api_tokens").fetchone()[0] == 0


def test_the_active_token_cap(world, monkeypatch):
    monkeypatch.setattr(tokens_mod, "MAX_ACTIVE_TOKENS", 2)
    op = world.unlocked()
    for _ in range(2):
        assert op.post("/api/tokens", json={"name": "x", "scopes": ["agents:read"]}, headers=H).status_code == 201
    assert op.post("/api/tokens", json={"name": "x", "scopes": ["agents:read"]}, headers=H).status_code == 400
