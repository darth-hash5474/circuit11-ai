# CortexMods: Pricing, Metering, and Growth Plan (revised)

> Revised from the original "Monetization, Metering, and Growth Upgrade" prompt so it matches the real
> codebase and stays on the right side of the law. Hand this whole file to the coding assistant.
> Changes from the original are summarized at the bottom ("What changed and why").

---

## 0. Role and ground rules

You are working in the CortexMods repository (`~/agentShelf`, GitHub `darth-hash5474/AgentShelf`,
deployed on Fly.io as app `agentshelf`). Small-business owners build an AI assistant in a 7-step
workshop (Job, Personality, Skills, Info, Rules, Connections, Review), test-drive it, and put it on
their website as a chat bubble or a hosted chat page.

### The real stack (don't assume anything else)

- **Server:** Python, FastAPI, Jinja templates. One file holds the routes: `web/main.py`.
- **Front end:** plain JavaScript and CSS with no build step (`web/static/`). The page's security
  rules allow only same-site scripts, with no inline scripts or styles.
- **Database:** SQLite, with no ORM. Tables are created in `shelf/accounts.py` and
  `shelf/publishing.py`. Columns added later are listed in `ADDED_COLUMNS` and added on startup.
  The app spending ledger is a separate `spend.db`.
- **Accounts:** email and password (scrypt), hashed session cookies, password reset by email, and
  account deletion. There are no "workspaces": a **user** owns their **assistants**.
- **Billing:** Stripe in test mode. The server creates checkout, a signed webhook updates
  `assistant_billing`, and a billing portal is available. Today each assistant is priced separately
  from its parts (`shelf/catalog.py`, `PRICING` and `quote()`).
- **AI:** Anthropic Python SDK in `shelf/llm.py`. The model comes from the `CORTEXMODS_MODEL`
  environment variable. Each reply is **one** structured call; there are no tools and no multi-step
  agent loop. There is a fail-closed global daily budget (`SpendLedger`) and a per-assistant daily
  spending limit.
- **Already built:** per-assistant monthly allowance (50 free, 2,000 paid) with atomic counting and
  refunds; a 30-day question log; "Leave a message" emails to the owner; alerts to the operator;
  running-low emails; daily backups; privacy and terms pages; rate limits; security headers; and the
  widget footer "AI assistant by CortexMods".
- **Email:** Resend. **Hosting:** one Fly machine with a volume (`agentshelf_data`).
- **Tests:** pytest with a fake AI (`FakeLLM`). Email and Stripe can be injected into `create_app`.
  Run them with `.venv/bin/python -m pytest -q`. The `tests/` folder never loads `.env`.

### Working rules

- Read the code before planning. Write a short findings note listing anything here that turns out
  to be wrong, then stop and wait for an OK before Stage 1.
- One stage per commit series. Stop for review after each stage. Ask before every push.
- Add tests with every change. Never delete or weaken existing tests.
- Ask before: adding a dependency (for example Pillow, Stripe Tax, or an SMS provider), any
  migration that drops or rewrites data, or anything that costs money.
- No secrets in code, logs, commits, or fixtures. Never log message content.
- No placeholder functions. If something can't be finished, say so in the stage report.
- Keep the plain-language tone: the people reading the screens aren't technical.
- **First, look at `git status`.** The working tree has uncommitted changes to job names and
  prices. Show them to the owner and get them committed or reverted before starting.

---

## 1. Honesty and legal constraints (these override everything below)

1. **Sell only what works today.** Every job, skill, connection, and plan description must match
   what the product does right now. Anything unfinished is labeled "Not available yet, join the
   waitlist", backed by a real waitlist.
2. **No fake urgency or scarcity.** No "only 3 slots left", countdown timers, or "rolling out this
   week" unless it's true.
3. **No dark patterns.** No hiding the free plan, pre-checked upsells, blurring someone's own
   work to pressure them, or making cancelling harder than signing up.
4. **Subscription law.** Before checkout, show the price, the billing period, that it renews
   automatically, and how to cancel. Require a clear action to agree (the checkout button itself
   counts when the terms are right next to it). After purchase, email a confirmation with the
   cancellation steps. Cancellation must work online (the Stripe billing portal does this).
   Give 30 days' notice before price changes. Annual plans need a reminder email before they renew.
   These follow state automatic-renewal laws such as California's, which apply even though the
   FTC's nationwide "click to cancel" rule was struck down in 2025.
5. **AI must always say it's AI.** The chat bubble always shows "AI assistant", and the assistant
   says so when asked (California and Utah have bot-disclosure laws). The removable "Powered by"
   branding is separate from this label, and the label can **never** be removed.
6. **No scraping or cold outreach.** CortexMods doesn't find or contact people. "Lead
   qualification" means asking questions of people who came to the business on their own.
7. **Text messages only with consent.** SMS is not built. If it's built later, it needs carrier
   registration (A2P 10DLC), the customer's written consent to receive texts, STOP and HELP
   handling, and limits on hours. Until then it's waitlist-only and is never sold.
8. **Search pages must be honest.** Structured data must match what's visible on the page. No
   invented reviews, ratings, or prices. No mass-produced near-duplicate pages.
9. **Privacy.** Owners' assistant setups and customers' chats are private. Nothing is public unless
   the owner opts in after seeing exactly what will be shown. Update `/privacy` whenever a new
   kind of data is collected.

### Fix these mismatches that exist today (Stage 1, before any selling)

- Job names are jargon and over-promise ("24/7 Automated Lead Triage Engine", "B2B Pipeline & Lead
  Qualification Assistant", "Knowledge Sync Hub"). Two jobs (`ops` and `researcher`) have the
  **same name**. Propose plain names and descriptions that match reality, for example "Customer
  Questions Helper", "New Customer Helper (asks a few qualifying questions)", "Booking Request
  Helper", "Study Helper", "Office Helper", and "Research Helper". Show them to the owner before
  applying.
- Skills that claim things the live assistant can't do: "Book appointments: finds an open time and
  books it" (it can only collect the request), "Send reminders" (nothing is sent), and "Write
  emails" (it drafts text in the chat only). Reword each one to say what actually happens.
- Rename the skill "Find good customers" to "Ask qualifying questions", so it doesn't suggest
  prospecting.
- Connections other than Website chat (Email, Calendar, Team chat, Text messages, Payments, Other
  apps) are not live. Mark them "Join the waitlist" and never charge for them.

---

## 2. Pricing: make a decent dollar, simply (owner decides the final numbers)

### Recommendation

Move from "a price per assistant built from its parts" to a few simple **account plans**. It's
easier to understand, easier to sell, and fits the Stripe setup better. The numbers below are a
starting point, not a decision.

| Plan | Price | Includes |
|---|---|---|
| Free | $0, no card | 1 live assistant, 50 customer messages a month, CortexMods branding |
| Starter | ~$39/mo | 1 live assistant, 1,000 messages, question log, leave-a-message emails |
| Pro | ~$99/mo | 3 live assistants, 4,000 messages, remove branding |
| Agency | ~$249/mo | 10 live assistants, 15,000 messages, remove branding, priority email support |
| Extra messages | $10 per 1,000 | One-time top-up for the current month, never automatic |

Annual billing can be two months free, but only once the annual reminder email exists.

**Done-for-you setup** ($150 to $300 one-time, sold through Prairie Web Studio) is probably the
biggest early income. Owners pay for someone else to set it up.

### Why these numbers work (from the price table in `shelf/llm.py`)

One live reply uses about 2,500 input and 150 output tokens:

| Model | No caching | With prompt caching |
|---|---|---|
| Opus 5.5 | ~$0.013 | ~$0.006 |
| Sonnet 5.5 | — | ~$0.003 |

So Starter's 1,000 messages cost about **$3 to $13** in AI. Stripe takes about $1.40 per payment,
and hosting costs a few dollars a month. That leaves a healthy margin.

The current $149 to $249 per assistant is legal, but it's priced like enterprise software for what
is a website FAQ and booking-request chat. Small businesses compare it to $30 to $100 a month tools
and will walk away.

**Owner's decision before Stage 2:** keep per-assistant pricing or switch to plans, and the final
numbers.

---

## 3. Stages

### Stage 1: Honest catalog and cost control (no billing changes)

1. Apply the approved job and skill renames and the honest Connections labels (Section 1).
2. **Waitlist:**
   - Table `waitlist_requests(id, email, user_id NULL, integration, created_at)`, unique on
     (email, integration).
   - In the Connections step, an unavailable connection opens a modal with exactly: "This connection
     isn't available yet. Leave your email and we'll let you know once when it launches." The email
     is prefilled for signed-in users.
   - The button "Continue with Website chat" simply continues. It does **not** jump to checkout.
   - When a connection launches, send one email with an unsubscribe link and a mailing address
     (CAN-SPAM), then mark those requests as notified.
   - Add this to `/privacy`.
3. **Model settings, no "router":**
   - Replace the single `CORTEXMODS_MODEL` with `CORTEXMODS_MODEL_LIVE` (real customers),
     `CORTEXMODS_MODEL_TEST` (owner test drive and setup helper), and keep the old variable as the
     fallback for both.
   - There's no embedding model, because nothing uses vector search. Don't add one until something
     does.
4. **Prompt caching:** mark the stable part of the system prompt (setup, rules, info) as cacheable,
   so repeat replies cost less. Check the API docs for the current syntax, and confirm with a test
   that cache read and write tokens are priced correctly in `call_cost`.
5. **Usage log, never content:**
   - Table `api_usage_logs(id, user_id, assistant_id, request_id, model, input_tokens, output_tokens, cache_read_tokens, cost_usd, kind, created_at)`,
     indexed on (user_id, created_at).
   - `kind` is one of: live_chat, test_drive, setup_helper, demo_site.
   - Write a row after every AI call. Add a test that message text never lands in this table.
6. **Limits on each call:** set `max_tokens` and a request timeout on every AI call (the SDK client
   already has a timeout). Add a test that a too-long reply or a timeout refunds the message.
   There's no agent loop yet, so there's no step limit. Add a step limit with the first real tool
   integration.
7. **Owner test-drive allowance:**
   - The test drive already requires login. Count AI test messages per **account** on the server.
     Suggested limit: 30 a day on the free plan, 200 on paid plans.
   - After the limit, test drives switch to the free practice replies with a note: "You've used
     today's AI test messages. Practice replies are on until tomorrow, or upgrade for more."
   - Don't blur their work or disable the workshop.
   - **Don't** say "choose a plan to put it live": the free plan can already go live. Tests: the
     count survives a cleared browser, and the limit is enforced by the server.
8. **Demo sites:** cap anonymous demo chats per IP (this already exists) and send them to
   `CORTEXMODS_MODEL_TEST`.

### Stage 2: Billing on account plans (only after the pricing decision)

1. **Plans live in config** (one list in `shelf/catalog.py` or a `plans` table). Use Stripe Products
   and Prices created in test mode, with Price ids in env vars. The UI reads prices from the server
   and never hardcodes them.
2. **Database:**
   - On `users`, add `plan` (free, starter, pro, agency; default free), `stripe_customer_id`, and
     `plan_status`.
   - Keep `assistant_billing` working until existing test subscriptions are moved over. Write the
     migration so it can be undone, and test it on a copy of the database first.
3. **Webhook idempotency:** add a `stripe_events(event_id UNIQUE, type, processed_at)` table, skip
   duplicates, and return 2xx quickly. Handle these events:
   - `checkout.session.completed`
   - `customer.subscription.created`, `customer.subscription.updated`, and `customer.subscription.deleted`
   - `invoice.paid`
   - `invoice.payment_failed`: start a 7-day grace period with an email, then drop to free. Don't
     delete anything.
   - `charge.refunded`
4. **Allowance:** messages per month come from the account's plan and are shared across that
   account's live assistants. Keep the existing atomic counting and refunds. When a plan has more
   live assistants than allowed after a downgrade, pause the extra ones and say so. Don't delete
   them.
5. **Top-ups:** one-time Checkout for "+1,000 messages this month", recorded in an append-only
   `credit_ledger(user_id, delta, reason, request_id, created_at)` with
   unique(request_id, reason). They're never bought automatically.
6. **Checkout page copy:** state the price, "renews monthly until you cancel", "cancel any time in
   Manage billing", and link the terms right by the button. Send a confirmation email with
   cancellation steps.
7. **Sales tax:** don't build it. Report to the owner that some states tax software subscriptions.
   Stripe Tax handles it for a fee, and an accountant should confirm.
8. **Tests:**
   - replayed webhooks don't double-grant
   - out-of-order events end in the right state
   - a failed payment leads to the grace period and then the free plan
   - a downgrade pauses extra assistants
   - top-ups are idempotent
9. **Live mode** stays off (`CORTEXMODS_ENABLE_LIVE_BILLING=0`) until the owner switches it.

### Stage 3: Branding and plan perks

1. The widget footer already exists. Add `rel="noopener noreferrer"`, and hide it when the
   account's plan includes "remove branding" (pass the flag in the public profile). The
   "AI assistant" label in the chat header **always** stays.
2. Tests: the footer shows on free, is hidden on Pro, and the AI label is present on every plan.

### Stage 4: A few honest public pages

1. **Pages and content:**
   - Server-rendered Jinja pages at `/solutions/<slug>`, driven by one content file (YAML or a
     Python list) with real, distinct content for each: the problem, how the assistant helps, an
     example conversation, what it **can't** do, and setup steps.
   - Proposed first set (owner approves): website chat for **salons and groomers**, **home service
     businesses**, **tutors and lesson studios**, and **local shops**.
   - Only website chat and the hosted chat page are real connections, so there are no
     `/integrations` pages until a second connection actually ships.
2. **Each page gets:**
   - a unique title and description, a canonical URL, and OpenGraph and Twitter tags
   - a "Build this assistant" button that links to the workshop with the matching job (reuse
     `/#/new/<scenario>`)
   - a `noindex` switch for unfinished pages
   - no time promises ("in 5 minutes") unless measured
3. **Structured data:** `Organization` on the home page, and `SoftwareApplication` with `offers` on
   a public pricing page, but only with the prices visibly shown there. None on solution pages
   beyond what's visible, and none on user-made pages.
4. **`/sitemap.xml`** lists the home, pricing, solutions, privacy, terms, and demo pages.
   **`/robots.txt`** allows those and disallows `/api/`, `/chat/`, and `/#`. The owner submits the
   sitemap in Google Search Console and Bing Webmaster Tools (a manual step). IndexNow is optional:
   one key file and one submit after deploy, no background job.
5. **Social images:** start with one static 1200x630 image per page, made once and committed. A
   dynamic image endpoint needs an image library: ask first.

### Stage 5 (later, after about 20 paying customers): Opt-in public showcases

Hold this stage until there are real customers who want it. User-made public pages on your domain
are a known search-spam risk when they're thin, and they're a privacy risk if done carelessly.

When it's built:

- Show only an owner-approved snapshot: name, job, a description the owner writes, and connection
  types. Never show rules, info, personality details, or chats.
- Flow: preview, consent, and publish. Pages start as `noindex` and pass a quality check
  (description length, no contact details or profanity, not a duplicate). Unpublishing makes the
  page return 404.
- "Use this setup" copies only the public snapshot.
- No structured data on these pages.

### Stage 6: Hardening and runbook

- Bot checks on signup if abuse appears. Ask before adding a CAPTCHA service.
- Owner dashboard numbers: messages this month, questions it couldn't answer, and leads received.
- A short admin query script for the operator: spend by day, by account, and by model, plus
  failures and webhook errors.
- `RUNBOOK.md`: env vars, deploy, restore from backup, rotate keys, and switch Stripe to live.

---

## 4. Business and legal checklist for the owner (not code)

- [ ] Form an LLC, get an EIN, and open a business bank account. Check whether Wichita or your
      county needs a business license.
- [ ] Ask an accountant about sales tax on software subscriptions and about income tax setup.
- [ ] Have a lawyer review `/terms` and `/privacy` before taking real money. Add a short
      acceptable-use section (customers' assistants must follow the law and Anthropic's usage
      policies).
- [ ] Offer business customers a simple data processing agreement when one asks. They control
      their customers' data, and CortexMods processes it for them.
- [ ] Confirm in Anthropic's current commercial terms how API inputs and outputs are used and
      retained, and match the privacy page to it.
- [ ] Search USPTO for "CortexMods" before spending money on branding.
- [ ] Keep the widget usable by keyboard and screen readers (ADA). Accessibility issues are a common
      complaint about chat widgets.
- [ ] Marketing emails (not account emails) need an unsubscribe link and a mailing address.

---

## 5. Report format after each stage

1. What changed, in plain language (files and behavior).
2. How to test it (exact commands or clicks).
3. What you weren't sure about or deliberately didn't do, and why.
4. Anything that conflicted with the codebase or with Section 1.

## 6. Definition of done

- Every job, skill, connection, plan, and page says only what the product does today.
- The free plan exists with no card. Paid plans are clear, renew honestly, and cancel online.
- Paid access changes only through verified Stripe webhooks, and replays are harmless.
- AI spending can't run away: per-account allowance, per-assistant daily limit, and a global
  budget, all failing closed.
- Owners' test drives are metered on the server, without blocking or blurring their work.
- Unavailable connections feed a real waitlist.
- A handful of genuinely useful public pages are indexable and in the sitemap.
- Tests pass. No secrets or customer messages in code, logs, or commits.

---

## What changed and why

| Original said | Revised to | Why |
|---|---|---|
| Next.js, Prisma, Supabase, Tailwind, workspaces | FastAPI, SQLite, plain JS, users | That's the real stack; inventing workspaces is a big rewrite for no customer benefit yet |
| Stage 0 discovery from scratch | Facts listed up front | Already known; saves a round trip |
| 5 free test messages, then blur and lock the screen | Daily AI test allowance per account, then practice replies | The free plan already goes live, so "choose a plan to go live" would be false. Blurring someone's own work is a pressure tactic. Test drives already need a login |
| Anonymous trial keyed by cookie and hashed IP | Per-account count | Owners are logged in; hashing IPs adds privacy obligations for nothing |
| Model router (cheap, premium, embedding) | Two model settings plus prompt caching | There's one call per reply and no vector search; caching saves more money than routing |
| Agent loop with MAX_STEPS | Token cap and timeout now; step limit with the first tool | There's no loop to limit yet |
| HTTP 402 "credits_exhausted" | Keep the friendly customer messages | Visitors on a business's site should never see billing jargon |
| "Text Messages" tier for sale | Waitlist only, plus SMS legal requirements | It isn't built, and texting has strict consent laws |
| Waitlist button "Continue to checkout" | "Continue with Website chat" (free) | Don't funnel a waitlist signup into a payment |
| Price per assistant from parts ($149 to $249/mo) | Simple account plans, owner to decide | Easier to buy; current prices are high for the market |
| `/integrations/*` pages | None until a second connection ships | Only website chat is real |
| JSON-LD SoftwareApplication on user agent pages | Only on the pricing page, matching visible prices | User pages aren't your product listing; mismatched structured data breaks Google's rules |
| Public showcases in Stage 5 | Wait until about 20 paying customers | Thin user-made pages are a search and privacy risk with little upside early |
| Dynamic OG image endpoint | Static images first | Avoids a new image dependency |
| IndexNow background job with retries | Optional one-time submit | Low value for a handful of pages |
| (missing) | Subscription-law checklist, AI-label rule, sales tax, LLC, lawyer review | Needed to make money legally |
