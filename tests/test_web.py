"""Web app: page, static assets, catalog and quote API, security headers."""
from fastapi.testclient import TestClient

import os
import tempfile

os.environ["AGENTSHELF_DATA_DIR"] = tempfile.mkdtemp(prefix="shelf-test-")
os.environ.pop("ANTHROPIC_API_KEY", None)

from web.main import create_app  # noqa: E402

client = TestClient(create_app())
H = {"x-agentshelf": "1"}


def test_page_and_assets():
    r = client.get("/")
    assert r.status_code == 200 and "AgentShelf" in r.text
    for path in ("/static/app.js", "/static/figure.js", "/static/icons.js", "/static/app.css", "/static/logo.svg"):
        assert client.get(path).status_code == 200, path


def test_security_headers():
    h = client.get("/").headers
    assert "script-src 'self'" in h["content-security-policy"] and h["x-frame-options"] == "DENY"


def test_catalog_api():
    cat = client.get("/api/catalog").json()
    assert {b["id"] for b in cat["bases"]} >= {"support", "sales", "tutor"}
    assert cat["pricing"]["max_skills"] == 6


def test_quote_api_prices_and_validates():
    build = {"base": "scheduler", "skills": ["book_meetings", "send_reminders", "handoff"],
             "guardrails": ["privacy", "spend_cap"], "integrations": ["calendar"]}
    r = client.post("/api/quote", json=build, headers=H).json()
    assert r["problems"] == [] and r["quote"]["total_usd"] == 19 + 5 + 4
    bad = client.post("/api/quote", json={"base": "robot"}, headers=H).json()
    assert any("unknown base" in p for p in bad["problems"])
    assert client.post("/api/quote", json={"name": "x" * 100}, headers=H).status_code == 422


def test_health():
    assert client.get("/health").json() == {"ok": True}
