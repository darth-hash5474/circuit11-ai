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
    assert cat["pricing"]["included_skills"] == 3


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
    (Build(skills=["teleport"], guardrails=LOCKED), "unknown skills"),
    (Build(skills=[s.id for s in c.SKILLS][:7], guardrails=LOCKED), "at most 6 skills"),
    (Build(knowledge=[{"type": "secrets"}], guardrails=LOCKED), "unknown knowledge type"),
    (Build(name="x" * 41, guardrails=LOCKED), "name is too long"),
])
def test_validation_catches_bad_builds(build, needle):
    assert any(needle in p for p in validate(build)), validate(build)


def test_quote_itemizes():
    b = Build(base="support", skills=["answer_questions", "bookings", "summaries", "teaching"],
              knowledge=[{"type": "faq"}] * 4, integrations=["email", "calendar"], guardrails=LOCKED)
    q = quote(b)
    assert q["total_usd"] == 29 + 1 * 5 + 1 * 2
    assert [line["usd"] for line in q["lines"]] == [29, 5, 2]
    sales = Build(base="sales", skills=["leads", "bookings", "orders"], guardrails=LOCKED)
    assert quote(sales)["total_usd"] == 49      # the Sales starter's three skills are all included


def test_catalog_uses_business_tier_pricing():
    prices = {base.id: base.price_usd for base in c.BASES}
    assert prices == {
        "support": 29, "sales": 49, "scheduler": 39,
        "tutor": 39, "ops": 79, "researcher": 79,
    }


def test_retired_connections_are_ignored_and_never_charged():
    """The old "Connections" step is gone. Stored builds may still carry the field; it changes nothing."""
    for old in (["calendar", "sms", "payments"], ["website_chat"], ["anything"]):
        b = Build(base="support", integrations=old, guardrails=LOCKED)
        assert quote(b)["total_usd"] == 29 and validate(b) == []
    assert "integrations" not in readiness(Build())["steps"]
    assert not any(item.id == "sms" for item in c.INTEGRATIONS)


def test_agent_actions_are_skills_and_links_are_info():
    skills = {s.id for s in c.SKILLS}
    assert {"answer_questions", "bookings", "orders", "leads", "drafting", "summaries", "teaching", "job_requests"} == skills
    assert {"booking_link", "payment_link"} <= {k.id for k in c.KNOWLEDGE_TYPES}
    assert not any("text message" in s.name.lower() or "sms" in s.id for s in c.SKILLS)

def test_empty_build_costs_nothing():
    assert quote(Build()) == {"lines": [], "total_usd": 0}


def test_readiness_counts_steps():
    assert readiness(Build())["percent"] == 0
    full = Build(base="sales", personality="friendly", skills=["qualify_leads"], knowledge=[{"type": "faq"}],
                 guardrails=LOCKED, integrations=["website_chat"])
    assert readiness(full)["percent"] == 100


def test_old_skill_names_map_to_the_merged_skills():
    """Saved builds, drafts, and API callers may still use the 15 original skills."""
    b = Build(base="support", guardrails=LOCKED, skills=[
        "answer_faq", "handoff", "custom_request", "book_meetings", "share_booking_link", "send_reminders",
        "take_orders", "share_payment_link", "qualify_leads", "project_discovery", "draft_emails", "summarize",
        "meeting_notes", "explain_concepts", "quiz", "answer_faq"])
    assert b.skills == ["answer_questions", "bookings", "orders", "leads", "drafting", "summaries", "teaching"]
    assert validate(b) == [] or all("at most" in p for p in validate(b))
    assert c.can_hand_off(["handoff"]) and c.can_hand_off(["custom_request"]) and c.can_hand_off(["answer_faq"])
    assert not c.can_hand_off(["bookings"])
    assert all(new in {s.id for s in c.SKILLS} for new in c.LEGACY_SKILLS.values())


def test_bookings_and_orders_stay_separate():
    from shelf.demo import SKILL_RULES
    assert "reminder" not in SKILL_RULES["bookings"] and "payment" not in SKILL_RULES["bookings"]
    assert "booking" not in SKILL_RULES["orders"]
    assert "appointment reminder" in SKILL_RULES["drafting"]
    assert "job_requests" in next(b for b in c.BASES if b.id == "support").suggested_skills


def test_orders_rule_picks_the_payment_link_by_label():
    from shelf.demo import SKILL_RULES
    assert "one per line" in SKILL_RULES["orders"] and "ask which one" in SKILL_RULES["orders"]


def test_job_requests_skill_collects_details_and_never_promises():
    from shelf.demo import system_prompt
    build = {"name": "Prairie Plumbing", "base": "support", "personality": "friendly",
             "skills": ["answer_questions", "job_requests"], "knowledge": [], "guardrails": ["privacy", "spend_cap"]}
    text = system_prompt(build, live=True).lower()
    for needed in ("best phone number", "address or town", "urgent", "emergency rule", "never promise a visit"):
        assert needed in text
