"""Web app: page, static assets, catalog and quote API, security headers."""
from fastapi.testclient import TestClient

import os
from pathlib import Path
import tempfile

os.environ["DESKFLYAI_DATA_DIR"] = tempfile.mkdtemp(prefix="shelf-test-")
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["AGENT_API_KEY"] = ""
os.environ["GEMINI_API_KEY"] = ""

from web.main import create_app  # noqa: E402

client = TestClient(create_app())
H = {"x-deskflyai": "1"}


def test_page_and_assets():
    r = client.get("/")
    assert r.status_code == 200 and "Circuit11 AI" in r.text
    for path in ("/static/app.js", "/static/figure.js", "/static/icons.js", "/static/app.css", "/static/logo.svg"):
        assert client.get(path).status_code == 200, path
    js = client.get("/static/app.js").text
    assert "/api/waitlist" in js and "limit_reached" in js and "simulateReply" in js
    assert "FREE_TEST_TURNS" not in js and "/api/checkout" not in js
    page = client.get("/app").text
    assert "booth-paywall" not in page and "activate your live shelf space" not in page
    assert "Join the waitlist" in page and "blur" not in page.lower()


def test_security_headers():
    h = client.get("/").headers
    assert "script-src 'self'" in h["content-security-policy"] and h["x-frame-options"] == "DENY"


def test_catalog_api():
    cat = client.get("/api/catalog").json()
    assert {b["id"] for b in cat["bases"]} >= {"support", "sales", "tutor"}
    assert cat["pricing"]["max_skills"] == 6


def test_quote_api_prices_and_validates():
    build = {"base": "scheduler", "skills": ["bookings", "answer_questions"],
             "guardrails": ["privacy", "spend_cap"], "integrations": ["calendar"]}
    r = client.post("/api/quote", json=build, headers=H).json()
    assert r["problems"] == [] and r["quote"]["total_usd"] == 39
    bad = client.post("/api/quote", json={"base": "robot"}, headers=H).json()
    assert any("unknown base" in p for p in bad["problems"])
    assert client.post("/api/quote", json={"name": "x" * 100}, headers=H).status_code == 422


def test_health():
    assert client.get("/health").json() == {"ok": True}


def test_privacy_and_terms_pages(tmp_path, monkeypatch):
    from shelf.llm import SpendLedger
    from web.main import create_app
    monkeypatch.setenv("DESKFLYAI_FROM_EMAIL", "Circuit11 AI <agent@circuit11.com>")
    c = TestClient(create_app(llm_factory=lambda: None, budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=1),
                              store=__import__("shelf.accounts", fromlist=["Store"]).Store(tmp_path / "a.db")))
    p = c.get("/privacy")
    assert p.status_code == 200 and "Anthropic" in p.text and "agent@circuit11.com" in p.text
    t = c.get("/terms")
    assert t.status_code == 200 and "Kansas" in t.text
    assert 'href="/privacy"' in c.get("/").text and 'href="/terms"' in c.get("/").text


def test_widget_greets_once_per_visit_and_can_be_turned_off():
    js = (Path(__file__).resolve().parent.parent / "web" / "static" / "widget.js").read_text()
    assert 'data-greet="off"' in js and "sessionStorage" in js and "AI assistant" in js
    assert 'script.getAttribute("data-greet") !== "off"' in js      # on by default, opt-out per site


def test_industry_pages():
    from fastapi.testclient import TestClient
    from web.industries import INDUSTRIES
    from web.main import create_app
    from shelf.accounts import Store
    import tempfile, os
    client = TestClient(create_app(store=Store(os.path.join(tempfile.mkdtemp(), "t.db"))))
    for slug in INDUSTRIES:
        r = client.get(f"/for/{slug}")
        assert r.status_code == 200 and "AI" in r.text
        assert f"/for/{slug}" in client.get("/sitemap.xml").text
    assert client.get("/for/nope").status_code == 404
    assert "/for/dental-medical" not in client.get("/sitemap.xml").text
    assert client.get("/for/dental-medical").status_code == 404


def test_receptionist_setup_builds_a_launch_ready_assistant():
    import os, tempfile
    from fastapi.testclient import TestClient
    from shelf.accounts import Store
    from shelf.publishing import launch_problems
    from web.main import create_app
    client = TestClient(create_app(store=Store(os.path.join(tempfile.mkdtemp(), "t.db"))), base_url="https://testserver")
    r = client.post("/api/auth/signup", json={"email": "o@example.com", "password": "correct horse battery"}, headers=H)
    assert r.status_code in (200, 201), r.text
    body = {"business": "Prairie Plumbing", "trade": "Plumbing", "services": "leaks, drains, water heaters",
            "towns": "Wichita, Derby", "hours": "Mon to Fri 7am to 5pm", "emergency": "Gas smell: call 911"}
    made = client.post("/api/assistants/receptionist", json=body, headers=H)
    assert made.status_code == 201, made.text
    build = made.json()["build"]
    assert build["base"] == "support" and "job_requests" in build["skills"] and len(build["knowledge"]) == 3
    assert launch_problems(build) == []
    assert "Gas smell: call 911" in build["knowledge"][2]["text"]


def test_sample_receptionist_is_one_click_and_launch_ready():
    import os, tempfile
    from fastapi.testclient import TestClient
    from shelf.accounts import Store
    from shelf.publishing import launch_problems
    from web.main import create_app
    client = TestClient(create_app(store=Store(os.path.join(tempfile.mkdtemp(), "t.db"))), base_url="https://testserver")
    assert client.post("/api/auth/signup", json={"email": "s@example.com", "password": "correct horse battery"}, headers=H).status_code in (200, 201)
    made = client.post("/api/assistants/sample", json={}, headers=H)
    assert made.status_code == 201 and made.json()["build"]["name"] == "Prairie Plumbing"
    assert launch_problems(made.json()["build"]) == []
