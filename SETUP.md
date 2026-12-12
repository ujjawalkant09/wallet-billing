# Setup

## Requirements

- Python 3.12+
- Docker (optional: PostgreSQL + Redis for the full stack and race tests)

## Quick start (SQLite)

```bash
git clone https://github.com/ujjawalkant09/wallet-billing.git && cd wallet-billing
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

export DJANGO_DEBUG=1
python manage.py migrate
python manage.py seed_demo
python manage.py runserver
```

Open http://localhost:8000/ for the demo UI, or http://localhost:8000/api/docs/
for Swagger.

Debug mode is off by default. With it off, the app won't start unless
`DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `RECHARGE_WEBHOOK_SECRET` and
`REDIS_URL` are set. Use `DJANGO_DEBUG=1` locally. Tests need nothing.

Without Celery nothing bills on a schedule. Run this while a call is live
(running it repeatedly is safe):

```bash
python manage.py bill_active_sessions
```

## Demo accounts

`seed_demo` creates these accounts (debug mode only), all with the password
`astro-demo-2468`:

| Username | Role | Rate |
|---|---|---|
| alice | USER, ₹500 wallet | |
| drbob | PROVIDER | ₹50/min |
| drmeera | PROVIDER | ₹20/min |

Log in as alice in one tab and drbob in another. Alice requests a consultation
and drbob accepts; the call starts and charges minute 1.

## Full stack (PostgreSQL, Redis, Celery)

```bash
docker compose up -d
export DJANGO_DEBUG=1
export DATABASE_URL=postgres://wallet:wallet@localhost:5432/wallet
export REDIS_URL=redis://localhost:6379/0
python manage.py migrate
python manage.py seed_demo

python manage.py runserver              # terminal 1
celery -A config worker -B -l info      # terminal 2, bills every 10 s
```

## Tests

```bash
python manage.py test
```

On SQLite, 76 pass and 5 are skipped: 4 race tests need PostgreSQL and 1 push
test needs Redis. To run all 81:

```bash
DATABASE_URL=postgres://wallet:wallet@localhost:5432/wallet \
REDIS_URL=redis://localhost:6379/1 python manage.py test
```

The six required scenarios are in
`consultations/tests/test_required_scenarios.py`.

Lint: `uvx ruff check . && uvx ruff format --check .`

## API walkthrough with curl

With the server running:

```bash
API=http://localhost:8000/api
json() { python3 -c "import sys, json; print(json.load(sys.stdin)$1)"; }

curl -s -XPOST $API/auth/register/ -H 'Content-Type: application/json' \
  -d '{"username":"ravi","password":"quiet-river-4821"}'
PID=$(curl -s -XPOST $API/auth/register/ -H 'Content-Type: application/json' \
  -d '{"username":"drtara","password":"quiet-river-4821","role":"PROVIDER","rate_per_minute":"50"}' | json '["id"]')

U=$(curl -s -XPOST $API/auth/token/ -H 'Content-Type: application/json' \
  -d '{"username":"ravi","password":"quiet-river-4821"}' | json '["access"]')
P=$(curl -s -XPOST $API/auth/token/ -H 'Content-Type: application/json' \
  -d '{"username":"drtara","password":"quiet-river-4821"}' | json '["access"]')

# Recharge, then send the signed gateway callback twice (credited once)
REF=$(curl -s -XPOST $API/wallet/recharges/ -H "Authorization: Bearer $U" \
  -H 'Content-Type: application/json' -d '{"amount":"500"}' | json '["reference"]')
python manage.py send_recharge_callback $REF --status success --times 2

SID=$(curl -s -XPOST $API/sessions/ -H "Authorization: Bearer $U" \
  -H 'Content-Type: application/json' -d '{"topic":"career"}' | json '["id"]')
curl -s -XPOST $API/sessions/$SID/assign/ -H "Authorization: Bearer $U" \
  -H 'Content-Type: application/json' -d "{\"provider_id\": $PID}"
curl -s -XPOST $API/sessions/$SID/accept/ -H "Authorization: Bearer $P"
curl -s -XPOST $API/sessions/$SID/start/  -H "Authorization: Bearer $U"   # charges minute 1
curl -s -XPOST $API/sessions/$SID/bill/   -H "Authorization: Bearer $U"   # same minute, no charge
curl -s -XPOST $API/sessions/$SID/end/    -H "Authorization: Bearer $U"
curl -s $API/wallet/transactions/ -H "Authorization: Bearer $U"
```

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `DJANGO_DEBUG` | `0` | `1` for local development |
| `DJANGO_SECRET_KEY` | required when debug is off | Django secret key |
| `DJANGO_ALLOWED_HOSTS` | required when debug is off | Comma-separated hosts |
| `RECHARGE_WEBHOOK_SECRET` | required when debug is off | HMAC key shared with the gateway |
| `REDIS_URL` | required when debug is off | Celery, channel layer, throttle cache |
| `DATABASE_URL` | SQLite | e.g. `postgres://user:pass@host:5432/db` |
| `BILLING_TICK_SECONDS` | `10` | Celery beat billing interval |
| `NUM_PROXIES` | `0` | Trusted reverse proxies, used to find the client IP |

## Production

Install `requirements.txt`, set the required variables, run `migrate`, serve
with `daphne config.asgi:application`, and run one `celery beat` plus any number
of workers. `python manage.py check --deploy` should report no issues.
