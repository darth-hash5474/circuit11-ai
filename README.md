# Circuit11 Receptionist

A chat box for a small business's website that does one job: **answer visitors' questions from what the business told us,
and pass everything else to the owner as a message.** It is sold as an add-on and lives at
`https://tools.circuit11.com/receptionist`.

## How it works
- **Operator side** (you, signed in through the circuit11.com dashboard): add a business with its owner's email, paste in
  what visitors ask about (hours, services, prices, policies, how to book), and copy the one-line embed code.
- **Visitor side**: the widget opens a chat. Claude answers in a few friendly sentences using only that information, says
  it is an AI if asked, and never claims anything was booked, ordered or paid. When it can't help, or the visitor wants a
  person, a "leave a message" form appears; the message is emailed to the owner (and kept here either way).
- **Limits**: each visitor is rate-limited, each business has a daily message ceiling, and there is a daily ceiling on
  model calls overall. Conversations are deleted after 90 days.

There are no customer accounts, billing or dashboards of its own: you set businesses up, and billing happens on circuit11.com.

## Run it
```
pip install -r requirements.txt
ANTHROPIC_API_KEY=... python -c "from receptionist.app import main; main()"     # http://127.0.0.1:8080
pytest
```

## Settings (environment variables)
| Name | What it does |
|---|---|
| `ANTHROPIC_API_KEY`, `CLAUDE_MODEL` | The model that answers (default `claude-haiku-5-5`). |
| `RESEND_API_KEY`, `FROM_EMAIL` | Sends visitors' messages to the owner. The sending domain must be verified in Resend. |
| `SSO_SECRET`, `OPERATOR_EMAIL`, `LOGIN_URL` | Dashboard sign-in. `SSO_SECRET` must match the `receptionist` entry in devforgeict's `SSO_APPS`. |
| `BASE_PATH`, `PUBLIC_URL` | Where it is mounted (`/receptionist`) and the public address used in the embed code. |
| `ALLOWED_HOSTS` | Hosts the operator pages answer on. The public chat answers on any website. |
| `DAILY_MODEL_CALLS`, `DAILY_CHATS_PER_BUSINESS`, `MESSAGES_PER_VISITOR` | Spending and abuse limits. |

## Deploying
The Fly app is still named `deskflyai` (app names can't be renamed). `fly deploy -a deskflyai`. The SQLite database lives on
the `deskflyai_data` volume; keep it at one machine.
