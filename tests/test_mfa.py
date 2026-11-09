"""Operator authenticator gate: TOTP maths, enrollment, step-up unlock, recovery codes, lockout."""
import time

import pytest
from fastapi.testclient import TestClient

from shelf import access, mfa
from shelf.accounts import MFA_REQUIRED_MESSAGE, Store
from shelf.catalog import LOCKED_GUARDRAILS
from shelf.llm import FakeLLM, SpendLedger
from web.main import create_app

H = {"x-cortexmods": "1"}
PW = "correct horse 42"
OP = "operator@example.com"
OWNER = "owner@example.com"
READY = {"name": "Snip", "base": "scheduler", "personality": "friendly", "skills": ["book_meetings", "handoff"],
         "knowledge": [{"type": "faq", "label": "Hours", "text": "Open 9-6 Tue-Sat."}],
         "guardrails": list(LOCKED_GUARDRAILS), "integrations": []}


# --------------------------------------------------------------------------- the maths
def test_totp_matches_the_rfc_6238_test_vector():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"          # base32 of the RFC's "12345678901234567890"
    assert mfa.code_at(secret, 59) == "287082"           # RFC 6238 gives 94287082 with 8 digits
    assert mfa.code_at(secret, 1111111109) == "081804"   # 07081804 in the RFC


def test_totp_accepts_one_step_of_clock_drift_and_nothing_more():
    secret = mfa.new_secret()
    now = 1_700_000_000
    assert mfa.match(secret, mfa.code_at(secret, now), now) is not None
    assert mfa.match(secret, mfa.code_at(secret, now - 30), now) is not None
    assert mfa.match(secret, mfa.code_at(secret, now + 30), now) is not None
    assert mfa.match(secret, mfa.code_at(secret, now - 90), now) is None
    assert mfa.match(secret, mfa.code_at(secret, now + 90), now) is None


def test_totp_refuses_a_code_that_was_already_used():
    secret, now = mfa.new_secret(), 1_700_000_000
    step = mfa.match(secret, mfa.code_at(secret, now), now)
    assert mfa.match(secret, mfa.code_at(secret, now), now, after_step=step) is None


@pytest.mark.parametrize("bad", ["", "12345", "1234567", "abcdef", "12 34", None])
def test_totp_rejects_malformed_codes(bad):
    assert mfa.match(mfa.new_secret(), bad, 1_700_000_000) is None


def test_an_unreadable_stored_secret_refuses_codes_instead_of_crashing():
    assert mfa.match("[unreadable: encrypted with a key that is no longer configured]", "123456", 1_700_000_000) is None


def test_recovery_codes_are_unique_normalized_and_hashed():
    codes = mfa.new_recovery_codes()
    assert len(codes) == len(set(codes)) == mfa.RECOVERY_CODE_COUNT
    assert mfa.hash_recovery(codes[0]) == mfa.hash_recovery(codes[0].upper().replace("-", " "))
    assert mfa.hash_recovery("not a code") is None


def test_provisioning_uri_is_what_authenticator_apps_expect():
    uri = mfa.provisioning_uri("ABCDEF", "me@example.com")
    assert uri.startswith("otpauth://totp/Cortex%20Mods%3Ame%40example.com?secret=ABCDEF")
    assert "issuer=Cortex%20Mods" in uri and "period=30" in uri and "digits=6" in uri


# --------------------------------------------------------------------------- the gate
class World:
    def __init__(self, tmp_path):
        self.store = Store(tmp_path / "shelf.db")
        self.app = create_app(llm_factory=lambda: FakeLLM([]), budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=50),
                              store=self.store, mailer=lambda to, subject, text: None,
                              alert_background=False, background_jobs=False)
        self.owner = self.signup(OWNER)
        self.wid = self.store.workspace_id_for_user(self.owner.get("/api/me").json()["user"]["id"])
        self.signup(OP)         # the configured operator, granted membership in every workspace

    def signup(self, email) -> TestClient:
        c = TestClient(self.app)
        assert c.post("/api/auth/signup", json={"email": email, "password": PW}, headers=H).status_code == 201
        return c

    def login(self, email=OP) -> TestClient:
        c = TestClient(self.app)
        assert c.post("/api/auth/login", json={"email": email, "password": PW}, headers=H).status_code == 200
        return c

    def enroll(self):
        """Returns (client, secret, recovery_codes, the code used to confirm)."""
        op = self.login()
        begun = op.post("/api/auth/mfa/begin", json={"password": PW}, headers=H)
        assert begun.status_code == 200, begun.text
        secret = begun.json()["secret"]
        code = mfa.code_at(secret)
        done = op.post("/api/auth/mfa/confirm", json={"code": code}, headers=H)
        assert done.status_code == 200, done.text
        return op, secret, done.json()["recovery_codes"], code

    def audit_actions(self, prefix="mfa."):
        with self.store._conn() as c:
            return [r["action"] for r in c.execute("SELECT action FROM audit_log WHERE action LIKE ?", (prefix + "%",))]


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("CORTEXMODS_OPERATOR_EMAIL", OP)
    monkeypatch.delenv("CORTEXMODS_REQUIRE_OPERATOR_MFA", raising=False)
    monkeypatch.delenv("CORTEXMODS_MFA_WINDOW_S", raising=False)
    return World(tmp_path)


def test_operator_powers_are_locked_until_the_code_is_entered(world):
    op = world.login()
    me = op.get("/api/console/me").json()
    assert me["is_operator"] is True and me["operator_locked"] is True and me["mfa"]["enrolled"] is False
    for path in ("/api/operator/workspaces", f"/api/workspaces/{world.wid}/overview",
                 f"/api/workspaces/{world.wid}/conversations", f"/api/workspaces/{world.wid}/export"):
        r = op.get(path)
        assert r.status_code == 403, path
        assert r.json()["detail"] == MFA_REQUIRED_MESSAGE
    assert op.post("/api/operator/workspaces", json={"name": "X", "owner_email": "x@example.com"},
                   headers=H).status_code == 403


def test_operator_role_cannot_be_handed_out_while_locked(world):
    op = world.login()
    r = op.post(f"/api/workspaces/{world.wid}/members", json={"email": OWNER, "role": "operator"}, headers=H)
    assert r.status_code == 403 and r.json()["detail"] == MFA_REQUIRED_MESSAGE


def test_ordinary_users_see_nothing_of_it(world):
    for path in ("/api/auth/mfa", "/api/operator/workspaces"):
        assert world.owner.get(path).status_code == 404
    assert world.owner.post("/api/auth/mfa/begin", json={"password": PW}, headers=H).status_code == 404
    me = world.owner.get("/api/console/me").json()
    assert me["is_operator"] is False and me["operator_locked"] is False and me["mfa"] is None


def test_enrolling_unlocks_the_session_and_shows_recovery_codes_once(world):
    op, secret, recovery, _ = world.enroll()
    assert len(recovery) == mfa.RECOVERY_CODE_COUNT
    assert op.get("/api/operator/workspaces").status_code == 200
    overview = op.get(f"/api/workspaces/{world.wid}/overview")
    assert overview.status_code == 200 and "operator" in overview.json()["roles"]
    status = op.get("/api/auth/mfa").json()
    assert status["enrolled"] and status["unlocked"] and status["recovery_codes_left"] == mfa.RECOVERY_CODE_COUNT
    assert "recovery_codes" not in status
    assert "mfa.enrolled" in world.audit_actions()


def test_setup_needs_the_password_again(world):
    op = world.login()
    r = op.post("/api/auth/mfa/begin", json={"password": "wrong password!"}, headers=H)
    assert r.status_code == 400
    assert op.get("/api/auth/mfa").json()["pending"] is False


def test_setup_with_a_wrong_first_code_does_not_enroll(world):
    op = world.login()
    secret = op.post("/api/auth/mfa/begin", json={"password": PW}, headers=H).json()["secret"]
    good = mfa.code_at(secret)
    wrong = "000000" if good != "000000" else "111111"
    assert op.post("/api/auth/mfa/confirm", json={"code": wrong}, headers=H).status_code == 400
    assert op.get("/api/auth/mfa").json()["enrolled"] is False
    assert op.get("/api/operator/workspaces").status_code == 403


def test_you_cannot_start_setup_again_once_enrolled(world):
    op, *_ = world.enroll()
    r = op.post("/api/auth/mfa/begin", json={"password": PW}, headers=H)
    assert r.status_code == 400 and "already set up" in r.json()["detail"]


def test_every_new_login_starts_locked_and_a_fresh_code_unlocks_it(world):
    _, secret, _, _ = world.enroll()
    again = world.login()
    assert again.get("/api/operator/workspaces").status_code == 403
    assert again.get("/api/console/me").json()["operator_locked"] is True
    r = again.post("/api/auth/mfa/verify", json={"code": mfa.code_at(secret, time.time() + 30)}, headers=H)
    assert r.status_code == 200 and r.json() == {"unlocked": True}
    assert again.get("/api/operator/workspaces").status_code == 200
    assert "mfa.unlocked" in world.audit_actions()


def test_unlocking_one_session_does_not_unlock_another(world):
    _, secret, _, _ = world.enroll()
    other = world.login()
    assert other.get("/api/operator/workspaces").status_code == 403


def test_a_used_code_cannot_be_replayed_on_a_new_login(world):
    _, _, _, used = world.enroll()
    again = world.login()
    r = again.post("/api/auth/mfa/verify", json={"code": used}, headers=H)
    assert r.status_code == 400
    assert again.get("/api/operator/workspaces").status_code == 403


def test_a_recovery_code_works_exactly_once(world):
    _, _, recovery, _ = world.enroll()
    first = world.login()
    assert first.post("/api/auth/mfa/verify", json={"code": recovery[0]}, headers=H).status_code == 200
    assert first.get("/api/operator/workspaces").status_code == 200
    assert first.get("/api/auth/mfa").json()["recovery_codes_left"] == mfa.RECOVERY_CODE_COUNT - 1
    second = world.login()
    assert second.post("/api/auth/mfa/verify", json={"code": recovery[0]}, headers=H).status_code == 400
    assert second.post("/api/auth/mfa/verify", json={"code": recovery[1].upper()}, headers=H).status_code == 200
    assert "mfa.recovery_code_used" in world.audit_actions()


def test_five_wrong_codes_lock_out_even_the_right_one(world):
    _, secret, _, _ = world.enroll()
    again = world.login()
    good = mfa.code_at(secret, time.time() + 30)
    wrong = "000000" if good != "000000" else "111111"
    for _ in range(5):
        assert again.post("/api/auth/mfa/verify", json={"code": wrong}, headers=H).status_code == 400
    r = again.post("/api/auth/mfa/verify", json={"code": good}, headers=H)
    assert r.status_code == 400 and "Too many wrong codes" in r.json()["detail"]
    assert again.get("/api/operator/workspaces").status_code == 403
    operator_id = again.get("/api/me").json()["user"]["id"]
    assert world.store.mfa_status(operator_id)["locked_for_s"] > 0


def test_the_unlock_expires_after_the_window(world, monkeypatch):
    op, *_ = world.enroll()
    assert op.get("/api/operator/workspaces").status_code == 200
    monkeypatch.setenv("CORTEXMODS_MFA_WINDOW_S", "0")
    assert op.get("/api/operator/workspaces").status_code == 403
    assert op.get("/api/console/me").json()["operator_locked"] is True


def test_logging_out_ends_the_unlock(world):
    op, secret, _, _ = world.enroll()
    token = op.cookies.get("shelf_session")
    assert op.post("/api/auth/logout", headers=H).status_code == 200
    assert world.store.operator_unlocked(token) is False


def test_the_requirement_can_be_switched_off_for_local_development(world, monkeypatch):
    monkeypatch.setenv("CORTEXMODS_REQUIRE_OPERATOR_MFA", "0")
    op = world.login()
    assert op.get("/api/operator/workspaces").status_code == 200
    assert op.get("/api/console/me").json()["operator_locked"] is False


def test_the_secret_is_encrypted_at_rest(world):
    _, secret, _, _ = world.enroll()
    with world.store._conn() as c:
        blob = c.execute("SELECT secret_enc FROM mfa_secrets").fetchone()["secret_enc"]
    assert bytes(blob).startswith(b"enc1:") and secret.encode() not in bytes(blob)
    with world.store._conn() as c:
        hashes = [r["code_hash"] for r in c.execute("SELECT code_hash FROM mfa_recovery_codes")]
    assert len(hashes) == mfa.RECOVERY_CODE_COUNT and all(len(h) == 64 for h in hashes)


def test_deleting_the_account_removes_the_authenticator_data(world):
    op, *_ = world.enroll()
    assert op.request("DELETE", "/api/account", json={"password": PW}, headers=H).status_code == 200
    with world.store._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM mfa_secrets").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM mfa_recovery_codes").fetchone()[0] == 0


# --------------------------------------------------------------------------- the gate beyond the console
# The operator has a membership row in every workspace. Until the code is entered, none of the shelf
# routes (assistants, workspace lists, members) may treat that row as access to a client's data.
def client_assistant(world) -> str:
    r = world.owner.post("/api/assistants", json={"build": READY}, headers=H)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_a_locked_operator_cannot_reach_client_assistants_on_the_shelf_routes(world):
    aid = client_assistant(world)
    op = world.login()
    assert aid not in [a["id"] for a in op.get("/api/assistants").json()["assistants"]]
    blocked = [
        op.get(f"/api/assistants/{aid}"),
        op.put(f"/api/assistants/{aid}", json={"build": {**READY, "name": "Hacked"}}, headers=H),
        op.post(f"/api/assistants/{aid}/duplicate", headers=H),
        op.delete(f"/api/assistants/{aid}", headers=H),
        op.get(f"/api/assistants/{aid}/publication"),
        op.get(f"/api/assistants/{aid}/messages"),
        op.get(f"/api/assistants/{aid}/launch-check"),
    ]
    assert [r.status_code for r in blocked] == [404] * len(blocked), [(r.request.url.path, r.status_code) for r in blocked]
    # the client's assistant is untouched
    assert world.owner.get(f"/api/assistants/{aid}").json()["build"]["name"] == "Snip"


def test_a_locked_operator_does_not_see_client_workspaces_or_members(world):
    op = world.login()
    listed = [w["id"] for w in op.get("/api/workspaces").json()["workspaces"]]
    assert world.wid not in listed and listed          # their own private workspace is still there
    assert op.get(f"/api/workspaces/{world.wid}/members").status_code == 404
    assert op.post(f"/api/workspaces/{world.wid}/members", json={"email": OP, "role": "client_reviewer"},
                   headers=H).status_code == 404
    assert op.post(f"/api/workspaces/{world.wid}/members", json={"email": OP, "role": "operator"},
                   headers=H).status_code == 403


def test_what_a_locked_operator_builds_goes_in_their_own_workspace_not_a_clients(world):
    op = world.login()
    made = op.post("/api/assistants", json={"build": READY}, headers=H)
    assert made.status_code == 201
    assert made.json()["id"] not in [a["id"] for a in world.owner.get("/api/assistants").json()["assistants"]]


def test_an_unlocked_operator_can_see_and_manage_client_assistants(world):
    aid = client_assistant(world)
    op, *_ = world.enroll()
    assert aid in [a["id"] for a in op.get("/api/assistants").json()["assistants"]]
    assert op.get(f"/api/assistants/{aid}").status_code == 200
    assert world.wid in [w["id"] for w in op.get("/api/workspaces").json()["workspaces"]]
    assert op.get(f"/api/workspaces/{world.wid}/members").status_code == 200
    renamed = op.put(f"/api/assistants/{aid}", json={"build": {**READY, "name": "Snip 2"}}, headers=H)
    assert renamed.status_code == 200 and renamed.json()["build"]["name"] == "Snip 2"


def test_the_lock_is_per_request_and_never_leaks_to_other_people(world):
    aid = client_assistant(world)
    locked_op = world.login()
    assert world.owner.get(f"/api/assistants/{aid}").status_code == 200
    assert locked_op.get(f"/api/assistants/{aid}").status_code == 404
    assert world.owner.get(f"/api/assistants/{aid}").status_code == 200
    assert world.owner.get("/api/workspaces").json()["workspaces"][0]["id"] == world.wid


def test_the_store_itself_fails_closed_once_a_session_is_looked_up(world):
    aid = client_assistant(world)
    locked = world.login()
    unlocked, *_ = world.enroll()
    try:
        locked_user = world.store.user_for(locked.cookies.get("shelf_session"))
        assert world.store.get_assistant(locked_user["id"], aid) is None
        assert world.store.list_workspaces(locked_user["id"]) and \
            world.wid not in [w["id"] for w in world.store.list_workspaces(locked_user["id"])]
        unlocked_user = world.store.user_for(unlocked.cookies.get("shelf_session"))
        assert world.store.get_assistant(unlocked_user["id"], aid) is not None
        assert world.store.user_for(None) is None            # no session clears any earlier lock
        assert access.LOCKED_OPERATOR.get() is None
    finally:
        access.set_locked_operator(None)


def test_with_the_requirement_off_the_shelf_routes_work_for_the_operator(world, monkeypatch):
    aid = client_assistant(world)
    monkeypatch.setenv("CORTEXMODS_REQUIRE_OPERATOR_MFA", "0")
    op = world.login()
    assert op.get(f"/api/assistants/{aid}").status_code == 200
