# CortexMods: Monetization, Metering, and Growth Upgrade (single prompt, staged)

## 0. Role and ground rules

You are working inside the existing CortexMods repository (cortexmods.com): a self-serve
platform where non-technical small-business owners, agencies, and startups configure an AI
agent through a 7-step wizard (Job, Personality, Skills, Info, Rules, Connections, Review)
and deploy it as a website chat widget or text-message agent.

**Before writing any code:**
1. Explore the repo. Identify the framework, language, database/ORM, auth, billing, hosting,
   and where the wizard, chat preview, embeddable widget, and agent runtime live.
2. Write a short findings note (stack, relevant files, conflicts with the plan below).
3. Adapt every instruction below to the real stack. Where this prompt names a technology
   (Prisma, Supabase, Tailwind, Next.js), it is an assumption. Use what the repo actually uses.
4. Stop and show me the findings plus a staged plan. Wait for my OK before Stage 1.

**Working rules**
- Small, reviewable changes. One stage per pull request. Stop for my review after each stage.
- Add or update tests with every stage. Never delete or weaken existing tests.
- Ask before: adding a major dependency, running a destructive migration, or anything that
  costs money.
- No secrets in code, logs, commits, or fixtures. All keys come from environment variables.
- No placeholder functions or TODO stubs in shipped paths. If something can't be finished,
  say so in the stage report instead of faking it.
- Keep new public routes from colliding with authenticated dashboard or billing routes.
- Model names are never hardcoded. Read them from env/config (for example `MODEL_PREMIUM`,
  `MODEL_CHEAP`, `MODEL_EMBEDDING`) so they can be updated without a deploy.

## 1. Honesty and compliance constraints (these override any copy or flow below)

- **No false scarcity or fake urgency.** Do not claim a rollout, queue, "slots," or
  "this week" provisioning unless it is true. Unfinished integrations are labeled honestly:
  "Coming soon" or "Join the waitlist," with a real waitlist stored in the database.
- **Pricing and plan copy must match what the product does today.** Do not advertise a
  feature that isn't live. Flag any mismatch you find between pricing copy and shipped features.
- **No outbound contact scraping product.** Do not build or promote a feature that scrapes
  personal contact records from directories. If the current "Sales Helper" implies this,
  report it to me and rename it to what actually ships.
- **Structured data must match visible page content.** No invented ratings, reviews, or prices.
- **Public pages describe only what is real.** Preset descriptions reflect actual capabilities.
- **Privacy:** agent configurations may contain private business rules and info. Nothing about
  an agent is public unless its owner explicitly opts in after seeing exactly what will be shown.

## 2. Target architecture (build the pieces that do not exist yet)

### 2.1 Data model (adapt to the repo's ORM; write reversible migrations)
- `workspaces` (or the repo's equivalent): add `subscription_tier` (enum: free, web_chat,
  text_messages, plus any existing tiers), `message_credits_remaining` (integer, never negative),
  `credits_reset_at` (timestamp, nullable).
- `api_usage_logs`: `id`, `workspace_id`, `agent_id`, `request_id`, `model`, `input_tokens`,
  `output_tokens`, `cost_usd` (numeric), `kind` (chat, classify, embed, tool), `created_at`.
  Index on (`workspace_id`, `created_at`). Never store message content here.
- `credit_ledger`: append-only record of every credit change: `workspace_id`, `delta`,
  `reason` (execution, plan_grant, refund, manual), `request_id` (unique with reason, for
  idempotency), `created_at`. `message_credits_remaining` is derived from or reconciled with it.
- `trial_sessions`: server-side free test-drive counter: `id`, `session_token_hash`,
  `ip_hash`, `agent_config_hash`, `messages_used`, `created_at`, `expires_at`.
- `waitlist_requests`: `id`, `email`, `workspace_id` (nullable), `integration` (sms, calendar,
  payments, other), `created_at`. Unique on (`email`, `integration`).
- `agents`: add `is_public` (boolean, default false), `public_slug` (unique, nullable),
  `public_snapshot` (JSON, nullable: the owner-approved public fields), `public_reviewed_at`
  (nullable), `public_noindex` (boolean, default true until reviewed).
- `stripe_events`: `event_id` (unique), `type`, `processed_at`. Used for webhook idempotency.

### 2.2 Model routing service (server-side only)
One module, `route(task) -> model`, with a typed `TaskKind`:
- cheap model: greetings, intent classification, short formatting, simple routing decisions
- premium model: multi-step reasoning, tool use, long-form drafting, anything customer-facing
  that needs quality
- embedding model: a dedicated embedding model for vectorization (never a chat model)
Default unknown task kinds to premium. Log every call to `api_usage_logs` with token counts
returned by the provider and cost computed from a config price table. Include a unit test
for each routing decision and for cost computation.

### 2.3 Agent execution guard (middleware around every agent run)
Order of operations for each invocation:
1. Authenticate and resolve workspace and agent.
2. **Reserve** one credit atomically (single SQL statement, no read-then-write race). If
   none remain, stop and return exactly:
   `{ "status": "credits_exhausted", "action_required": "upgrade_tier" }` with HTTP 402.
3. Run the agent loop with limits: `MAX_STEPS` (configurable, default 8 autonomous
   iterations per invocation, overridable per agent type), a per-invocation token budget, and
   a wall-clock timeout. On hitting a limit, halt cleanly and return a structured
   `{ "status": "step_limit_reached" }` or `{ "status": "budget_reached" }` response with whatever
   partial result is safe. Never leave a half-applied tool action.
4. **Settle** the credit: charge on success. On failure, timeout, or limit hit before any useful
   output, refund the reserved credit via a ledger entry. Settlement is idempotent by `request_id`.
5. Write the `api_usage_logs` rows.
Also enforce a per-workspace daily spend ceiling and a global daily ceiling (env-configured).
If a ceiling is hit, fail closed with a clear message. Tests: concurrent runs cannot
overdraw credits, refunds happen on failure, duplicate `request_id` does not double charge,
the step limit halts and returns the structured response.

### 2.4 Free test drive (server-enforced)
- The 5 free messages are counted on the server in `trial_sessions`, keyed by a signed,
  httpOnly session cookie plus a hashed IP. Local storage may mirror the count for UI only,
  never as the source of truth.
- Free test-drive messages use the cheap model by default and are capped by a global daily
  trial budget. If the budget is exhausted, show a friendly "test drive is busy, try again later."
- On attempt 6, the server refuses with a structured response and the UI: disables the input,
  blurs the history pane, and shows this overlay copy:
  "Your assistant is configured and working. To put it live on your website or connect it to
  messaging channels, choose a plan."
  with a primary button that creates a server-side Stripe Checkout Session.
- Rate limit the trial endpoint per IP and per session. Add tests: count cannot be reset by
  clearing client storage, 6th message is refused server-side.

### 2.5 Billing (Stripe)
- Create Checkout Sessions only on the server, with `client_reference_id` set to the workspace.
- Map plans from config, not hardcoded in the UI: Website Chat and Text Messages tiers (keep
  the current prices unless I say otherwise; show them as read from config).
- **The webhook is the source of truth for access.** Verify the signature. On
  `checkout.session.completed`, `invoice.paid`, `customer.subscription.updated/deleted`, and
  `invoice.payment_failed`, update `subscription_tier` and grant credits. Record each event id
  in `stripe_events` and skip duplicates. Return 2xx quickly and do work idempotently.
- Handle cancellation, failed payment (grace period), and refunds. Add a customer billing
  portal link. Test with Stripe test-mode events and replayed events.

### 2.6 Wizard changes
- **Step 1 (Job):** update the catalog from a config array, not scattered literals. Rename the
  presets to clearer business names, for example "Lead Capture and Qualification" and
  "Internal Knowledge Assistant." Keep price display config-driven. For the sales preset, apply
  Section 1: do not promote contact scraping; offer what actually ships. Show me the proposed
  names and descriptions before applying them.
- **Step 6 (Connections):** replace "Coming Soon" with an honest "Join waitlist" badge in a
  distinct color. Clicking opens a modal that says exactly what is true: "This integration isn't
  available yet. Leave your email and we'll notify you when it launches," with an email field
  (prefilled for signed-in users) that writes to `waitlist_requests`. Include a secondary button
  "Continue with Website Chat" that proceeds to checkout for the live channel. Do not mention
  queues, slots, or provisioning timelines.
- Wire Website Chat and Text Messages to server-side Checkout per 2.5.

### 2.7 Embedded widget footer
Add a small "Powered by CortexMods" link at the bottom of the client-facing chat widget,
opening https://cortexmods.com in a new tab with `rel="noopener noreferrer"`. Use the repo's
existing styling system. Make it removable by a plan flag (`hide_branding`) for higher tiers.
Do not change the widget's behavior or interfere with the host page. Test that the link
renders and the flag removes it.

### 2.8 Public pages and SEO (quality over volume)
- Build `/solutions/[slug]` and `/integrations/[slug]` as server-rendered or statically
  generated pages driven by a typed content collection (file-based or CMS). Each page must have
  genuinely distinct, useful content: the problem, how the agent solves it, a concrete example
  conversation, limits and setup requirements. Start with **3 to 5 pages** where I confirm the
  integration actually works today. Propose the list and wait for my approval. Do not generate
  hundreds of near-identical pages.
- Each page: unique title and meta description, canonical URL, OpenGraph and Twitter tags,
  and a CTA "Build this assistant" that deep-links to wizard Step 1 with the matching preset.
  Do not promise "5 minutes" unless you measure it; use neutral copy.
- Page-level `noindex` support so unfinished pages stay out of search.

### 2.9 Opt-in public agent showcases
- `/agents/[slug]` renders only the owner-approved `public_snapshot`: agent name, job category,
  a short owner-written description, and the list of connection types. **Never** publish rules,
  info, knowledge-base content, personality prompts, or customer data.
- Flow: owner clicks "Make public," sees a preview of exactly what will be shown, edits the
  description, confirms. Pages default to `noindex` until a manual or automated quality check
  sets `public_noindex=false` (minimum description length, no profanity or contact data,
  not a duplicate of another public page). Owners can unpublish at any time and the page returns 404.
- "Clone this agent" copies only the public snapshot (job, personality preset, skills, connection
  types) into the new user's wizard. It never copies private fields.
- JSON-LD `SoftwareApplication` only on indexable pages, with `name` and `description` from the
  snapshot. Include `offers` with a price only when the page visibly shows that same price. No
  ratings or reviews.

### 2.10 Sitemap, robots, indexing, social images
- `/sitemap.xml`: dynamically lists `/solutions/*`, `/integrations/*`, and `/agents/*` where
  `is_public` is true AND `public_noindex` is false. Cache sensibly. Split if over 50,000 URLs.
- `/robots.txt`: allow public routes, disallow dashboard, billing, API, and auth routes, and
  include `Sitemap: https://cortexmods.com/sitemap.xml`.
- Indexing notifications: submit new or changed URLs to **IndexNow** (supported by Bing and
  Yandex) from a background job with retries and rate limits. Do **not** use Google's Indexing
  API for these pages: it is officially limited to job-posting and livestream content. Google
  discovers pages through the sitemap. Submit the sitemap in Search Console (note this as a
  manual step for me).
- `/api/og`: generate OpenGraph images (1200x630) from a template with the CortexMods mark, the
  agent or page name, and a generic illustration. Escape and length-limit all text, cache
  results, and reject unknown slugs. Use "Ready to clone" only on opt-in public agent pages.

## 3. Execution plan (one stage per PR; stop for review after each)

**Stage 0: Discovery.** Findings note, adapted plan, list of conflicts with Section 1. No code.

**Stage 1: Data and metering foundation.** 2.1 migrations (reversible), 2.2 routing service,
2.3 execution guard with credit reservation, refunds, step and budget limits, spend ceilings.
Tests for races, idempotency, and limits. No UI changes yet.

**Stage 2: Billing.** 2.5 Checkout, webhooks, idempotency, failed-payment handling, billing
portal. Test with Stripe test mode. Nothing charges real money until I say so.

**Stage 3: Test drive and wizard.** 2.4 server-enforced trial and overlay, 2.6 Step 1 and
Step 6 changes with the real waitlist, Checkout wiring.

**Stage 4: Public growth surface.** 2.7 footer, 2.8 three to five approved landing pages,
2.10 sitemap, robots, IndexNow, OG images.

**Stage 5: Opt-in showcases.** 2.9 public agent pages with preview, consent, unpublish, quality
gate, and safe clone.

**Stage 6: Hardening.** Rate limits on public and trial endpoints, abuse and bot checks on
signup and trial, security headers, logging that never records message content or keys,
dashboards or queries for credits, spend, failures, and webhook errors, and a short runbook
(env vars, migrations, rollback, how to rotate keys).

## 4. Report format after each stage
1. What changed (files and behavior), in plain language.
2. How to test it (exact commands or clicks).
3. What you were unsure about or deliberately did not do, and why.
4. Anything in this prompt that conflicted with the real codebase or with Section 1.

## 5. Definition of done
- A visitor gets exactly 5 free messages, enforced on the server, then is asked to choose a plan.
- A paid workspace's access is controlled only by verified Stripe webhooks, and replays are harmless.
- Agent runs cannot overdraw credits, runaway loops halt with a structured response, and spend
  ceilings fail closed.
- Unavailable integrations are honestly labeled and feed a real waitlist.
- Public pages are few, genuinely useful, indexable, and in the sitemap. Opt-in agent pages
  expose only what owners approved.
- Every claim on a public or checkout page is true of the product today.
- Tests pass, and no secrets or customer content appear in the repo or logs.