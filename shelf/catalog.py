"""The parts bin: everything a customer can snap onto an agent.

Build-a-Bear for AI agents:
  base         -> the body (what job the agent does)
  personality  -> the face (how it talks)
  skills       -> the tools in its hands
  knowledge    -> the backpack (your FAQs, policies, price lists)
  guardrails   -> the heart (what it must never do)
  integrations -> the display stand (where it lives and what it connects to)

This file is the single source of truth: the page fetches it from /api/catalog, and
quote() prices a build with the same numbers. Prices are EXAMPLES until real pricing is set.
"""
from dataclasses import asdict, dataclass, field

# --------------------------------------------------------------------------- pricing (examples)
PRICING = {
    "currency": "USD",
    "included_skills": 2,        # skills included in the base price
    "extra_skill_usd": 5,        # per skill beyond that
    "integration_usd": 4,        # per integration
    "included_knowledge": 3,     # knowledge sources included
    "extra_knowledge_usd": 2,    # per source beyond that
    "max_skills": 6,
    "max_knowledge": 10,
}


@dataclass(frozen=True)
class Base:
    id: str
    name: str
    tagline: str
    color: str          # body color on the figure
    emblem: str         # icon key drawn on the chest
    price_usd: int
    suggested_skills: tuple[str, ...]
    greeting: str
    sample_questions: tuple[str, ...] = ()   # one-click customer questions in the Demo Booth


@dataclass(frozen=True)
class Personality:
    id: str
    name: str
    description: str
    face: str           # face key: friendly | professional | playful | concise
    sample: str         # how a reply sounds


@dataclass(frozen=True)
class Skill:
    id: str
    name: str
    description: str
    icon: str


@dataclass(frozen=True)
class KnowledgeType:
    id: str
    name: str
    description: str
    placeholder: str


@dataclass(frozen=True)
class Guardrail:
    id: str
    name: str
    description: str
    default_on: bool = True
    locked: bool = False   # always on, can't be removed


@dataclass(frozen=True)
class Integration:
    id: str
    name: str
    description: str
    icon: str
    status: str = "preview"   # nothing is wired up yet; the UI says so


BASES = (
    Base("support", "Support Agent", "Answers customer questions 24/7", "#2F6FED", "headset", 19,
         ("answer_faq", "handoff"), "Hi! How can I help you today?",
         ("What are your hours?", "My order arrived damaged. What now?", "Can I talk to a real person?")),
    Base("sales", "Sales Assistant", "Qualifies leads and books demos", "#E8553D", "chart", 29,
         ("qualify_leads", "book_meetings"), "Hey there! What brings you in today?",
         ("How much does it cost?", "We're a team of 12. Is this a fit?", "Can I see a demo this week?")),
    Base("scheduler", "Scheduler", "Books, moves, and confirms appointments", "#1AAE7A", "calendar", 19,
         ("book_meetings", "send_reminders"), "Hi! Want to book a time?",
         ("Can I book something for Tuesday afternoon?", "I need to move my appointment.", "Do you take walk-ins?")),
    Base("tutor", "Tutor", "Guides learners to the answer, never gives it", "#8B5CF6", "book", 19,
         ("explain_concepts", "quiz"), "Hi! What are you working on?",
         ("Just give me the answer to number 3.", "I don't get fractions at all.", "Can you quiz me before my test?")),
    Base("ops", "Ops Assistant", "Handles the busywork behind the scenes", "#F2A900", "gear", 24,
         ("summarize", "draft_emails"), "Ready to help. What needs doing?",
         ("Summarize this week's customer emails.", "Draft a reply to a late-payment email.", "What's on my plate today?")),
    Base("researcher", "Researcher", "Digs up answers and summarizes them", "#0EA5B7", "magnifier", 24,
         ("summarize", "answer_faq"), "Hi! What should I look into?",
         ("What do our customers complain about most?", "Find me three competitors.", "Summarize our refund policy.")),
)

PERSONALITIES = (
    Personality("friendly", "Friendly", "Warm, upbeat, and easy to talk to", "friendly",
                "Happy to help! Here's what I found:"),
    Personality("professional", "Professional", "Polished, precise, and calm", "professional",
                "Certainly. Here is the information you requested:"),
    Personality("playful", "Playful", "Fun and a little cheeky, but still helpful", "playful",
                "Ooh, good one! Here's the scoop:"),
    Personality("concise", "Straight to the point", "Short answers, no fluff", "concise",
                "Here you go:"),
)

SKILLS = (
    Skill("answer_faq", "Answer FAQs", "Answers common questions from your knowledge", "chat"),
    Skill("handoff", "Hand off to a human", "Passes tricky conversations to your team", "hand"),
    Skill("book_meetings", "Book meetings", "Finds open times and books them", "calendar"),
    Skill("send_reminders", "Send reminders", "Nudges people before appointments", "bell"),
    Skill("qualify_leads", "Qualify leads", "Asks the right questions to find good fits", "filter"),
    Skill("draft_emails", "Draft emails", "Writes replies for you to approve", "mail"),
    Skill("summarize", "Summarize", "Turns long threads and docs into short notes", "lines"),
    Skill("take_orders", "Take orders", "Collects order details step by step", "cart"),
    Skill("explain_concepts", "Explain concepts", "Teaches with hints and examples", "bulb"),
    Skill("quiz", "Quiz me", "Checks understanding with practice questions", "check"),
)

KNOWLEDGE_TYPES = (
    KnowledgeType("faq", "FAQ", "Questions and answers your customers ask", "Q: What are your hours?\nA: 9 to 5, Monday to Friday."),
    KnowledgeType("policy", "Policy", "Returns, refunds, shipping, rules", "Refunds within 30 days with a receipt."),
    KnowledgeType("prices", "Price list", "Products, services, and prices", "Haircut: $30\nColor: $80"),
    KnowledgeType("website", "Website page", "A page to learn from (link)", "https://example.com/about"),
    KnowledgeType("notes", "Notes", "Anything else it should know", "We're closed on public holidays."),
)

GUARDRAILS = (
    Guardrail("privacy", "Protects private data", "Never reveals personal or payment details", locked=True),
    Guardrail("spend_cap", "Spending cap", "Stops before it exceeds your monthly AI budget", locked=True),
    Guardrail("on_topic", "Stays on topic", "Politely declines anything outside your business"),
    Guardrail("handoff_when_unsure", "Asks for help when unsure", "Hands off instead of guessing"),
    Guardrail("approval", "Your approval before sending", "Emails and messages wait for your OK", default_on=False),
    Guardrail("no_advice", "No medical, legal, or financial advice", "Points people to a professional instead"),
)

INTEGRATIONS = (
    Integration("website_chat", "Website chat", "A chat bubble on your site", "bubble"),
    Integration("email", "Email", "Reads and drafts email replies", "mail"),
    Integration("calendar", "Calendar", "Google Calendar or Outlook", "calendar"),
    Integration("team_chat", "Team chat", "Slack or Discord alerts and handoffs", "team"),
    Integration("sms", "Text messages", "Replies to customers by SMS", "phone"),
    Integration("payments", "Payments", "Takes deposits and payments", "card"),
    Integration("webhooks", "Webhooks", "Connect anything else", "plug"),
)


def catalog() -> dict:
    """Everything the workshop page needs, as plain JSON."""
    return {
        "bases": [asdict(b) for b in BASES],
        "personalities": [asdict(p) for p in PERSONALITIES],
        "skills": [asdict(s) for s in SKILLS],
        "knowledge_types": [asdict(k) for k in KNOWLEDGE_TYPES],
        "guardrails": [asdict(g) for g in GUARDRAILS],
        "integrations": [asdict(i) for i in INTEGRATIONS],
        "pricing": PRICING,
    }


# --------------------------------------------------------------------------- a build
@dataclass
class Build:
    name: str = ""
    base: str | None = None
    personality: str | None = None
    skills: list[str] = field(default_factory=list)
    knowledge: list[dict] = field(default_factory=list)   # {"type": "faq", "label": ..., "text": ...}
    guardrails: list[str] = field(default_factory=list)
    integrations: list[str] = field(default_factory=list)


_IDS = {
    "base": {b.id for b in BASES},
    "personality": {p.id for p in PERSONALITIES},
    "skills": {s.id for s in SKILLS},
    "knowledge": {k.id for k in KNOWLEDGE_TYPES},
    "guardrails": {g.id for g in GUARDRAILS},
    "integrations": {i.id for i in INTEGRATIONS},
}
LOCKED_GUARDRAILS = tuple(g.id for g in GUARDRAILS if g.locked)


def validate(build: Build) -> list[str]:
    """Problems with a build (empty list = valid)."""
    problems = []
    if build.base is not None and build.base not in _IDS["base"]:
        problems.append(f"unknown base {build.base!r}")
    if build.personality is not None and build.personality not in _IDS["personality"]:
        problems.append(f"unknown personality {build.personality!r}")
    for kind in ("skills", "guardrails", "integrations"):
        values = getattr(build, kind)
        bad = [v for v in values if v not in _IDS[kind]]
        if bad:
            problems.append(f"unknown {kind}: {', '.join(bad)}")
        if len(set(values)) != len(values):
            problems.append(f"duplicate {kind}")
    if len(build.skills) > PRICING["max_skills"]:
        problems.append(f"at most {PRICING['max_skills']} skills")
    if len(build.knowledge) > PRICING["max_knowledge"]:
        problems.append(f"at most {PRICING['max_knowledge']} knowledge sources")
    for k in build.knowledge:
        if k.get("type") not in _IDS["knowledge"]:
            problems.append(f"unknown knowledge type {k.get('type')!r}")
    missing = [g for g in LOCKED_GUARDRAILS if g not in build.guardrails]
    if missing:
        problems.append(f"required guardrails missing: {', '.join(missing)}")
    if len(build.name) > 40:
        problems.append("name is too long (40 characters max)")
    return problems


def quote(build: Build) -> dict:
    """Monthly price for a build, itemized. Same rules the page shows."""
    p = PRICING
    base = next((b for b in BASES if b.id == build.base), None)
    lines = []
    if base:
        lines.append({"label": f"{base.name} base", "usd": base.price_usd})
    extra_skills = max(0, len(build.skills) - p["included_skills"])
    if extra_skills:
        lines.append({"label": f"{extra_skills} extra skill(s)", "usd": extra_skills * p["extra_skill_usd"]})
    extra_knowledge = max(0, len(build.knowledge) - p["included_knowledge"])
    if extra_knowledge:
        lines.append({"label": f"{extra_knowledge} extra knowledge source(s)",
                      "usd": extra_knowledge * p["extra_knowledge_usd"]})
    if build.integrations:
        lines.append({"label": f"{len(build.integrations)} integration(s)",
                      "usd": len(build.integrations) * p["integration_usd"]})
    return {"lines": lines, "total_usd": sum(line["usd"] for line in lines)}


def readiness(build: Build) -> dict:
    """How complete a build is, step by step (drives the progress meter)."""
    steps = {
        "base": build.base is not None,
        "personality": build.personality is not None,
        "skills": len(build.skills) > 0,
        "knowledge": len(build.knowledge) > 0,
        "guardrails": all(g in build.guardrails for g in LOCKED_GUARDRAILS),
        "integrations": len(build.integrations) > 0,
    }
    return {"steps": steps, "percent": round(100 * sum(steps.values()) / len(steps))}
