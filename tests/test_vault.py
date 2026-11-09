"""Stage 3: vault agents. While the operator's session is unlocked by the authenticator they can maintain
any agent and run agents without being charged; in every other state they are billed like anyone else.

Fake model only. The billing exemption is decided in exactly one place (Store.billing_exempt); these tests
pin its behaviour from the outside (HTTP) and from the inside (the store and the ledger)."""
import hashlib
import time

import pytest
from fastapi.testclient import TestClient

from shelf import access, mfa
from shelf.accounts import MFA_REQUIRED_MESSAGE, Store
from shelf.catalog import LOCKED_GUARDRAILS
from shelf.llm import FakeLLM, SpendLedger
from shelf.vault import VaultAgents, VaultLocked
from web.main import SESSION_COOKIE, create_app

H = {"x-cortexmods": "1"}
PW = "correct horse 42"
OP = "operator@example.com"
OWNER = "owner@example.com"
SITE = "https://mysalon.example"
READY = {"name": "Snip", "base": "scheduler", "personality": "friendly", "skills": ["book_meetings", "handoff"],
         "knowledge": [{"type": "faq", "label": "Hours", "text": "Open 9-6 Tue-Sat."}],
         "guardrails": list(LOCKED_GUARDRAILS), "integrations": []}


def say(reply="We're open 9 to 6, Tuesday to Saturday."):
    return {"reply": reply, "used_knowledge": [1], "skills_used": [], "guardrails_triggered": [],
            "answered": True}


class World:
    def __init__(self, tmp_path):
        self.store = Store(tmp_path / "shelf.db")
        self.llm = FakeLLM([say() for _ in range(40)])
        self.app = create_app(llm_factory=lambda: self.llm, budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=50),
                              store=self.store, mailer=lambda to, subject, text: None,
                              alert_background=False, background_jobs=False)
        self.inbox = self.app.state.inbox
        self.owner = self.signup(OWNER)
        self.owner_id = self.owner.get("/api/me").json()["user"]["id"]
        self.wid = self.store.workspace_id_for_user(self.owner_id)          # the client's workspace
        op = self.signup(OP)                                                 # the configured operator
        self.op_id = op.get("/api/me").json()["user"]["id"]
        self.op_wid = self.store.workspace_id_for_user(self.op_id)          # the operator's own workspace
        self.secret = None

    def signup(self, email) -> TestClient:
        c = TestClient(self.app)
        assert c.post("/api/auth/signup", json={"email": email, "password": PW}, headers=H).status_code == 201
        return c

    def login(self, email=OP) -> TestClient:
        c = TestClient(self.app)
        assert c.post("/api/auth/login", json={"email": email, "password": PW}, headers=H).status_code == 200
        return c

    def unlocked_operator(self) -> TestClient:
        """A fresh login that has entered a code. The first call enrolls the authenticator."""
        op = self.login()
        if self.secret is None:
            self.secret = op.post("/api/auth/mfa/begin", json={"password": PW}, headers=H).json()["secret"]
            done = op.post("/api/auth/mfa/confirm", json={"code": mfa.code_at(self.secret)}, headers=H)
            assert done.status_code == 200, done.text
        else:
            r = op.post("/api/auth/mfa/verify", json={"code": mfa.code_at(self.secret, time.time() + 30 * self._n())},
                        headers=H)
            assert r.status_code == 200, r.text
        assert op.get("/api/operator/workspaces").status_code == 200
        return op

    _count = 0

    def _n(self) -> int:
        World._count += 1          # a different time step each time: a code can only be used once
        return World._count

    def managed(self, wid, credits):
        self.inbox.set_managed(self.op_id, wid, True)
        if credits:
            self.inbox.top_up_credits(wid, credits, f"test-grant:{wid}:{time.time()}", reason="manual")

    def balance(self, wid) -> int:
        return self.inbox.settings(wid)["message_credits_remaining"]

    def agent(self, client, build=READY) -> str:
        r = client.post("/api/assistants", json={"build": build}, headers=H)
        assert r.status_code == 201, r.text
        return r.json()["id"]

    def run(self, client, wid, aid, **extra):
        return client.post(f"/api/workspaces/{wid}/agents/{aid}/run", headers=H,
                           json={"messages": [{"role": "user", "content": "When are you open?"}], **extra})

    def ledger(self, wid):
        with self.store._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT user_id, delta, reason, request_id, exempt, exempt_amount FROM credit_ledger "
                "WHERE workspace_id = ? ORDER BY id", (wid,))]

    def audit(self, prefix, wid=None):
        with self.store._conn() as c:
            q, args = "SELECT * FROM audit_log WHERE action LIKE ?", [prefix + "%"]
            if wid is not None:
                q, args = q + " AND workspace_id = ?", args + [wid]
            return [dict(r) for r in c.execute(q + " ORDER BY id", args)]

    def publish(self, aid, uid=None) -> str:
        uid = uid or self.owner_id
        assert self.store.issue_go_live_code(uid, aid, "secret-code")
        assert self.store.verify_go_live_code(uid, aid, "secret-code")
        r = self.owner.post(f"/api/assistants/{aid}/publish", json={"allowed_websites": [SITE]}, headers=H)
        assert r.status_code == 200, r.text
        return r.json()["site_key"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("CORTEXMODS_OPERATOR_EMAIL", OP)
    monkeypatch.delenv("CORTEXMODS_REQUIRE_OPERATOR_MFA", raising=False)
    monkeypatch.delenv("CORTEXMODS_MFA_WINDOW_S", raising=False)
    return World(tmp_path)


# =========================================================================== exempt while unlocked
def test_an_unlocked_operator_runs_an_agent_without_being_charged(world):
    world.managed(world.wid, 3)
    aid = world.agent(world.owner)
    op = world.unlocked_operator()
    r = world.run(op, world.wid, aid)
    assert r.status_code == 200, r.text
    assert r.json()["billing"] == {"exempt": True, "credits_charged": 0, "exempt_amount": 1}
    assert world.balance(world.wid) == 3                       # the client's credits are untouched
    row = world.ledger(world.wid)[-1]
    assert (row["user_id"], row["delta"], row["exempt"], row["exempt_amount"]) == (world.op_id, 0, 1, 1)
    assert row["request_id"].startswith("console_run:")


def test_exempt_runs_are_audited_with_who_what_and_when(world):
    world.managed(world.wid, 3)
    aid = world.agent(world.owner)
    before = time.time()
    world.run(world.unlocked_operator(), world.wid, aid)
    [entry] = world.audit("billing.exempt_run", world.wid)
    assert entry["actor_user_id"] == world.op_id and entry["entity_id"] == aid and entry["created_at"] >= before
    assert '"amount_credits":1' in entry["details_json"] and '"balance":3' in entry["details_json"]


def test_exempt_means_no_payment_prompt_even_with_zero_credits(world):
    world.managed(world.wid, 0)
    aid = world.agent(world.owner)
    assert world.run(world.owner, world.wid, aid).status_code == 402          # a customer is asked to upgrade
    r = world.run(world.unlocked_operator(), world.wid, aid)
    assert r.status_code == 200 and r.json()["billing"]["exempt"] is True
    assert world.balance(world.wid) == 0


def test_the_billing_page_and_console_tell_the_ui_the_session_is_exempt(world):
    world.managed(world.wid, 1)
    op = world.unlocked_operator()
    assert op.get("/api/console/me").json()["billing_exempt"] is True
    assert op.get(f"/api/workspaces/{world.wid}/billing").json()["billing_exempt"] is True
    assert world.owner.get("/api/console/me").json()["billing_exempt"] is False


def test_an_unlocked_operator_is_not_held_to_the_daily_test_allowance(world):
    token = world.unlocked_operator().cookies.get(SESSION_COOKIE)
    today = world.store._utc_day()
    with world.store._conn() as c:
        c.executemany("INSERT INTO test_drive_reservations (user_id, request_id, day, status, created_at) "
                      "VALUES (?, ?, ?, 'completed', ?)",
                      [(world.op_id, f"used-{i}", today, time.time()) for i in range(30)])
    assert world.store.user_for(token)["id"] == world.op_id
    assert world.store.reserve_test_drive(world.op_id, "one-more", 30) == "reserved"
    [entry] = world.audit("billing.exempt_test_drive")
    assert entry["actor_user_id"] == world.op_id and '"daily_limit":30' in entry["details_json"]
    # the same allowance still stops a locked session and any other user
    world.store.user_for(None)
    assert world.store.reserve_test_drive(world.op_id, "locked-try", 30) == "limited"
    with world.store._conn() as c:
        c.executemany("INSERT INTO test_drive_reservations (user_id, request_id, day, status, created_at) "
                      "VALUES (?, ?, ?, 'completed', ?)",
                      [(world.owner_id, f"o-{i}", today, time.time()) for i in range(30)])
    assert world.store.reserve_test_drive(world.owner_id, "owner-try", 30) == "limited"


# =========================================================================== billed in every other state
def test_other_people_are_billed_normally(world):
    world.managed(world.wid, 3)
    aid = world.agent(world.owner)
    r = world.run(world.owner, world.wid, aid)
    assert r.status_code == 200 and r.json()["billing"] == {"exempt": False, "credits_charged": 1, "exempt_amount": 0}
    assert world.balance(world.wid) == 2
    assert world.ledger(world.wid)[-1]["delta"] == -1 and world.ledger(world.wid)[-1]["exempt"] == 0
    assert world.audit("billing.exempt") == []


def test_a_locked_operator_is_billed_normally_and_cannot_reach_client_workspaces(world):
    world.managed(world.op_wid, 3)
    locked = world.login()
    own = world.agent(locked)
    r = world.run(locked, world.op_wid, own)
    assert r.status_code == 200 and r.json()["billing"]["exempt"] is False
    assert world.balance(world.op_wid) == 2                               # charged like any owner
    assert locked.get("/api/console/me").json()["billing_exempt"] is False
    world.managed(world.wid, 3)
    client_agent = world.agent(world.owner)
    denied = world.run(locked, world.wid, client_agent)
    assert denied.status_code == 403 and denied.json()["detail"] == MFA_REQUIRED_MESSAGE
    assert world.balance(world.wid) == 3


def test_an_expired_unlock_window_goes_back_to_billing_at_once(world):
    world.managed(world.op_wid, 3)
    op = world.unlocked_operator()
    own = world.agent(op)
    assert world.run(op, world.op_wid, own).json()["billing"]["exempt"] is True
    with world.store._conn() as c:
        c.execute("UPDATE sessions SET mfa_at = mfa_at - ?", (world.store._mfa_window_s() + 1,))
    assert op.get("/api/console/me").json()["billing_exempt"] is False
    r = world.run(op, world.op_wid, own)
    assert r.status_code == 200 and r.json()["billing"] == {"exempt": False, "credits_charged": 1, "exempt_amount": 0}
    assert world.balance(world.op_wid) == 2


def test_an_expired_session_is_not_exempt_and_gets_no_access(world):
    world.managed(world.op_wid, 3)
    op = world.unlocked_operator()
    own = world.agent(op)
    with world.store._conn() as c:
        c.execute("UPDATE sessions SET expires_at = ?", (time.time() - 1,))
    assert world.run(op, world.op_wid, own).status_code == 401
    assert world.balance(world.op_wid) == 3


def test_logging_out_ends_the_exemption_even_for_a_request_already_in_flight(world):
    op = world.unlocked_operator()
    token = op.cookies.get(SESSION_COOKIE)
    assert world.store.user_for(token)["id"] == world.op_id
    assert world.store.billing_exempt(world.op_id) is True
    assert op.post("/api/auth/logout", headers=H).status_code == 200
    # the request context still names the old session, but it is gone from the database
    assert world.store.billing_exempt(world.op_id) is False
    assert world.store.user_for(token) is None and world.store.billing_exempt(world.op_id) is False
    replay = TestClient(world.app, cookies={SESSION_COOKIE: token})
    assert replay.get("/api/console/me").status_code == 401


def test_a_new_login_takes_the_exemption_back_from_the_earlier_one(world):
    world.managed(world.op_wid, 3)
    first = world.unlocked_operator()
    own = world.agent(first)
    assert first.get("/api/console/me").json()["billing_exempt"] is True
    second = world.login()                                                # same operator, new login
    assert second.get("/api/console/me").json()["billing_exempt"] is False
    assert first.get("/api/console/me").json()["billing_exempt"] is False      # the old unlock is gone too
    assert first.get("/api/operator/agents").status_code == 403
    r = world.run(first, world.op_wid, own)
    assert r.json()["billing"]["exempt"] is False and world.balance(world.op_wid) == 2
    assert "mfa.relocked_by_new_login" in [a["action"] for a in world.audit("mfa.")]


def test_nothing_the_client_sends_can_switch_the_exemption_on(world):
    world.managed(world.wid, 3)
    aid = world.agent(world.owner)
    forged = {"x-cortexmods-exempt": "1", "x-billing-exempt": "true", "x-forwarded-user": OP, **H}
    owner = world.login(OWNER)
    owner.cookies.set("billing_exempt", "1")
    owner.cookies.set("operator", "1")
    r = owner.post(f"/api/workspaces/{world.wid}/agents/{aid}/run?exempt=1&billing_exempt=true",
                         headers=forged,
                         json={"messages": [{"role": "user", "content": "hi"}], "exempt": True,
                               "billing_exempt": True, "operator": True})
    assert r.status_code == 200 and r.json()["billing"]["exempt"] is False
    assert world.balance(world.wid) == 2
    # and a locked operator who sends the same flags is no better off
    world.managed(world.op_wid, 3)
    locked = world.login()
    own = world.agent(locked)
    r = locked.post(f"/api/workspaces/{world.op_wid}/agents/{own}/run?exempt=1", headers=forged,
                    json={"messages": [{"role": "user", "content": "hi"}], "billing_exempt": True})
    assert r.json()["billing"]["exempt"] is False and world.balance(world.op_wid) == 2


def test_billing_exempt_fails_closed_on_anything_unexpected(world):
    op = world.unlocked_operator()
    token = op.cookies.get(SESSION_COOKIE)
    store = world.store
    assert store.user_for(token)["id"] == world.op_id
    assert store.billing_exempt(world.op_id) is True
    assert store.billing_exempt(world.owner_id) is False               # a session only ever speaks for its own user
    assert store.billing_exempt(None) is False
    assert store.billing_exempt(world.op_id, now=time.time() + store._mfa_window_s() + 5) is False
    access.set_session(None)                                           # no session on this request (a public widget call)
    assert store.billing_exempt(world.op_id) is False
    owner_token = world.owner.cookies.get(SESSION_COOKIE)
    assert store.user_for(owner_token)["id"] == world.owner_id
    assert store.billing_exempt(world.owner_id) is False               # not an operator
    assert store.billing_exempt(world.op_id) is False
    # the operator role is checked every time too
    assert store.user_for(token)["id"] == world.op_id
    with store._conn() as c:
        c.execute("DELETE FROM memberships WHERE user_id = ? AND role = 'operator'", (world.op_id,))
    assert store.billing_exempt(world.op_id) is False


def test_with_the_authenticator_requirement_switched_off_nobody_is_exempt(world, monkeypatch):
    world.unlocked_operator()
    monkeypatch.setenv("CORTEXMODS_REQUIRE_OPERATOR_MFA", "0")
    token = world.login().cookies.get(SESSION_COOKIE)
    with world.store._conn() as c:        # a session that does carry a fresh code time, so only the switch is under test
        c.execute("UPDATE sessions SET mfa_at = ? WHERE token_hash = ?",
                  (time.time(), hashlib.sha256(token.encode()).hexdigest()))
    assert world.store.user_for(token)["id"] == world.op_id
    assert world.store.operator_unlocked(token) is True               # development convenience for operator tools...
    assert world.store.billing_exempt(world.op_id) is False           # ...but never a free pass on billing


def test_a_public_widget_chat_is_never_exempt_even_for_an_operator_owned_agent(world):
    op = world.unlocked_operator()
    aid = world.agent(op)
    assert world.store.issue_go_live_code(world.op_id, aid, "secret-code")
    assert world.store.verify_go_live_code(world.op_id, aid, "secret-code")
    key = op.post(f"/api/assistants/{aid}/publish", json={"allowed_websites": [SITE]}, headers=H).json()["site_key"]
    world.managed(world.op_wid, 3)         # metered from here on (a managed workspace's go-live gate is a separate step)
    visitor = TestClient(world.app)
    r = visitor.post("/api/public/chat", json={"key": key, "messages": [{"role": "user", "content": "hours?"}]},
                     headers={"origin": SITE})
    assert r.status_code == 200, r.text
    assert world.balance(world.op_wid) == 2                           # the customer's message used a credit
    assert all(row["exempt"] == 0 for row in world.ledger(world.op_wid))


# =========================================================================== maintenance is behind the lock
def vault_routes(app):
    found = []
    for route in app.routes:
        path = getattr(route, "path", "")
        if path.startswith("/api/operator/agents"):
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                found.append((method, path))
    return found


def test_every_maintenance_route_is_denied_while_locked(world):
    routes = vault_routes(world.app)
    assert len(routes) >= 7, routes                      # list, detail, edit, pause, resume, rotate, delete
    aid = world.agent(world.owner)
    locked = world.login()
    for method, path in routes:
        url = path.replace("{aid}", aid)
        r = locked.request(method, url, headers=H, json={"confirm": "DELETE"} if method == "DELETE" else {})
        assert r.status_code == 403, (method, path, r.status_code)
        assert r.json()["detail"] == MFA_REQUIRED_MESSAGE, (method, path)
    # the run action is a member route; a locked operator holds no role in the client's workspace
    r = world.run(locked, world.wid, aid)
    assert r.status_code == 403 and r.json()["detail"] == MFA_REQUIRED_MESSAGE
    # nothing changed
    assert world.store.get_assistant(world.owner_id, aid)["build"]["name"] == "Snip"
    assert world.audit("vault.agent") == []


def test_maintenance_routes_are_invisible_to_everyone_else(world):
    aid = world.agent(world.owner)
    anon = TestClient(world.app)
    for method, path in vault_routes(world.app):
        url = path.replace("{aid}", aid)
        body = {"confirm": "DELETE"} if method == "DELETE" else {}
        assert anon.request(method, url, headers=H, json=body).status_code == 401, (method, path)
        assert world.owner.request(method, url, headers=H, json=body).status_code == 404, (method, path)


def test_the_vault_refuses_a_locked_caller_even_if_a_route_forgot_to_check(world):
    vault = VaultAgents(world.store, world.inbox)
    world.agent(world.owner)
    access.set_locked_operator(world.op_id)
    try:
        with pytest.raises(VaultLocked):
            vault.list_all(world.op_id)
    finally:
        access.set_locked_operator(None)
    with pytest.raises(VaultLocked):
        vault.list_all(world.owner_id)                    # not an operator at all


# =========================================================================== maintenance while unlocked
def test_the_operator_sees_every_agent_across_workspaces(world):
    mine = world.agent(world.unlocked_operator())
    theirs = world.agent(world.owner)
    op = world.unlocked_operator()
    agents = {a["id"]: a for a in op.get("/api/operator/agents").json()["agents"]}
    assert agents[mine]["workspace_id"] == world.op_wid and agents[theirs]["workspace_id"] == world.wid
    assert agents[theirs]["owner_email"] == OWNER and agents[theirs]["name"] == "Snip"
    assert agents[theirs]["published"] is None
    assert "knowledge" not in agents[theirs] and "build" not in agents[theirs]       # the list is a summary
    detail = op.get(f"/api/operator/agents/{theirs}").json()
    assert detail["build"]["knowledge"][0]["label"] == "Hours" and detail["workspace"]
    assert op.get("/api/operator/agents/nope").status_code == 400


def test_the_operator_can_edit_pause_resume_rotate_and_delete_and_each_is_audited(world):
    aid = world.agent(world.owner)
    old_key = world.publish(aid)
    op = world.unlocked_operator()

    r = op.put(f"/api/operator/agents/{aid}/config", headers=H,
               json={"build": {**READY, "name": "Snippy"}, "delivery_mode": "approve_first"})
    assert r.status_code == 200, r.text
    assert r.json()["build"]["name"] == "Snippy" and r.json()["delivery_mode"] == "approve_first"
    assert op.put(f"/api/operator/agents/{aid}/config", headers=H, json={}).status_code == 400
    bad = op.put(f"/api/operator/agents/{aid}/config", headers=H, json={"build": {**READY, "base": "nonsense"}})
    assert bad.status_code == 400

    assert op.post(f"/api/operator/agents/{aid}/pause", headers=H).json() == {"id": aid, "published": "paused"}
    listed = {a["id"]: a for a in op.get("/api/operator/agents").json()["agents"]}
    assert listed[aid]["published"] == "paused"
    assert op.post(f"/api/operator/agents/{aid}/resume", headers=H).json() == {"id": aid, "published": "live"}

    new_key = op.post(f"/api/operator/agents/{aid}/rotate-key", headers=H).json()["site_key"]
    assert new_key != old_key
    assert TestClient(world.app).post("/api/public/chat", headers={"origin": SITE},
                                      json={"key": old_key, "messages": [{"role": "user", "content": "hi"}]}
                                      ).status_code == 404

    assert op.request("DELETE", f"/api/operator/agents/{aid}", headers=H, json={}).status_code == 422       # must confirm
    assert op.request("DELETE", f"/api/operator/agents/{aid}", headers=H, json={"confirm": "DELETE"}).json() == {"ok": True}
    assert world.store.get_assistant(world.owner_id, aid) is None

    entries = world.audit("vault.agent", world.wid)
    assert [e["action"] for e in entries] == ["vault.agent.edited", "vault.agent.paused", "vault.agent.resumed",
                                              "vault.agent.key_rotated", "vault.agent.deleted"]
    assert {e["actor_user_id"] for e in entries} == {world.op_id} and {e["entity_id"] for e in entries} == {aid}
    assert all(e["created_at"] > 0 for e in entries)
    assert new_key not in " ".join(e["details_json"] for e in entries)         # the key itself is never logged


def test_pausing_or_rotating_an_unpublished_agent_says_so(world):
    aid = world.agent(world.owner)
    op = world.unlocked_operator()
    for action in ("pause", "resume", "rotate-key"):
        r = op.post(f"/api/operator/agents/{aid}/{action}", headers=H)
        assert r.status_code == 400 and "isn't published" in r.json()["detail"]
    assert world.audit("vault.agent") == []


def test_a_paid_agents_price_stays_locked_for_the_operator_too(world):
    aid = world.agent(world.owner)
    with world.store._conn() as c:
        c.execute("INSERT INTO assistant_billing (assistant_id, user_id, status, amount_cents, updated_at) "
                  "VALUES (?, ?, 'active', 100, ?)", (aid, world.owner_id, time.time()))
    op = world.unlocked_operator()
    r = op.put(f"/api/operator/agents/{aid}/config", headers=H,
               json={"build": {**READY, "skills": ["book_meetings", "handoff", "answer_faq"]}})
    assert r.status_code == 400 and "price is locked" in r.json()["detail"]
