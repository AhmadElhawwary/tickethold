# TicketHold architecture

TicketHold sells numbered seats for events. The hard part is not the CRUD.
It is keeping three promises when thousands of people click at the same time:

1. **A seat is never sold twice.**
2. **A buyer is never charged twice**, even if they double-click Pay or their phone retries after a timeout.
3. **Every confirmed booking gets its email**, even if the email provider is down for a while or a worker crashes.

Everything below exists to keep one of those promises.

## System diagram

```mermaid
flowchart LR
    B[Browser<br/>seat map + timer] -->|HTTPS JSON| W1
    subgraph App tier - stateless, scale out
      W1[gunicorn worker 1..N<br/>Django + DRF]
    end
    W1 -->|rate-limit counters| R[(Redis)]
    W1 -->|one transaction:<br/>seats, booking, outbox row| P[(PostgreSQL)]
    subgraph Background tier - scale out
      K1[run_worker #1]
      K2[run_worker #2]
    end
    K1 -->|SELECT ... FOR UPDATE SKIP LOCKED| P
    K2 -->|SELECT ... FOR UPDATE SKIP LOCKED| P
    K1 --> E[Email provider]
    K2 --> E
    M[Prometheus] -->|/metrics| W1
```

## Booking lifecycle

```mermaid
sequenceDiagram
    participant U as Buyer
    participant API as Django API
    participant DB as PostgreSQL
    participant PG as Payment gateway
    participant WK as Worker
    U->>API: POST /api/events/1/holds {seat_ids}
    API->>DB: BEGIN; lock seats ORDER BY id; conditional UPDATE; COMMIT
    API-->>U: 201 hold (expires in 10 min) or 409 + taken seats
    U->>API: POST /api/holds/{id}/confirm + Idempotency-Key
    API->>DB: BEGIN; INSERT idempotency row (dupes wait here)
    API->>DB: lock hold + seats, check not expired
    API->>PG: charge(token, total, key)
    API->>DB: INSERT booking, items, outbox row; store response; COMMIT
    API-->>U: 201 booking
    WK->>DB: claim outbox rows (SKIP LOCKED)
    WK->>WK: send email (idempotent)
    WK->>DB: mark done / retry later / dead-letter
```

Seat states: `available -> held -> sold`, and `held -> available` on release or expiry.
Hold states: `active -> confirmed | released | expired`.

## Key decisions and trade-offs

### 1. Holds with a timer, not "buy now"

Buyers pick seats, get them held for 10 minutes (`HOLD_TTL_SECONDS`), then pay.
This is what real ticketing sites do: without holds, two buyers can both reach
the payment page for the same seat and one of them is refunded.

*Trade-off:* a held seat is unsellable for up to 10 minutes even if the buyer
walks away. The TTL and a per-IP rate limit keep hoarding in check.

### 2. Claiming seats: lock in order, then one conditional UPDATE

```python
locked = Seat.objects.select_for_update().filter(id__in=ids).order_by("id")   # step 1
claimed = Seat.objects.filter(id__in=ids).filter(
    Q(status="available") | Q(status="held", held_until__lt=clock_timestamp())
).update(status="held", hold=hold, held_until=hold.expires_at)               # step 2
if claimed != len(ids): rollback -> 409
```

* **Step 1** locks the rows **in id order**. Two buyers asking for overlapping
  seats (A wants 3,7 and B wants 7,3) queue up instead of deadlocking.
* **Step 2** puts the rule "a seat is free if it is available or its hold has
  lapsed" inside the `WHERE` clause, so checking and writing are one statement.
* **All or nothing:** if any seat is gone, the whole hold rolls back and the
  buyer is told exactly which seats were taken.

**Proof that this matters.** I replaced it with the obvious version (read the
seat status, then update) and ran the concurrency tests: **24 of 30 buyers
"won" the same seat**, and overlapping requests hit a Postgres
`deadlock detected` error. The real version passes: exactly one winner.

Alternatives considered:

| Option | Why not (here) |
|---|---|
| Optimistic locking (version column, retry on conflict) | Good when conflicts are rare. In a flash sale they are the norm, so retries pile up. |
| `SERIALIZABLE` isolation | Correct, but every conflict becomes a serialization failure the app must retry; harder to explain which seat was lost. |
| Redis lock per seat | A second source of truth; if Redis and Postgres disagree, which wins? Keeping the rule in the database avoids that. |
| `NOWAIT` / `SKIP LOCKED` on seat rows | Fails fast instead of queueing, which would cut p95 latency in a rush, but can report a seat as taken when the other buyer's hold then rolls back. A reasonable next step if latency matters more. |

### 3. The database has the final word

Even if application code had a bug, the schema refuses bad states:

* `UniqueConstraint(BookingItem.seat)`: a seat can be in only one booking. A test inserts a second sale directly and expects `IntegrityError`.
* `CheckConstraint seat_status_consistent`: a held seat must have a hold and an expiry; an available seat must have neither.
* `UniqueConstraint(event, section, row, number)`: no duplicate seats.

### 4. One clock: the database's

Every "has this expired?" decision uses Postgres `clock_timestamp()`, not the
web server's clock. Several app servers with drifting clocks still agree on
whether a hold is alive. (`now()` was not used because it is frozen at the
start of a transaction, which can be stale after waiting on a lock.)

### 5. Lazy expiry plus a sweeper

A lapsed hold's seats are free **immediately**: the claim query and the seat
map both treat `held_until < now` as available. A background sweep then marks
those holds `expired` and clears the seats, so the data stays tidy.
No cron job has to run on time for buyers to see correct availability.

### 6. Idempotent payment (no double charge)

The client sends an `Idempotency-Key` header with every Pay request (the page
makes one key per attempt). The server:

1. Inserts `(key, scope)` into `IdempotencyRecord` as the **first** step of the transaction. A concurrent duplicate blocks on the unique index until the first request commits, then gets the stored response (`"replayed": true`).
2. Does the work inside a savepoint. Business errors (declined card, expired hold) roll back to the savepoint, but their response is still stored, so a retry gets the same answer.
3. Same key + different body returns `422`, which catches client bugs.

A key is passed on to the payment gateway too (real gateways like Stripe
accept one), so the gateway also dedupes.

*Tested:* 10 threads send the same Pay request at once: one booking, ten identical answers. In the load test, every 5th buyer double-clicks: always the same booking.

*Known trade-off:* the charge happens while the seat rows are locked. With a
fast gateway that is fine. With a slow one, the better design is a payment
intent state machine: create a `pending_payment` booking, commit, call the
gateway, then confirm or cancel in a second transaction, with a reconciliation
job for crashes in between.

### 7. Transactional outbox for emails

Sending the email inside the booking transaction would make the booking fail
whenever the email provider is slow. Sending it after commit risks losing it
if the process dies between commit and send. Instead the booking transaction
also inserts an `OutboxEvent` row: **both exist or neither does**.

Workers (`manage.py run_worker`, run as many as you like) claim rows with
`SELECT ... FOR UPDATE SKIP LOCKED`, so each worker gets a different batch and
nobody waits. On failure: exponential backoff (2, 4, 8 ... up to 300 s), then
`dead` after `OUTBOX_MAX_ATTEMPTS`, visible in `/metrics`.

Delivery is **at-least-once**, so the consumer is idempotent: `EmailLog` has a
unique link to the outbox row, and a redelivered event cannot send a second
email (tested by replaying a delivered event).

*Why not Celery or Kafka?* For one service and this volume, Postgres already
gives durability, ordering by id and safe parallel consumers. Fewer moving
parts, and the outbox can feed a real broker later without changing the
booking code.

### 8. Rate limiting

A fixed-window counter per client IP on hold attempts, stored in Redis so all
web processes share it (`429` + `Retry-After`). Fixed windows allow a short
burst of up to 2x at a window edge; acceptable, because the limiter only stops
seat-hoarding bots. Correctness never depends on it.
`TRUSTED_PROXY_COUNT` controls whether `X-Forwarded-For` is trusted, so a
client cannot spoof its IP when there is no proxy.

### 9. Observability

* JSON logs, one line per event, with a request id on every line (`X-Request-ID` is accepted from the caller if safe and echoed back).
* Business events are logged: `hold_created`, `hold_conflict`, `payment_declined`, `booking_confirmed`, `outbox_retry`, `outbox_dead_letter`.
* `/metrics` in Prometheus format, computed from the database at scrape time so it is correct across many processes: seats by status, holds by status, bookings, outbox backlog and **delivery lag** (age of the oldest pending event).
* `/healthz` (process alive) and `/readyz` (database reachable) for a load balancer or Kubernetes.

### 10. Stateless web tier

No session state on the server: holds live in Postgres, the browser keeps only
the hold id. Any gunicorn worker on any machine can serve any request, so the
web tier scales by adding processes behind a load balancer.

## Measured results

On a 4-vCPU cloud container, gunicorn with 4 processes x 8 threads, 2 workers,
PostgreSQL 16 and Redis on the same machine (`scripts/load_test.py --buyers 600 --concurrency 120`):

| What | Result |
|---|---|
| Buyers / seats | 600 buyers rushing 50 seats at once |
| Throughput | 640 requests in 2.8 s (about 230 requests/s) |
| Hold latency | p50 328 ms, p95 1.34 s, p99 1.58 s |
| Pay latency | p50 131 ms, p95 452 ms |
| Outcomes | 33 holds won, 567 told "taken" (409); of the 33, 28 paid and 5 had their test card declined |
| Seats sold twice | 0 |
| Double charges from double clicks | 0 |
| Server errors (5xx) | 0 |
| Confirmation emails | all delivered, outbox lag back to 0 s |

Hold p95 is high because 600 people fight for the same 50 rows and queue on
their locks. That is the price of the "queue, don't fail" choice in decision 2;
the `NOWAIT` option in that table is how to trade it back.

## What I would add next

* Payment intent state machine (decision 6) and a webhook from the gateway.
* Waiting room / virtual queue in front of very large on-sales.
* Read replica or a short cache for the seat map, which is read far more than written.
* Partition old holds and idempotency records, with a cleanup job.
* User accounts and real auth (today the admin API uses a bearer token).

## Questions to be ready for in an interview

* Why lock rows in id order? What deadlock does that prevent?
* What happens if the worker crashes after sending an email but before marking the row done?
* Why `clock_timestamp()` and not `now()`?
* How would you support 100x the traffic? (Stateless web tier, connection pooling with PgBouncer, the waiting room, seat map caching, sharding by event.)
* Where is the system only "at-least-once", and how is that made safe?
* What would change if payment took 5 seconds?
