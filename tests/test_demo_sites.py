"""Fictional business microsites and their anonymous practice chat."""
import html
from html import escape

from fastapi.testclient import TestClient

from shelf.accounts import Store
from shelf.llm import FakeLLM, LLMError, SpendLedger
from shelf.scenarios import SCENARIOS
from web.main import create_app

H = {"x-deskflyai": "1"}


def make_client(tmp_path, replies):
    fake = FakeLLM(replies)
    app = create_app(
        llm_factory=lambda: fake,
        store=Store(tmp_path / "shelf.db"),
        budget=SpendLedger(tmp_path / "spend.db", daily_limit_usd=5),
    )
    return TestClient(app), fake


def test_demo_lab_and_all_six_business_sites_render(tmp_path):
    client, _ = make_client(tmp_path, [])

    index = client.get("/demos")
    assert index.status_code == 200
    assert "See a receptionist at work" in index.text
    for scenario_id, scenario in SCENARIOS.items():
        response = client.get(f"/demos/{scenario_id}")
        assert response.status_code == 200
        assert escape(scenario["business"]) in response.text
        assert scenario["headline"] in response.text
        assert "Practice only" in response.text
        assert f'data-theme="{scenario["look"]["theme"]}"' in response.text   # each business has its own look
        for _, label, text in scenario["knowledge"]:                          # the page shows the same facts the AI uses
            assert text in html.unescape(response.text)
    assert client.get("/demos/not-a-business").status_code == 404


def test_each_demo_site_chat_runs_its_matching_assistant(tmp_path):
    replies = [{
        "reply": f"Sample answer for {scenario_id}.",
        "used_knowledge": [1],
        "skills_used": [],
        "guardrails_triggered": [],
    } for scenario_id in SCENARIOS]
    client, fake = make_client(tmp_path, replies)

    for scenario_id in SCENARIOS:
        response = client.post(
            f"/api/demo-sites/{scenario_id}/chat",
            json={"messages": [{"role": "user", "content": "Tell me about your business."}]},
            headers=H,
        )
        assert response.status_code == 200
        assert response.json() == {"reply": f"Sample answer for {scenario_id}.", "fallback": False}
    assert len(fake.calls) == len(SCENARIOS)
    assert "Prairie Plumbing" in fake.calls[0]["system"]
    assert "Fieldnote Research" in fake.calls[-1]["system"]
    assert any("Harbor & Pine" in c["system"] for c in fake.calls)


def test_demo_site_uses_grounded_practice_reply_when_provider_fails(tmp_path):
    for index, llm in enumerate((None, FakeLLM([LLMError("AI is unavailable")]))):
        app = create_app(
            llm_factory=(lambda: llm) if llm else None,
            store=Store(tmp_path / f"{index}.db"),
            budget=SpendLedger(tmp_path / f"{index}-spend.db", daily_limit_usd=5),
        )
        response = TestClient(app).post(
            "/api/demo-sites/support/chat",
            json={"messages": [{"role": "user", "content": "What time do you close?"}]},
            headers=H,
        )
        assert response.status_code == 200
        assert response.json()["fallback"] is True
        assert "Open daily, 9am–6pm" in response.json()["reply"]
        if "notice" in response.json():
            assert "showing a practice reply" in response.json()["notice"]


def test_demo_site_chat_rejects_bad_requests(tmp_path):
    client, _ = make_client(tmp_path, [])
    assert client.post(
        "/api/demo-sites/unknown/chat",
        json={"messages": [{"role": "user", "content": "Hi"}]},
        headers=H,
    ).status_code == 404
    assert client.post(
        "/api/demo-sites/support/chat",
        json={"messages": [{"role": "assistant", "content": "Hello"}]},
        headers=H,
    ).status_code == 422
    assert client.post(
        "/api/demo-sites/support/chat",
        json={"messages": [{"role": "user", "content": "Hi"}]},
    ).status_code == 403
