"""The product moved from deskflyai.com to ai.circuit11.com. The OLD host must keep serving what customers' websites
depend on (the widget, the API, hosted chat pages, /health) and only redirect the human-facing pages."""
import os
import tempfile

from fastapi.testclient import TestClient

os.environ["DESKFLYAI_DATA_DIR"] = tempfile.mkdtemp(prefix="shelf-test-")
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["AGENT_API_KEY"] = ""
os.environ["GEMINI_API_KEY"] = ""

from shelf.accounts import Store  # noqa: E402
from web.main import create_app  # noqa: E402

NEW = "https://ai.circuit11.com"


def clients(monkeypatch, public=NEW):
    if public:
        monkeypatch.setenv("DESKFLYAI_PUBLIC_URL", public)
    else:
        monkeypatch.delenv("DESKFLYAI_PUBLIC_URL", raising=False)
    app = create_app(store=Store(os.path.join(tempfile.mkdtemp(), "t.db")))
    return (TestClient(app, base_url="http://deskflyai.com", follow_redirects=False),
            TestClient(app, base_url="https://ai.circuit11.com", follow_redirects=False))


def test_human_pages_on_the_old_host_redirect_to_the_new_one(monkeypatch):
    old, _ = clients(monkeypatch)
    for path in ("/", "/app", "/console", "/privacy", "/terms", "/demos", "/for/plumbing", "/pay/abc", "/staff"):
        r = old.get(path)
        assert r.status_code == 301 and r.headers["location"] == NEW + path, path


def test_the_query_string_survives_the_redirect(monkeypatch):
    old, _ = clients(monkeypatch)
    r = old.get("/sso?token=abc.def&next=%2Fconsole")
    assert r.status_code == 301 and r.headers["location"] == NEW + "/sso?token=abc.def&next=%2Fconsole"


def test_everything_customers_depend_on_keeps_working_on_the_old_host(monkeypatch):
    old, _ = clients(monkeypatch)
    assert old.get("/health").status_code == 200
    assert old.get("/static/widget.js").status_code == 200                       # the script embedded on customers' sites
    assert old.get("/robots.txt").status_code == 200
    for path in ("/api/public/assistant", "/api/catalog", "/chat/unknown-key"):  # served (or cleanly refused), never bounced
        assert old.get(path).status_code != 301, path
    assert old.post("/api/public/chat", json={}, headers={"x-deskflyai": "1"}).status_code != 301


def test_the_new_host_is_never_redirected(monkeypatch):
    _, new = clients(monkeypatch)
    for path in ("/", "/privacy", "/terms", "/app"):
        assert new.get(path).status_code == 200, path


def test_nothing_redirects_until_the_new_address_is_configured(monkeypatch):
    old, _ = clients(monkeypatch, public=None)                                  # safe default: behaves exactly as before
    assert old.get("/").status_code == 200


def test_the_legacy_host_list_is_configurable(monkeypatch):
    monkeypatch.setenv("DESKFLYAI_LEGACY_HOSTS", "oldname.example")
    old = TestClient(create_app(store=Store(os.path.join(tempfile.mkdtemp(), "t.db"))), base_url="http://oldname.example",
                     follow_redirects=False)
    monkeypatch.setenv("DESKFLYAI_PUBLIC_URL", NEW)
    old = TestClient(create_app(store=Store(os.path.join(tempfile.mkdtemp(), "t.db"))), base_url="http://oldname.example",
                     follow_redirects=False)
    assert old.get("/privacy").status_code == 301
    assert TestClient(old.app, base_url="https://ai.circuit11.com", follow_redirects=False).get("/privacy").status_code == 200
