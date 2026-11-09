"""Operator alerts: unexpected errors and the daily AI budget."""
from fastapi.testclient import TestClient

from shelf.accounts import Store
from shelf.alerts import MAX_PER_DAY, Alerts
from shelf.llm import SpendLedger
from web.main import create_app


def make(tmp_path, monkeypatch, budget=5.0):
    monkeypatch.setenv("CORTEXMODS_ALERT_EMAIL", "ops@example.com")
    mail = []
    ledger = SpendLedger(tmp_path / "s.db", daily_limit_usd=budget)
    app = create_app(llm_factory=lambda: None, budget=ledger, store=Store(tmp_path / "a.db"),
                     mailer=lambda to, subject, text: mail.append((to, subject, text)), alert_background=False)
    return app, ledger, mail


def test_unexpected_errors_email_the_operator_once_an_hour(tmp_path, monkeypatch):
    app, _, mail = make(tmp_path, monkeypatch)

    @app.get("/boom")
    def boom():
        raise RuntimeError("database fell over")

    c = TestClient(app, raise_server_exceptions=False)
    r = c.get("/boom")
    assert r.status_code == 500 and "went wrong" in r.json()["error"] and "database" not in r.text
    c.get("/boom")
    assert len(mail) == 1
    to, subject, text = mail[0]
    assert to == "ops@example.com" and "RuntimeError at GET /boom" in subject and "database fell over" in text


def test_budget_running_out_emails_once_per_day(tmp_path, monkeypatch):
    app, ledger, mail = make(tmp_path, monkeypatch, budget=0.05)
    ledger.record(1.0)
    c = TestClient(app)
    assert c.get("/api/ai").json()["available"] is False
    assert c.get("/api/ai").json()["available"] is False
    assert len(mail) == 1 and "budget" in mail[0][1].lower()


def test_no_alert_address_means_no_email(tmp_path, monkeypatch):
    app, _, mail = make(tmp_path, monkeypatch)
    monkeypatch.delenv("CORTEXMODS_ALERT_EMAIL")

    @app.get("/boom")
    def boom():
        raise ValueError("x")

    TestClient(app, raise_server_exceptions=False).get("/boom")
    assert mail == []


def test_alerts_have_a_daily_ceiling():
    sent = []
    alerts = Alerts(lambda s, t: sent.append(s), log=lambda *_: None, background=False)
    for i in range(MAX_PER_DAY + 5):
        alerts.notify(f"kind-{i}", f"problem {i}", "details")
    assert len(sent) == MAX_PER_DAY
