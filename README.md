# TicketHold

Event ticketing backend where **a seat can never be sold twice and a buyer is never charged twice**, even when hundreds of people click at the same moment.

Django + Django REST Framework, PostgreSQL, Redis, a background worker, and a small seat-map website.

![CI](https://github.com/AhmadElhawwary/tickethold/actions/workflows/ci.yml/badge.svg)

**Read the design first:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains every decision, the alternatives, and the measured results.

## Highlights

- **Concurrency-safe seat holds:** rows locked in a fixed order plus one conditional `UPDATE`. Without it, a test shows 24 of 30 buyers "winning" the same seat.
- **Idempotent payments:** an `Idempotency-Key` header and a unique index make double clicks and retries return the same booking.
- **Transactional outbox:** confirmation emails are written in the same transaction as the booking and delivered by workers using `FOR UPDATE SKIP LOCKED`, with backoff and a dead-letter state.
- **Database-enforced rules:** unique and check constraints refuse a double sale even if application code is wrong.
- **Operable:** JSON logs with request ids, Prometheus `/metrics` (including outbox delivery lag), `/healthz` and `/readyz`, Redis rate limiting.
- **Tested at three levels:** 31 unit and concurrency tests on real Postgres, a 600-buyer flash-sale load test, and end-to-end tests that drive the website.

| Flash sale: 600 buyers, 50 seats | Result |
|---|---|
| Seats sold twice | 0 |
| Double charges | 0 |
| Server errors | 0 |
| Hold latency p50 / p95 | 328 ms / 1.34 s |
| Pay latency p50 / p95 | 131 ms / 452 ms |

## Run it

### With Docker (easiest)

```bash
docker compose up --build
```

Open http://localhost:8000, pick seats, hold them and pay with the test card.
This starts Postgres, Redis, the web app, two workers, and a demo event.

### Without Docker

Needs Python 3.12+, PostgreSQL 14+ and (optionally) Redis.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
createdb tickethold                # or create it in pgAdmin
cp .env.example .env               # then set POSTGRES_* to match your database
python manage.py migrate
python manage.py seed_demo
python manage.py runserver         # terminal 1
python manage.py run_worker        # terminal 2
```

Settings come from environment variables or the `.env` file (see `.env.example`).

Test cards: `tok_visa` approves, `tok_decline` declines. Emails ending in `@bounce.test` fail delivery, to show retries and the dead-letter state.

## API

| Method | Path | What it does |
|---|---|---|
| GET | `/api/events` | List events |
| POST | `/api/events` | Create an event with sections (admin, `Authorization: Bearer <ADMIN_TOKEN>`) |
| GET | `/api/events/{id}/seats` | Seat map with live status |
| GET | `/api/events/{id}/stats` | Seats by status, items sold, revenue |
| POST | `/api/events/{id}/holds` | Hold seats `{"seat_ids": [..], "email": ".."}` → `201`, `409` with taken seats, `429` |
| GET | `/api/holds/{id}` | Hold status and expiry |
| DELETE | `/api/holds/{id}` | Release a hold |
| POST | `/api/holds/{id}/confirm` | Pay `{"payment_token": "tok_visa"}` with `Idempotency-Key` header → `201`, `402`, `409`, `422` |
| GET | `/api/bookings/{id}` | Booking and confirmation-email status |
| GET | `/healthz`, `/readyz`, `/metrics` | Operations |

Errors always have one shape: `{"error": {"code": "...", "message": "...", "details": {...}}}`.

## Tests

```bash
python manage.py test tests                      # 31 unit + concurrency tests (needs Postgres)
python scripts/load_test.py --buyers 600         # against a running server with HOLD_RATE_LIMIT raised
cd e2e && npm install && node ui_flow.mjs        # website end to end, no browser needed (server + worker running, HOLD_TTL_SECONDS=15)
pytest e2e/test_browser.py                       # same flow in real Chromium (after: python -m playwright install chromium)
```

CI (`.github/workflows/ci.yml`) runs all four on every push, against real Postgres and Redis service containers.

## Project layout

```
booking/services.py      business rules: holds, confirm, idempotency
booking/outbox.py        worker: outbox delivery, retries, hold expiry
booking/models.py        schema and database constraints
booking/api.py           HTTP layer (DRF), ops endpoints
booking/ratelimit.py     Redis fixed-window limiter
booking/metrics.py       Prometheus metrics from the database
booking/static, templates  seat-map website (vanilla JS)
tests/                   unit, API and concurrency tests
scripts/load_test.py     flash-sale load test with invariant checks
e2e/                     website end-to-end tests
docs/ARCHITECTURE.md     design, trade-offs, results
```
