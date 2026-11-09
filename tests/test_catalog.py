"""Parts catalog, validation, pricing and readiness."""
import pytest

from shelf import catalog as c
from shelf.catalog import Build, quote, readiness, validate

LOCKED = list(c.LOCKED_GUARDRAILS)


def test_catalog_shape_and_unique_ids():
    cat = c.catalog()
    for key in ("bases", "personalities", "skills", "knowledge_types", "guardrails", "integrations"):
        ids = [x["id"] for x in cat[key]]
        assert ids and len(ids) == len(set(ids)), key
    assert cat["pricing"]["included_skills"] == 2


def test_suggested_skills_exist_and_icons_are_set():
    skill_ids = {s.id for s in c.SKILLS}
    for b in c.BASES:
        assert set(b.suggested_skills) <= skill_ids, b.id
        assert b.color.startswith("#") and len(b.color) == 7
    assert all(s.icon for s in c.SKILLS) and all(i.icon for i in c.INTEGRATIONS)


def test_locked_guardrails_are_required():
    assert set(LOCKED) == {"privacy", "spend_cap"}
    assert any("required guardrails" in p for p in validate(Build(guardrails=[])))
    assert validate(Build(guardrails=LOCKED)) == []


@pytest.mark.parametrize("build,needle", [
    (Build(base="robot", guardrails=LOCKED), "unknown base"),
    (Build(personality="grumpy", guardrails=LOCKED), "unknown personality"),
    (Build(skills=["answer_faq", "answer_faq"], guardrails=LOCKED), "duplicate skills"),
    (Build(skills=["teleport"], guardrails=LOCKED), "unknown skills"),
    (Build(skills=[s.id for s in c.SKILLS][:7], guardrails=LOCKED), "at most 6 skills"),
    (Build(knowledge=[{"type": "secrets"}], guardrails=LOCKED), "unknown knowledge type"),
    (Build(name="x" * 41, guardrails=LOCKED), "name is too long"),
])
def test_validation_catches_bad_builds(build, needle):
    assert any(needle in p for p in validate(build)), validate(build)


def test_quote_itemizes():
    b = Build(base="support", skills=["answer_faq", "handoff", "summarize", "quiz"],
              knowledge=[{"type": "faq"}] * 4, integrations=["email", "calendar"], guardrails=LOCKED)
    q = quote(b)
    assert q["total_usd"] == 149 + 2 * 5 + 1 * 2
    assert [line["usd"] for line in q["lines"]] == [149, 10, 2]


def test_catalog_uses_business_tier_pricing():
    prices = {base.id: base.price_usd for base in c.BASES}
    assert prices == {
        "support": 149, "sales": 199, "scheduler": 149,
        "tutor": 149, "ops": 249, "researcher": 249,
    }


def test_unavailable_connections_are_waitlist_only_and_not_charged():
    b = Build(base="support", integrations=["calendar", "sms", "payments"], guardrails=LOCKED)
    assert quote(b)["total_usd"] == 149
    assert quote(Build(base="support", integrations=["website_chat"], guardrails=LOCKED))["total_usd"] == 153
    statuses = {item.id: item.status for item in c.INTEGRATIONS}
    assert statuses["website_chat"] == "available"
    assert all(statuses[item] == "waitlist" for item in ("email", "calendar", "team_chat", "sms", "payments", "webhooks"))
    assert all("waitlist" in item.description.lower() for item in c.INTEGRATIONS if item.status == "waitlist")


def test_empty_build_costs_nothing():
    assert quote(Build()) == {"lines": [], "total_usd": 0}


def test_readiness_counts_steps():
    assert readiness(Build())["percent"] == 0
    full = Build(base="sales", personality="friendly", skills=["qualify_leads"], knowledge=[{"type": "faq"}],
                 guardrails=LOCKED, integrations=["website_chat"])
    assert readiness(full)["percent"] == 100
