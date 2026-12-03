"""Email confirmation: the sign-up link confirms an address once, and an address only grants access once confirmed."""
import re
import time

import pytest
from fastapi.testclient import TestClient

from shelf.accounts import AccountError, Store
from shelf.catalog import LOCKED_GUARDRAILS
from shelf.emailer import EmailDeliveryError
from shelf.llm import SpendLedger
from web.main import create_app

H = {"x-deskflyai": "1"}
PW = "correct horse 42"
VERIFY_LINK = re.compile(r"/app#/verify/([A-Za-z0-9_-]+)")
RESET_LINK = re.compile(r"/app#/reset/([A-Za-z0-9_-]+)")
RESEND = "/api/auth/verify/resend"
BUILD = {"name": "Snip", "base": "scheduler", "personality": "friendly", "skills": ["book_meetings"],
         "knowledge": [{"type": "faq", "label": "Hours", "text": "9-6"}], "guardrails": list(LOCKED_GUARDRAILS),
         "integrations": ["calendar"]}


class Env:
    """An app with a temp store and a mailbox that remembers every email it was asked to send."""

    def __init__(self, tmp_path, mailer=None):
        self.sent: list[tuple[str, str, str]] = []
        self.store = Store(tmp_path / "shelf.db")
        self.app = create_app(budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=5), store=self.store,
                              mailer=mailer or (lambda to, subject, text: self.sent.append((to, subject, text))))

    def signup(self, email="alice@example.com") -> TestClient:
        client = TestClient(self.app)
        r = client.post("/api/auth/signup", json={"email": email, "password": PW}, headers=H)
        assert r.status_code == 201, r.text
        return client

    def token(self, to: str | None = None) -> str:
        mails = [m for m in self.sent if (to is None or m[0] == to) and "Confirm your email" in m[1]]
        assert mails, "no confirmation email was sent"
        return VERIFY_LINK.search(mails[-1][2]).group(1)

    def confirm(self, token: str):
        return TestClient(self.app).post("/api/auth/verify", json={"token": token}, headers=H)

    def user_id(self, client: TestClient) -> int:
        return client.get("/api/me").json()["user"]["id"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DESKFLYAI_EMAIL_VERIFICATION", "1")
    return Env(tmp_path)


# --------------------------------------------------------------------------- the link
def test_signup_emails_one_confirmation_link(env):
    client = env.signup()
    assert len(env.sent) == 1
    to, subject, text = env.sent[0]
    assert to == "alice@example.com" and "Confirm your email" in subject
    assert VERIFY_LINK.search(text)
    assert client.get("/api/auth/verify").json() == {"enabled": True, "verified": False, "email": "alice@example.com"}


def test_the_link_confirms_the_address_once(env):
    client = env.signup()
    token = env.token()
    assert env.confirm(token).status_code == 200
    assert client.get("/api/auth/verify").json()["verified"] is True
    replay = env.confirm(token)
    assert replay.status_code == 400 and "already used" in replay.text


def test_a_wrong_or_expired_link_is_refused(env):
    env.signup()
    assert env.confirm("x" * 40).status_code == 400
    token = env.token()
    with env.store._conn() as c:
        c.execute("UPDATE email_verifications SET expires_at = 1")
    assert env.confirm(token).status_code == 400


def test_only_a_hash_of_the_link_is_stored(env):
    env.signup()
    token = env.token()
    with env.store._conn() as c:
        rows = c.execute("SELECT token_hash FROM email_verifications").fetchall()
    assert len(rows) == 1 and rows[0]["token_hash"] != token and len(rows[0]["token_hash"]) == 64


def test_status_needs_a_login(env):
    assert TestClient(env.app).get("/api/auth/verify").status_code == 401
    assert TestClient(env.app).post(RESEND, json={}, headers=H).status_code == 401


# --------------------------------------------------------------------------- asking again
def test_resend_replaces_the_old_link_and_is_rate_limited(env):
    client = env.signup()
    first = env.token()
    r = client.post(RESEND, json={}, headers=H)
    assert r.status_code == 200 and r.json()["verified"] is False
    second = env.token()
    assert second != first
    assert env.confirm(first).status_code == 400          # the earlier link was replaced
    for _ in range(4):
        assert client.post(RESEND, json={}, headers=H).status_code == 200
    assert client.post(RESEND, json={}, headers=H).status_code == 429   # five an hour, then wait


def test_resend_sends_nothing_once_confirmed(env):
    client = env.signup()
    assert env.confirm(env.token()).status_code == 200
    env.sent.clear()
    r = client.post(RESEND, json={}, headers=H)
    assert r.status_code == 200 and r.json()["verified"] is True
    assert env.sent == []


def test_a_mail_failure_does_not_break_signup(tmp_path, monkeypatch):
    monkeypatch.setenv("DESKFLYAI_EMAIL_VERIFICATION", "1")

    def down(to, subject, text):
        raise EmailDeliveryError("down")

    env = Env(tmp_path, mailer=down)
    client = env.signup()
    assert client.get("/api/auth/verify").json()["verified"] is False
    assert client.post(RESEND, json={}, headers=H).status_code == 502


# --------------------------------------------------------------------------- the switch
def test_it_is_off_unless_switched_on(tmp_path, monkeypatch):
    monkeypatch.delenv("DESKFLYAI_EMAIL_VERIFICATION", raising=False)
    env = Env(tmp_path)
    client = env.signup()
    assert env.sent == []
    assert client.get("/api/auth/verify").json() == {"enabled": False, "verified": True, "email": "alice@example.com"}
    assert client.post(RESEND, json={}, headers=H).status_code == 503


def test_it_stays_off_when_email_cannot_be_sent(tmp_path, monkeypatch):
    monkeypatch.setenv("DESKFLYAI_EMAIL_VERIFICATION", "1")     # switched on, but no mail service is configured
    app = create_app(budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=5), store=Store(tmp_path / "shelf.db"))
    client = TestClient(app)
    assert client.post("/api/auth/signup", json={"email": "a@example.com", "password": PW}, headers=H).status_code == 201
    assert client.get("/api/auth/verify").json()["enabled"] is False


# --------------------------------------------------------------------------- where it is required
def test_an_unconfirmed_account_cannot_be_added_to_a_workspace(env):
    owner = env.signup("owner@example.com")
    env.signup("bob@example.com")
    wid = env.store.workspace_id_for_user(env.user_id(owner))
    body = {"email": "bob@example.com", "role": "client_reviewer"}
    refused = owner.post(f"/api/workspaces/{wid}/members", json=body, headers=H)
    assert refused.status_code == 400 and "confirmed their email" in refused.text
    assert env.confirm(env.token("bob@example.com")).status_code == 200
    assert owner.post(f"/api/workspaces/{wid}/members", json=body, headers=H).status_code == 201


def test_a_managed_client_account_must_be_confirmed(env, monkeypatch):
    monkeypatch.setenv("DESKFLYAI_OPERATOR_EMAIL", "op@example.com")
    operator_id = env.store.create_user("op@example.com", PW)
    env.store.create_user("client@example.com", PW)
    with pytest.raises(AccountError, match="hasn't confirmed"):
        env.store.create_managed_workspace(operator_id, "Client Co", "client@example.com", require_verified=True)
    _, created = env.store.create_managed_workspace(operator_id, "Client Co", "client@example.com")  # switch off: allowed
    assert created is False
    _, created = env.store.create_managed_workspace(operator_id, "Other Co", "new@example.com", require_verified=True)
    assert created is True                                            # a brand-new account is invited instead


# --------------------------------------------------------------------------- other proof of ownership
def test_a_password_reset_confirms_the_address(env):
    client = env.signup()
    uid = env.user_id(client)
    anon = TestClient(env.app)
    assert anon.post("/api/auth/forgot", json={"email": "alice@example.com"}, headers=H).status_code == 200
    reset_mail = [m for m in env.sent if "Reset your" in m[1]][-1]
    token = RESET_LINK.search(reset_mail[2]).group(1)
    assert not env.store.is_email_verified(uid)
    r = anon.post("/api/auth/reset", json={"token": token, "password": "another horse 77"}, headers=H)
    assert r.status_code == 200
    assert env.store.is_email_verified(uid)


def test_a_go_live_code_confirms_the_address_but_a_wrong_code_does_not(env):
    client = env.signup()
    uid = env.user_id(client)
    aid = env.store.create_assistant(uid, BUILD)["id"]
    assert env.store.issue_go_live_code(uid, aid, "123456")
    assert not env.store.verify_go_live_code(uid, aid, "000000")
    assert not env.store.is_email_verified(uid)
    assert env.store.verify_go_live_code(uid, aid, "123456")
    assert env.store.is_email_verified(uid)


def test_staff_sign_in_counts_as_confirmed(env):
    env.store.staff_session("staff@example.com", time.time() + 3600)
    with env.store._conn() as c:
        row = c.execute("SELECT id FROM users WHERE email = ?", ("staff@example.com",)).fetchone()
    assert env.store.is_email_verified(row["id"])


# --------------------------------------------------------------------------- upgrading an existing database
def test_accounts_that_existed_before_the_feature_count_as_confirmed(tmp_path):
    store = Store(tmp_path / "shelf.db")
    uid = store.create_user("old@example.com", PW)
    assert not store.is_email_verified(uid)                          # a new account starts unconfirmed
    with store._conn() as c:                                         # make this look like a database from before
        c.execute("ALTER TABLE users DROP COLUMN email_verified_at")
    reopened = Store(tmp_path / "shelf.db")
    assert reopened.is_email_verified(uid)                           # grandfathered, not locked out
    newer = reopened.create_user("new@example.com", PW)
    assert not reopened.is_email_verified(newer)


# --------------------------------------------------------------------------- the screens
def test_the_shelf_page_and_script_know_about_confirmation(env):
    client = TestClient(env.app)
    assert 'id="verify-banner"' in client.get("/app").text
    script = client.get("/static/app.js").text
    assert "/api/auth/verify" in script and 'parts[0] === "verify"' in script
