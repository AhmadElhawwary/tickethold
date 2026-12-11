"""Real concurrency against PostgreSQL: many threads, each with its own
database connection, racing for the same seats."""
import random
import threading
from collections import Counter

from django.db import connection
from django.test import TransactionTestCase

from booking import services
from booking.models import Booking, BookingItem, Seat

from .helpers import make_event


def run_in_threads(n, target):
    barrier = threading.Barrier(n)
    results = [None] * n

    def worker(i):
        try:
            barrier.wait()
            results[i] = ("ok", target(i))
        except Exception as exc:  # noqa: BLE001
            results[i] = ("err", exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


class ConcurrencyTests(TransactionTestCase):
    def test_thirty_buyers_one_seat_exactly_one_wins(self):
        event_id, seats = make_event()
        results = run_in_threads(30, lambda i: services.create_hold(event_id, [seats[0]], f"u{i}@example.com"))
        wins = [r for r in results if r[0] == "ok"]
        losses = [r for r in results if r[0] == "err"]
        self.assertEqual(len(wins), 1)
        self.assertTrue(all(isinstance(e, services.SeatsUnavailable) for _, e in losses))

    def test_overlapping_requests_never_deadlock_or_double_hold(self):
        event_id, seats = make_event(rows=2, seats_per_row=6)
        rng = random.Random(7)
        picks = [rng.sample(seats, 3) for _ in range(40)]
        results = run_in_threads(40, lambda i: services.create_hold(event_id, picks[i], f"u{i}@example.com"))
        errors = [e for kind, e in results if kind == "err"]
        self.assertTrue(all(isinstance(e, services.SeatsUnavailable) for e in errors), errors)
        held_seats = Counter()
        for kind, hold in results:
            if kind == "ok":
                held_seats.update(s["id"] for s in hold["seats"])
        self.assertTrue(all(c == 1 for c in held_seats.values()))
        self.assertEqual(Seat.objects.filter(status=Seat.HELD).count(), sum(held_seats.values()))

    def test_double_click_pay_charges_once(self):
        event_id, seats = make_event()
        hold = services.create_hold(event_id, seats[:2], "a@example.com")
        results = run_in_threads(10, lambda i: services.confirm_hold(hold["id"], "tok_visa", "same-key"))
        self.assertTrue(all(kind == "ok" for kind, _ in results), results)
        booking_ids = {r.body["booking_id"] for _, r in results}
        self.assertEqual(len(booking_ids), 1)
        self.assertEqual(Booking.objects.count(), 1)
        self.assertEqual(BookingItem.objects.count(), 2)

    def test_parallel_confirms_with_different_keys_book_once(self):
        event_id, seats = make_event()
        hold = services.create_hold(event_id, seats[:1], "a@example.com")
        results = run_in_threads(10, lambda i: services.confirm_hold(hold["id"], "tok_visa", f"key-{i}"))
        statuses = Counter(r.status for _, r in results)
        self.assertEqual(statuses[201], 1)
        self.assertEqual(statuses[409], 9)
