"""Accounts and the shelf: signup, login, sessions, password storage, CRUD, limits, ownership."""
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from shelf import accounts
from shelf.accounts import MAX_ASSISTANTS, AccountError, Store, check_password, hash_password
from shelf.catalog import LOCKED_GUARDRAILS
from shelf.llm import SpendLedger
from web.main import SESSION_COOKIE, create_app

H = {"x-cortexmods": "1"}
PW = "correct horse 42"
BUILD = {"name": "Snip", "base": "scheduler", "personality": "friendly", "skills": ["book_meetings"],
         "knowledge": [{"type": "faq", "label": "Hours", "text": "9-6"}], "guardrails": list(LOCKED_GUARDRAILS),
         "integrations": ["calendar"]}


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "shelf.db")


@pytest.fixture
def app(tmp_path, store):
    return create_app(budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=5), store=store)


def signup(app, email="alice@example.com", password=PW) -> TestClient:
    c = TestClient(app)
    r = c.post("/api/auth/signup", json={"email": email, "password": password}, headers=H)
    assert r.status_code == 201, r.text
    return c


# --------------------------------------------------------------------------- passwords
def test_passwords_are_scrypt_hashed_and_salted():
    a, b = hash_password(PW), hash_password(PW)
    assert a.startswith("scrypt$") and PW not in a and a != b  # random salt each time
    assert check_password(PW, a) and not check_password("wrong password!", a)
    assert not check_password(PW, "garbage")


def test_production_default_cost(monkeypatch):
    monkeypatch.delenv("CORTEXMODS_SCRYPT_N", raising=False)
    assert accounts._scrypt_n() == 2 ** 15


def test_database_never_holds_the_password(store):
    store.create_user("alice@example.com", PW)
    raw = store.path.read_bytes()
    assert PW.encode() not in raw


# --------------------------------------------------------------------------- signup rules
@pytest.mark.parametrize("email,password,needle", [
    ("not-an-email", PW, "valid email"),
    ("alice@example", PW, "valid email"),
    ("alice@example.com", "short", "at least 10"),
    ("alice@example.com", "aaaaaaaaaaaa", "harder-to-guess"),
    ("alice@example.com", "alice@example.com", "harder-to-guess"),
])
def test_signup_rules(store, email, password, needle):
    with pytest.raises(AccountError, match=needle):
        store.create_user(email, password)


def test_duplicate_email_is_case_insensitive(store):
    store.create_user("Alice@Example.com", PW)
    with pytest.raises(AccountError, match="already exists"):
        store.create_user("alice@example.com ", PW)


def test_signup_endpoint_sets_safe_session_cookie(app):
    c = TestClient(app)
    r = c.post("/api/auth/signup", json={"email": "alice@example.com", "password": PW}, headers=H)
    assert r.status_code == 201 and r.json()["user"]["email"] == "alice@example.com"
    cookie = r.headers["set-cookie"]
    assert f"{SESSION_COOKIE}=" in cookie and "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    assert c.get("/api/me").json()["user"]["email"] == "alice@example.com"


def test_https_public_origin_always_sets_secure_cookie(tmp_path, monkeypatch):
    monkeypatch.setenv("CORTEXMODS_PUBLIC_URL", "https://cortexmods.example")
    monkeypatch.setenv("CORTEXMODS_SECURE_COOKIES", "0")
    c = TestClient(create_app(
        budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=5),
        store=Store(tmp_path / "shelf.db"),
    ), base_url="https://testserver")
    r = c.post("/api/auth/signup", json={"email": "secure@example.com", "password": PW}, headers=H)
    assert r.status_code == 201 and "secure" in r.headers["set-cookie"].lower()


def test_signup_errors_are_readable(app):
    c = TestClient(app)
    r = c.post("/api/auth/signup", json={"email": "nope", "password": PW}, headers=H)
    assert r.status_code == 400 and "valid email" in r.json()["detail"]


# --------------------------------------------------------------------------- login / sessions
def test_login_and_generic_failures(app):
    signup(app)
    c = TestClient(app)
    bad_pw = c.post("/api/auth/login", json={"email": "alice@example.com", "password": "wrong password!"}, headers=H)
    no_user = c.post("/api/auth/login", json={"email": "nobody@example.com", "password": PW}, headers=H)
    assert bad_pw.status_code == no_user.status_code == 401
    assert bad_pw.json()["detail"] == no_user.json()["detail"]  # doesn't reveal which emails exist
    ok = c.post("/api/auth/login", json={"email": "ALICE@example.com", "password": PW}, headers=H)
    assert ok.status_code == 200 and c.get("/api/me").status_code == 200


def test_login_is_rate_limited(app):
    signup(app)
    c = TestClient(app)
    for _ in range(10):
        c.post("/api/auth/login", json={"email": "alice@example.com", "password": "wrong password!"}, headers=H)
    r = c.post("/api/auth/login", json={"email": "alice@example.com", "password": PW}, headers=H)
    assert r.status_code == 429


def test_logout_ends_the_session(app):
    c = signup(app)
    assert c.post("/api/auth/logout", headers=H).status_code == 200
    assert c.get("/api/me").status_code == 401


def test_expired_and_forged_sessions_fail(store):
    uid = store.create_user("alice@example.com", PW)
    token = store.create_session(uid)
    assert store.user_for(token)["id"] == uid
    assert store.user_for("forged-token") is None and store.user_for(None) is None
    with sqlite3.connect(store.path) as c:
        c.execute("UPDATE sessions SET expires_at = ?", (time.time() - 1,))
    assert store.user_for(token) is None


def test_session_tokens_are_stored_hashed(store):
    uid = store.create_user("alice@example.com", PW)
    token = store.create_session(uid)
    assert token.encode() not in store.path.read_bytes()


# --------------------------------------------------------------------------- the shelf
def test_shelf_crud(app):
    c = signup(app)
    assert c.get("/api/assistants").json() == {"assistants": []}
    blank = c.post("/api/assistants", json={}, headers=H)
    assert blank.status_code == 201 and blank.json()["build"]["guardrails"] == list(LOCKED_GUARDRAILS)
    aid = c.post("/api/assistants", json={"build": BUILD}, headers=H).json()["id"]
    got = c.get(f"/api/assistants/{aid}").json()
    assert got["build"]["name"] == "Snip" and got["active"] is False
    upd = c.put(f"/api/assistants/{aid}", json={"build": {**BUILD, "name": "Snippy"}, "active": False}, headers=H).json()
    assert upd["build"]["name"] == "Snippy" and upd["active"] is False
    dup = c.post(f"/api/assistants/{aid}/duplicate", headers=H).json()
    assert dup["id"] != aid and dup["build"]["name"] == "Snippy (copy)"
    assert len(c.get("/api/assistants").json()["assistants"]) == 3
    assert c.delete(f"/api/assistants/{aid}", headers=H).status_code == 200
    assert c.get(f"/api/assistants/{aid}").status_code == 404


def test_locked_rules_are_always_kept(app):
    c = signup(app)
    r = c.post("/api/assistants", json={"build": {**BUILD, "guardrails": ["on_topic"]}}, headers=H).json()
    assert r["build"]["guardrails"][:2] == list(LOCKED_GUARDRAILS)


def test_invalid_builds_are_rejected(app):
    c = signup(app)
    r = c.post("/api/assistants", json={"build": {**BUILD, "base": "robot"}}, headers=H)
    assert r.status_code == 400 and "isn't valid" in r.json()["detail"]
    aid = c.post("/api/assistants", json={"build": BUILD}, headers=H).json()["id"]
    assert c.put(f"/api/assistants/{aid}", json={"build": {**BUILD, "skills": ["teleport"]}}, headers=H).status_code == 400


def test_shelf_limit(app, monkeypatch):
    monkeypatch.setattr(accounts, "MAX_ASSISTANTS", 2)
    c = signup(app)
    for _ in range(2):
        assert c.post("/api/assistants", json={}, headers=H).status_code == 201
    r = c.post("/api/assistants", json={}, headers=H)
    assert r.status_code == 400 and "up to 2" in r.json()["detail"]
    assert MAX_ASSISTANTS == 25  # the real default


def test_users_cannot_touch_each_others_assistants(app):
    alice, bob = signup(app, "alice@example.com"), signup(app, "bob@example.com")
    aid = alice.post("/api/assistants", json={"build": BUILD}, headers=H).json()["id"]
    assert bob.get("/api/assistants").json() == {"assistants": []}
    assert bob.get(f"/api/assistants/{aid}").status_code == 404
    assert bob.put(f"/api/assistants/{aid}", json={"active": False}, headers=H).status_code == 404
    assert bob.post(f"/api/assistants/{aid}/duplicate", headers=H).status_code == 404
    assert bob.delete(f"/api/assistants/{aid}", headers=H).status_code == 404
    assert alice.get(f"/api/assistants/{aid}").json()["active"] is False  # untouched


def test_shelf_needs_login_and_header(app):
    anon = TestClient(app)
    assert anon.get("/api/assistants").status_code == 401
    assert anon.post("/api/assistants", json={}, headers=H).status_code == 401
    c = signup(app)
    assert c.post("/api/assistants", json={}).status_code == 403          # missing header
    aid = c.post("/api/assistants", json={}, headers=H).json()["id"]
    assert c.delete(f"/api/assistants/{aid}").status_code == 403
    assert c.put(f"/api/assistants/{aid}", json={}).status_code == 403


def test_old_database_gets_new_columns(tmp_path):
    """A database made before amount_cents existed still works after an upgrade."""
    import sqlite3
    from shelf.accounts import SCHEMA
    path = tmp_path / "old.db"
    old_schema = SCHEMA.replace("    amount_cents INTEGER,\n", "")
    assert old_schema != SCHEMA
    with sqlite3.connect(path) as c:
        c.executescript(old_schema)
    store = Store(path)
    uid = store.create_user("old@example.com", "correct horse 42")
    item = store.create_assistant(uid, {})
    assert store.list_assistants(uid)[0]["id"] == item["id"]
    Store(path)  # running the upgrade twice is harmless


# ------------------------------------------------------------------ password reset
def reset_app(tmp_path):
    sent = []
    store = Store(tmp_path / "shelf.db")
    app = create_app(llm_factory=lambda: None, budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=5), store=store,
                     mailer=lambda to, subject, text: sent.append((to, subject, text)))
    c = TestClient(app)
    assert c.post("/api/auth/signup", json={"email": "owner@example.com", "password": PW}, headers=H).status_code == 201
    return app, c, sent


def link_token(text):
    import re
    return re.search(r"#/reset/([A-Za-z0-9_-]+)", text).group(1)


def test_password_reset_flow(tmp_path):
    app, old_session, sent = reset_app(tmp_path)
    anon = TestClient(app)
    r = anon.post("/api/auth/forgot", json={"email": "Owner@Example.com"}, headers=H)
    assert r.status_code == 200 and len(sent) == 1 and sent[0][0] == "owner@example.com"
    token = link_token(sent[0][2])
    assert anon.post("/api/auth/reset", json={"token": token, "password": "short"}, headers=H).status_code == 400
    r = anon.post("/api/auth/reset", json={"token": token, "password": "a brand new phrase 7"}, headers=H)
    assert r.status_code == 200 and anon.get("/api/me").status_code == 200
    assert old_session.get("/api/me").status_code == 401                       # old logins are ended
    assert anon.post("/api/auth/reset", json={"token": token, "password": "another new phrase 8"},
                     headers=H).status_code == 400                               # the link works once
    assert TestClient(app).post("/api/auth/login", json={"email": "owner@example.com", "password": PW},
                                headers=H).status_code == 401
    assert TestClient(app).post("/api/auth/login", json={"email": "owner@example.com", "password": "a brand new phrase 7"},
                                headers=H).status_code == 200


def test_forgot_password_does_not_reveal_accounts(tmp_path):
    app, _, sent = reset_app(tmp_path)
    anon = TestClient(app)
    real = anon.post("/api/auth/forgot", json={"email": "owner@example.com"}, headers=H).json()
    fake = anon.post("/api/auth/forgot", json={"email": "nobody@example.com"}, headers=H).json()
    assert real == fake and len(sent) == 1


def test_reset_links_expire(tmp_path, monkeypatch):
    app, _, sent = reset_app(tmp_path)
    anon = TestClient(app)
    anon.post("/api/auth/forgot", json={"email": "owner@example.com"}, headers=H)
    token = link_token(sent[0][2])
    real_time = time.time
    monkeypatch.setattr(accounts.time, "time", lambda: real_time() + accounts.RESET_TTL_S + 5)
    assert anon.post("/api/auth/reset", json={"token": token, "password": "a brand new phrase 7"}, headers=H).status_code == 400


def test_only_the_token_hash_is_stored(tmp_path):
    app, _, sent = reset_app(tmp_path)
    TestClient(app).post("/api/auth/forgot", json={"email": "owner@example.com"}, headers=H)
    token = link_token(sent[0][2])
    raw = (tmp_path / "shelf.db").read_bytes()
    assert token.encode() not in raw


# ------------------------------------------------------------------ deleting an account
def test_delete_account_removes_everything_and_cancels_billing(tmp_path, monkeypatch):
    from types import SimpleNamespace
    canceled, expired = [], []
    fake_stripe = SimpleNamespace(v1=SimpleNamespace(
        subscriptions=SimpleNamespace(cancel=lambda sid: canceled.append(sid)),
        checkout=SimpleNamespace(sessions=SimpleNamespace(expire=lambda sid: expired.append(sid)))))
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fake")
    store = Store(tmp_path / "shelf.db")
    app = create_app(llm_factory=lambda: None, budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=5), store=store,
                     stripe_client_factory=lambda key: fake_stripe)
    owner, other = TestClient(app), TestClient(app)
    owner.post("/api/auth/signup", json={"email": "owner@example.com", "password": PW}, headers=H)
    other.post("/api/auth/signup", json={"email": "other@example.com", "password": PW}, headers=H)
    paid = owner.post("/api/assistants", json={}, headers=H).json()["id"]
    pending = owner.post("/api/assistants", json={}, headers=H).json()["id"]
    kept = other.post("/api/assistants", json={}, headers=H).json()["id"]
    uid = owner.get("/api/me").json()["user"]["id"]
    with store._conn() as c:
        c.execute("INSERT INTO assistant_billing (assistant_id, user_id, stripe_subscription_id, status, updated_at) "
                  "VALUES (?, ?, 'sub_123', 'active', 0)", (paid, uid))
        c.execute("INSERT INTO assistant_billing (assistant_id, user_id, checkout_session_id, status, updated_at) "
                  "VALUES (?, ?, 'cs_456', 'checkout_pending', 0)", (pending, uid))

    r = owner.request("DELETE", "/api/account", json={"password": "wrong password here"}, headers=H)
    assert r.status_code == 400 and owner.get("/api/me").status_code == 200 and canceled == []

    r = owner.request("DELETE", "/api/account", json={"password": PW}, headers=H)
    assert r.status_code == 200
    assert canceled == ["sub_123"] and expired == ["cs_456"]
    assert owner.get("/api/me").status_code == 401
    assert TestClient(app).post("/api/auth/login", json={"email": "owner@example.com", "password": PW},
                                headers=H).status_code == 401
    with store._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM assistants WHERE user_id = ?", (uid,)).fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM assistant_billing WHERE user_id = ?", (uid,)).fetchone()[0] == 0
    assert other.get(f"/api/assistants/{kept}").status_code == 200          # other people's data is untouched


def test_delete_account_keeps_everything_if_stripe_fails(tmp_path, monkeypatch):
    import stripe
    from types import SimpleNamespace
    def boom(sid):
        raise stripe.APIConnectionError("down")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fake")
    store = Store(tmp_path / "shelf.db")
    app = create_app(llm_factory=lambda: None, budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=5), store=store,
                     stripe_client_factory=lambda key: SimpleNamespace(v1=SimpleNamespace(
                         subscriptions=SimpleNamespace(cancel=boom))))
    owner = TestClient(app)
    owner.post("/api/auth/signup", json={"email": "owner@example.com", "password": PW}, headers=H)
    aid = owner.post("/api/assistants", json={}, headers=H).json()["id"]
    uid = owner.get("/api/me").json()["user"]["id"]
    with store._conn() as c:
        c.execute("INSERT INTO assistant_billing (assistant_id, user_id, stripe_subscription_id, status, updated_at) "
                  "VALUES (?, ?, 'sub_1', 'active', 0)", (aid, uid))
    assert owner.request("DELETE", "/api/account", json={"password": PW}, headers=H).status_code == 502
    assert owner.get(f"/api/assistants/{aid}").status_code == 200
