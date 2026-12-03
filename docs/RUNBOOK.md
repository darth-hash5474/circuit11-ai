# Circuit11 AI runbook

Short, practical steps for running Circuit11 AI on Fly.io (app `deskflyai`, one machine, volume
`deskflyai_data` mounted at `/data`).

## Environment variables

Set secrets with `fly secrets set NAME=value -a deskflyaiapp` (this restarts the machine). Never commit them.

| Variable | Needed for | Notes |
|---|---|---|
| `ANTHROPIC_API_KEY` (Claude is the only provider; `AGENT_MODEL` optionally pins one model) | Real AI replies | Without it, practice replies are used and live chats are handed to a person. |
| `MODEL_PREMIUM`, `MODEL_CHEAP` | Model routing | Cheap: greetings, classification, formatting (handoff summaries, eval judging). Premium: everything else. Legacy `DESKFLYAI_MODEL*` are fallbacks. |
| `DESKFLYAI_DAILY_BUDGET_USD` | Whole-service AI ceiling | Fails closed. Default $3. |
| `DESKFLYAI_USER_DAILY_BUDGET_USD` | Per-account / workspace ceiling | Fails closed. |
| `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` | Billing | Test keys (`sk_test_`) work right away. Live keys also need `DESKFLYAI_ENABLE_LIVE_BILLING=1`. |
| `DESKFLYAI_PUBLIC_URL` | Stripe return URLs, email links, canonical URL, sitemap | e.g. `https://deskflyaiapp.fly.dev`. |
| `RESEND_API_KEY`, `DESKFLYAI_FROM_EMAIL` | All email (handoffs, codes, resets, receipts to customers) | Verify the sender domain in Resend. |
| `DESKFLYAI_DATA_KEY` | Encryption of conversations at rest | Strongly recommended. See "Rotating keys". |
| `DESKFLYAI_OPERATOR_EMAIL` | Platform operator role | That account gets operator access to every workspace. |
| `DESKFLYAI_MANAGED_*` | Optional managed service | `DESKFLYAI_MANAGED_ENABLED=0` (or an empty monthly price) disables managed checkout. |

Full list with defaults: `.env.example`.

## Stripe webhook events

Endpoint `https://<host>/api/stripe/webhook`, events: `checkout.session.completed`,
`checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed`,
`customer.subscription.created`, `customer.subscription.updated`, `customer.subscription.deleted`,
`invoice.paid`, `invoice.payment_failed`, `charge.refunded`. Each event id is processed once
(`stripe_events`), so Stripe retries and replays are harmless.

## Deploying

```bash
.venv/bin/python -m pytest -q                         # must pass
fly volumes snapshots create <volume-id> -a deskflyaiapp  # safety copy before schema changes
fly deploy -a deskflyaiapp --remote-only
curl -s https://deskflyaiapp.fly.dev/health              # {"ok": true}
```

## Migrations

Schema changes live in `shelf/migrations.py` as numbered versions and run automatically on startup,
each in its own transaction (a failure rolls that version back and the app won't start, so the
previous machine image keeps the data untouched). `rollback_latest()` reverses the newest version but
refuses once real data exists in the tables it would drop.

## Rolling back a bad release

1. `fly releases -a deskflyaiapp` and redeploy the previous image:
   `fly deploy -a deskflyaiapp --image <previous image ref>`.
2. Code rollbacks are safe across migrations 1-5: new columns and tables are ignored by older code.
3. If data itself is damaged, restore from a volume snapshot
   (`fly volumes snapshots list <volume-id>`, then create a volume from it) or from a daily copy in
   `/data/backups/` (stop traffic, copy over `/data/shelf.db`, restart).

## Rotating keys

- **Stripe / Resend / Anthropic:** create the new key in the provider, `fly secrets set`, confirm the
  site works, then revoke the old key.
- **`DESKFLYAI_DATA_KEY`:** set the new key as `DESKFLYAI_DATA_KEY` and move the old one to
  `DESKFLYAI_DATA_KEY_PREVIOUS` (both are tried for reading). Old rows stay readable. Drop the old key
  only after every conversation encrypted with it has passed its retention period.
- **First switch from the key file to an env key:** copy the file's contents
  (`fly ssh console -C "cat /data/.data_key"`) into `DESKFLYAI_DATA_KEY_PREVIOUS`, set a new
  `DESKFLYAI_DATA_KEY`, then delete `/data/.data_key`.
- **Leaked site key (pk_...):** the owner presses "New key" in Website settings; the old snippet stops.

## Operator authenticator (lost phone)

Operator powers need a code from an authenticator app on top of the password
(`DESKFLYAI_REQUIRE_OPERATOR_MFA=1`, the default). Each login must unlock again, and an unlock lasts
`DESKFLYAI_MFA_WINDOW_S` seconds (4 hours by default). Five wrong codes in a row lock the account for
15 minutes.

- **Lost phone, still have recovery codes:** log in, open Operator, and enter a recovery code instead of
  an app code. Each one works once. Eight are shown at setup.
- **Lost phone and recovery codes:** this needs access to the Fly volume on purpose, so a stolen password
  can't reset it. Run
  `fly ssh console -C "sqlite3 /data/shelf.db \"DELETE FROM mfa_secrets WHERE user_id = (SELECT id FROM users WHERE email = 'you@example.com')\""`
  (recovery codes go with it), then log in and set the authenticator up again. If `sqlite3` isn't in the
  image, use `python3 -c` with the `sqlite3` module instead.
- **Locked out because of a lost `DESKFLYAI_DATA_KEY`:** the stored secret can't be read. Recovery codes
  still work; otherwise use the step above.
- **Local development:** set `DESKFLYAI_REQUIRE_OPERATOR_MFA=0`. Never do this in production.

## Vault agents and exempt runs

While the operator's session is unlocked by the authenticator ("vault login active"), the console shows a
banner, **Vault agents** is available, and agent runs the operator starts aren't billed.

**Maintaining an agent.** Console → Operator → **Vault agents**: Run, Rename, Pause/Resume (the published
widget), Rotate key (the old embed code stops working at once), Delete (asks you to type DELETE). A paid
assistant's price stays locked and an assistant with an active subscription can't be deleted until the
subscription is canceled in billing. These are also API routes under `/api/operator/agents`.

**What "exempt" means.** The run isn't charged and isn't blocked by a zero balance or the daily test
allowance. It still uses the model, so the daily AI budget and the per-request logs apply as usual.

**Where to look afterwards** (the audit log is append-only):
- Exempt runs: `SELECT * FROM credit_ledger WHERE exempt = 1` (`exempt_amount` is the credits a customer
  would have paid; `delta` is 0). The matching `billing.exempt_run` and `billing.exempt_test_drive` rows are
  in `audit_log` with the operator as `actor_user_id`.
- Maintenance: `SELECT * FROM audit_log WHERE action LIKE 'vault.agent.%'` (edited, paused, resumed,
  key_rotated, deleted). The website key itself is never written to the log.
- Locks taken back by a new login: `mfa.relocked_by_new_login`.

**When it stops being free** (each of these takes effect on the very next check): the unlock window ends
(`DESKFLYAI_MFA_WINDOW_S`), you log out, the session expires, you log in again anywhere (the earlier
unlock is cleared too, so unlock again with a fresh code), or the operator role is removed. If runs start
being charged unexpectedly, you are locked: open **Operator** and enter a code.

**Troubleshooting.** `curl`ing the API with only a cookie never makes a run free by itself; a session must
have entered a code within the window. Setting `DESKFLYAI_REQUIRE_OPERATOR_MFA=0` (development only) turns
the exemption off, because nobody is unlocked by a code in that mode.

## Handling a data deletion request

1. Ask which business they talked to and the email or phone number they used.
2. In the Team console for that workspace: **Data → Erase a customer's data**, enter the contact.
   This deletes every conversation in that workspace with that contact, plus matching "leave a message"
   records. It is audit-logged (without the contact itself).
3. For a whole business: the owner uses **Data → Delete all conversations**, or deletes their account
   (subscriptions are canceled first).
4. Backups roll off within 7 days (in-app) and 14 days (Fly snapshots); tell the requester that.

## When the AI provider is down

Nothing to do in an emergency. Live chats automatically tell customers the team will follow up
(with the business's real hours), create an escalation in the inbox, and email reviewers. Test drives
switch to practice replies. You get an alert if the daily budget runs out. If the outage is long,
consider pausing busy assistants from their Website settings.

## Background jobs (run inside the app)

Every ~30 s: deliver queued email (retries 2/4/8/16/32 min, then marked failed). Hourly: delete
conversations past each workspace's retention, downgrade plans past their payment grace period.
Every 5 min: reminders for held replies past a workspace's reminder time, eval reruns for assistants
whose rules or info changed. `/api/operator/workspaces` shows pending and failed email counts.

## Logs

The app writes one JSON line per request (method, path without query string, status, ms). Request
bodies, message content, tokens and keys are never logged. `fly logs -a deskflyaiapp`.
