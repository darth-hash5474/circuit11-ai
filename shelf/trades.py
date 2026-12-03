"""The home-services receptionist: turn a short plain-language form into a ready-to-test assistant build."""

TRADES = ("Plumbing", "Heating and air", "Electrical", "Roofing", "Cleaning", "Landscaping", "Other home service")


def _clean(text: str) -> str:
    return " ".join((text or "").split())


def trade_build(*, business: str, trade: str, services: str, not_services: str, towns: str, hours: str,
                reply_time: str, emergency: str, pricing: str) -> dict:
    """A build for the single offer. Exactly three pieces of info, so it stays inside the plan's included three."""
    business, trade = _clean(business), _clean(trade)
    lines_services = [f"{business} is a {trade.lower()} company.", f"Services: {_clean(services)}."]
    if _clean(not_services):
        lines_services.append(f"We do not do: {_clean(not_services)}.")
    lines_services.append(f"Towns we serve: {_clean(towns)}.")
    hours_text = f"Office hours: {_clean(hours)}."
    if _clean(reply_time):
        hours_text += f" After hours, requests are answered: {_clean(reply_time)}."
    rules = []
    if _clean(emergency):
        rules.append(f"Emergency rule (give this exactly, first, when something sounds urgent or dangerous): {_clean(emergency)}")
    rules.append(f"Pricing: {_clean(pricing)}" if _clean(pricing) else
                 "Pricing: we do not quote prices in chat. The team follows up with an estimate.")
    return {
        "name": business[:40], "base": "support", "personality": "friendly",
        "skills": ["answer_questions", "job_requests"],
        "knowledge": [
            {"type": "faq", "label": "Services and towns", "text": " ".join(lines_services)[:4000]},
            {"type": "faq", "label": "Hours and reply time", "text": hours_text[:4000]},
            {"type": "policy", "label": "Emergencies and pricing", "text": " ".join(rules)[:4000]},
        ],
        "guardrails": ["privacy", "spend_cap", "on_topic", "handoff_when_unsure"],
        "integrations": [],
    }


SAMPLE = dict(
    business="Prairie Plumbing", trade="Plumbing",
    services="Leaks and burst pipes, clogged drains and drain cleaning, water heater repair and replacement, "
             "toilet and faucet repair and installation, sump pumps and garbage disposals.",
    not_services="Commercial or industrial work, septic systems and well pumps.",
    towns="Wichita, Derby, Haysville, Park City, Maize, Andover and Goddard.",
    hours="Monday to Friday, 7am to 5pm. Closed weekends and holidays.",
    reply_time="First thing the next business morning, usually by 8am.",
    emergency="For a gas smell, leave the house and call 911 first. For a burst pipe or flooding, shut off the main "
              "water valve if you can do it safely, then tell us your address and phone number and we will call you "
              "back as soon as the office opens.",
    pricing="Service calls start at $89, which covers the visit and the first 30 minutes. We give a written estimate "
            "before any work begins. We do not quote final prices in chat.",
)
