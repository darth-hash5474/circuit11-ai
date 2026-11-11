"""Staff sign-in through the devforgeict.com bridge."""
import base64
import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient

from shelf.accounts import Store
from web.main import create_app

H = {"x-deskflyai": "1"}
OP = "me@example.com"
SECRET = "s" * 40


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def token(secret=SECRET, aud="deskflyai", sub=OP, exp_in=60, sx_in=3600, jti="j1", iss="devforgeict.com"):
    now = int(time.time())
    body = b64(json.dumps({"iss": iss, "aud": aud, "sub": sub, "iat": now, "exp": now + exp_in, "jti": jti,
                           "sx": now + sx_in}).encode())
    sig = hmac.new(secret.encode(), f"devforge-sso-v1.{body}".encode(), hashlib.sha256).digest()
    return f"{body}.{b64(sig)}"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DESKFLYAI_SSO_SECRET", SECRET)
    monkeypatch.setenv("DESKFLYAI_OPERATOR_EMAIL", OP)
    app = create_app(store=Store(tmp_path / "shelf.db"))
    return TestClient(app, follow_redirects=False)


def test_a_valid_token_signs_the_operator_in_and_unlocks_operator_powers(client):
    r = client.get("/sso", params={"token": token()})
    assert r.status_code == 303 and r.headers["location"] == "/app"
    me = client.get("/api/me", headers=H).json()["user"]
    assert me["email"] == OP
    assert client.get("/api/auth/mfa", headers=H).json()["unlocked"] is True


def test_a_token_works_only_once(client):
    t = token()
    assert client.get("/sso", params={"token": t}).headers["location"] == "/app"
    other_browser = TestClient(client.app, follow_redirects=False)
    assert other_browser.get("/sso", params={"token": t}).headers["location"] == "/staff"
    assert other_browser.get("/api/me", headers=H).status_code == 401


@pytest.mark.parametrize("kw", [{"secret": "x" * 40}, {"aud": "outreach"}, {"sub": "other@example.com"},
                                {"exp_in": -5}, {"iss": "evil.example"}])
def test_bad_tokens_are_refused(client, kw):
    r = client.get("/sso", params={"token": token(**kw)})
    assert r.headers["location"] == "/staff"
    assert client.get("/api/me", headers=H).status_code == 401


def test_the_session_never_outlives_the_access_key(client):
    r = client.get("/sso", params={"token": token(sx_in=120)})
    cookie = r.headers["set-cookie"]
    assert any(f"Max-Age={n}" in cookie for n in (118, 119, 120))      # the 120 seconds the key has left


def test_the_operator_cannot_use_a_password_when_the_bridge_is_on(client):
    r = client.post("/api/auth/login", json={"email": OP, "password": "whatever long password 1"}, headers=H)
    assert r.status_code == 403 and "devforgeict.com" in r.json()["detail"]


def test_staff_link_goes_to_the_dashboard(client):
    assert client.get("/staff").headers["location"].startswith("https://devforgeict.com")


@pytest.mark.parametrize("secret,email", [("short", OP), (SECRET, ""), ("short", "")])
def test_a_bad_bridge_setup_leaves_the_site_running_with_staff_sign_in_off(tmp_path, monkeypatch, secret, email):
    monkeypatch.setenv("DESKFLYAI_SSO_SECRET", secret)
    monkeypatch.setenv("DESKFLYAI_OPERATOR_EMAIL", email)
    c = TestClient(create_app(store=Store(tmp_path / "shelf.db")), follow_redirects=False)   # must not raise
    assert c.get("/health").status_code == 200
    assert c.get("/sso", params={"token": token(secret=secret)}).headers["location"] == "/staff"
    assert c.get("/api/me", headers=H).status_code == 401
