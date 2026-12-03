# Circuit11 AI

**Build your own AI assistant, like a Build-a-Bear workshop.** Choose its job, give it a
personality, pick its skills, teach it about your business, set the rules it always follows,
choose where it works, and try it out before you pay anything. Every assistant you build lives
on your own shelf, ready to customize, test, or turn on and off.

> Status: **self-serve beta.** Businesses sign up, build and test an assistant, put it on their
> website for free, upgrade per assistant through Stripe (test mode until live billing is enabled),
> and handle handoffs in the Team console. Calendar, SMS, payments, and inbox connections are not
> implemented; those show "Join the waitlist".

## Handoffs, review, and the Team console

- **Live chat keeps a server-side, encrypted transcript.** Customers see "AI assistant" in the header, a
  disclosure line, and a **Talk to a person** button.
- **Handoff triggers:** the customer asks for a person, a risk rule set to "hand off" matches (pricing,
  refunds, legal, medical, commitments, or custom words), the AI uses its `escalate_to_human` action, the AI
  is unsure twice in a row, or the AI provider/budget is unavailable. The customer is told what happens
  next using the workspace's business hours; no response time is ever invented.
- **Held replies:** risk rules can be set to "hold for approval". Live chat can't wait, so the draft is held
  for staff and the customer is handed off. "Leave a message" follow-ups get an AI-drafted email reply that
  is held (approve-first mode, the default) or sent automatically (auto mode, only if no rule matches).
- **Team console** (`/console`): inbox with filters, transcript + AI summary, reply as a person (emailed
  when the customer consented), resolve, approve/edit/reject held replies, good/bad ratings, corrections
  (an owner must accept them; they become rules or info with an audit entry), evals with an adversarial
  pack and regressions, go-live checklist, business hours, retention, notification emails, usage, audit
  log, export, erase-on-request, managed billing, and an operator console with private notes.
- Runbook: [docs/RUNBOOK.md](docs/RUNBOOK.md).

## Your account and shelf

- Sign up or log in with an email and password. You see assistants in workspaces where you are a member.
- Each account starts with a private workspace and a `client_owner` membership. Owners can add
  existing accounts as `client_reviewer`; set `DESKFLYAI_OPERATOR_EMAIL` to grant the platform
  operator role across workspaces. The **Team console** (`/console`) is the reviewer inbox and client portal.
- **My Shelf** is the home screen after login. Filter assistants by active status, customize,
  test drive, duplicate, delete, or turn them on and off.
- **Add new assistant** opens the workshop. Changes are saved to that assistant on your shelf
  automatically.
- **Operator authenticator.** The platform operator's powers (the all-workspaces console and the
  `operator` role inside any workspace, including the shelf's assistant, workspace and member routes)
  need a code from an authenticator app on top of the password. Until it's entered, the store treats the
  operator as an ordinary member (`shelf/access.py`), so a route can't forget the check.
  First visit to **Operator** walks through setup (password, secret key, first code, eight one-time
  recovery codes). Every new login starts locked; an unlock lasts 4 hours (`DESKFLYAI_MFA_WINDOW_S`).
  Codes can't be replayed, five wrong tries lock it for 15 minutes, and the secret is encrypted at rest.
  See the runbook for a lost phone. Set `DESKFLYAI_REQUIRE_OPERATOR_MFA=0` for local development only.
- **Vault agents (operator, while unlocked).** With the authenticator unlocked, **Vault agents** in the
  console lists every assistant in every workspace and lets the operator run it, rename or edit its
  setup (`PUT /api/operator/agents/{id}/config`), pause or resume it, rotate its website install key, or
  delete it. Every one of these routes starts with the same lock check as the rest of the operator
  console: a locked session gets 403 with "Enter your authenticator code to unlock operator tools." Each
  change writes a `vault.agent.*` audit row (who, what, when) in the assistant's workspace.
- **No payment prompts while the vault login is active.** `Store.billing_exempt(user_id)` is the one
  place that decides it, and it is true only for an operator whose current session entered an
  authenticator code inside the unlock window. It is used at the two places that charge or limit a person
  (`reserve_workspace_credit` for message credits, `reserve_test_drive` for the daily test allowance).
  An exempt run doesn't touch the balance. It writes a `credit_ledger` row with `delta = 0`,
  `exempt = 1` and `exempt_amount` = the credits a customer would have paid, plus a `billing.exempt_run`
  audit row. Spend ceilings (the daily AI budget) still apply to everyone, and so does a customer's own
  traffic through a published widget: that never carries a session, so it is never exempt.
  It reverts at once on logout, an expired session or unlock window, or a new login (a new login clears
  every earlier unlock for that user). It is never read from the request, and it is off entirely when
  `DESKFLYAI_REQUIRE_OPERATOR_MFA=0`.
- Passwords are stored as scrypt hashes. Session tokens are random, stored hashed in SQLite,
  and sent in an HttpOnly, SameSite=Lax cookie.
- Checkout uses the configured monthly price for the selected job and add-ons. The shelf's Go live
  flow uses a one-time email code before opening Stripe Checkout.
  Subscriptions become active only after a signed Stripe webhook confirms payment, and the price is
  fixed while checkout is pending or active.
- The signed-in workshop test drive gets 30 AI messages per day on free accounts and 200 on accounts
  with an active paid assistant. The count is server-side; practice replies remain available when
  the daily AI allowance or service budget is used up.
- Managed workspaces have atomic credit reservations, a ledger, and failure refunds. Existing
  self-serve accounts keep their current per-assistant monthly message limits until managed billing
  is introduced; workspace credit enforcement is applied only to operator-managed workspaces.
- Password reset by emailed link is available. Email confirmation is available when
  `DESKFLYAI_EMAIL_VERIFICATION=1` and Resend is configured (see below); with it off, nothing changes.
- This prototype is still not cleared as an account system for sensitive or production data.

### Email confirmation

When switched on, each new account is emailed a single-use link (valid 24 hours; only a hash is stored).
Signed-in users see a banner with a "send again" button (5 sends per hour). Confirmation is deliberately
light: it does **not** block trying the workshop, going live, or paying. It is required only where an
address could otherwise be used to put someone into a workspace they did not agree to: adding a member
by email, and an operator creating a managed workspace for an existing account. An address also counts
as confirmed once the person uses a password-reset link, a go-live code, or staff sign-in. Accounts
created before this feature existed are treated as confirmed when the database upgrades.

Switch it on with `DESKFLYAI_EMAIL_VERIFICATION=1` (set in `fly.toml`). It needs a working
`RESEND_API_KEY` and a verified sender domain; without them the switch silently does nothing.
Endpoints: `GET /api/auth/verify` (status), `POST /api/auth/verify` (token), `POST /api/auth/verify/resend`.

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
   DESKFLYAI_PUBLIC_URL=https://your-test-host.example
   RESEND_API_KEY=re_...
   DESKFLYAI_FROM_EMAIL=Circuit11 AI <verified@your-domain.example>
   DESKFLYAI_SECURE_COOKIES=1
   DESKFLYAI_ENABLE_LIVE_BILLING=0
   ```

5. In local development, forward Stripe test events to `http://127.0.0.1:8000/api/stripe/webhook`
   with Stripe CLI, use `http://127.0.0.1:8000` as the local public URL, and set
   `DESKFLYAI_SECURE_COOKIES=0`. Set secure cookies to `1` when using HTTPS.

The Go live button emails a random code that expires after 10 minutes. After verification,
Checkout starts the assistant's monthly subscription. Keep `DESKFLYAI_ENABLE_LIVE_BILLING=0`:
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
   Stripe **test-mode** keys and keep `DESKFLYAI_ENABLE_LIVE_BILLING=0`. Set
   `DESKFLYAI_PUBLIC_URL` to the HTTPS Fly hostname (or to a custom domain only after confirming
   its DNS and certificate are intended for this app). Configure Resend and an optional
   `ANTHROPIC_API_KEY` separately.
4. Deploy and verify `/health`, account signup/login, and the sample demos. Use Stripe test mode
   and confirm a webhook reaches `/api/stripe/webhook` before considering the billing flow tested.
5. Do not attach `ai.circuit11.com` until confirming it should serve Circuit11 AI rather than an
   existing site. DNS and certificate changes can affect whatever currently uses that domain.

The template runs one machine because SQLite and in-memory rate limits are not configured for
multi-instance operation. Review monitoring and real integration execution before production use.

## Backups

Everything (accounts, assistants, subscriptions) lives in one SQLite file on the Fly volume, so it's
protected two ways:

1. **Fly volume snapshots.** Fly snapshots the `/data` disk daily; `fly.toml` keeps 14 days
   (`snapshot_retention`). This covers losing the whole disk. List them with
   `fly volumes list`, then `fly volumes snapshots list <volume-id>`. To restore, create a new volume
   from a snapshot (`fly volumes create deskflyai_data --snapshot-id <id> --region <region>`) and
   attach it to the machine.
2. **Daily copies inside the app.** On Fly, the app writes `/data/backups/shelf-YYYY-MM-DD.db`
   a minute after starting and then once a day, keeping the newest 7. Use these after a bad update.
   To download one: `fly ssh sftp get /data/backups/shelf-YYYY-MM-DD.db`.
   To restore one: stop traffic, copy it over `/data/shelf.db` (`fly ssh console`), and restart.

Both live with Fly. For protection against losing the Fly account itself, download a copy now and
then and keep it somewhere else.

## Try the business demo websites

Start Circuit11 AI, then open `/demos`. The Demo Lab contains six fictional businesses matching the
workshop jobs: customer support, sales, appointments, tutoring, office help, and research. Each
site has its own sample business information and chat assistant. Suggested questions exercise the
same assistant prompt and response path as the workshop's Test drive.

The demo chat is available without signing in and is rate-limited per visitor. It uses the shared
daily AI budget when a model is configured; if AI is unavailable or the budget is used up, it gives
a small, clearly labeled practice reply based only on the fictional sample information. These
sample sites do not use customer data, make bookings, send messages, accept payments, or connect
external systems.

## Publishing to a customer's website or app

Website chat publishing is implemented for test use: it provides an owner-controlled snapshot,
allowed-domain checks, and a public chat API. It does not connect external email, calendar, SMS, or
payment services. The Demo Lab demonstrates the six business problems, but it does not connect
those third-party tools.

The current website-chat implementation includes a hosted assistant page, copy/paste widget,
public chat API, allowed-domain checks, per-assistant rate and spend limits, and owner-controlled
pause/unpublish. It remains a prototype and should be load-tested and reviewed before production.
App integrations such as calendar booking or sending email must be connected and permissioned
separately; the current skills describe capabilities but do not perform those actions.

## The setup helper and the test drive

- **Setup helper** ("Ask for help"): an AI expert that knows every part in the workshop. It
  asks about your business, explains the choices in plain words, and suggests a complete setup
  you can apply with one click. It can only suggest parts that really exist.
- **Test drive:** talk to your assistant the way a customer would, before you pay anything. It
  runs on the real AI using your setup. "Try asking" offers one-click sample questions, and the
  **parts in use** tiles light up whenever your assistant uses a piece of info, a skill, or a rule.
- Test-drive messages are counted per account and reset at midnight UTC. Failed AI calls don't
  consume an allowance. Provider model, token, cache, and cost metadata are logged without message
  text. The setup helper has its own usage kind and does not consume test-drive messages.
- Without `ANTHROPIC_API_KEY` (or once the daily budget is used up), the setup helper takes a
  break and the test drive switches to clearly labeled practice replies.

**Cost controls** (every visitor's message costs API money): a daily spend cap
(`DESKFLYAI_DAILY_BUDGET_USD`, default $3, fails closed), a per-account daily spend cap
(`DESKFLYAI_USER_DAILY_BUDGET_USD`), workspace spend reservations, per-assistant daily spend limits
for live chat, per-visitor rate limits, size limits on messages and builds, and a required
`x-deskflyai` header on API calls. `MODEL_CHEAP` routes greetings, classifications, and formatting;
`MODEL_PREMIUM` handles other tasks, including unknown task kinds; and `MODEL_EMBEDDING` is reserved
for embedding work. Model IDs must be supported by the configured Anthropic provider. Legacy
`DESKFLYAI_MODEL_LIVE`, `DESKFLYAI_MODEL_TEST`, and `DESKFLYAI_MODEL` settings remain fallbacks.
`MAX_STEPS` (default 8), `DESKFLYAI_TOKEN_BUDGET`, and
`DESKFLYAI_EXECUTION_TIMEOUT_SECONDS` bound each model invocation. Vector retrieval and embedding
calls are not implemented yet.

## Run it

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env                 # configure model settings and ANTHROPIC_API_KEY
python -m uvicorn web.main:app --reload    # then open http://127.0.0.1:8000
python -m pytest -q
```

## How it's built

```
shelf/catalog.py        the parts bin: bases, personalities, skills, knowledge types,
                        guardrails, integrations, example pricing; validate(), quote(), readiness()
shelf/tech.py           setup helper: parts sheet prompt, suggested setups, suggestion cleaning
shelf/demo.py           test drive: the assistant's prompt from the setup, parts-in-use signals
shelf/scenarios.py      fictional sample businesses and grounded practice replies
shelf/llm.py            Claude wrapper, daily spend cap, usage/cost reporting, fake model
shelf/execution.py      workspace spend/credit reservations, run limits, and content-free usage logging
shelf/migrations.py     versioned, reversible SQLite schema upgrades
web/main.py             FastAPI: workshop, billing, demo sites, and chat APIs
web/templates/          the workshop page
web/static/
  app.js                login, shelf, workshop state + rendering and autosave
  figure.js             draws the assistant as an SVG robot; newly added parts animate on
  icons.js              small line-icon set
  app.css               design tokens, light/dark, runway-light part cards, the mission card
  home.css              public homepage (navy hero, blueprint grid, mono labels)
  logo.svg              orbit-and-core mark, also the favicon
tests/                  catalog, pricing, validation, API
```

**Look and feel:** the visual brand is aerospace, matching Circuit11 (Wichita, the Air Capital).
Night-sky navy (`#0B1220`) with a blueprint grid, Air Capital sky blue (`#1F66E0`) for actions,
cool navy-slate neutrals, and runway-light amber (`#FBBF24`) used sparingly for small highlights.
Labels use a monospace "instrument panel" style (`// FLIGHT PLAN`). Each stylesheet declares the
same tokens at the top (`--bg`, `--ink`, `--accent`, `--signal`, `--sky`, `--grid`), so a palette
change is one block per file. The sample businesses in the Demo Lab keep their own looks on purpose.

**The robot shows the setup:** job → body color and chest-screen icon, personality → the
expression on its visor, skills → tool badges around it, info → the power pack on its back (with a
count), rules → the shield on its chest, connections → lights on its display stand. (In the code
these are `base`, `personality`, `skills`, `knowledge`, `guardrails`, and `integrations`.)

**Pricing lives in one place** (`shelf/catalog.py`). The page shows it live; `/api/quote`
recomputes it on the server, which is what checkout will trust.

**Privacy:** accounts, sessions, assistants, and billing metadata are stored in the local SQLite
database (`data/shelf.db`). Keep the database file private and back it up securely.

## Staff sign-in through circuit11.com

Staff (the operator) sign in on the circuit11.com dashboard with the emailed code and the rotating access key, then
click "Open Circuit11 AI". That hands this app a signed token (60 seconds, single use) at `/sso`, which starts an
operator session already unlocked for operator powers. No password and no authenticator app for staff.
Customers keep their normal email-and-password accounts.

Set these (Fly secrets) to turn it on:

| Variable | What |
| --- | --- |
| `DESKFLYAI_SSO_SECRET` | 32+ characters; the same value as this app's `secret` in devforgeict's `SSO_APPS` |
| `DESKFLYAI_OPERATOR_EMAIL` | the operator's email (already used for operator access) |
| `DESKFLYAI_STAFF_LOGIN_URL` | optional; defaults to `https://circuit11.com/dashboard` (`/staff` redirects there) |

On circuit11.com add to `SSO_APPS`: `"deskflyai": {"url": "https://ai.circuit11.com/sso", "secret": "<same secret>"}`.
Once the secret is set, the operator's password login is refused, so circuit11.com is the only way in as staff.
