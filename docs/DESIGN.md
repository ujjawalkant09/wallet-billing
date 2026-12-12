# Design notes

Backend for paid 1:1 consultations on an astrologer platform. The code uses the
brief's word *provider* for astrologers.

## State diagram

```mermaid
stateDiagram-v2
    [*] --> unassigned: user creates
    unassigned --> assigned: user assigns a provider
    assigned --> accepted_by_provider: provider accepts
    accepted_by_provider --> in_progress: user starts (balance ≥ 5 × rate)
    in_progress --> completed: user / provider ends
    in_progress --> completed: system ends (insufficient balance)
    unassigned --> cancelled: cancel
    assigned --> cancelled: cancel
    accepted_by_provider --> cancelled: cancel
```

The state machine is a single dict, `Session.ALLOWED_TRANSITIONS`. Any other move
raises `InvalidTransition`, returned as HTTP 400. I didn't use django-fsm because
it's archived, and a dict is easier to read and test.

## ER diagram

```mermaid
erDiagram
    USER ||--|| WALLET : has
    WALLET ||--o{ WALLET_TRANSACTION : ledger
    USER ||--o{ RECHARGE_TRANSACTION : initiates
    USER ||--o{ SESSION : "books (USER)"
    USER |o--o{ SESSION : "serves (PROVIDER)"

    USER { string role "USER | PROVIDER"
           decimal rate_per_minute "providers only" }
    WALLET { decimal balance "CHECK >= 0" }
    WALLET_TRANSACTION { string kind "CREDIT | DEBIT"
                         decimal amount
                         decimal balance_after }
    RECHARGE_TRANSACTION { uuid reference "unique"
                           string status "pending | success | failed" }
    SESSION { string status
              decimal rate_per_minute "copied at start"
              int billed_minutes
              decimal amount_billed
              int talk_seconds
              string ended_by
              string end_reason }
```

Database constraints back up the checks in code: `CHECK (balance >= 0)`, a
unique recharge `reference`, a partial unique index allowing one `in_progress`
session per user, and providers must have a positive rate.

## Key decisions

**Prepaid, per started minute.** Minute 1 is charged at `start`, and each later
minute is charged as soon as it begins. If a minute starts that the wallet can't
pay for, the system ends the session (`ended_by=system`,
`end_reason=insufficient_balance`), so the wallet never goes negative. Charging
at the end of each minute would let users talk on credit.

```
minutes_started = floor(elapsed_seconds / 60) + 1
due             = minutes_started - billed_minutes
affordable      = min(due, balance // rate)
```

A call that ends at 2:40 has started 3 minutes (₹150 at ₹50/min); one that ends
at 3:00 has started minute 4.

**No double billing.** The session stores `billed_minutes`, and billing only
charges `due`. A second call in the same minute computes 0. The session row is
locked (`select_for_update`) while billing, so concurrent calls are serialised.
If billing runs late, one call charges all missed minutes, or ends the session at
the last minute the wallet could pay for.

**Wallet safety.** Every balance change locks the wallet row inside a
transaction, `debit()` refuses to overdraw, and the database `CHECK` catches
anything else. Each change writes a ledger row with `balance_after`.

**Idempotent recharge.** The callback locks the recharge row. Only a `pending`
recharge can change status and credit the wallet. A repeated callback returns
`already_processed: true` and does nothing. A test sends 10 identical callbacks
in parallel on PostgreSQL; with the lock removed, it fails.

**Webhook signature.** The gateway signs `"<timestamp>.<raw body>"` with
HMAC-SHA256. The server rejects bad signatures and timestamps more than 5 minutes
old with a generic 403.

**Concurrency.** Locks are always taken session first, then wallet, to avoid
deadlocks. The partial unique index stops two in-progress sessions for one user
even if two `start` requests race.

**Fixed rate.** The provider's rate is copied onto the session at start, so a
price change doesn't affect a running session.

**Layering.** Views handle auth and roles. `services.py` holds the business
rules, one transaction per action, and raises domain exceptions that one DRF
handler turns into `400 {"error", "detail"}`. Other people's sessions return 404.

**Auto-start.** The brief requires a "user starts session" step, so the API keeps
`start`. The demo UI calls it automatically when the provider accepts.

## Optional extras

Outside the required scope, added so the flow works end to end:

- Celery beat runs billing every 10 s. Billing is idempotent, so frequent runs
  are safe. Each session is billed in its own transaction; an error on one is
  logged and retried on the next run.
- A WebSocket pushes billing events after commit and tells the client to hang up
  when the system ends a call. redis-py 8's default 5 s socket timeout raced
  channels-redis' 5 s blocking read, so the channel layer uses 15 s.
- Production settings: debug off by default, required secrets checked at
  startup, HTTPS settings, login rate limits per IP and per username, and all
  Django password validators.
- A small demo UI in `frontend/`, available only in debug mode.

## Trade-offs and next steps

- Billing may lag up to one tick (10 s) at a minute boundary.
- Next: refresh-token rotation and logout, verifying the paid amount from a real
  gateway, linking ledger rows to their session or recharge, alerting if billing
  stops, and a connection pool for PostgreSQL.
