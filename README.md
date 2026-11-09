# AgentShelf

**Build-a-Bear for AI agents.** Pick a base, give it a personality, snap on skills, pack its
backpack with your business knowledge, give it a heart (guardrails), put it on the stand
(integrations), and box it up.

> Status: **workshop UI prototype.** Building, pricing, and a simulated test drive work.
> Real agents, accounts, and checkout come next. Prices shown are examples.

## Run it

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
uvicorn web.main:app --reload        # then open http://127.0.0.1:8000
python -m pytest -q
```

## How it's built

```
shelf/catalog.py        the parts bin: bases, personalities, skills, knowledge types,
                        guardrails, integrations, example pricing; validate(), quote(), readiness()
web/main.py             FastAPI: the page, GET /api/catalog, POST /api/quote, /health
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
