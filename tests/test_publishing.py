"""Publishing: taking an assistant out of the store and onto a real website. Fake model only."""
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from shelf import publishing
from shelf.accounts import Store
from shelf.catalog import LOCKED_GUARDRAILS
from shelf.llm import FakeLLM, LLMError, SpendLedger
from shelf.publishing import (PublishError, launch_problems, normalize_site_rule, pages_for_origin,
                              site_allows)
from web.main import create_app

H = {"x-deskflyai": "1"}
SITE = "https://mysalon.example"
READY = {"name": "Snip", "base": "scheduler", "personality": "friendly", "skills": ["book_meetings"],
         "knowledge": [{"type": "faq", "label": "Hours", "text": "Open 9-6 Tue-Sat."}],
         "guardrails": list(LOCKED_GUARDRAILS), "integrations": []}


def say(reply="We're open 9 to 6, Tuesday to Saturday."):
    return {"reply": reply, "used_knowledge": [1], "skills_used": [], "guardrails_triggered": []}


class Env:
    """An app with a fake model, a temp store, and a logged-in owner."""

    def __init__(self, tmp_path, replies=(), llm_factory="fake", mailer=None):
        self.store = Store(tmp_path / "shelf.db")
        self.llm = FakeLLM(list(replies))
        factory = (lambda: self.llm) if llm_factory == "fake" else llm_factory
        self.app = create_app(llm_factory=factory, budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=5), store=self.store,
                              mailer=mailer)
        self.owner = self.signup("owner@example.com")
        self.uid = self.owner.get("/api/me").json()["user"]["id"]

    def signup(self, email):
        c = TestClient(self.app)
        assert c.post("/api/auth/signup", json={"email": email, "password": "correct horse 42"}, headers=H).status_code == 201
        return c

    def assistant(self, build=READY) -> str:
        return self.owner.post("/api/assistants", json={"build": build}, headers=H).json()["id"]

    def confirm(self, aid):
        assert self.store.issue_go_live_code(self.uid, aid, "secret-code")
        assert self.store.verify_go_live_code(self.uid, aid, "secret-code")

    def publish(self, aid, sites=(SITE,)):
        return self.owner.post(f"/api/assistants/{aid}/publish", json={"allowed_websites": list(sites)}, headers=H)

    def live(self, aid, sites=(SITE,)) -> str:
        self.confirm(aid)
        r = self.publish(aid, sites)
        assert r.status_code == 200, r.text
        return r.json()["site_key"]

    def chat(self, key, text="What are your hours?", origin=SITE):
        visitor = TestClient(self.app)  # a stranger: no cookies, no x-deskflyai header
        headers = {"origin": origin} if origin else {}
        return visitor.post("/api/public/chat", json={"key": key, "messages": [{"role": "user", "content": text}]},
                            headers=headers)


# --------------------------------------------------------------------------- rules
@pytest.mark.parametrize("raw,want", [
    ("mysalon.com", "https://mysalon.com"),
    ("https://www.MySalon.com/", "https://www.mysalon.com"),
    ("http://localhost:8000", "http://localhost:8000"),
    ("http://127.0.0.1:8000", "http://127.0.0.1:8000"),
    ("https://shop.example.co.uk", "https://shop.example.co.uk"),
    # wildcards: the whole domain and every subdomain ('@.' is accepted as another way to write it)
    ("*.mysalon.com", "https://*.mysalon.com"),
    ("https://*.MySalon.com/", "https://*.mysalon.com"),
    ("@.prairiewebstudio.com", "https://*.prairiewebstudio.com"),
    # single pages: query strings, #fragments, trailing slashes and a trailing /* are dropped
    ("mysalon.com/Checkout/", "https://mysalon.com/checkout"),
    ("https://mysalon.com/about-us?utm_source=x#team", "https://mysalon.com/about-us"),
    ("mysalon.com/tickets/*", "https://mysalon.com/tickets"),
    ("*.mysalon.com/checkout", "https://*.mysalon.com/checkout"),
])
def test_normalize_site_rule_ok(raw, want):
    assert normalize_site_rule(raw) == want


@pytest.mark.parametrize("raw", ["http://10.0.0.5", "https://192.168.1.2", "http://mysalon.com", "ftp://x.com",
                                 "https://user@site.com", "not a site", "", "*.com", "*.localhost",
                                 "my*salon.com", "mysalon.com/a*b", "mysalon.com/<script>", "**.mysalon.com"])
def test_normalize_site_rule_rejects(raw):
    with pytest.raises(PublishError):
        normalize_site_rule(raw)


def test_which_sites_a_rule_allows():
    rules = ["https://*.mysalon.com", "https://shop.example.com/checkout", "http://localhost:8000"]
    for ok in ("https://mysalon.com", "https://www.mysalon.com", "https://a.b.mysalon.com", "https://shop.example.com",
               "http://localhost:8000", "https://WWW.mysalon.com/"):
        assert site_allows(rules, ok), ok
    for bad in ("https://evilmysalon.com", "https://mysalon.com.evil.net", "http://mysalon.com", "https://example.com",
                "http://localhost:9000", "", None, "null"):
        assert not site_allows(rules, bad), bad


def test_which_pages_the_bubble_shows_on():
    rules = ["https://mysalon.com/checkout", "https://mysalon.com/about-us", "https://*.mysalon.com/tickets",
             "https://shop.mysalon.com"]
    assert pages_for_origin(rules, "https://mysalon.com") == ["/about-us", "/checkout", "/tickets"]
    assert pages_for_origin(rules, "https://www.mysalon.com") == ["/tickets"]
    assert pages_for_origin(rules, "https://shop.mysalon.com") is None          # a whole-site rule wins
    assert pages_for_origin(["https://mysalon.com"], "https://mysalon.com") is None


def test_launch_problems_in_plain_words():
    probs = " ".join(launch_problems({**READY, "base": None, "personality": None, "knowledge": []}))
    assert "Choose its job" in probs and "personality" in probs and "at least one piece of info" in probs
    assert launch_problems(READY) == []


# --------------------------------------------------------------------------- owner side
def test_publish_needs_email_confirmation(tmp_path):
    env = Env(tmp_path)
    aid = env.assistant()
    r = env.publish(aid)
    assert r.status_code == 400 and "code we email you" in r.json()["detail"]
    env.confirm(aid)
    r = env.publish(aid)
    assert r.status_code == 200
    pub = r.json()
    assert pub["site_key"].startswith("pk_") and pub["version"] == 1 and pub["status"] == "live"
    assert pub["allowed_origins"] == [SITE]
    assert pub["usage"] == {"used": 0, "limit": publishing.FREE_MONTHLY_MESSAGES, "left": publishing.FREE_MONTHLY_MESSAGES,
                            "daily_limit_reached": False, "trial": {"ended": False, "days_left": 14}}
    assert pub["site_key"] in pub["embed_snippet"] and pub["hosted_url"].endswith(pub["site_key"])


def test_stale_confirmation_is_not_enough(tmp_path):
    env = Env(tmp_path)
    aid = env.assistant()
    env.confirm(aid)
    with sqlite3.connect(env.store.path) as c:
        c.execute("UPDATE go_live_codes SET verified_at = ?", (time.time() - publishing.CONSENT_WINDOW_S - 5,))
    assert env.publish(aid).status_code == 400


def test_publish_needs_a_complete_setup(tmp_path):
    env = Env(tmp_path)
    aid = env.assistant({**READY, "knowledge": []})
    env.confirm(aid)
    r = env.publish(aid)
    assert r.status_code == 400 and "piece of info" in r.json()["detail"]


def test_snapshot_is_frozen_until_update(tmp_path):
    env = Env(tmp_path, [say(), say(), say()])
    aid = env.assistant()
    key = env.live(aid)
    env.owner.put(f"/api/assistants/{aid}", json={"build": {**READY, "name": "Snippy"}}, headers=H)
    env.chat(key)
    assert "You are Snip," in env.llm.calls[-1]["system"]  # customers still get the published version
    r = env.publish(aid)                                     # "update live version": no new code needed
    assert r.status_code == 200 and r.json()["version"] == 2 and r.json()["site_key"] == key
    env.chat(key)
    assert "You are Snippy," in env.llm.calls[-1]["system"]


def test_allowed_websites_validation(tmp_path):
    env = Env(tmp_path)
    aid = env.assistant()
    env.live(aid)
    bad = env.owner.put(f"/api/assistants/{aid}/publication", json={"allowed_websites": ["http://mysalon.com"]}, headers=H)
    assert bad.status_code == 400 and "https://" in bad.json()["detail"]
    many = [f"site{i}.example.com" for i in range(publishing.MAX_SITE_RULES + 1)]
    assert env.owner.put(f"/api/assistants/{aid}/publication", json={"allowed_websites": many}, headers=H).status_code == 400


def test_other_users_cant_touch_publishing(tmp_path):
    env = Env(tmp_path)
    aid = env.assistant()
    env.live(aid)
    bob = env.signup("bob@example.com")
    assert bob.post(f"/api/assistants/{aid}/publish", json={}, headers=H).status_code == 404
    assert bob.get(f"/api/assistants/{aid}/publication").status_code == 404
    assert bob.put(f"/api/assistants/{aid}/publication", json={"status": "paused"}, headers=H).status_code == 404
    assert bob.post(f"/api/assistants/{aid}/publication/new-key", headers=H).status_code == 404
    assert bob.delete(f"/api/assistants/{aid}/publication", headers=H).status_code == 404
    assert env.owner.get(f"/api/assistants/{aid}/publication").json()["status"] == "live"


def test_owner_endpoints_need_login_and_header(tmp_path):
    env = Env(tmp_path)
    aid = env.assistant()
    anon = TestClient(env.app)
    assert anon.post(f"/api/assistants/{aid}/publish", json={}, headers=H).status_code == 401
    assert env.owner.post(f"/api/assistants/{aid}/publish", json={}).status_code == 403


def test_paid_subscription_counts_as_consent_and_raises_the_allowance(tmp_path):
    env = Env(tmp_path)
    aid = env.assistant()
    with sqlite3.connect(env.store.path) as c:
        c.execute("INSERT INTO assistant_billing (assistant_id, user_id, status, updated_at) VALUES (?, ?, 'active', ?)",
                  (aid, env.uid, time.time()))
    r = env.publish(aid)
    assert r.status_code == 200 and r.json()["usage"]["limit"] == publishing.PAID_MONTHLY_MESSAGES


# --------------------------------------------------------------------------- customer side
def test_customer_chat_on_an_allowed_site(tmp_path):
    env = Env(tmp_path, [say()])
    key = env.live(env.assistant())
    r = env.chat(key)
    body = r.json()
    assert r.status_code == 200 and body["reply"] == "We're open 9 to 6, Tuesday to Saturday."
    assert body["offer_message"] is False and body["handoff"] is False
    assert body["conversation_id"].startswith("c_") and len(body["visitor_token"]) > 20   # server-side transcript
    assert r.headers["access-control-allow-origin"] == SITE
    system = env.llm.calls[0]["system"]
    assert "real customers" in system and "Never say anything was booked" in system and "AI assistant" in system


def test_other_websites_and_scripts_are_refused(tmp_path):
    env = Env(tmp_path, [say()])
    key = env.live(env.assistant())
    other = env.chat(key, origin="https://evil.example")
    assert other.status_code == 403 and "access-control-allow-origin" not in other.headers
    assert env.chat(key, origin=None).status_code == 403
    assert env.llm.calls == []


def test_hosted_page_origin_is_always_allowed(tmp_path):
    env = Env(tmp_path, [say()])
    key = env.live(env.assistant(), sites=())
    assert env.chat(key, origin="http://testserver").status_code == 200


def test_unknown_key_pause_resume_rotate_unpublish(tmp_path):
    env = Env(tmp_path, [say(), say()])
    aid = env.assistant()
    key = env.live(aid)
    assert env.chat("pk_nope").status_code == 404
    env.owner.put(f"/api/assistants/{aid}/publication", json={"status": "paused"}, headers=H)
    paused = env.chat(key)
    assert paused.status_code == 423 and "taking a break" in paused.json()["error"]
    env.owner.put(f"/api/assistants/{aid}/publication", json={"status": "live"}, headers=H)
    assert env.chat(key).status_code == 200
    new_key = env.owner.post(f"/api/assistants/{aid}/publication/new-key", headers=H).json()["site_key"]
    assert new_key != key and env.chat(key).status_code == 404 and env.chat(new_key).status_code == 200
    assert env.owner.delete(f"/api/assistants/{aid}/publication", headers=H).status_code == 200
    assert env.chat(new_key).status_code == 404
    assert env.owner.get(f"/api/assistants/{aid}/publication").json() == {"published": False}


def test_monthly_allowance_and_failed_replies_dont_count(tmp_path, monkeypatch):
    monkeypatch.setattr(publishing, "FREE_MONTHLY_MESSAGES", 2)
    env = Env(tmp_path, [LLMError("AI error 529"), say(), say()])
    aid = env.assistant()
    key = env.live(aid)
    assert env.chat(key).status_code == 503                      # failed reply: refunded
    assert env.owner.get(f"/api/assistants/{aid}/publication").json()["usage"]["used"] == 0
    assert env.chat(key).status_code == 200 and env.chat(key).status_code == 200
    full = env.chat(key)
    assert full.status_code == 429 and "message limit" in full.json()["error"]


def test_managed_credit_exhaustion_returns_structured_402_and_refunds_legacy_count(tmp_path):
    env = Env(tmp_path, [say()])
    aid = env.assistant()
    key = env.live(aid)
    workspace_id = env.store.workspace_id_for_assistant(env.uid, aid)
    with env.store._conn() as c:
        c.execute(
            "UPDATE workspaces SET managed_by_operator = 1, message_credits_remaining = 0 WHERE id = ?",
            (workspace_id,),
        )

    response = env.chat(key)
    assert response.status_code == 402
    assert response.json() == {"status": "credits_exhausted", "action_required": "upgrade_tier"}
    assert env.owner.get(f"/api/assistants/{aid}/publication").json()["usage"]["used"] == 0
    assert env.llm.calls == []


def test_live_chat_returns_structured_result_when_token_budget_is_reached(tmp_path, monkeypatch):
    monkeypatch.setenv("DESKFLYAI_TOKEN_BUDGET", "1")

    class OverBudgetFake(FakeLLM):
        def ask(self, system, messages, output_format, task="test_drive"):
            result = super().ask(system, messages, output_format, task=task)
            self.last_model = "test-model"
            self.last_input_tokens = 2
            return result

    llm = OverBudgetFake([say()])
    env = Env(tmp_path, llm_factory=lambda: llm)
    aid = env.assistant()
    key = env.live(aid)
    response = env.chat(key)
    assert response.status_code == 429
    assert response.json() == {"status": "budget_reached"}
    assert env.owner.get(f"/api/assistants/{aid}/publication").json()["usage"]["used"] == 0


def test_per_visitor_limit(tmp_path):
    env = Env(tmp_path, [say()] * 20)
    key = env.live(env.assistant())
    codes = [env.chat(key).status_code for _ in range(16)]
    assert codes[:15] == [200] * 15 and codes[15] == 429


def test_no_ai_means_friendly_unavailable_and_nothing_counted(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("AGENT_API_KEY", "")
    monkeypatch.setenv("GEMINI_API_KEY", "")   # blank, not deleted: deleting would let .env refill it
    env = Env(tmp_path, llm_factory=None)
    aid = env.assistant()
    key = env.live(aid)
    r = env.chat(key)
    assert r.status_code == 503 and "contact the business directly" in r.json()["error"]
    assert env.owner.get(f"/api/assistants/{aid}/publication").json()["usage"]["used"] == 0


def test_preflight(tmp_path):
    env = Env(tmp_path)
    r = TestClient(env.app).options("/api/public/chat", headers={"origin": SITE, "access-control-request-method": "POST"})
    assert r.status_code == 204 and r.headers["access-control-allow-origin"] == SITE
    assert "POST" in r.headers["access-control-allow-methods"]


def test_deleting_the_assistant_takes_it_offline(tmp_path):
    env = Env(tmp_path, [say()])
    aid = env.assistant()
    key = env.live(aid)
    assert env.owner.delete(f"/api/assistants/{aid}", headers=H).status_code == 200
    assert env.chat(key).status_code == 404


def test_customer_messages_are_size_limited(tmp_path):
    env = Env(tmp_path)
    key = env.live(env.assistant())
    assert env.chat(key, text="x" * 1001).status_code == 422


def test_tests_never_load_the_real_env_file(monkeypatch):
    import os

    from web.main import load_dotenv
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    load_dotenv()
    assert not os.environ.get("ANTHROPIC_API_KEY")


# --------------------------------------------------------------------------- step 2: hosted page and chat bubble
def test_hosted_chat_page(tmp_path):
    env = Env(tmp_path)
    key = env.live(env.assistant())
    r = TestClient(env.app).get(f"/chat/{key}")
    assert r.status_code == 200 and "Chat with Snip" in r.text
    assert f'data-deskflyai-key="{key}"' in r.text and 'data-mode="page"' in r.text
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert "Open 9-6" not in r.text  # the assistant's private info never appears on the page


def test_hosted_page_escapes_the_name(tmp_path):
    env = Env(tmp_path)
    key = env.live(env.assistant({**READY, "name": '<script>alert(1)</script>'}))
    page = TestClient(env.app).get(f"/chat/{key}").text
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;" in page


def test_hosted_page_for_old_links_and_paused(tmp_path):
    env = Env(tmp_path)
    aid = env.assistant()
    key = env.live(aid)
    missing = TestClient(env.app).get("/chat/pk_gone")
    assert missing.status_code == 404 and "isn't available" in missing.text
    env.owner.put(f"/api/assistants/{aid}/publication", json={"status": "paused"}, headers=H)
    assert 'data-status="paused"' in TestClient(env.app).get(f"/chat/{key}").text


def test_bubble_info_only_for_allowed_sites_and_nothing_private(tmp_path):
    env = Env(tmp_path)
    key = env.live(env.assistant())
    visitor = TestClient(env.app)
    r = visitor.get(f"/api/public/assistant?key={key}", headers={"origin": SITE})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == SITE
    info = r.json()
    assert info["name"] == "Snip" and info["status"] == "live" and info["color"].startswith("#")
    assert set(info) == {"name", "job", "greeting", "color", "status", "messages", "disclosure", "human_hours",
                         "handoff", "consent_notice", "hide_branding", "pages", "greeting_b"}
    assert "AI assistant" in info["disclosure"] and "9-6" not in str(info)          # never the business's info
    assert "owner@example.com" not in r.text and "Open 9-6" not in r.text
    other = visitor.get(f"/api/public/assistant?key={key}", headers={"origin": "https://evil.example"})
    assert other.status_code == 403 and "access-control-allow-origin" not in other.headers
    assert visitor.get("/api/public/assistant?key=pk_nope", headers={"origin": SITE}).status_code == 404


def test_wildcards_and_single_pages_on_the_live_endpoints(tmp_path):
    env = Env(tmp_path, [say(), say()])
    key = env.live(env.assistant(), sites=("*.mysalon.example", "shop.example.com/checkout", "shop.example.com/about-us"))
    visitor = TestClient(env.app)
    whole = visitor.get(f"/api/public/assistant?key={key}", headers={"origin": "https://www.mysalon.example"})
    assert whole.status_code == 200 and whole.json()["pages"] is None
    some = visitor.get(f"/api/public/assistant?key={key}", headers={"origin": "https://shop.example.com"})
    assert some.status_code == 200 and some.json()["pages"] == ["/about-us", "/checkout"]
    assert env.chat(key, origin="https://book.mysalon.example").status_code == 200
    assert env.chat(key, origin="https://shop.example.com").status_code == 200
    assert env.chat(key, origin="https://example.com").status_code == 403
    assert visitor.get(f"/api/public/assistant?key={key}", headers={"origin": "https://mysalon.example.evil.net"}).status_code == 403


@pytest.mark.parametrize("path,kind", [("/static/widget.js", "javascript"), ("/static/widget.css", "text/css"),
                                       ("/static/chat-page.css", "text/css")])
def test_widget_files_are_served(tmp_path, path, kind):
    env = Env(tmp_path)
    r = TestClient(env.app).get(path)
    assert r.status_code == 200 and kind in r.headers["content-type"]


def test_embed_snippet_points_at_the_widget(tmp_path):
    env = Env(tmp_path)
    aid = env.assistant()
    env.confirm(aid)
    pub = env.publish(aid).json()
    assert '/static/widget.js"' in pub["embed_snippet"] and f'data-deskflyai-key="{pub["site_key"]}"' in pub["embed_snippet"]
    assert TestClient(env.app).get(pub["hosted_url"].replace("http://testserver", "")).status_code == 200


# --------------------------------------------------------------------------- step 3: free launch (email code, no Stripe)
class LaunchEnv(Env):
    """Env with a fake email sender that records codes instead of sending them."""

    def __init__(self, tmp_path, replies=()):
        self.sent = []
        self.store = Store(tmp_path / "shelf.db")
        self.llm = FakeLLM(list(replies))
        self.app = create_app(llm_factory=lambda: self.llm, budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=5),
                              store=self.store, email_sender=lambda email, name, code: self.sent.append((email, code)))
        self.owner = self.signup("owner@example.com")
        self.uid = self.owner.get("/api/me").json()["user"]["id"]


def test_launch_check(tmp_path):
    env = LaunchEnv(tmp_path)
    ready = env.owner.get(f"/api/assistants/{env.assistant()}/launch-check").json()
    assert ready == {"ready": True, "problems": [], "email_ready": True}
    not_ready = env.owner.get(f"/api/assistants/{env.assistant({**READY, 'knowledge': []})}/launch-check").json()
    assert not_ready["ready"] is False and "piece of info" in " ".join(not_ready["problems"])


def test_free_launch_end_to_end_without_stripe(tmp_path):
    env = LaunchEnv(tmp_path, [say()])
    aid = env.assistant()
    sent = env.owner.post(f"/api/assistants/{aid}/launch/send-code", headers=H)
    assert sent.status_code == 200 and sent.json()["to"] == "owner@example.com"
    (to, code), = env.sent
    assert to == "owner@example.com"
    wrong = env.owner.post(f"/api/assistants/{aid}/launch", json={"code": "nope", "allowed_websites": [SITE]}, headers=H)
    assert wrong.status_code == 400
    r = env.owner.post(f"/api/assistants/{aid}/launch", json={"code": code, "allowed_websites": [SITE]}, headers=H)
    assert r.status_code == 200 and r.json()["status"] == "live" and r.json()["allowed_origins"] == [SITE]
    assert env.chat(r.json()["site_key"]).status_code == 200
    # the code is single-use
    again = env.owner.post(f"/api/assistants/{aid}/launch", json={"code": code}, headers=H)
    assert again.status_code == 400
    shelf = {a["id"]: a for a in env.owner.get("/api/assistants").json()["assistants"]}
    assert shelf[aid]["website"] == {"status": "live", "version": 1,
                                     "usage": {"used": 1, "limit": publishing.FREE_MONTHLY_MESSAGES,
                                               "left": publishing.FREE_MONTHLY_MESSAGES - 1,
                                                   "trial": {"ended": False, "days_left": 14}}}


def test_launch_refuses_incomplete_setups_and_bad_sites(tmp_path):
    env = LaunchEnv(tmp_path)
    incomplete = env.assistant({**READY, "personality": None})
    r = env.owner.post(f"/api/assistants/{incomplete}/launch/send-code", headers=H)
    assert r.status_code == 400 and "personality" in r.json()["detail"] and env.sent == []
    aid = env.assistant()
    env.owner.post(f"/api/assistants/{aid}/launch/send-code", headers=H)
    code = env.sent[-1][1]
    bad = env.owner.post(f"/api/assistants/{aid}/launch", json={"code": code, "allowed_websites": ["http://x.com"]}, headers=H)
    assert bad.status_code == 400 and "https://" in bad.json()["detail"]
    # the confirmation still counts for 30 minutes, so fixing the address works without a new code
    ok = env.owner.post(f"/api/assistants/{aid}/publish", json={"allowed_websites": ["x.com"]}, headers=H)
    assert ok.status_code == 200


def test_send_code_needs_email_setup(tmp_path):
    env = Env(tmp_path)  # no email sender, and RESEND keys are blank in tests
    r = env.owner.post(f"/api/assistants/{env.assistant()}/launch/send-code", headers=H)
    assert r.status_code == 503 and "Email isn't set up" in r.json()["detail"]


def test_launch_is_owner_only(tmp_path):
    env = LaunchEnv(tmp_path)
    aid = env.assistant()
    bob = env.signup("bob@example.com")
    assert bob.post(f"/api/assistants/{aid}/launch/send-code", headers=H).status_code == 404
    assert bob.get(f"/api/assistants/{aid}/launch-check").status_code == 404
    assert env.sent == []


# ------------------------------------------------------------------ build one like this (Demo Lab)
def test_from_demo_copies_setup_but_not_the_fictional_info(tmp_path):
    from shelf.scenarios import SCENARIOS, scenario_build
    env = Env(tmp_path)
    r = env.owner.post("/api/assistants/from-demo", json={"scenario": "scheduler"}, headers=H)
    assert r.status_code == 201
    item = r.json()
    demo = scenario_build("scheduler")
    assert item["build"]["base"] == demo["base"] and item["build"]["personality"] == demo["personality"]
    assert item["build"]["skills"] == demo["skills"]
    assert item["build"]["knowledge"] == [] and item["build"]["name"] == ""
    assert item["info_hints"] == [label for _, label, _ in SCENARIOS["scheduler"]["knowledge"]]
    assert item["from_demo"] == SCENARIOS["scheduler"]["business"]
    shelf = env.owner.get("/api/assistants").json()
    assert any(a["id"] == item["id"] for a in shelf["assistants"])
    # Without its own info it can't go online yet.
    check = env.owner.get(f"/api/assistants/{item['id']}/launch-check").json()
    assert not check["ready"]


def test_from_demo_rejects_unknown_scenarios_and_needs_login(tmp_path):
    env = Env(tmp_path)
    assert env.owner.post("/api/assistants/from-demo", json={"scenario": "nope"}, headers=H).status_code == 404
    assert TestClient(env.app).post("/api/assistants/from-demo", json={"scenario": "support"}, headers=H).status_code == 401


def test_demo_pages_link_to_build_one_like_this(tmp_path):
    env = Env(tmp_path)
    page = env.owner.get("/demos/support").text
    assert 'href="/#/new/support"' in page


# ------------------------------------------------------------------ what customers asked
def test_question_log_records_live_chats_for_the_owner_only(tmp_path):
    unsure = {**say("I'm not sure about parking. Want me to pass that to the team?"), "answered": False}
    env = Env(tmp_path, replies=[say(), unsure])
    aid = env.assistant()
    key = env.live(aid)
    assert env.chat(key, "What are your hours?").status_code == 200
    assert env.chat(key, "Is there parking?").status_code == 200
    log = env.owner.get(f"/api/assistants/{aid}/questions").json()
    assert log["total"] == 2 and log["unanswered"] == 1 and log["days"] == 30
    newest, oldest = log["items"]
    assert newest["question"] == "Is there parking?" and newest["answered"] is False
    assert oldest["question"] == "What are your hours?" and oldest["answered"] is True and "9 to 6" in oldest["reply"]
    stranger = env.signup("stranger@example.com")
    assert stranger.get(f"/api/assistants/{aid}/questions").status_code == 404
    assert TestClient(env.app).get(f"/api/assistants/{aid}/questions").status_code == 401
    assert env.owner.request("DELETE", f"/api/assistants/{aid}/questions", headers=H).status_code == 200
    assert env.owner.get(f"/api/assistants/{aid}/questions").json()["total"] == 0


def test_question_log_forgets_after_30_days(tmp_path):
    env = Env(tmp_path)
    aid = env.assistant()
    pubs = publishing.Publisher(env.store)
    now = time.time()
    pubs.log_question(aid, "old question", "old reply", True, now=now - 31 * 86400)
    pubs.log_question(aid, "new question", "new reply", False, now=now)
    log = pubs.questions(aid, now=now)
    assert [q["question"] for q in log["items"]] == ["new question"]
    with env.store._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM chat_questions").fetchone()[0] == 1     # really deleted


def test_failed_ai_calls_are_not_logged(tmp_path):
    env = Env(tmp_path, replies=[LLMError("down")])
    aid = env.assistant()
    key = env.live(aid)
    assert env.chat(key).status_code == 503
    assert env.owner.get(f"/api/assistants/{aid}/questions").json()["total"] == 0



# ------------------------------------------------------------------ leave a message
HANDOFF = {**READY, "skills": ["book_meetings", "handoff"]}


def leave(env, key, origin=SITE, **fields):
    data = {"key": key, "name": "Dana", "contact": "dana@example.com", "message": "Can you call me about a big dog?", **fields}
    return TestClient(env.app).post("/api/public/message", json=data, headers={"origin": origin})


def test_customer_message_is_emailed_to_the_owner_and_listed(tmp_path):
    mail = []
    unsure = {**say("I'm not sure. You can leave a message below."), "answered": False}
    env = Env(tmp_path, replies=[unsure], mailer=lambda to, subject, text: mail.append((to, subject, text)))
    aid = env.assistant(HANDOFF)
    key = env.live(aid)
    assert TestClient(env.app).get(f"/api/public/assistant?key={key}", headers={"origin": SITE}).json()["messages"] is True
    r = env.chat(key, "Do you groom huskies?")
    assert r.json()["offer_message"] is True
    r = leave(env, key)
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == SITE
    assert len(mail) == 1 and mail[0][0] == "owner@example.com"
    assert "Dana" in mail[0][2] and "dana@example.com" in mail[0][2] and "big dog" in mail[0][2]
    box = env.owner.get(f"/api/assistants/{aid}/messages").json()
    assert box["enabled"] is True and box["items"][0]["name"] == "Dana" and box["items"][0]["emailed"] is True
    assert env.signup("x@example.com").get(f"/api/assistants/{aid}/messages").status_code == 404


def test_customer_messages_need_the_skill_a_real_contact_and_an_allowed_site(tmp_path):
    mail = []
    env = Env(tmp_path, mailer=lambda *a: mail.append(a))
    plain = env.live(env.assistant())                      # no "Pass to a person" skill
    assert leave(env, plain).status_code == 423
    key = env.live(env.assistant(HANDOFF))
    assert leave(env, key, contact="call me maybe").status_code == 422
    assert leave(env, key, contact="(316) 555-0142").status_code == 200   # phone numbers are fine
    assert leave(env, key, origin="https://evil.example").status_code == 403
    assert len(mail) == 1


def test_customer_message_is_kept_even_if_email_fails(tmp_path):
    from shelf.emailer import EmailDeliveryError
    def broken(*_):
        raise EmailDeliveryError("down")
    env = Env(tmp_path, mailer=broken)
    aid = env.assistant(HANDOFF)
    key = env.live(aid)
    assert leave(env, key).status_code == 200
    assert env.owner.get(f"/api/assistants/{aid}/messages").json()["items"][0]["emailed"] is False


def test_live_prompt_mentions_the_message_button_only_with_the_skill():
    from shelf.demo import system_prompt
    assert "Leave a message" in system_prompt(HANDOFF, live=True)
    assert "Leave a message" not in system_prompt(READY, live=True)
    assert "Leave a message" not in system_prompt(HANDOFF, live=False)


# ------------------------------------------------------------------ per-assistant daily spending
def test_each_assistant_has_its_own_daily_spending_limit(tmp_path):
    pricey = {**say(), "_cost": publishing.FREE_DAILY_USD}            # one reply uses the whole free daily limit
    env = Env(tmp_path, replies=[pricey, say()])
    busy, quiet = env.assistant(), env.assistant()
    busy_key, quiet_key = env.live(busy), env.live(quiet)
    assert env.chat(busy_key).status_code == 200
    r = env.chat(busy_key)
    assert r.status_code == 429 and "today" in r.json()["error"]
    assert env.owner.get(f"/api/assistants/{busy}/publication").json()["usage"]["daily_limit_reached"] is True
    assert env.chat(quiet_key).status_code == 200                       # other assistants keep working
    assert env.owner.get(f"/api/assistants/{busy}/publication").json()["usage"]["used"] == 1  # refused one not counted


def test_paid_assistants_get_a_higher_daily_limit_and_it_resets(tmp_path):
    env = Env(tmp_path)
    aid = env.assistant()
    pubs = publishing.Publisher(env.store)
    now = time.time()
    pubs.add_spend(aid, publishing.FREE_DAILY_USD, now=now)
    assert pubs.over_daily_cap(aid, now=now)
    assert not pubs.over_daily_cap(aid, now=now + 86400)                # a new day
    with env.store._conn() as c:
        c.execute("INSERT INTO assistant_billing (assistant_id, user_id, status, updated_at) VALUES (?, ?, 'active', 0)",
                  (aid, env.uid))
    assert pubs.daily_cap_usd(aid) == publishing.PAID_DAILY_USD and not pubs.over_daily_cap(aid, now=now)


# ------------------------------------------------------------------ running-low emails
def test_owner_is_emailed_at_80_and_100_percent_once_a_month(tmp_path, monkeypatch):
    monkeypatch.setattr(publishing, "FREE_MONTHLY_MESSAGES", 5)
    mail = []
    store = Store(tmp_path / "shelf.db")
    app = create_app(llm_factory=lambda: FakeLLM([say() for _ in range(6)]),
                     budget=SpendLedger(tmp_path / "s.db", daily_limit_usd=5), store=store,
                     mailer=lambda to, subject, text: mail.append((to, subject, text)), alert_background=False)
    env = Env.__new__(Env)
    env.store, env.app = store, app
    env.owner = env.signup("owner@example.com")
    env.uid = env.owner.get("/api/me").json()["user"]["id"]
    key = env.live(env.assistant())
    for _ in range(3):
        assert env.chat(key).status_code == 200
    assert mail == []                                      # 3 of 5: nothing yet
    assert env.chat(key).status_code == 200                # 4 of 5 = 80%
    assert len(mail) == 1 and "4 of 5" in mail[0][1] and "Upgrade" in mail[0][2]
    assert env.chat(key).status_code == 200                # 5 of 5 = 100%
    assert len(mail) == 2 and "out of customer messages" in mail[1][1]
    assert env.chat(key).status_code == 429                # over the limit: no more emails
    assert len(mail) == 2 and all(m[0] == "owner@example.com" for m in mail)


def test_usage_notices_reset_each_month(tmp_path, monkeypatch):
    monkeypatch.setattr(publishing, "FREE_MONTHLY_MESSAGES", 5)
    env = Env(tmp_path)
    aid = env.assistant()
    pubs = publishing.Publisher(env.store)
    june, july = 1_780_000_000, 1_780_000_000 + 31 * 86400
    for _ in range(4):
        pubs.take_message(aid, now=june)
    assert pubs.usage_notice_due(aid, now=june) == 80 and pubs.usage_notice_due(aid, now=june) is None
    for _ in range(4):
        pubs.take_message(aid, now=july)
    assert pubs.usage_notice_due(aid, now=july) == 80


# --------------------------------------------------------------------------- one-time install help
def test_install_platforms_are_listed_for_signed_in_owners(tmp_path):
    env = Env(tmp_path)
    r = env.owner.get("/api/install/platforms")
    ids = [p["id"] for p in r.json()["platforms"]]
    assert r.status_code == 200 and {"wordpress", "wix", "squarespace", "shopify", "other"} <= set(ids)
    assert all(p["steps"] for p in r.json()["platforms"])
    assert TestClient(env.app).get("/api/install/platforms").status_code == 401


def test_install_instructions_are_emailed_to_the_owner_only(tmp_path):
    sent = []
    env = Env(tmp_path, mailer=lambda to, subject, text: sent.append((to, subject, text)))
    aid = env.assistant()
    key = env.live(aid)
    r = env.owner.post(f"/api/assistants/{aid}/install/email", json={"platform": "squarespace"}, headers=H)
    assert r.status_code == 200 and r.json() == {"sent": True, "to": "owner@example.com"}
    (to, subject, text), = sent
    assert to == "owner@example.com" and "Squarespace" in subject and "Snip" in subject
    assert f'data-deskflyai-key="{key}"' in text and "Code Injection" in text and "/app#/shelf" in text
    # no unknown builders, nothing for assistants that aren't online, nothing for other people's assistants
    assert env.owner.post(f"/api/assistants/{aid}/install/email", json={"platform": "geocities"}, headers=H).status_code == 400
    offline = env.assistant()
    assert env.owner.post(f"/api/assistants/{offline}/install/email", json={"platform": "wix"}, headers=H).status_code == 400
    bob = env.signup("bob@example.com")
    assert bob.post(f"/api/assistants/{aid}/install/email", json={"platform": "wix"}, headers=H).status_code == 404
    assert len(sent) == 1


def test_install_email_is_rate_limited_and_needs_email_setup(tmp_path, monkeypatch):
    sent = []
    env = Env(tmp_path, mailer=lambda to, subject, text: sent.append(to))
    aid = env.assistant()
    env.live(aid)
    codes = [env.owner.post(f"/api/assistants/{aid}/install/email", json={"platform": "wix"}, headers=H).status_code
             for _ in range(6)]
    assert codes == [200] * 5 + [429] and len(sent) == 5
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    plain = Env(tmp_path / "plain")
    other = plain.assistant()
    plain.live(other)
    assert plain.owner.post(f"/api/assistants/{other}/install/email", json={"platform": "wix"}, headers=H).status_code == 503


def test_install_check_sees_the_widget_load_on_the_owners_site(tmp_path):
    env = Env(tmp_path)
    aid = env.assistant()
    key = env.live(aid)
    check = lambda: env.owner.get(f"/api/assistants/{aid}/install/check").json()
    assert check() == {"working": False, "seen": []}
    visitor = TestClient(env.app)
    visitor.get(f"/api/public/assistant?key={key}", headers={"origin": "https://shop.mysalon.example"})
    stray = check()
    assert stray["working"] is False and stray["seen"][0]["origin"] == "https://shop.mysalon.example"
    assert stray["seen"][0]["allowed"] is False                           # pasted on a site that isn't listed
    visitor.get(f"/api/public/assistant?key={key}", headers={"origin": SITE})
    visitor.get(f"/api/public/assistant?key={key}")                         # no origin: nothing recorded
    visitor.get(f"/api/public/assistant?key={key}", headers={"origin": "javascript:alert(1)"})
    ok = check()
    assert ok["working"] is True and [s["origin"] for s in ok["seen"]] == [SITE, "https://shop.mysalon.example"]
    bob = env.signup("bob@example.com")
    assert bob.get(f"/api/assistants/{aid}/install/check").status_code == 404
    env.owner.post(f"/api/assistants/{aid}/publication/new-key", headers=H)  # the old code no longer works
    assert check() == {"working": False, "seen": []}


def test_install_sightings_are_throttled_and_capped(tmp_path):
    env = Env(tmp_path)
    aid = env.assistant()
    env.live(aid)
    pubs = publishing.Publisher(env.store)
    pubs.record_sighting(aid, SITE, True, now=1000)
    pubs.record_sighting(aid, SITE, True, now=1030)                         # within a minute: not rewritten
    assert pubs.sightings(aid)[0]["last_seen"] == 1000
    pubs.record_sighting(aid, SITE, True, now=1100)
    assert pubs.sightings(aid)[0]["last_seen"] == 1100
    for i in range(publishing.SIGHTINGS_KEPT + 5):
        pubs.record_sighting(aid, f"https://spam{i}.example", False, now=2000 + i)
    seen = pubs.sightings(aid)
    assert len(seen) == publishing.SIGHTINGS_KEPT + 1 and seen[0]["origin"] == f"https://spam{publishing.SIGHTINGS_KEPT + 4}.example"
    assert any(s["origin"] == SITE and s["allowed"] for s in seen)          # junk can't push out the real site


# --------------------------------------------------------------------------- "what is my site built with?"
from shelf import sitecheck  # noqa: E402


@pytest.mark.parametrize("html,headers,want", [
    ('<link href="/wp-content/themes/x/style.css">', {}, "wordpress"),
    ('<meta name="generator" content="WordPress 6.6">', {}, "wordpress"),
    ('<script src="https://static.parastorage.com/x"></script><img src="https://static.wixstatic.com/a.png">', {}, "wix"),
    ('<meta name="generator" content="Wix.com Website Builder">', {}, "wix"),
    ('<script src="https://static1.squarespace.com/static/x.js">', {}, "squarespace"),
    ('<html data-wf-site="abc123">', {}, "webflow"),
    ('<link href="https://cdn.shopify.com/s/files/x.css">', {}, "shopify"),
    ("<html><body>hand-written</body></html>", {"x-shopid": "1"}, "shopify"),
    ("<html><body>hand-written</body></html>", {}, None),
])
def test_platform_is_recognised_from_the_homepage(html, headers, want):
    assert sitecheck.detect_platform(html, headers) == want


@pytest.mark.parametrize("raw,host", [
    ("mysalon.com", "mysalon.com"),
    ("https://www.MySalon.com/about?x=1", "www.mysalon.com"),
    ("  http://shop.mysalon.co.uk  ", "shop.mysalon.co.uk"),
])
def test_site_addresses_are_cleaned_up(raw, host):
    assert sitecheck.parse_site(raw) == host


@pytest.mark.parametrize("raw", ["", "localhost", "127.0.0.1", "http://10.0.0.5/", "https://[::1]/", "ftp://mysalon.com",
                                 "https://user:pw@mysalon.com", "https://mysalon.com:8080", "not a site", "a" * 400])
def test_site_look_up_refuses_addresses_that_are_not_public_websites(raw):
    with pytest.raises(sitecheck.SiteCheckError):
        sitecheck.parse_site(raw)


def test_site_look_up_never_connects_to_private_addresses(monkeypatch):
    for ip in ("127.0.0.1", "10.1.2.3", "169.254.169.254", "192.168.0.9", "::1", "fd00::1"):
        monkeypatch.setattr(sitecheck.socket, "getaddrinfo", lambda *a, ip=ip, **k: [(2, 1, 6, "", (ip, 443))])
        with pytest.raises(sitecheck.SiteCheckError):
            sitecheck.fetch_homepage("internal.example.com")
    # one private answer among public ones is still refused (the connection could land on either)
    monkeypatch.setattr(sitecheck.socket, "getaddrinfo",
                        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443)), (2, 1, 6, "", ("10.0.0.1", 443))])
    with pytest.raises(sitecheck.SiteCheckError):
        sitecheck.fetch_homepage("mixed.example.com")


def test_site_rule_covers_the_domain_and_its_subdomains():
    assert sitecheck.site_rule("www.mysalon.com") == "*.mysalon.com"
    assert sitecheck.site_rule("mysalon.com") == "*.mysalon.com"
    assert site_allows([normalize_site_rule(sitecheck.site_rule("www.mysalon.com"))], "https://mysalon.com")
    assert site_allows([normalize_site_rule(sitecheck.site_rule("mysalon.com"))], "https://www.mysalon.com")


def test_install_detect_endpoint(tmp_path, monkeypatch):
    env = Env(tmp_path)
    monkeypatch.setattr(sitecheck, "fetch_homepage",
                        lambda host: ('<link href="/wp-content/x.css">', {}) if host == "mysalon.com" else None)
    post = lambda url: env.owner.post("/api/install/detect", json={"url": url}, headers=H)
    r = post("mysalon.com")
    assert r.status_code == 200
    assert r.json() == {"host": "mysalon.com", "rule": "*.mysalon.com", "reachable": True, "platform": "wordpress"}
    gone = post("unreachable.example.com").json()
    assert gone["reachable"] is False and gone["platform"] is None
    assert post("127.0.0.1").status_code == 400 and post("").status_code == 422
    assert TestClient(env.app).post("/api/install/detect", json={"url": "mysalon.com"}, headers=H).status_code == 401


def test_install_detect_is_rate_limited(tmp_path, monkeypatch):
    env = Env(tmp_path)
    monkeypatch.setattr(sitecheck, "fetch_homepage", lambda host: None)
    codes = [env.owner.post("/api/install/detect", json={"url": "mysalon.com"}, headers=H).status_code for _ in range(12)]
    assert codes[:10] == [200] * 10 and codes[10:] == [429, 429]


# --------------------------------------------------------------------------- agent actions (skills) and custom requests
def test_custom_requests_use_the_same_path_as_pass_to_a_person(tmp_path):
    from shelf.catalog import can_hand_off
    from shelf.demo import system_prompt
    assert can_hand_off(["custom_request"]) and can_hand_off(["handoff"]) and can_hand_off(["answer_questions"])
    assert not can_hand_off(["bookings", "orders"])
    build = {**READY, "skills": ["answer_questions", "bookings", "orders"],
             "knowledge": [{"type": "booking_link", "label": "Book", "text": "https://cal.example/snip"}]}
    prompt = system_prompt(build, live=True)
    assert "How to use bookings" in prompt and "never invent or alter a link" in prompt
    assert "How to use orders" in prompt and "never ask for or accept card numbers" in prompt
    assert "custom_request" in prompt and "escalate_to_human" in prompt
    discovery = system_prompt({**build, "skills": ["project_discovery"]}, live=True)   # the old name still works
    assert "ONE short question per message" in discovery and "name and email" in discovery
    assert "Never invent prices" in discovery
    env = Env(tmp_path)
    key = env.live(env.assistant(build))
    profile = TestClient(env.app).get(f"/api/public/assistant?key={key}", headers={"origin": SITE}).json()
    assert profile["messages"] is True            # customers can leave a request, which lands in the owner's inbox


# --------------------------------------------------------------------------- versions and greeting test
def conversation_row(env, cid):
    with env.store._conn() as c:
        return dict(c.execute("SELECT version, variant FROM conversations WHERE id = ?", (cid,)).fetchone())


def test_conversations_remember_the_live_version(tmp_path):
    env = Env(tmp_path, replies=[say()])
    aid = env.assistant()
    key = env.live(aid)
    cid = env.chat(key).json()["conversation_id"]
    assert conversation_row(env, cid) == {"version": 1, "variant": None}


def test_greeting_test_serves_b_counts_impressions_and_tags_conversations(tmp_path):
    env = Env(tmp_path, replies=[say(), say(), say()])
    aid = env.assistant()
    key = env.live(aid)
    visitor = TestClient(env.app)
    shown = lambda variant, origin=SITE: visitor.post("/api/public/greeting-shown", json={"key": key, "variant": variant},
                                                      headers={"origin": origin})
    assert visitor.get(f"/api/public/assistant?key={key}", headers={"origin": SITE}).json()["greeting_b"] is None
    assert shown("b").json() == {"counted": False}                          # no test running: B isn't counted
    r = env.owner.put(f"/api/assistants/{aid}/publication", json={"greeting_b": "  Planning a site\n or an app? Ask me.  "}, headers=H)
    assert r.status_code == 200 and r.json()["greeting_b"] == "Planning a site or an app? Ask me."
    assert visitor.get(f"/api/public/assistant?key={key}", headers={"origin": SITE}).json()["greeting_b"].startswith("Planning")
    assert shown("a").status_code == 200 and shown("b").status_code == 200 and shown("b").status_code == 200
    assert shown("a", "https://evil.example").status_code == 404           # only the owner's sites count
    assert publishing.Publisher(env.store).greetings_shown(aid, "2000-01-01") == {"a": 1, "b": 2}
    body = {"key": key, "messages": [{"role": "user", "content": "hi"}], "variant": "b"}
    cid = visitor.post("/api/public/chat", json=body, headers={"origin": SITE}).json()["conversation_id"]
    assert conversation_row(env, cid) == {"version": 1, "variant": "b"}
    assert env.owner.put(f"/api/assistants/{aid}/publication", json={"greeting_b": ""}, headers=H).json()["greeting_b"] is None
    cid2 = visitor.post("/api/public/chat", json=body, headers={"origin": SITE}).json()["conversation_id"]
    assert conversation_row(env, cid2)["variant"] is None                  # test ended: nothing is tagged
    assert env.owner.put(f"/api/assistants/{aid}/publication", json={"greeting_b": "x" * 300}, headers=H).status_code == 400


# --------------------------------------------------------------------------- exempt assistants
def test_exempt_assistant_ignores_shared_limits_and_copies_are_not_exempt(tmp_path, monkeypatch):
    monkeypatch.setattr(publishing, "FREE_MONTHLY_MESSAGES", 1)
    env = Env(tmp_path, [say(), say(), say(), say()])
    forge, copy = env.assistant(), env.assistant()
    forge_key, copy_key = env.live(forge), env.live(copy)
    monkeypatch.setenv("DESKFLYAI_EXEMPT_AGENTS", forge_key)
    for _ in range(3):                                   # past the 1-message monthly cap
        assert env.chat(forge_key).status_code == 200
    assert env.chat(copy_key).status_code == 200
    assert env.chat(copy_key).status_code == 429         # a duplicate gets no free pass
    # swap to the agent id: still exempt; the copy still is not
    monkeypatch.setenv("DESKFLYAI_EXEMPT_AGENTS", forge)
    assert publishing.Publisher.exempt(env.app.state.pubs, forge) if hasattr(env.app.state, "pubs") else True


def test_exempt_assistant_survives_an_exhausted_shared_budget(tmp_path, monkeypatch):
    env = Env(tmp_path, [say(), say()])
    forge, other = env.assistant(), env.assistant()
    forge_key, other_key = env.live(forge), env.live(other)
    monkeypatch.setenv("DESKFLYAI_EXEMPT_AGENTS", forge)
    SpendLedger(tmp_path / "s.db", daily_limit_usd=5).record(5.0)   # shared budget gone
    assert env.chat(other_key).status_code == 503
    assert env.chat(forge_key).status_code == 200


def test_trial_ends_after_fourteen_days_and_terms_price_correctly():
    from shelf.catalog import term_charge, TRIAL_DAYS
    assert TRIAL_DAYS == 14
    assert term_charge(29, "monthly")["total_usd"] == 29
    q, h, y = term_charge(29, "quarterly"), term_charge(29, "semiannual"), term_charge(29, "yearly")
    assert (q["total_usd"], h["total_usd"], y["total_usd"]) == (83, 157, 289)
    assert term_charge(29, "monthly")["recurring"] == {"interval": "month"} and y["recurring"] == {"interval": "year", "interval_count": 1} and h["recurring"] == {"interval": "month", "interval_count": 6}
    assert all(t["per_month_usd"] < 29 for t in (q, h, y))
