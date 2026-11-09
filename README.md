# AgentShelf

**Build-a-Bear for AI agents.** Pick a base, give it a personality, snap on skills, pack its
backpack with your business knowledge, give it a heart (guardrails), put it on the stand
(integrations), and box it up.

> Status: **workshop prototype.** Building, pricing, the Tech, and the Demo Booth work.
> Accounts and checkout come next. Prices shown are examples.

## The Tech and the Demo Booth

- **The Tech** ("Ask the Tech"): the workshop's AI expert, like the guitar tech who knows every
  pickup and string gauge. It asks about your business, explains parts, and writes up a
  **work order** you can snap onto your agent with one click. It can only suggest real parts.
- **The Demo Booth** ("Plug in & play"): try your agent before talking price. Your build runs
  on the real model; "riffs" are one-click sample customer questions, and the **pedalboard**
  lights up each part (knowledge, skills, guardrails) as it kicks in.
- Without `ANTHROPIC_API_KEY` (or once the daily budget is spent), the Tech takes a break and
  the booth uses simulated replies.

**Cost controls** (every visitor's message costs API money): a daily spend cap
(`AGENTSHELF_DAILY_BUDGET_USD`, default $3, fails closed), a per-visitor rate limit, size
limits on messages and builds, and a required `x-agentshelf` header on API calls.

## Run it

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env                 # add ANTHROPIC_API_KEY for the Tech + Demo Booth
python -m uvicorn web.main:app --reload    # then open http://127.0.0.1:8000
python -m pytest -q
```

## How it's built

```
shelf/catalog.py        the parts bin: bases, personalities, skills, knowledge types,
                        guardrails, integrations, example pricing; validate(), quote(), readiness()
shelf/tech.py           the Tech: parts sheet prompt, work orders, suggestion cleaning
shelf/demo.py           the Demo Booth agent: prompt from the build, pedal signals
shelf/llm.py            Claude wrapper, daily spend cap, fake model for tests
web/main.py             FastAPI: page, /api/catalog, /api/quote, /api/ai, /api/tech, /api/demo
web/templates/          the workshop page
web/static/
  app.js                state + rendering (one state object, re-rendered on every change)
  figure.js             draws the agent "minifig" as SVG; new parts get a snap-on animation
  icons.js              small line-icon set
  app.css               design tokens, light/dark, brick-style part cards, the box
tests/                  catalog, pricing, validation, API
```

**The figure is the build:** base → body color and chest emblem, personality → face,
skills → tool badges around it, knowledge → backpack, guardrails → heart-shield,
integrations → studs on the display stand.

**Pricing lives in one place** (`shelf/catalog.py`). The page shows it live; `/api/quote`
recomputes it on the server, which is what checkout will trust.

**Privacy:** the build is saved only in the visitor's browser (localStorage) for now.
