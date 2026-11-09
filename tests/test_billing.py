"""Per-assistant go-live verification and Stripe subscription workflow."""
import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest
from fastapi.testclient import TestClient

from shelf.accounts import Store
from shelf.catalog import LOCKED_GUARDRAILS
from shelf.emailer import EmailDeliveryError, send_go_live_code
from shelf.llm import SpendLedger
from web.main import create_app

H = {"x-cortexmods": "1"}
PW = "correct horse 42"
WEBHOOK_SECRET = "whsec_test_only"
BUILD = {
    "name": "Snip", "base": "scheduler", "personality": "friendly", "skills": ["book_meetings"],
    "knowledge": [{"type": "faq", "label": "Hours", "text": "9-6"}],
    "guardrails": list(LOCKED_GUARDRAILS), "integrations": ["calendar"],
}


@pytest.fixture
def billing_app(tmp_path, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_dummy")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK_SECRET)
    monkeypatch.setenv("CORTEXMODS_PUBLIC_URL", "https://cortexmods.example")
    emails = []
    checkout_calls = []
    checkout_options = []
    portal_calls = []

    def create_checkout(params, options=None):
        checkout_calls.append(params)
        checkout_options.append(options)
        return SimpleNamespace(
            id="cs_test_123", url="https://checkout.stripe.test/session", expires_at=int(time.time()) + 3600,
        )

    def create_portal(params):
        portal_calls.append(params)
        return SimpleNamespace(url="https://billing.stripe.test/portal")

    stripe_client = SimpleNamespace(v1=SimpleNamespace(
        checkout=SimpleNamespace(sessions=SimpleNamespace(create=create_checkout)),
        billing_portal=SimpleNamespace(sessions=SimpleNamespace(create=create_portal)),
    ))
    store = Store(tmp_path / "shelf.db")
    app = create_app(
        store=store,
        budget=SpendLedger(tmp_path / "spend.db", daily_limit_usd=5),
        email_sender=lambda email, name, code: emails.append((email, name, code)),
        stripe_client_factory=lambda key: stripe_client,
    )
    client = TestClient(app, base_url="https://testserver")
    signed_up = client.post("/api/auth/signup", json={"email": "owner@example.com", "password": PW}, headers=H)
    assert signed_up.status_code == 201
    response = client.post("/api/assistants", json={"build": BUILD}, headers=H)
    assert response.status_code == 201
    return SimpleNamespace(
        client=client, emails=emails, checkout_calls=checkout_calls, checkout_options=checkout_options,
        portal_calls=portal_calls,
        assistant_id=response.json()["id"], store=store,
    )


def signed_event(client, event_type, obj, created=None, secret=WEBHOOK_SECRET):
    timestamp = int(time.time())
    payload = json.dumps({
        "id": f"evt_{event_type.replace('.', '_')}",
        "type": event_type,
        "created": created or timestamp,
        "data": {"object": obj},
    })
    signature = hmac.new(secret.encode(), f"{timestamp}.{payload}".encode(), hashlib.sha256).hexdigest()
    return client.post(
        "/api/stripe/webhook", content=payload,
        headers={"stripe-signature": f"t={timestamp},v1={signature}"},
    )


def test_go_live_sends_code_and_starts_monthly_checkout(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    item = c.get(f"/api/assistants/{aid}").json()
    assert item["active"] is False and item["billing_status"] == "inactive"

    sent = c.post(f"/api/assistants/{aid}/go-live", headers=H)
    assert sent.status_code == 200 and sent.json()["sent"] is True
    email, name, code = billing_app.emails[0]
    assert (email, name) == ("owner@example.com", "Snip")
    assert len(code) >= 30
    assert hashlib.sha256(code.encode()).hexdigest().encode() in billing_app.store.path.read_bytes()
    assert code.encode() not in billing_app.store.path.read_bytes()

    started = c.post(f"/api/assistants/{aid}/go-live/verify", json={"code": code}, headers=H)
    assert started.status_code == 200 and started.json()["checkout_url"] == "https://checkout.stripe.test/session"
    params = billing_app.checkout_calls[0]
    assert params["mode"] == "subscription"
    assert params["line_items"][0]["price_data"]["unit_amount"] == 14900
    assert params["line_items"][0]["price_data"]["recurring"] == {"interval": "month"}
    assert params["metadata"] == params["subscription_data"]["metadata"]
    assert params["customer_email"] == "owner@example.com"
    assert billing_app.checkout_options[0]["idempotency_key"].startswith(f"assistant-{aid}-")
    pending = c.get(f"/api/assistants/{aid}").json()
    assert pending["active"] is False and pending["billing_status"] == "checkout_pending"
    assert c.put(f"/api/assistants/{aid}", json={"active": True}, headers=H).status_code == 400
    assert c.put(f"/api/assistants/{aid}", json={"build": {**BUILD, "base": "sales"}}, headers=H).status_code == 400


def test_stripe_webhooks_control_activation_and_billing_portal(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    c.post(f"/api/assistants/{aid}/go-live", headers=H)
    code = billing_app.emails[0][2]
    c.post(f"/api/assistants/{aid}/go-live/verify", json={"code": code}, headers=H)
    created = int(time.time())

    active = signed_event(c, "checkout.session.completed", {
        "mode": "subscription", "payment_status": "paid", "subscription": "sub_test_123",
        "customer": "cus_test_123", "metadata": {"assistant_id": aid, "user_id": "1"},
    }, created)
    assert active.status_code == 200 and active.json() == {"received": True}
    item = c.get(f"/api/assistants/{aid}").json()
    assert item["active"] is True and item["billing_status"] == "active"
    assert item["billing_amount_cents"] == 14900
    assert c.delete(f"/api/assistants/{aid}", headers=H).status_code == 400
    assert c.get(f"/api/assistants/{aid}").status_code == 200

    portal = c.post(f"/api/assistants/{aid}/billing-portal", headers=H)
    assert portal.status_code == 200 and portal.json()["url"] == "https://billing.stripe.test/portal"
    assert billing_app.portal_calls == [{
        "customer": "cus_test_123", "return_url": "https://cortexmods.example/#/shelf",
    }]

    canceled = signed_event(c, "customer.subscription.deleted", {
        "id": "sub_test_123", "customer": "cus_test_123", "status": "canceled",
        "metadata": {"assistant_id": aid, "user_id": "1"},
    }, created + 10)
    assert canceled.status_code == 200
    item = c.get(f"/api/assistants/{aid}").json()
    assert item["active"] is False and item["billing_status"] == "canceled"
    assert c.delete(f"/api/assistants/{aid}", headers=H).status_code == 200


def test_preview_checkout_starts_dynamic_assistant_subscription(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    response = c.post("/api/checkout", json={"assistant_id": aid}, headers=H)
    assert response.status_code == 200
    assert response.json()["checkout_url"] == "https://checkout.stripe.test/session"
    params = billing_app.checkout_calls[0]
    assert params["line_items"][0]["price_data"]["unit_amount"] == 14900
    assert params["metadata"] == {"assistant_id": aid, "user_id": "1"}
    assert c.post("/api/checkout", json={"assistant_id": aid}, headers=H).json() == response.json()
    assert len(billing_app.checkout_calls) == 1


def test_preview_checkout_is_authenticated_and_owner_scoped(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    assert c.post("/api/checkout", json={"assistant_id": aid}, headers=H).status_code == 200
    other = TestClient(c.app, base_url="https://testserver")
    other.post("/api/auth/signup", json={"email": "other@example.com", "password": PW}, headers=H)
    assert other.post("/api/checkout", json={"assistant_id": aid}, headers=H).status_code == 404


def test_preview_checkout_rejects_an_incomplete_assistant(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    c.put(f"/api/assistants/{aid}", json={"build": {"base": "scheduler"}}, headers=H)
    response = c.post("/api/checkout", json={"assistant_id": aid}, headers=H)
    assert response.status_code == 400
    assert "personality" in response.json()["detail"].lower()
    assert billing_app.checkout_calls == []


def test_existing_subscription_keeps_its_legacy_price_lock(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    with billing_app.store._conn() as conn:
        conn.execute(
            "INSERT INTO assistant_billing (assistant_id, user_id, amount_cents, status, updated_at) "
            "VALUES (?, 1, 2300, 'active', ?)", (aid, time.time()))
        conn.execute("UPDATE assistants SET active = 1 WHERE id = ?", (aid,))
    unchanged = c.put(f"/api/assistants/{aid}", json={"build": BUILD}, headers=H)
    assert unchanged.status_code == 200
    repriced = c.put(f"/api/assistants/{aid}", json={"build": {**BUILD, "base": "sales"}}, headers=H)
    assert repriced.status_code == 400


def test_waitlist_records_public_email_requests_once_per_connection(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    payload = {"email": "Visitor@example.com", "integration_id": "calendar"}
    assert c.post("/api/waitlist", json=payload, headers=H).status_code == 201
    assert c.post("/api/waitlist", json=payload, headers=H).status_code == 201
    with billing_app.store._conn() as conn:
        rows = conn.execute(
            "SELECT email, integration FROM waitlist_requests WHERE user_id IS NULL"
        ).fetchall()
    assert [(row["email"], row["integration"]) for row in rows] == [("visitor@example.com", "calendar")]
    assert c.post("/api/waitlist", json={**payload, "integration_id": "website_chat"}, headers=H).status_code == 422


def test_webhook_rejects_bad_signatures_and_does_not_need_custom_header(billing_app):
    c = billing_app.client
    assert c.post("/api/stripe/webhook", content="{}", headers={"stripe-signature": "bad"}).status_code == 400
    response = signed_event(c, "unhandled.event", {})
    assert response.status_code == 200


def test_go_live_is_owner_scoped_and_codes_are_attempt_limited(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    other = TestClient(c.app, base_url="https://testserver")
    assert other.post(f"/api/assistants/{aid}/go-live", headers=H).status_code == 401
    other.post("/api/auth/signup", json={"email": "other@example.com", "password": PW}, headers=H)
    assert other.post(f"/api/assistants/{aid}/go-live", headers=H).status_code == 404

    c.post(f"/api/assistants/{aid}/go-live", headers=H)
    code = billing_app.emails[0][2]
    for _ in range(5):
        assert c.post(f"/api/assistants/{aid}/go-live/verify", json={"code": "wrong"}, headers=H).status_code == 400
    assert c.post(f"/api/assistants/{aid}/go-live/verify", json={"code": code}, headers=H).status_code == 400
    assert billing_app.checkout_calls == []


def test_go_live_needs_provider_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "")
    monkeypatch.setenv("CORTEXMODS_PUBLIC_URL", "")
    c = TestClient(create_app(
        store=Store(tmp_path / "shelf.db"),
        budget=SpendLedger(tmp_path / "spend.db", daily_limit_usd=5),
        email_sender=lambda *_: pytest.fail("must not send without Stripe configuration"),
    ))
    c.post("/api/auth/signup", json={"email": "owner@example.com", "password": PW}, headers=H)
    aid = c.post("/api/assistants", json={"build": BUILD}, headers=H).json()["id"]
    response = c.post(f"/api/assistants/{aid}/go-live", headers=H)
    assert response.status_code == 503 and "isn't configured" in response.json()["detail"]


def test_live_billing_stays_disabled_without_explicit_opt_in(billing_app, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_live_never_use_in_tests")
    monkeypatch.delenv("CORTEXMODS_ENABLE_LIVE_BILLING", raising=False)
    response = billing_app.client.post(
        f"/api/assistants/{billing_app.assistant_id}/go-live", headers=H,
    )
    assert response.status_code == 503
    assert billing_app.emails == []


def test_resend_email_payload_and_errors_are_safe(monkeypatch):
    from shelf import emailer

    monkeypatch.setenv("RESEND_API_KEY", "re_test_secret")
    monkeypatch.setenv("CORTEXMODS_FROM_EMAIL", "Cortex Mods <verified@example.com>")
    requests = []

    class Response:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

    def fake_urlopen(request, timeout):
        requests.append((request, timeout))
        return Response()

    monkeypatch.setattr(emailer, "urlopen", fake_urlopen)
    send_go_live_code("owner@example.com", "Snip", "random-one-time-key")
    request, timeout = requests[0]
    payload = json.loads(request.data)
    assert request.full_url == "https://api.resend.com/emails" and timeout == 10
    assert request.get_header("Authorization") == "Bearer re_test_secret"
    assert payload["to"] == ["owner@example.com"] and "random-one-time-key" in payload["text"]
    assert "<script>" not in payload["text"]

    def failed_urlopen(*_, **__):
        raise HTTPError("https://api.resend.com/emails", 401, "unauthorized", None, None)

    monkeypatch.setattr(emailer, "urlopen", failed_urlopen)
    with pytest.raises(EmailDeliveryError, match="couldn't send"):
        send_go_live_code("owner@example.com", "Snip", "random-one-time-key")
