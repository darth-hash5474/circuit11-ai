# AgentShelf

**Build-a-Bear for AI agents.** Pick a base, give it a personality, snap on skills, pack its
backpack with your business knowledge, give it a heart (guardrails), put it on the stand
(integrations), and box it up.

> Status: **workshop and demo prototype.** People can sign up, build AI assistants, and try six
> fictional business websites with sample assistants. Per-assistant Stripe subscriptions and
> go-live email verification are wired for testing; publishing a customer's own assistant and
> connecting real business tools are not ready.

## Your account and shelf

- Sign up or log in with an email and password. Each account sees only its own assistants.
- **My Shelf** is the home screen after login. Filter assistants by active status, customize,
  test drive, duplicate, delete, or turn them on and off.
- **Add new assistant** opens the workshop. Changes are saved to that assistant on your shelf
  automatically.
- Passwords are stored as scrypt hashes. Session tokens are random, stored hashed in SQLite,
  and sent in an HttpOnly, SameSite=Lax cookie.
- Go-live uses an assistant-specific, one-time email code, followed by a monthly Stripe Checkout
  subscription. The subscription becomes active only after a signed Stripe webhook confirms
  payment. Subscription price is fixed while checkout is pending or active.
- Account email verification and password reset are not available yet. Do not use this prototype
  as an account system for sensitive or production data.

## Set up Stripe and go-live email (test mode)

1. Create a Stripe account and use its **test-mode** secret key and webhook signing secret.
2. In Stripe, enable the customer billing portal. Configure a webhook for
   `/api/stripe/webhook` with these events:
   `checkout.session.completed`, `checkout.session.async_payment_succeeded`,
   `checkout.session.async_payment_failed`, `customer.subscription.created`,
   `customer.subscription.updated`, `customer.subscription.deleted`, `invoice.paid`, and
   `invoice.payment_failed`.
3. Create a Resend account, verify a sender domain, and create an API key.
4. Put the credentials in the ignored `.env` file or deployment secrets, never in source control:

   ```text
   STRIPE_SECRET_KEY=sk_test_...
   STRIPE_WEBHOOK_SECRET=whsec_...
   AGENTSHELF_PUBLIC_URL=https://your-test-host.example
   RESEND_API_KEY=re_...
   AGENTSHELF_FROM_EMAIL=AgentShelf <verified@your-domain.example>
   AGENTSHELF_SECURE_COOKIES=1
   AGENTSHELF_ENABLE_LIVE_BILLING=0
   ```

5. In local development, forward Stripe test events to `http://127.0.0.1:8000/api/stripe/webhook`
   with Stripe CLI, use `http://127.0.0.1:8000` as the local public URL, and set
   `AGENTSHELF_SECURE_COOKIES=0`. Set secure cookies to `1` when using HTTPS.

The Go live button emails a random code that expires after 10 minutes. After verification,
Checkout starts the assistant's monthly subscription. Keep `AGENTSHELF_ENABLE_LIVE_BILLING=0`:
live charging is intentionally disabled until the actual assistant runtime, integrations,
deployment, legal terms, and support flow are ready. A successful test subscription does not
deploy or connect an assistant.

## Fly.io deployment template

The repository includes a single-machine Fly.io template (`Dockerfile`, `.dockerignore`, and
`fly.toml`). It stores both SQLite databases on a persistent Fly volume at `/data`, requires HTTPS,
and checks `/health`. The template deliberately keeps live Stripe billing disabled and contains no
provider credentials. It is a deployment starting point, not a production-readiness guarantee.

Before deploying:

1. Install and sign in to `flyctl`. Change the placeholder `app` name in `fly.toml` to a unique Fly
   app name, and choose a `primary_region`.
2. Create the Fly app and a persistent volume in that same region. The volume is required; without
   it, account and billing data can be lost when a machine is replaced.
3. Configure provider credentials as Fly secrets, not in this repository. For initial testing use
   Stripe **test-mode** keys and keep `AGENTSHELF_ENABLE_LIVE_BILLING=0`. Set
   `AGENTSHELF_PUBLIC_URL` to the HTTPS Fly hostname (or to a custom domain only after confirming
   its DNS and certificate are intended for this app). Configure Resend and an optional
   `ANTHROPIC_API_KEY` separately.
4. Deploy and verify `/health`, account signup/login, and the sample demos. Use Stripe test mode
   and confirm a webhook reaches `/api/stripe/webhook` before considering the billing flow tested.
5. Do not attach `cortexmods.com` until confirming it should serve AgentShelf rather than an
   existing site. DNS and certificate changes can affect whatever currently uses that domain.

The template runs one machine because SQLite and in-memory rate limits are not configured for
multi-instance operation. Review authentication recovery, privacy/terms, backups, monitoring,
customer-owned assistant publishing, and real integration execution before production use.

## Try the business demo websites

Start AgentShelf, then open `/demos`. The Demo Lab contains six fictional businesses matching the
workshop jobs: customer support, sales, appointments, tutoring, office help, and research. Each
site has its own sample business information and chat assistant. Suggested questions exercise the
same assistant prompt and response path as the workshop's Test drive.

The demo chat is available without signing in and is rate-limited per visitor. It uses the shared
daily AI budget when a model is configured; if AI is unavailable or the budget is used up, it gives
a small, clearly labeled practice reply based only on the fictional sample information. These
sample sites do not use customer data, make bookings, send messages, accept payments, or connect
external systems.

## Publishing to a customer's website or app

That workflow is **not implemented yet**. At present, Go live verifies an email and processes a
test subscription; it does not deploy the assistant. The Demo Lab demonstrates the six business
problems, but it does not publish an assistant built in a customer's account.

A practical website launch should provide a hosted assistant page and a copy/paste website chat
widget, with a public chat API, allowed-domain controls, per-assistant rate and spend limits, and
an owner-controlled pause/unpublish action. App integrations such as calendar booking or sending
email must be connected and permissioned separately; the current skills describe capabilities but
do not perform those actions. Do not promise production deployment or real-world actions until
those pieces are built and tested.

## The Tech and the Demo Booth

- **The Tech** ("Ask the Tech"): the workshop's AI expert. It knows every part on the shelf,
  asks about your business, explains parts in plain words, and writes up a
  **work order** you can snap onto your agent with one click. It can only suggest real parts.
- **The Demo Booth** ("Test drive"): try your agent before talking price. Your build runs
  on the real model; "Try asking" offers one-click sample customer questions, and the
  **parts in use** tiles light up each part (knowledge, skills, guardrails) as it's used.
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
shelf/demo.py           the Demo Booth agent: prompt from the build, parts-in-use signals
shelf/scenarios.py      fictional sample businesses and grounded practice replies
shelf/llm.py            Claude wrapper, daily spend cap, fake model for tests
web/main.py             FastAPI: workshop, billing, demo sites, and chat APIs
web/templates/          the workshop page
web/static/
  app.js                login, shelf, workshop state + rendering and autosave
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

**Privacy:** accounts, sessions, assistants, and billing metadata are stored in the local SQLite
database (`data/shelf.db`). Keep the database file private and back it up securely.
