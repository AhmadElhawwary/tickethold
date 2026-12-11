from django.test import TestCase, override_settings

from booking import services
from booking.models import Hold, Seat

from .helpers import expire, make_event


class HoldTests(TestCase):
    def setUp(self):
        self.event_id, self.seats = make_event()

    def test_hold_claims_seats_and_sets_expiry(self):
        hold = services.create_hold(self.event_id, self.seats[:2], "a@example.com")
        self.assertEqual(hold["status"], "active")
        self.assertEqual(hold["total_cents"], 20000)
        self.assertEqual(Seat.objects.filter(status=Seat.HELD).count(), 2)

    def test_conflict_is_all_or_nothing(self):
        services.create_hold(self.event_id, [self.seats[1]], "a@example.com")
        with self.assertRaises(services.SeatsUnavailable) as ctx:
            services.create_hold(self.event_id, self.seats[:3], "b@example.com")
        self.assertEqual(ctx.exception.details["seat_ids"], [self.seats[1]])
        # seats 0 and 2 were not left half-claimed
        self.assertEqual(Seat.objects.filter(status=Seat.HELD).count(), 1)
        self.assertEqual(Hold.objects.count(), 1)

    def test_lapsed_hold_seats_can_be_taken(self):
        first = services.create_hold(self.event_id, [self.seats[0]], "a@example.com")
        expire(first["id"])
        second = services.create_hold(self.event_id, [self.seats[0]], "b@example.com")
        self.assertEqual(Seat.objects.get(pk=self.seats[0]).hold_id.hex, second["id"].replace("-", ""))

    @override_settings(MAX_SEATS_PER_HOLD=3)
    def test_max_seats_per_hold(self):
        with self.assertRaises(services.BookingError):
            services.create_hold(self.event_id, self.seats[:4], "a@example.com")

    def test_seats_from_another_event_are_rejected(self):
        other_event, other_seats = make_event()
        with self.assertRaises(services.NotFound):
            services.create_hold(self.event_id, [other_seats[0]], "a@example.com")

    def test_release_returns_seats(self):
        hold = services.create_hold(self.event_id, self.seats[:2], "a@example.com")
        services.release_hold(hold["id"])
        self.assertEqual(Seat.objects.filter(status=Seat.AVAILABLE).count(), len(self.seats))
        with self.assertRaises(services.HoldNotActive):
            services.release_hold(hold["id"])

    def test_seat_map_shows_lapsed_hold_as_available(self):
        hold = services.create_hold(self.event_id, [self.seats[0]], "a@example.com")
        expire(hold["id"])
        statuses = {s["id"]: s["status"] for s in services.seat_map(self.event_id)}
        self.assertEqual(statuses[self.seats[0]], "available")
