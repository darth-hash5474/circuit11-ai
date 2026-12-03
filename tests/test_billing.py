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

H = {"x-deskflyai": "1"}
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
    monkeypatch.setenv("DESKFLYAI_PUBLIC_URL", "https://deskflyai.example")
    emails = []
    checkout_calls = []
    checkout_options = []
    portal_calls = []

    def create_checkout(params, options=None):
        checkout_calls.append(params)
        checkout_options.append(options)
        embedded = params.get("ui_mode") == "embedded_page"     # Stripe gives an embedded session no url
        return SimpleNamespace(
            id="cs_test_123", url=None if embedded else "https://checkout.stripe.test/session",
            expires_at=int(time.time()) + 3600,
        )

    def create_portal(params):
        portal_calls.append(params)
        return SimpleNamespace(url="https://billing.stripe.test/portal")

    money_calls = []     # what the app asked Stripe to cancel, refund, or expire

    stripe_client = SimpleNamespace(v1=SimpleNamespace(
        checkout=SimpleNamespace(sessions=SimpleNamespace(
            create=create_checkout, expire=lambda sid: money_calls.append(("expire", sid)),
            retrieve=lambda sid: SimpleNamespace(client_secret="cs_test_123_secret_abc", status="open"))),
        billing_portal=SimpleNamespace(sessions=SimpleNamespace(create=create_portal)),
        subscriptions=SimpleNamespace(
            cancel=lambda sid: money_calls.append(("cancel", sid)),
            retrieve=lambda sid, params=None: SimpleNamespace(
                current_period_end=1795000000, cancel_at_period_end=False,
                default_payment_method=SimpleNamespace(card=SimpleNamespace(
                    brand="visa", last4="4242", exp_month=12, exp_year=2030))),
        ),
        invoices=SimpleNamespace(list=lambda params: SimpleNamespace(data=[SimpleNamespace(
            created=1794000000, amount_paid=3900, total=3900, status="paid",
            hosted_invoice_url="https://invoice.stripe.test/i/1")])),
        charges=SimpleNamespace(list=lambda params: SimpleNamespace(data=[SimpleNamespace(id="ch_dup")])),
        refunds=SimpleNamespace(create=lambda params: money_calls.append(("refund", params["charge"]))),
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
        portal_calls=portal_calls, money_calls=money_calls, app=app,
        assistant_id=response.json()["id"], store=store,
    )


def signed_event(client, event_type, obj, created=None, secret=WEBHOOK_SECRET, event_id=None):
    timestamp = int(time.time())
    payload = json.dumps({
        "id": event_id or f"evt_{event_type.replace('.', '_')}",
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
    assert len(code) == 6 and code.isdigit()
    assert hashlib.sha256(code.encode()).hexdigest().encode() in billing_app.store.path.read_bytes()
    assert code.encode() not in billing_app.store.path.read_bytes()

    started = c.post(f"/api/assistants/{aid}/go-live/verify", json={"code": code}, headers=H)
    assert started.status_code == 200 and started.json()["checkout_url"] == "https://checkout.stripe.test/session"
    params = billing_app.checkout_calls[0]
    assert params["mode"] == "subscription"
    assert params["line_items"][0]["price_data"]["unit_amount"] == 3900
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
    assert item["billing_amount_cents"] == 3900
    assert c.delete(f"/api/assistants/{aid}", headers=H).status_code == 400
    assert c.get(f"/api/assistants/{aid}").status_code == 200

    portal = c.post(f"/api/assistants/{aid}/billing-portal", headers=H)
    assert portal.status_code == 200 and portal.json()["url"] == "https://billing.stripe.test/portal"
    assert billing_app.portal_calls == [{
        "customer": "cus_test_123", "return_url": "https://deskflyai.example/app#/shelf",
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
    assert params["line_items"][0]["price_data"]["unit_amount"] == 3900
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
    monkeypatch.setenv("DESKFLYAI_PUBLIC_URL", "")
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
    monkeypatch.delenv("DESKFLYAI_ENABLE_LIVE_BILLING", raising=False)
    response = billing_app.client.post(
        f"/api/assistants/{billing_app.assistant_id}/go-live", headers=H,
    )
    assert response.status_code == 503
    assert billing_app.emails == []


def test_resend_email_payload_and_errors_are_safe(monkeypatch):
    from shelf import emailer

    monkeypatch.setenv("RESEND_API_KEY", "re_test_secret")
    monkeypatch.setenv("DESKFLYAI_FROM_EMAIL", "Circuit11 AI <verified@example.com>")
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


# --------------------------------------------------------------------------- payment links
def link_session(sid, slug="agent-scheduler", email="owner@example.com", sub="sub_link_1", cus="cus_link_1", **extra):
    """What Stripe sends when someone pays through one of the payment links."""
    return {"id": sid, "mode": "subscription", "payment_status": "paid", "payment_link": "plink_x",
            "subscription": sub, "customer": cus, "amount_total": 3900, "metadata": {"slug": slug},
            "customer_details": {"email": email}, **extra}


def pay_link(c, sid, created=None, **kw):
    return signed_event(c, "checkout.session.completed", link_session(sid, **kw), created=created, event_id=f"evt_{sid}")


def test_paying_through_a_link_switches_the_matching_assistant_on(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    assert c.get(f"/api/assistants/{aid}/payment").json() == {
        "paid": False, "paid_web": False, "paid_link": False, "can_pay_web": True, "can_pay_link": True}
    assert pay_link(c, "cs_link_1").status_code == 200
    item = c.get(f"/api/assistants/{aid}").json()
    assert item["active"] is True and item["billing_status"] == "active"
    assert c.get(f"/api/assistants/{aid}/payment").json() == {
        "paid": True, "paid_web": False, "paid_link": True, "can_pay_web": False, "can_pay_link": False}
    assert billing_app.store.link_payment("cs_link_1")["outcome"] == "activated"
    assert billing_app.money_calls == []


def test_a_paid_assistant_cannot_be_paid_for_again_on_the_website(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    pay_link(c, "cs_link_1")
    again = c.post("/api/checkout", json={"assistant_id": aid}, headers=H)
    assert again.status_code == 409 and "payment link" in again.json()["detail"]


def test_a_second_payment_by_link_after_the_website_is_cancelled_and_refunded(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    signed_event(c, "checkout.session.completed", {
        "mode": "subscription", "payment_status": "paid", "subscription": "sub_web_1", "customer": "cus_web_1",
        "metadata": {"assistant_id": aid, "user_id": "1"}}, event_id="evt_web_paid")
    flags = c.get(f"/api/assistants/{aid}/payment").json()
    assert flags["paid_web"] and not flags["paid_link"] and not flags["can_pay_link"]
    pay_link(c, "cs_link_2", sub="sub_link_2", cus="cus_link_2")
    assert billing_app.money_calls == [("cancel", "sub_link_2"), ("refund", "ch_dup")]
    assert billing_app.store.link_payment("cs_link_2")["outcome"] == "duplicate"
    stored = billing_app.store.billing_for(1, aid)
    assert stored["stripe_subscription_id"] == "sub_web_1" and stored["paid_via"] == "web"


def test_a_second_payment_by_website_after_a_link_is_cancelled_and_refunded(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    pay_link(c, "cs_link_1")
    signed_event(c, "checkout.session.completed", {
        "mode": "subscription", "payment_status": "paid", "subscription": "sub_web_2", "customer": "cus_web_2",
        "metadata": {"assistant_id": aid, "user_id": "1"}}, event_id="evt_web_second")
    assert billing_app.money_calls == [("cancel", "sub_web_2"), ("refund", "ch_dup")]
    assert billing_app.store.billing_for(1, aid)["stripe_subscription_id"] == "sub_link_1"


def test_renewals_are_not_duplicates_and_the_guard_lifts_when_the_subscription_ends(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    pay_link(c, "cs_link_1")
    signed_event(c, "invoice.paid", {"id": "in_2", "subscription": "sub_link_1", "customer": "cus_link_1"},
                 event_id="evt_renewal")
    assert billing_app.money_calls == []                       # a renewal is the same subscription, never blocked
    assert c.get(f"/api/assistants/{aid}/payment").json()["paid"] is True
    signed_event(c, "customer.subscription.deleted", {"id": "sub_link_1", "customer": "cus_link_1",
                                                      "status": "canceled", "metadata": {}},
                 created=int(time.time()) + 60, event_id="evt_ended")
    flags = c.get(f"/api/assistants/{aid}/payment").json()
    assert flags["paid"] is False and flags["can_pay_web"] and flags["can_pay_link"]
    pay_link(c, "cs_link_3", created=int(time.time()) + 120, sub="sub_link_3", cus="cus_link_3")   # allowed again
    assert c.get(f"/api/assistants/{aid}").json()["active"] is True and billing_app.money_calls == []


def test_a_link_payment_that_cannot_be_matched_switches_nothing_on_and_alerts(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    pay_link(c, "cs_nobody", email="stranger@example.com")
    pay_link(c, "cs_wrongplan", slug="agent-tutor")                 # owner has no unpaid 'tutor' assistant
    assert c.get(f"/api/assistants/{aid}").json()["active"] is False
    assert billing_app.store.link_payment("cs_nobody")["outcome"] == "unmatched"
    assert "no Circuit11 AI account" in billing_app.store.link_payment("cs_nobody")["note"]
    assert "no 'tutor' assistant" in billing_app.store.link_payment("cs_wrongplan")["note"]


def test_other_link_products_are_recorded_and_never_switch_agents_on(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    signed_event(c, "checkout.session.completed", {
        "id": "cs_site", "mode": "payment", "payment_status": "paid", "payment_link": "plink_site",
        "amount_total": 50000, "metadata": {"slug": "static-site-payment"},
        "customer_details": {"email": "owner@example.com"}}, event_id="evt_site")
    assert billing_app.store.link_payment("cs_site")["outcome"] == "other"
    assert c.get(f"/api/assistants/{aid}").json()["active"] is False


def test_the_same_link_event_twice_changes_nothing(billing_app):
    c = billing_app.client
    pay_link(c, "cs_link_1")
    assert pay_link(c, "cs_link_1").json() == {"received": True, "duplicate": True}
    signed_event(c, "checkout.session.async_payment_succeeded", link_session("cs_link_1"), event_id="evt_async_again")
    assert billing_app.money_calls == []


# --------------------------------------------------------------------------- embedded checkout page
def start_checkout(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    c.post(f"/api/assistants/{aid}/go-live", headers=H)
    code = billing_app.emails[-1][2]
    return c.post(f"/api/assistants/{aid}/go-live/verify", json={"code": code}, headers=H)


def test_without_a_publishable_key_checkout_stays_on_the_hosted_page(billing_app, monkeypatch):
    monkeypatch.delenv("STRIPE_PUBLISHABLE_KEY", raising=False)
    started = start_checkout(billing_app)
    assert started.json()["checkout_url"] == "https://checkout.stripe.test/session"
    params = billing_app.checkout_calls[0]
    assert "ui_mode" not in params and params["success_url"].endswith("checkout=success")


def test_embedded_checkout_uses_our_own_pay_page(billing_app, monkeypatch):
    monkeypatch.setenv("STRIPE_PUBLISHABLE_KEY", "pk_test_abc123")
    c, aid = billing_app.client, billing_app.assistant_id
    started = start_checkout(billing_app)
    assert started.status_code == 200 and started.json()["checkout_url"] == f"/pay/{aid}"
    params = billing_app.checkout_calls[0]
    assert params["ui_mode"] == "embedded_page" and params["return_url"].endswith("checkout=success")
    assert "success_url" not in params and params["managed_payments"] == {"enabled": True}
    assert params["branding_settings"]["background_color"] == "#111a2e"
    assert params["line_items"][0]["price_data"]["product_data"]["tax_code"] == "txcd_10105002"

    page = c.get(f"/pay/{aid}")
    assert page.status_code == 200 and "Snip" in page.text and 'data-key="pk_test_abc123"' in page.text
    csp = page.headers["content-security-policy"]
    assert "https://js.stripe.com" in csp and "frame-src" in csp and "unsafe-eval" not in csp

    secret = c.post(f"/api/assistants/{aid}/checkout-secret", headers=H)
    assert secret.status_code == 200 and secret.json() == {"client_secret": "cs_test_123_secret_abc"}
    # a reload during the open checkout reuses the same session
    again = c.post(f"/api/assistants/{aid}/go-live/verify",
                   json={"code": billing_app.emails[-1][2]}, headers=H)
    assert again.json()["checkout_url"] == f"/pay/{aid}" and len(billing_app.checkout_calls) == 1


def test_pay_page_needs_a_login_and_an_open_checkout(billing_app, monkeypatch):
    monkeypatch.setenv("STRIPE_PUBLISHABLE_KEY", "pk_test_abc123")
    c, aid = billing_app.client, billing_app.assistant_id
    assert c.get(f"/pay/{aid}").status_code == 410                      # nothing started yet
    assert c.post(f"/api/assistants/{aid}/checkout-secret", headers=H).status_code == 409
    stranger = TestClient(billing_app.app, base_url="https://testserver")
    assert stranger.get(f"/pay/{aid}", follow_redirects=False).status_code == 303
    assert stranger.post(f"/api/assistants/{aid}/checkout-secret", headers=H).status_code == 401


def test_a_publishable_key_from_the_wrong_mode_is_ignored(billing_app, monkeypatch):
    monkeypatch.setenv("STRIPE_PUBLISHABLE_KEY", "pk_live_abc123")     # secret key is sk_test_
    assert start_checkout(billing_app).json()["checkout_url"] == "https://checkout.stripe.test/session"


def test_billing_panel_shows_plan_card_and_invoices(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    before = c.get(f"/api/assistants/{aid}/billing-details").json()
    assert before["status"] == "inactive" and before["card"] is None and before["can_manage"] is False
    c.post(f"/api/assistants/{aid}/go-live", headers=H)
    c.post(f"/api/assistants/{aid}/go-live/verify", json={"code": billing_app.emails[0][2]}, headers=H)
    signed_event(c, "checkout.session.completed", {
        "mode": "subscription", "payment_status": "paid", "subscription": "sub_test_123",
        "customer": "cus_test_123", "metadata": {"assistant_id": aid, "user_id": "1"}}, int(time.time()))
    d = c.get(f"/api/assistants/{aid}/billing-details").json()
    assert d["status"] == "active" and d["amount_cents"] == 3900 and d["can_manage"] is True
    assert d["next_charge"] == 1795000000 and d["card"] == {
        "brand": "visa", "last4": "4242", "exp_month": 12, "exp_year": 2030}
    assert d["invoices"] == [{"date": 1794000000, "amount_cents": 3900, "status": "paid",
                              "url": "https://invoice.stripe.test/i/1"}]
    stranger = TestClient(billing_app.app, base_url="https://testserver")
    assert stranger.get(f"/api/assistants/{aid}/billing-details").status_code == 401


@pytest.mark.parametrize("key,expected", [("rk_test_abc", True), ("sk_test_abc", True), ("rk_live_abc", False), ("whsec_x", False)])
def test_restricted_stripe_keys_are_accepted_like_secret_keys(billing_app, monkeypatch, key, expected):
    monkeypatch.setenv("STRIPE_SECRET_KEY", key)
    monkeypatch.setenv("DESKFLYAI_ENABLE_LIVE_BILLING", "0")       # live keys stay off unless this is "1"
    sent = billing_app.client.post(f"/api/assistants/{billing_app.assistant_id}/go-live", headers=H)
    assert (sent.status_code == 200) is expected


def test_go_live_starts_a_14_day_card_trial_and_prices_the_chosen_term(billing_app):
    c, aid = billing_app.client, billing_app.assistant_id
    c.post(f"/api/assistants/{aid}/go-live", headers=H)
    code = billing_app.emails[-1][2]
    started = c.post(f"/api/assistants/{aid}/go-live/verify", json={"code": code, "term": "yearly"}, headers=H)
    assert started.status_code == 200
    params = billing_app.checkout_calls[-1]
    assert params["subscription_data"]["trial_period_days"] == 14
    assert params["subscription_data"]["trial_settings"]["end_behavior"]["missing_payment_method"] == "cancel"
    assert params["payment_method_collection"] == "always"
    price = params["line_items"][0]["price_data"]
    assert price["recurring"] == {"interval": "year", "interval_count": 1} and price["unit_amount"] == 38800
