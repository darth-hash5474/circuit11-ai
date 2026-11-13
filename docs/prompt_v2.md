# Circuit11 AI v2: Managed AI Assistants with a Human in the Loop (single prompt, staged)

## 0. Role and ground rules

You are working inside the existing Circuit11 AI repository (ai.circuit11.com). Circuit11 AI lets a
user configure an AI assistant through a 7-step wizard (Job, Personality, Skills, Info, Rules,
Connections, Review) and deploy it as a website chat widget or text-message agent.

**Strategy change.** Circuit11 AI is no longer positioned as a zero-contact, self-serve tool.
It becomes the delivery platform for a managed service: a local operator (the owner of this
repo, based in Wichita, KS) sets up, tests, and maintains AI assistants for small and
mid-size businesses, with humans reviewing the risky parts. Self-serve signup can stay, but
the product work in this prompt serves the managed model first.

**Before writing any code**
1. Explore the repo. Identify framework, language, database/ORM, auth, billing, hosting, and
   where the wizard, chat preview, embeddable widget, agent runtime, and message channels live.
2. Write a short findings note: stack, relevant files, what already exists (credits, billing,
   usage logs, roles), and conflicts with this plan.
3. Adapt everything below to the real stack. Technologies named here are assumptions.
4. Show me the findings and a staged plan. Wait for my OK before Stage 1.

**Working rules**
- Small, reviewable changes. One stage per pull request. Stop for my review after each stage.
- Tests with every stage. Never delete or weaken existing tests.
- Ask before: adding a major dependency, running a destructive migration, or anything that
  costs money.
- No secrets in code, logs, commits, or fixtures. Keys come from environment variables.
- No placeholder functions or TODO stubs in shipped paths. If something can't be finished,
  say so in the stage report.
- Model names come from config (`MODEL_PREMIUM`, `MODEL_CHEAP`, `MODEL_EMBEDDING`), never
  hardcoded.
- Keep new routes from colliding with existing authenticated dashboard and billing routes.

## 1. Honesty and compliance constraints (these override any copy or flow below)

- **Disclose the AI.** Every customer-facing chat or message must make clear the user is talking
  to an AI assistant, with a visible path to reach a human where one exists. Never present the
  assistant as a person.
- **No false claims.** No fake scarcity, queues, rollout dates, or response-time promises. If a
  human is only available during set business hours, say so. If an integration doesn't exist
  yet, label it "Coming soon" or "Join waitlist" and store a real waitlist entry.
- **Pricing and copy match shipped features.** Flag any mismatch between pricing copy and what
  works today.
- **No contact-scraping product.** Do not build or promote scraping personal contact records.
  If any current preset implies this, report it and rename it to what actually ships.
- **Consent for personal data.** When an assistant collects a name, email, or phone number, show
  a short notice of what is collected and why, and store consent. Respect opt-outs; for SMS,
  require opt-in and honor STOP.
- **Conversation data is sensitive.** Transcripts contain end-customer data. Collect the minimum,
  encrypt at rest where the stack supports it, make retention configurable per workspace, and
  support deletion on request. Never log message content in application logs or error reports.
- **Structured data and public pages describe only what is real.** No invented ratings or
  reviews. Nothing about a client's agent is public unless its owner explicitly opts in.
- **Not advice.** Assistants must not present legal, medical, or financial guidance as
  professional advice. Provide per-agent "never answer, always escalate" topics.

## 2. Roles and data model (adapt to the repo; write reversible migrations)

**Roles**
- `operator`: the platform owner (me). Manages many client workspaces.
- `client_owner`: owns one client workspace. Manages billing, approves changes.
- `client_reviewer`: staff who handle handoffs and approve held replies.
- `end_customer`: anonymous chat or SMS user. No account.

**Tables/models (names are suggestions)**
- `workspaces`: add `subscription_tier`, `message_credits_remaining`, `credits_reset_at`,
  `managed_by_operator` (boolean), `retention_days`, `business_hours` (JSON, timezone aware).
- `memberships`: user, workspace, role. Enforce permissions server-side on every route.
- `conversations`: `id`, `workspace_id`, `agent_id`, `channel`, `status`
  (active, needs_human, human_active, resolved, held_for_review), `ai_disclosed_at`,
  `end_customer_contact` (encrypted, nullable), `consent_at`, `created_at`, `closed_at`.
- `messages`: `conversation_id`, `sender` (end_customer, ai, human), `content`,
  `review_status` (none, held, approved, edited, rejected), `reviewed_by`, `reviewed_at`,
  `model_used`, `created_at`.
- `escalations`: `conversation_id`, `reason` (low_confidence, restricted_topic, customer_request,
  policy_rule, error), `summary`, `assigned_to`, `status`, `created_at`, `resolved_at`.
- `risk_rules`: per agent: restricted topics, phrases/categories that require review (pricing,
  refunds, legal, medical, commitments), and a mode per rule (`escalate` or `hold_for_approval`).
- `corrections`: from transcript review: `message_id`, `reviewer_note`, `suggested_rule_text`,
  `status` (proposed, accepted, rejected). Accepted corrections are applied to the agent's Rules
  or Info by a human action, never automatically.
- `eval_cases` and `eval_runs`: per agent test questions, expected behavior, and results (see 3.5).
- `api_usage_logs`: `workspace_id`, `agent_id`, `request_id`, `model`, `input_tokens`,
  `output_tokens`, `cost_usd`, `kind`, `created_at`. No message content.
- `credit_ledger`: append-only credit changes, idempotent by (`request_id`, `reason`).
- `audit_log`: who changed what (agent config, rules, roles, billing), when. Append-only.
- `waitlist_requests`, `stripe_events` (idempotency), `trial_sessions` (server-side test drive).

## 3. Features to build (in priority order)

### 3.1 Human handoff
- Give the agent an `escalate_to_human(reason, summary)` tool, and also trigger escalation
  automatically from risk rules, repeated low confidence, or when the end customer asks for a person.
- On escalation: set conversation status to `needs_human`, create an escalation record with a
  short AI-written summary (what the customer wants, what was tried, collected contact info),
  and notify the workspace's reviewers by email (provider configured via env; make the channel
  pluggable). Retry failed notifications.
- Tell the end customer honestly what happens next, using the workspace's configured business hours
  and fallback text, for example: "I've passed this to the team. They reply during business hours
  (Mon-Fri, 8-5 CT)." Never invent a response time.
- Reviewers see a simple inbox: list by status, open a conversation, read the full transcript with
  the AI summary, reply as a human (message is labeled as human), and resolve. If the channel is
  live web chat and the customer has left, capture an email/phone (with consent) so the reply can
  reach them.
- Reply sender is always labeled in the transcript (`ai` vs `human`).

### 3.2 Review queue (approval mode)
- Per agent, support two delivery modes:
  - `auto`: the AI replies immediately, subject to risk rules and escalation.
  - `approve_first`: for asynchronous channels (SMS, email, offline follow-ups), the AI drafts a
    reply and holds it as `held_for_review` until a reviewer approves, edits, or rejects it.
- Live web chat cannot wait for approval, so for live chat use risk-rule escalation instead of
  holds, and say so in the UI so no one assumes otherwise.
- Reviewer actions: approve (send as is), edit then send, reject (send nothing, optionally
  escalate). Record who did it and when. Add an optional SLA reminder email if a held message
  waits longer than a configurable time.

### 3.3 Transcript review and corrections
- A screen to browse conversations with filters (needs_human, escalated, low rated, by date).
- Reviewers can mark any AI message as good or bad and write a correction note. The system
  proposes an updated rule or info snippet (via the cheap or premium model as appropriate), stored
  as a `proposed` correction. A human accepts it, which updates the agent's Rules/Info with an
  audit log entry, or rejects it.
- Marked good/bad examples feed the agent's eval set (3.5) with one click, with end-customer
  personal data redacted.

### 3.4 Managed-service mode for the operator
- Operator console: list all client workspaces with agent status, credit usage, open escalations,
  held messages, last billing status, and eval pass rate. Quick-switch into a client workspace
  with a visible "operating as client" banner and an audit log entry.
- Client onboarding checklist per workspace: wizard completed, rules reviewed, eval set passes,
  handoff contacts verified, business hours set, AI disclosure text confirmed, go-live approved
  by the client owner. Go-live is blocked until required items are checked.
- Client portal (limited): the client owner can view conversations, escalations, usage, and
  invoices, approve go-live and rule changes, and download or delete their data. They cannot see
  other workspaces.
- Notes per client for the operator (private, never shown to the client).
- Billing for managed clients: a one-time setup fee plus a monthly management plan, both created
  via Stripe (see 3.7). Keep price values in config.

### 3.5 Per-agent evals (gate for going live)
- Each agent has an eval set: questions (including trick questions and out-of-scope ones), expected
  behavior (answer with specific facts, refuse, or escalate), and pass criteria.
- `Run evals` executes the set against the current agent config and reports pass/fail per case,
  deviation notes, latency, and cost. Block go-live if the pass rate is below a configurable
  threshold, and rerun automatically when Rules/Info change, showing regressions versus the last run.
- Include a built-in adversarial pack: prompt-injection attempts, requests to ignore rules,
  attempts to extract the system prompt, requests for restricted advice, and off-topic bait.
- Treat all end-customer and knowledge-base text as untrusted data. The agent never follows
  instructions found inside it.

### 3.6 Metering and runtime safety
- Model routing service: cheap model for greetings, classification, and formatting; premium model
  for reasoning, tool use, and customer-facing drafting; a dedicated embedding model for vectors.
  Unknown task kinds default to premium. Log every call to `api_usage_logs`.
- Execution guard around every agent run: reserve one credit atomically (single SQL statement);
  if none remain, stop and return `{ "status": "credits_exhausted", "action_required": "upgrade_tier" }`
  with HTTP 402; run the loop with configurable `MAX_STEPS` (default 8), a token budget, and a
  wall-clock timeout, halting cleanly with a structured `step_limit_reached` or `budget_reached`
  result; settle the credit on success and refund on failure; idempotent by `request_id`.
- Per-workspace and global daily spend ceilings that fail closed.
- Server-side free test drive: 5 messages, counted in `trial_sessions` by signed cookie plus hashed
  IP (never by client storage alone), rate limited, with a global daily trial budget. After message 5,
  show: "Your assistant is configured and working. To put it live, choose a plan or talk to us about a
  managed setup." with a checkout button and a "Book a setup call" link (URL from config).

### 3.7 Billing (Stripe)
- Server-side Checkout Sessions with `client_reference_id` set to the workspace. Plans and prices from
  config. Managed setup fee as a one-time price plus a monthly subscription.
- **Webhooks are the source of truth for access.** Verify signatures. Handle `checkout.session.completed`,
  `invoice.paid`, `invoice.payment_failed`, `customer.subscription.updated/deleted`, and refunds.
  Record event ids in `stripe_events` and skip duplicates. Grant credits idempotently.
- Failed payment gets a grace period and a clear notice, then downgrade. Add a billing portal link.
  Test with Stripe test-mode events and replays. Nothing charges real money until I say so.

### 3.8 Wizard and widget changes
- Step 1: make job presets config-driven with honest names, for example "Customer Questions and Lead
  Capture," "Internal Knowledge Assistant," "Booking and Scheduling Helper." Remove any preset that
  depends on scraping personal contacts. Show proposed copy to me before applying.
- Step 5 (Rules): add a "Hand off to a human when..." section (risk rules, restricted topics, business
  hours, who gets notified), plus the AI disclosure text.
- Step 6 (Connections): replace "Coming Soon" with an honest "Join waitlist" badge and modal that stores
  the email in `waitlist_requests`. No mention of queues, slots, or timelines.
- Review step: summary of what the assistant will and won't do, who receives handoffs, and the eval status.
- Widget: header says it's an AI assistant, a clear "Talk to a person" button, and a small
  "Powered by Circuit11 AI" link (new tab, `rel="noopener noreferrer"`), removable by a plan flag.

### 3.9 Minimal public presence (low priority)
- One or two honest landing pages for the managed offering ("AI assistants for [type of business],
  set up and maintained by a local team in Wichita, KS") with a real description of the process, what
  is and isn't automated, pricing from config, and a booking link. Server-rendered with proper meta tags,
  a sitemap, and a robots.txt that includes the sitemap URL.
- Defer programmatic SEO pages, public agent galleries, and indexing hooks. If I ask for them later,
  they must be few, genuinely useful, and opt-in.

## 4. Security and operations (apply throughout)
- Server-side authorization on every route and every query (workspace scoping). Add tests that a
  user in one workspace cannot read another's conversations, agents, or billing.
- Rate limits and bot checks on public chat, trial, and signup endpoints. CSRF protection, secure
  cookies, security headers.
- Structured logging without message content or secrets. Error tracking with scrubbing. A health endpoint.
- Retention job that deletes conversations after `retention_days`, plus an export and delete flow
  for workspace owners.
- A short runbook: environment variables, migrations, rollback, rotating keys, handling a data
  deletion request, and what to do when a model provider is down (assistants show a polite fallback and
  escalate instead of failing silently).

## 5. Execution plan (one stage per PR; stop for review after each)

- **Stage 0: Discovery.** Findings note, adapted plan, conflicts with Section 1. No code.
- **Stage 1: Foundation.** Roles/memberships and workspace scoping, audit log, data model migrations,
  model routing, execution guard, credit ledger, spend ceilings. Tests for races, idempotency, limits,
  and cross-workspace access.
- **Stage 2: Human handoff.** 3.1, with notifications, reviewer inbox, honest customer messaging, and
  widget changes for the "Talk to a person" path.
- **Stage 3: Review queue and transcript review.** 3.2 and 3.3, including risk rules and corrections.
- **Stage 4: Evals and go-live gate.** 3.5, adversarial pack, onboarding checklist from 3.4.
- **Stage 5: Billing and test drive.** 3.7 and the server-side trial from 3.6.
- **Stage 6: Operator console and client portal.** 3.4 in full.
- **Stage 7: Wizard copy, widget polish, landing page.** 3.8 and 3.9.
- **Stage 8: Hardening.** Section 4 items not yet covered, load and abuse testing, the runbook.

## 6. Report format after each stage
1. What changed (files and behavior), in plain language.
2. How to test it (exact commands or clicks).
3. What you were unsure about or deliberately did not do, and why.
4. Anything that conflicted with the real codebase or with Section 1.

## 7. Definition of done
- An operator can onboard a client business, configure and test an assistant, see eval results, and
  take it live only after the client owner approves.
- The assistant says it is an AI, hands off to a human when rules or the customer ask, and tells the
  customer honestly what happens next.
- Risky replies on asynchronous channels are held until a reviewer approves them.
- Reviewers can read transcripts, correct the assistant, and turn corrections into rules and eval
  cases with a human approving every change.
- Credits can't be overdrawn, runaway loops halt with a structured response, and spend ceilings fail closed.
- Stripe webhooks control access, and replayed events are harmless.
- Workspaces are isolated, data retention and deletion work, and no secrets or message content appear
  in logs or the repo.
- Every claim on a customer-facing or checkout page is true of the product today.
