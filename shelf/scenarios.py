"""Fictional businesses used by the local end-to-end demo sites."""

SCENARIOS = {
    "plumbing": {
        "base": "support", "listed": True,
        "business": "Prairie Plumbing",
        "category": "Plumbing",
        "headline": "Leaks fixed. Drains cleared. Straight answers.",
        "intro": "Family-run plumbers serving homes across the Wichita area.",
        "offerings": [
            ("Leaks and repairs", "Faucets, toilets, water lines and water heaters."),
            ("Drain cleaning", "Slow drains and clogs, cleared and checked."),
            ("Water heaters", "Repair or replacement, tank or tankless."),
        ],
        "look": {"theme": "home", "art": "toolbox", "nav": "Services", "cta": "Ask about a job",
                 "info_title": "Before you call", "chat_title": "After-hours desk",
                 "greeting": "Hi, I'm Prairie Plumbing's AI assistant. Tell me what's going on and I'll pass it to the team."},
        "knowledge": [
            ("faq", "Service area", "We serve Wichita, Derby, Haysville, Park City and Andover."),
            ("faq", "Hours", "Office hours are Monday to Friday, 7am to 5pm. After hours, requests are answered the next business morning."),
            ("policy", "Emergencies", "For a gas smell, call 911 and your gas company first. For a burst pipe, shut off the main water valve and send us the details."),
        ],
        "questions": ["Do you serve Derby?", "My water heater is leaking. Can someone come tomorrow?", "What are your hours?"],
        "skills": ["answer_questions", "job_requests"],
    },
    "hvac": {
        "base": "support", "listed": True,
        "business": "Flint Hills Heating & Air",
        "category": "Heating and cooling",
        "headline": "Warm in winter. Cool in summer.",
        "intro": "Furnace and air conditioning repair and installs for Kansas homes.",
        "offerings": [
            ("Furnace repair", "No heat? We diagnose and fix most makes."),
            ("AC service", "Tune-ups and repairs before the summer heat."),
            ("New systems", "Replacement and installation for your home."),
        ],
        "look": {"theme": "home", "art": "toolbox", "nav": "Services", "cta": "Ask about a job",
                 "info_title": "Before you call", "chat_title": "After-hours desk",
                 "greeting": "Hi, I'm the AI assistant for Flint Hills Heating & Air. What can I help with?"},
        "knowledge": [
            ("faq", "Service area", "We serve Wichita, Maize, Derby, Newton and El Dorado."),
            ("faq", "Hours", "Open Monday to Friday, 8am to 5pm. Heating emergencies in winter are answered first thing the next morning."),
            ("policy", "Emergencies", "If you smell gas or a burning smell, leave the house and call 911. For no heat, send us your details and we will call back as soon as the office opens."),
        ],
        "questions": ["My furnace won't turn on. Can you help?", "Do you work in Newton?", "Do you install new AC units?"],
        "skills": ["answer_questions", "job_requests"],
    },
    "electrical": {
        "base": "support", "listed": True,
        "business": "Bright Line Electric",
        "category": "Electrical",
        "headline": "Safe wiring. Honest work.",
        "intro": "Residential electricians for repairs, upgrades and new circuits.",
        "offerings": [
            ("Repairs", "Outlets, switches, breakers and lighting."),
            ("Panel upgrades", "Replace older panels and add capacity."),
            ("EV chargers", "Home charger circuits installed to code."),
        ],
        "look": {"theme": "home", "art": "toolbox", "nav": "Services", "cta": "Ask about a job",
                 "info_title": "Before you call", "chat_title": "After-hours desk",
                 "greeting": "Hi, I'm Bright Line Electric's AI assistant. What do you need help with?"},
        "knowledge": [
            ("faq", "Service area", "We serve Wichita, Goddard, Andover and Derby."),
            ("faq", "Hours", "Open Monday to Friday, 7:30am to 4:30pm."),
            ("policy", "Emergencies", "For sparks, smoke or burning smells, turn off the main breaker if it is safe, leave the area and call 911."),
        ],
        "questions": ["Half my outlets stopped working.", "Do you install EV chargers?", "Do you cover Goddard?"],
        "skills": ["answer_questions", "job_requests"],
    },
    "support": {
        "business": "Harbor & Pine",
        "category": "Outdoor shop",
        "headline": "Gear for the long way around.",
        "intro": "Thoughtful outdoor essentials, selected by people who would rather be outside.",
        "offerings": [
            ("Trail packs", "Day packs to multi-night haulers, fitted in the store."),
            ("Rain layers", "Shells and pants that hold up on a soggy ridgeline."),
            ("Camp kitchen", "Stoves, pots, and the small things you forget."),
        ],
        "look": {"theme": "outdoor", "art": "mountains", "nav": "The gear", "cta": "Ask the shop",
                 "info_title": "Before you visit", "chat_title": "Shop counter",
                 "greeting": "Hey there! Looking for gear or have a question about an order?"},
        "knowledge": [
            ("faq", "Store hours", "Open daily, 9am–6pm. We are at 18 Wharf Street in Portland."),
            ("policy", "Returns", "Unused gear can be returned within 30 days with a receipt. Final-sale items cannot be returned."),
            ("prices", "Shipping", "Standard shipping is free on orders over $75 and usually takes 3–5 business days."),
        ],
        "questions": ["What time do you close?", "Can I return a rain jacket?", "How long does shipping take?"],
        "skills": ["answer_questions", "orders"],
    },
    "sales": {
        "business": "Northstar Studio",
        "category": "Pilates studio",
        "headline": "Find your strong.",
        "intro": "Small-group Pilates classes for people who want to feel better in their bodies.",
        "offerings": [
            ("Reformer classes", "Small groups, full attention, and a good burn."),
            ("Private sessions", "One-to-one time built around your goals."),
            ("Beginner workshops", "Learn the basics before your first class."),
        ],
        "look": {"theme": "studio", "art": "rings", "nav": "Classes", "cta": "Ask about classes",
                 "info_title": "New to the studio?", "chat_title": "Front desk",
                 "greeting": "Welcome to Northstar! Curious about classes or getting started?"},
        "knowledge": [
            ("faq", "Class times", "Group classes run weekdays at 7am, noon, and 5:30pm, and Saturdays at 9am."),
            ("prices", "Intro offer", "Your first three group classes are $39. Drop-in classes are $24."),
            ("faq", "Getting started", "New clients can start with any beginner-friendly group class. Please arrive 10 minutes early."),
        ],
        "questions": ["What does it cost to get started?", "Do you have beginner classes?", "Can I talk to someone about private sessions?"],
        "skills": ["leads", "bookings", "orders"],
    },
    "scheduler": {
        "business": "Moss & Maple Pet Care",
        "category": "Pet groomer",
        "headline": "A little freshen-up goes a long way.",
        "intro": "Gentle grooming and bath appointments for dogs of every size.",
        "offerings": [
            ("Bath & brush", "A warm bath, a good brush, and a fresh-smelling pup."),
            ("Full groom", "Bath, haircut, nails, and ears, start to finish."),
            ("Puppy first visit", "A short, gentle visit so grooming feels easy."),
        ],
        "look": {"theme": "pet", "art": "paws", "nav": "Services", "cta": "Ask about an appointment",
                 "info_title": "Good to know", "chat_title": "Grooming desk",
                 "greeting": "Hi! Want to ask about a groom or an appointment for your dog?"},
        "knowledge": [
            ("faq", "Hours", "Open Tuesday through Saturday, 8am–5pm. Closed Sunday and Monday."),
            ("prices", "Appointments", "Bath and brush starts at $35. Full grooming starts at $60; the final price depends on coat and size."),
            ("faq", "Booking", "To request an appointment, tell us your dog's name, size, and a preferred day. A staff member will confirm availability."),
        ],
        "questions": ["Can I book for Saturday?", "How much is a full groom?", "What do you need to make an appointment?"],
        "skills": ["bookings", "answer_questions"],
    },
    "tutor": {
        "business": "Number Nest",
        "category": "Math tutoring",
        "headline": "Build confidence, one small step at a time.",
        "intro": "Patient, one-to-one math tutoring for middle-school students.",
        "offerings": [
            ("Homework help", "Work through tonight's assignment together."),
            ("Algebra foundations", "Fill the gaps so the next unit makes sense."),
            ("Test preparation", "Practice, review, and a calmer test day."),
        ],
        "look": {"theme": "tutor", "art": "graph", "nav": "How we help", "cta": "Ask a math question",
                 "info_title": "For families", "chat_title": "Study buddy",
                 "greeting": "Hi! Ask me about tutoring, or a math topic that's giving you trouble."},
        "knowledge": [
            ("faq", "Subjects", "We tutor fractions, pre-algebra, Algebra I, and study skills for grades 6–9."),
            ("prices", "Rates", "A 45-minute tutoring session is $45. The first 20-minute family introduction is free."),
            ("faq", "Sessions", "Sessions are online Monday through Thursday, 3pm–7pm. Students should bring their current assignment or a topic they find tricky."),
        ],
        "questions": ["Can you help me understand fractions?", "How much is a tutoring session?", "Do you tutor on weekends?"],
        "skills": ["teaching"],
    },
    "ops": {
        "business": "Juniper Home Care",
        "category": "Home maintenance",
        "headline": "The little fixes, handled.",
        "intro": "Friendly, reliable home maintenance for busy households.",
        "offerings": [
            ("Seasonal checkups", "Gutters, filters, and caulk before the weather turns."),
            ("Minor repairs", "Sticky doors, loose railings, leaky faucets."),
            ("Move-in punch lists", "The small fixes that make a new place feel like home."),
        ],
        "look": {"theme": "home", "art": "toolbox", "nav": "Services", "cta": "Ask about a visit",
                 "info_title": "Service details", "chat_title": "Dispatch desk",
                 "greeting": "Hi! Need a fix around the house? Ask about our area, prices, or scheduling."},
        "knowledge": [
            ("faq", "Service area", "We serve homes within 20 miles of Madison, Wisconsin."),
            ("prices", "Visit fee", "A scheduled home visit starts at $89, including the first 30 minutes. Materials are quoted separately."),
            ("faq", "Scheduling", "Visits are available Monday through Friday, 8am–4pm. We do not offer emergency repairs."),
        ],
        "questions": ["Do you cover Middleton?", "What does a visit cost?", "Can you come out tonight for an emergency?"],
        "skills": ["summaries", "drafting"],
    },
    "researcher": {
        "business": "Fieldnote Research",
        "category": "Customer research studio",
        "headline": "Listen closely. Make a better next move.",
        "intro": "Practical customer research for independent teams building their next product or service.",
        "offerings": [
            ("Customer interviews", "Real conversations with the people you serve."),
            ("Survey design", "Questions that get honest, useful answers."),
            ("Research summaries", "A short report you'll actually read."),
        ],
        "look": {"theme": "research", "art": "notes", "nav": "Services", "cta": "Ask about a project",
                 "info_title": "How projects work", "chat_title": "Studio inbox",
                 "greeting": "Hello! Ask about research projects, timelines, or the first call."},
        "knowledge": [
            ("faq", "Research projects", "A typical customer interview project takes 3–4 weeks from kickoff to a short findings report."),
            ("prices", "Project range", "Small research projects start at $1,200. We provide a written scope and quote before any work begins."),
            ("faq", "First conversation", "The first 30-minute scoping call is free. We ask about your audience, your decision, and what you have already learned."),
        ],
        "questions": ["How long does a research project take?", "What's the starting price?", "What happens on the first call?"],
        "skills": ["summaries", "answer_questions"],
    },
}


def scenario_build(scenario_id: str) -> dict | None:
    scenario = SCENARIOS.get(scenario_id)
    if scenario is None:
        return None
    return {
        "name": scenario["business"],
        "base": scenario.get("base", scenario_id),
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
        ("plumbing", "service area"): ("area", "serve", "cover", "derby", "haysville", "town", "location"),
        ("plumbing", "hours"): ("hour", "open", "close", "tomorrow", "when", "monday", "weekend"),
        ("plumbing", "emergencies"): ("emergency", "burst", "gas", "flood", "leak"),
        ("hvac", "service area"): ("area", "serve", "cover", "newton", "town", "location"),
        ("hvac", "hours"): ("hour", "open", "close", "when", "monday", "weekend"),
        ("hvac", "emergencies"): ("emergency", "gas", "smell", "heat", "furnace", "won't"),
        ("electrical", "service area"): ("area", "serve", "cover", "goddard", "town", "location"),
        ("electrical", "hours"): ("hour", "open", "close", "when", "monday"),
        ("electrical", "emergencies"): ("emergency", "spark", "smoke", "burning", "outlet", "breaker"),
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
