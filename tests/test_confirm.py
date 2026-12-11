from django.db import IntegrityError, transaction
from django.test import TestCase

from booking import services
from booking.models import Booking, BookingItem, OutboxEvent, Seat

from .helpers import expire, make_event


class ConfirmTests(TestCase):
    def setUp(self):
        self.event_id, self.seats = make_event()
        self.hold = services.create_hold(self.event_id, self.seats[:2], "a@example.com")

    def test_confirm_creates_booking_and_outbox_event_together(self):
        result = services.confirm_hold(self.hold["id"], "tok_visa", "key-1")
        self.assertEqual(result.status, 201)
        self.assertEqual(Booking.objects.count(), 1)
        self.assertEqual(Seat.objects.filter(status=Seat.SOLD).count(), 2)
        self.assertEqual(OutboxEvent.objects.filter(topic="booking.confirmed").count(), 1)

    def test_same_key_replays_without_second_charge(self):
        first = services.confirm_hold(self.hold["id"], "tok_visa", "key-1")
        second = services.confirm_hold(self.hold["id"], "tok_visa", "key-1")
        self.assertEqual(second.status, 201)
        self.assertTrue(second.body["replayed"])
        self.assertEqual(second.body["booking_id"], first.body["booking_id"])
        self.assertEqual(Booking.objects.count(), 1)

    def test_same_key_different_request_is_rejected(self):
        services.confirm_hold(self.hold["id"], "tok_visa", "key-1")
        with self.assertRaises(services.IdempotencyKeyReused):
            services.confirm_hold(self.hold["id"], "tok_decline", "key-1")

    def test_decline_keeps_hold_and_a_new_key_can_retry(self):
        declined = services.confirm_hold(self.hold["id"], "tok_decline", "key-1")
        self.assertEqual(declined.status, 402)
        self.assertEqual(Seat.objects.filter(status=Seat.HELD).count(), 2)
        ok = services.confirm_hold(self.hold["id"], "tok_visa", "key-2")
        self.assertEqual(ok.status, 201)

    def test_expired_hold_cannot_be_paid(self):
        expire(self.hold["id"])
        result = services.confirm_hold(self.hold["id"], "tok_visa", "key-1")
        self.assertEqual(result.status, 409)
        self.assertEqual(result.body["error"]["code"], "hold_expired")
        self.assertEqual(Booking.objects.count(), 0)

    def test_second_confirm_with_new_key_is_refused(self):
        services.confirm_hold(self.hold["id"], "tok_visa", "key-1")
        result = services.confirm_hold(self.hold["id"], "tok_visa", "key-2")
        self.assertEqual(result.status, 409)
        self.assertEqual(Booking.objects.count(), 1)

    def test_database_refuses_to_sell_a_seat_twice(self):
        """Defense in depth: even if app code had a bug, the unique
        constraint on BookingItem.seat stops a second sale."""
        services.confirm_hold(self.hold["id"], "tok_visa", "key-1")
        booking = Booking.objects.get()
        with self.assertRaises(IntegrityError), transaction.atomic():
            BookingItem.objects.create(booking=booking, seat_id=self.seats[0], price_cents=1)
