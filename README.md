# Wallet-based per-minute session billing

Django + DRF backend for paid 1:1 consultations. I built it for an astrologer
platform: users top up a wallet, book an astrologer, and pay the astrologer's
per-minute rate while the call runs. The code uses the brief's term *provider*.

- Setup, tests and a curl walkthrough: [SETUP.md](SETUP.md)
- Diagrams and design decisions: [docs/DESIGN.md](docs/DESIGN.md)
- API docs (when running): http://localhost:8000/api/docs/

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
export DJANGO_DEBUG=1
python manage.py migrate
python manage.py seed_demo      # alice / drbob / drmeera, password astro-demo-2468
python manage.py runserver
python manage.py test
```

## Required scope

- **Wallet:** balance, ledger of credits and debits, never negative (checked in
  code and by a database `CHECK`).
- **Recharge:** mock recharge with a callback. A repeated callback is a no-op,
  so the wallet is credited once.
- **Session states:** `unassigned → assigned → accepted_by_provider →
  in_progress → completed`, plus cancel before start. Invalid transitions return
  400.
- **Billing:** each started minute is prepaid. Starting needs a balance of at
  least 5 × rate. Billing charges `minutes_started - billed_minutes` under a row
  lock, so calling it twice never charges a minute twice.
- **Insufficient balance:** if the next minute can't be paid, the session ends
  with `ended_by=system` and `end_reason=insufficient_balance`.
- **Roles:** USER and PROVIDER, JWT auth. Users only see their own sessions.

### Required test scenarios

All six are in `consultations/tests/test_required_scenarios.py`:

1. Can't start with less than 5 minutes of balance
2. Recharge → create → accept → start → bill 2 minutes → end
3. Session auto-ends when the balance runs out, never negative
4. Invalid transition returns 400
5. Duplicate recharge callback credits once
6. Duplicate billing charges once

The suite has 81 tests in total, including race tests that run 10 threads
against PostgreSQL.

## Optional extras

Not required by the brief; I added them to run the flow end to end:

- Celery beat billing every 10 s, plus a `bill_active_sessions` command
- WebSocket events for live sessions (Channels + Redis)
- HMAC-signed recharge webhook
- Rate limiting, JSON logs, OpenAPI schema (drf-spectacular)
- Production settings that refuse to start without secrets
- A small HTML/JS demo UI in `frontend/`, debug mode only

## API

| Method | Endpoint | Role |
|---|---|---|
| POST | `/api/auth/register/`, `/api/auth/token/`, `/api/auth/token/refresh/` | anyone |
| GET | `/api/auth/me/`, `/api/auth/providers/` | any |
| GET | `/api/wallet/`, `/api/wallet/transactions/` | any |
| GET, POST | `/api/wallet/recharges/` | USER |
| POST | `/api/wallet/recharges/callback/` | gateway (signed) |
| GET, POST | `/api/sessions/` | USER creates, both list |
| POST | `/api/sessions/{id}/assign/` | USER |
| POST | `/api/sessions/{id}/accept/` | PROVIDER |
| POST | `/api/sessions/{id}/start/` | USER |
| POST | `/api/sessions/{id}/bill/`, `/end/`, `/cancel/` | participants |

Business-rule errors return `400 {"error": "<code>", "detail": "<message>"}`.

## Project layout

```
config/          settings, URLs, ASGI, Celery
core/            error handler, permissions, events, logging, throttles
accounts/        users, roles, JWT, seed_demo
wallet/          wallet, ledger, recharges, webhook signing
consultations/   sessions, state machine, billing, Celery task, WebSocket
frontend/        demo UI
docs/            DESIGN.md
```

## AI usage

I used Claude (Anthropic) as a coding assistant. I made the design decisions:
prepaid per started minute, creating a session before assigning a provider, JWT,
SQLite with optional PostgreSQL, keeping the brief's 5 × rate rule, auto-starting
the call when the provider accepts, and the astrologer use case. I also chose to
add the scheduler, the signed webhook and a security review. The assistant
helped with researching approaches, writing code and tests, and drafting docs. I
reviewed and tested the result.
