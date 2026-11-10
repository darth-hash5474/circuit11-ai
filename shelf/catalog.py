"""The parts bin: everything a customer can snap onto an agent.

Build-a-Bear for AI agents:
  base         -> the body (what job the agent does)
  personality  -> the face (how it talks)
  skills       -> the tools in its hands
  knowledge    -> the backpack (your FAQs, policies, price lists)
  guardrails   -> the heart (what it must never do)
  integrations -> the display stand (where it lives and what it connects to)

This file is the single source of truth: the page fetches it from /api/catalog, and
quote() prices a build with the same numbers.
"""
from dataclasses import asdict, dataclass, field

# --------------------------------------------------------------------------- pricing
PRICING = {
    "currency": "USD",
    "included_skills": 2,        # skills included in the base price
    "extra_skill_usd": 5,        # per skill beyond that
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
    sample: str         # an example reply, shown on the part card (never fed to the AI as a script)
    voice: str = ""     # how this person talks, for the AI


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
    status: str = "available"


BASES = (
    Base("support", "Website FAQ & Lead Handoff",
         "Answers from the business info you provide and lets customers leave a message for follow-up.",
         "#2F6FED", "headset", 29,
         ("answer_faq", "handoff"), "Hi! How can I help you today?",
         ("What are your hours?", "My order arrived damaged. What now?", "Can I talk to a real person?")),
    Base("sales", "Inbound Sales Qualification Assistant",
         "Answers product questions and asks qualifying questions of visitors who contact your business.",
         "#E8553D", "chart", 49,
         ("qualify_leads", "book_meetings"), "Hey there! What brings you in today?",
         ("How much does it cost?", "We're a team of 12. Is this a fit?", "Can I see a demo this week?")),
    Base("scheduler", "Appointment Request Assistant",
         "Collects appointment requests; it can't check a calendar, book, or send confirmations.",
         "#1AAE7A", "calendar", 39,
         ("book_meetings", "send_reminders"), "Hi! Want to book a time?",
         ("Can I book something for Tuesday afternoon?", "I need to move my appointment.", "Do you take walk-ins?")),
    Base("tutor", "Guided Learning Assistant",
         "Explains information you provide and offers practice questions; no course platform is connected.",
         "#8B5CF6", "book", 39,
         ("explain_concepts", "quiz"), "Hi! What are you working on?",
         ("Just give me the answer to number 3.", "I don't get fractions at all.", "Can you quiz me before my test?")),
    Base("ops", "Internal Onboarding & Knowledge Assistant",
         "Answers team questions from documents you provide; it doesn't sync with other workspaces.",
         "#F2A900", "gear", 79,
         ("summarize", "draft_emails"), "Ready to help. What needs doing?",
         ("Summarize this week's customer emails.", "Draft a reply to a late-payment email.", "What's on my plate today?")),
    Base("researcher", "Business Information Summary Assistant",
         "Summarizes information you provide; it can't browse the web or search a vector database.",
         "#0EA5B7", "magnifier", 79,
         ("summarize", "answer_faq"), "Hi! What should I look into?",
         ("What do our customers complain about most?", "Find me three competitors.", "Summarize our refund policy.")),
)

PERSONALITIES = (
    Personality("friendly", "Friendly", "Warm and easy to talk to", "friendly",
                "Oh, good question! We're open until 6 tonight, so there's still time to swing by.",
                "Talks like a warm person at the front counter who's glad you asked. Reacts to what the customer "
                "actually said before or while answering, uses contractions and everyday words, and lets a little "
                "warmth show. At most one exclamation point."),
    Personality("professional", "Professional", "Polite, calm, and businesslike", "professional",
                "Of course. We're open 9 to 6 every day, and you'll find us at 18 Wharf Street.",
                "Talks like a capable office manager: courteous, calm, and precise, in complete sentences with no "
                "slang. Still personable, never stiff: no form-letter phrases like \"Certainly, here is the "
                "information you requested.\""),
    Personality("playful", "Playful", "Fun and lighthearted, but still helpful", "playful",
                "Saturday pampering? Great call. We're open 8 to 5, so your pup can strut out looking fresh.",
                "Talks like the funny one on the team: light, upbeat, the occasional bit of wordplay that fits the "
                "business. The answer still comes through clearly. Doesn't force a joke into every reply and never "
                "jokes at the customer's expense."),
    Personality("concise", "Straight to the point", "Short, simple answers", "concise",
                "We close at 6 tonight.",
                "Talks like a busy, kind person texting back: the answer first, in as few words as still sound "
                "natural, usually one sentence. Skips pleasantries but is never curt or cold."),
)

SKILLS = (
    Skill("answer_faq", "Answer common questions", "Uses the info you give it to answer customers", "chat"),
    Skill("handoff", "Pass to a person", "Sends tricky questions to you or your staff", "hand"),
    Skill("book_meetings", "Collect booking requests", "Helps a customer describe a request; it doesn't check a calendar or book.", "calendar"),
    Skill("share_booking_link", "Share your booking page", "Sends customers to your own booking page (Calendly, Google Calendar, and so on) so they pick a time themselves. Add the link under Info.", "calendar"),
    Skill("share_payment_link", "Share your payment link", "Sends customers to your own payment page (Stripe, Square, PayPal) to pay. It never takes card details in the chat. Add the link under Info.", "card"),
    Skill("send_reminders", "Draft reminders and renewal notices", "Writes reminders, subscription renewals, and follow-ups for you to review; it doesn't send them.", "bell"),
    Skill("meeting_notes", "Summarize meeting notes", "Turns notes pasted into the chat into a short summary with action items.", "lines"),
    Skill("project_discovery", "Run a project discovery chat", "Interviews a visitor, one question at a time, about what they want built (a site, an app, an assistant) and why, then hands you a clear project brief with their contact details.", "filter"),
    Skill("custom_request", "Take custom requests", "For anything it can't do yet, like connecting another app, it asks what the customer needs and passes the request to you with a summary of the chat.", "plug"),
    Skill("qualify_leads", "Ask qualifying questions", "Asks visitors who contact your business a few questions about what they need.", "filter"),
    Skill("draft_emails", "Draft email replies", "Writes email text in the chat for you to review and send.", "mail"),
    Skill("summarize", "Summarize provided info", "Summarizes text and documents you add to the assistant.", "lines"),
    Skill("take_orders", "Discuss order requests", "Helps a customer describe an order; it doesn't place orders or take payment.", "cart"),
    Skill("explain_concepts", "Explain things", "Explains ideas with hints and examples", "bulb"),
    Skill("quiz", "Practice questions", "Asks practice questions to check understanding", "check"),
)

def can_hand_off(skills) -> bool:
    """True when the assistant may pass a customer to a person. "Take custom requests" is that same path,
    so it counts too: the request lands in the owner's inbox with the chat summary."""
    return bool({"handoff", "custom_request"} & set(skills or []))


KNOWLEDGE_TYPES = (
    KnowledgeType("faq", "Common questions", "Questions customers ask, with your answers", "Q: What are your hours?\nA: 9 to 5, Monday to Friday."),
    KnowledgeType("policy", "Policies", "Returns, refunds, shipping, and other rules", "Refunds within 30 days with a receipt."),
    KnowledgeType("prices", "Price list", "What you sell and what it costs", "Haircut: $30\nColor: $80"),
    KnowledgeType("booking_link", "Booking page link", "Where customers book a time with you", "https://calendly.com/yourname/30min"),
    KnowledgeType("payment_link", "Payment link", "Where customers pay you", "https://buy.stripe.com/your-payment-link"),
    KnowledgeType("website", "Web page", "A link to a page on your website", "https://example.com/about"),
    KnowledgeType("notes", "Notes", "Anything else it should know about your business", "We're closed on public holidays."),
)

GUARDRAILS = (
    Guardrail("privacy", "Keeps private info private", "Never shares personal or payment details", locked=True),
    Guardrail("spend_cap", "Monthly cost limit", "Stops before it goes over your monthly budget", locked=True),
    Guardrail("on_topic", "Stays on topic", "Politely says no to anything unrelated to your business"),
    Guardrail("handoff_when_unsure", "Gets a person when unsure", "Asks you or your staff instead of guessing"),
    Guardrail("approval", "Waits for your OK", "Doesn't send emails or messages until you approve them", default_on=False),
    Guardrail("no_advice", "No medical, legal, or financial advice", "Suggests seeing a professional instead"),
)

INTEGRATIONS = (
    Integration("website_chat", "Website chat", "A chat box on your website", "bubble"),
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
    custom_rules: list[str] = field(default_factory=list)   # accepted corrections; stored outside the build


_IDS = {
    "base": {b.id for b in BASES},
    "personality": {p.id for p in PERSONALITIES},
    "skills": {s.id for s in SKILLS},
    "knowledge": {k.id for k in KNOWLEDGE_TYPES},
    "guardrails": {g.id for g in GUARDRAILS},
    "integrations": {i.id for i in INTEGRATIONS},
}
MAX_CUSTOM_RULES = 30
LOCKED_GUARDRAILS = tuple(g.id for g in GUARDRAILS if g.locked)


def validate(build: Build) -> list[str]:
    """Problems with a build (empty list = valid)."""
    problems = []
    if build.base is not None and build.base not in _IDS["base"]:
        problems.append(f"unknown base {build.base!r}")
    if build.personality is not None and build.personality not in _IDS["personality"]:
        problems.append(f"unknown personality {build.personality!r}")
    # `integrations` is a retired field (the old "Connections" step). Old builds may still carry it; it's ignored.
    for kind in ("skills", "guardrails"):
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
    if len(build.custom_rules) > MAX_CUSTOM_RULES or any(len(str(r)) > 300 for r in build.custom_rules):
        problems.append(f"at most {MAX_CUSTOM_RULES} custom rules of 300 characters")
    if len(build.name) > 40:
        problems.append("name is too long (40 characters max)")
    return problems


def quote(build: Build) -> dict:
    """Monthly price for a build, itemized. Same rules the page shows."""
    p = PRICING
    base = next((b for b in BASES if b.id == build.base), None)
    lines = []
    if base:
        lines.append({"label": base.name, "usd": base.price_usd})
    extra_skills = max(0, len(build.skills) - p["included_skills"])
    if extra_skills:
        lines.append({"label": f"{extra_skills} extra skill(s)", "usd": extra_skills * p["extra_skill_usd"]})
    extra_knowledge = max(0, len(build.knowledge) - p["included_knowledge"])
    if extra_knowledge:
        lines.append({"label": f"{extra_knowledge} extra piece(s) of info",
                      "usd": extra_knowledge * p["extra_knowledge_usd"]})
    return {"lines": lines, "total_usd": sum(line["usd"] for line in lines)}


def readiness(build: Build) -> dict:
    """How complete a build is, step by step (drives the progress meter)."""
    steps = {
        "base": build.base is not None,
        "personality": build.personality is not None,
        "skills": len(build.skills) > 0,
        "knowledge": len(build.knowledge) > 0,
        "guardrails": all(g in build.guardrails for g in LOCKED_GUARDRAILS),
    }
    return {"steps": steps, "percent": round(100 * sum(steps.values()) / len(steps))}
