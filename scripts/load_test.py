"""Flash-sale load test against a running TicketHold server.

Many buyers rush a small hall at the same moment. Afterwards the script
checks the invariants that matter and prints latency percentiles:
  * no seat appears in two bookings
  * sold seats == booking items == revenue / price
  * every buyer got a clear answer (201, 409 or 402), never a 5xx

Usage:
  python scripts/load_test.py --base-url http://127.0.0.1:8000 --buyers 400 --concurrency 100
The server needs HOLD_RATE_LIMIT raised, since every buyer here shares one IP.
"""
import argparse
import asyncio
import random
import statistics
import sys
import time
import uuid
from collections import Counter

import httpx


def pct(values, p):
    if not values:
        return 0.0
    values = sorted(values)
    k = max(0, min(len(values) - 1, round(p / 100 * (len(values) - 1))))
    return values[k]


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--buyers", type=int, default=400)
    ap.add_argument("--concurrency", type=int, default=100)
    ap.add_argument("--admin-token", default="dev-admin-token")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    limits = httpx.Limits(max_connections=args.concurrency, max_keepalive_connections=args.concurrency)
    async with httpx.AsyncClient(base_url=args.base_url, timeout=30, limits=limits) as client:
        r = await client.post(
            "/api/events",
            headers={"Authorization": f"Bearer {args.admin_token}"},
            json={
                "name": f"Flash sale {uuid.uuid4().hex[:6]}",
                "venue": "Load test hall",
                "starts_at": "2030-01-01T19:00:00Z",
                "sections": [{"name": "Floor", "rows": 5, "seats_per_row": 10, "price_cents": 50000}],
            },
        )
        r.raise_for_status()
        event_id = r.json()["id"]
        seats = [s["id"] for s in (await client.get(f"/api/events/{event_id}/seats")).json()["seats"]]
        print(f"event {event_id}: {len(seats)} seats, {args.buyers} buyers, concurrency {args.concurrency}")

        sem = asyncio.Semaphore(args.concurrency)
        latencies = {"hold": [], "confirm": []}
        outcomes = Counter()
        start_gate = asyncio.Event()

        async def timed(kind, coro):
            t0 = time.perf_counter()
            resp = await coro
            latencies[kind].append((time.perf_counter() - t0) * 1000)
            return resp

        async def buyer(i):
            want = rng.sample(seats, rng.choice([1, 2, 2, 3]))
            card = "tok_decline" if i % 10 == 0 else "tok_visa"
            await start_gate.wait()
            async with sem:
                h = await timed("hold", client.post(f"/api/events/{event_id}/holds", json={"seat_ids": want, "email": f"buyer{i}@example.com"}))
                outcomes[f"hold {h.status_code}"] += 1
                if h.status_code != 201:
                    return
                hold_id = h.json()["id"]
                key = str(uuid.uuid4())
                # Every 5th buyer double-clicks Pay: two identical requests at once.
                sends = 2 if i % 5 == 0 else 1
                results = await asyncio.gather(*[
                    timed("confirm", client.post(f"/api/holds/{hold_id}/confirm", json={"payment_token": card}, headers={"Idempotency-Key": key}))
                    for _ in range(sends)
                ])
                for c in results:
                    outcomes[f"confirm {c.status_code}"] += 1
                if sends == 2 and results[0].status_code == 201:
                    same = results[0].json()["booking_id"] == results[1].json()["booking_id"]
                    outcomes["double-click same booking" if same else "double-click DIFFERENT booking"] += 1

        tasks = [asyncio.create_task(buyer(i)) for i in range(args.buyers)]
        t0 = time.perf_counter()
        start_gate.set()
        await asyncio.gather(*tasks)
        elapsed = time.perf_counter() - t0

        stats = (await client.get(f"/api/events/{event_id}/stats")).json()

    total_requests = len(latencies["hold"]) + len(latencies["confirm"])
    print(f"\n{total_requests} requests in {elapsed:.2f}s ({total_requests / elapsed:.0f} req/s)")
    for kind, vals in latencies.items():
        if vals:
            print(f"{kind:8s} n={len(vals):4d}  p50={pct(vals, 50):6.1f}ms  p95={pct(vals, 95):6.1f}ms  p99={pct(vals, 99):6.1f}ms  mean={statistics.mean(vals):6.1f}ms")
    print("\noutcomes:")
    for k, v in sorted(outcomes.items()):
        print(f"  {k:32s} {v}")
    print(f"\nfinal seats: {stats['seats']}, booking items: {stats['booking_items']}, revenue: {stats['revenue_cents'] / 100:.2f}")

    failures = []
    if any(k.endswith(("500", "502", "503", "504")) for k in outcomes):
        failures.append("server errors seen")
    if outcomes.get("double-click DIFFERENT booking"):
        failures.append("a double click created two bookings")
    if stats["seats"]["sold"] != stats["booking_items"]:
        failures.append("sold seats != booking items")
    if stats["revenue_cents"] != stats["booking_items"] * 50000:
        failures.append("revenue does not match seats sold")
    if failures:
        print("\nFAIL: " + "; ".join(failures))
        sys.exit(1)
    print("\nPASS: no seat sold twice, no double charge, no 5xx")


if __name__ == "__main__":
    asyncio.run(main())
