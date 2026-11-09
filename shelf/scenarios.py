"""Fictional businesses used by the local end-to-end demo sites."""

SCENARIOS = {
    "support": {
        "business": "Harbor & Pine",
        "category": "Outdoor shop",
        "headline": "Gear for the long way around.",
        "intro": "Thoughtful outdoor essentials, selected by people who would rather be outside.",
        "offerings": ["Trail packs", "Rain layers", "Camp kitchen"],
        "knowledge": [
            ("faq", "Store hours", "Open daily, 9am–6pm. We are at 18 Wharf Street in Portland."),
            ("policy", "Returns", "Unused gear can be returned within 30 days with a receipt. Final-sale items cannot be returned."),
            ("prices", "Shipping", "Standard shipping is free on orders over $75 and usually takes 3–5 business days."),
        ],
        "questions": ["What time do you close?", "Can I return a rain jacket?", "How long does shipping take?"],
        "skills": ["answer_faq", "handoff"],
    },
    "sales": {
        "business": "Northstar Studio",
        "category": "Pilates studio",
        "headline": "Find your strong.",
        "intro": "Small-group Pilates classes for people who want to feel better in their bodies.",
        "offerings": ["Reformer classes", "Private sessions", "Beginner workshops"],
        "knowledge": [
            ("faq", "Class times", "Group classes run weekdays at 7am, noon, and 5:30pm, and Saturdays at 9am."),
            ("prices", "Intro offer", "Your first three group classes are $39. Drop-in classes are $24."),
            ("faq", "Getting started", "New clients can start with any beginner-friendly group class. Please arrive 10 minutes early."),
        ],
        "questions": ["What does it cost to get started?", "Do you have beginner classes?", "Can I talk to someone about private sessions?"],
        "skills": ["qualify_leads", "book_meetings"],
    },
    "scheduler": {
        "business": "Moss & Maple Pet Care",
        "category": "Pet groomer",
        "headline": "A little freshen-up goes a long way.",
        "intro": "Gentle grooming and bath appointments for dogs of every size.",
        "offerings": ["Bath & brush", "Full groom", "Puppy first visit"],
        "knowledge": [
            ("faq", "Hours", "Open Tuesday through Saturday, 8am–5pm. Closed Sunday and Monday."),
            ("prices", "Appointments", "Bath and brush starts at $35. Full grooming starts at $60; the final price depends on coat and size."),
            ("faq", "Booking", "To request an appointment, tell us your dog's name, size, and a preferred day. A staff member will confirm availability."),
        ],
        "questions": ["Can I book for Saturday?", "How much is a full groom?", "What do you need to make an appointment?"],
        "skills": ["book_meetings", "send_reminders"],
    },
    "tutor": {
        "business": "Number Nest",
        "category": "Math tutoring",
        "headline": "Build confidence, one small step at a time.",
        "intro": "Patient, one-to-one math tutoring for middle-school students.",
        "offerings": ["Homework help", "Algebra foundations", "Test preparation"],
        "knowledge": [
            ("faq", "Subjects", "We tutor fractions, pre-algebra, Algebra I, and study skills for grades 6–9."),
            ("prices", "Rates", "A 45-minute tutoring session is $45. The first 20-minute family introduction is free."),
            ("faq", "Sessions", "Sessions are online Monday through Thursday, 3pm–7pm. Students should bring their current assignment or a topic they find tricky."),
        ],
        "questions": ["Can you help me understand fractions?", "How much is a tutoring session?", "Do you tutor on weekends?"],
        "skills": ["explain_concepts", "quiz"],
    },
    "ops": {
        "business": "Juniper Home Care",
        "category": "Home maintenance",
        "headline": "The little fixes, handled.",
        "intro": "Friendly, reliable home maintenance for busy households.",
        "offerings": ["Seasonal checkups", "Minor repairs", "Move-in punch lists"],
        "knowledge": [
            ("faq", "Service area", "We serve homes within 20 miles of Madison, Wisconsin."),
            ("prices", "Visit fee", "A scheduled home visit starts at $89, including the first 30 minutes. Materials are quoted separately."),
            ("faq", "Scheduling", "Visits are available Monday through Friday, 8am–4pm. We do not offer emergency repairs."),
        ],
        "questions": ["Do you cover Middleton?", "What does a visit cost?", "Can you come out tonight for an emergency?"],
        "skills": ["summarize", "draft_emails"],
    },
    "researcher": {
        "business": "Fieldnote Research",
        "category": "Customer research studio",
        "headline": "Listen closely. Make a better next move.",
        "intro": "Practical customer research for independent teams building their next product or service.",
        "offerings": ["Customer interviews", "Survey design", "Research summaries"],
        "knowledge": [
            ("faq", "Research projects", "A typical customer interview project takes 3–4 weeks from kickoff to a short findings report."),
            ("prices", "Project range", "Small research projects start at $1,200. We provide a written scope and quote before any work begins."),
            ("faq", "First conversation", "The first 30-minute scoping call is free. We ask about your audience, your decision, and what you have already learned."),
        ],
        "questions": ["How long does a research project take?", "What's the starting price?", "What happens on the first call?"],
        "skills": ["summarize", "answer_faq"],
    },
}


def scenario_build(scenario_id: str) -> dict | None:
    scenario = SCENARIOS.get(scenario_id)
    if scenario is None:
        return None
    return {
        "name": scenario["business"],
        "base": scenario_id,
        "personality": "friendly",
        "skills": scenario["skills"],
        "knowledge": [
            {"type": kind, "label": label, "text": text}
            for kind, label, text in scenario["knowledge"]
        ],
        "guardrails": ["privacy", "spend_cap", "on_topic", "handoff_when_unsure"],
        "integrations": [],
    }


def offline_reply(scenario_id: str, message: str) -> str:
    """Provide deterministic, grounded answers when no model key is configured."""
    scenario = SCENARIOS[scenario_id]
    query = message.casefold()
    topic_words = {
        ("support", "store hours"): ("hour", "open", "close", "closed", "sunday", "monday", "tuesday",
                                     "wednesday", "thursday", "friday", "saturday"),
        ("support", "returns"): ("return", "refund", "exchange"),
        ("support", "shipping"): ("ship", "delivery", "arrive", "order"),
        ("sales", "class times"): ("class time", "schedule", "weekday", "saturday", "when"),
        ("sales", "intro offer"): ("price", "cost", "offer", "rate", "much", "free"),
        ("sales", "getting started"): ("beginner", "start", "new client", "first class"),
        ("scheduler", "hours"): ("hour", "open", "close", "closed", "sunday", "monday", "tuesday",
                                 "wednesday", "thursday", "friday", "saturday"),
        ("scheduler", "appointments"): ("book", "appointment", "availability", "schedule"),
        ("scheduler", "booking"): ("book", "appointment", "availability", "schedule"),
        ("tutor", "subjects"): ("fraction", "algebra", "subject", "grade", "tutor"),
        ("tutor", "rates"): ("price", "cost", "rate", "session", "much"),
        ("tutor", "sessions"): ("session", "schedule", "hour", "weekend", "assignment"),
        ("ops", "service area"): ("area", "cover", "serve", "location", "middleton", "madison"),
        ("ops", "visit fee"): ("price", "cost", "fee", "visit", "much"),
        ("ops", "scheduling"): ("schedule", "emergency", "tonight", "available", "visit"),
        ("researcher", "research projects"): ("project", "research", "long", "timeline", "week"),
        ("researcher", "project range"): ("price", "cost", "range", "quote", "much"),
        ("researcher", "first conversation"): ("call", "first", "start", "conversation", "free"),
    }
    for _, label, answer in scenario["knowledge"]:
        terms = topic_words.get((scenario_id, label.casefold()), ())
        if any(term in query for term in terms):
            return answer
    return (
        f"I'm the practice assistant for {scenario['business']}. I can help with "
        "the information shown on this demo site, or you can ask for a team member."
    )


def starter_from_scenario(scenario_id: str) -> tuple[dict, list[str]] | None:
    """A new owner's starting point copied from a demo: the job, personality, skills, and rules,
    but NOT the fictional business's info (that would make a real assistant state made-up facts).
    Returns (build, info_hints): the hints are the kinds of info the demo used, e.g. "Store hours"."""
    demo = scenario_build(scenario_id)
    if demo is None:
        return None
    hints = [label for _, label, _ in SCENARIOS[scenario_id]["knowledge"]]
    return {**demo, "name": "", "knowledge": []}, hints
