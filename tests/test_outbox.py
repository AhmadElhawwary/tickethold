from django.test import TestCase, override_settings

from booking import services
from booking.models import EmailLog, Hold, OutboxEvent, Seat
from booking.outbox import expire_holds, process_outbox

from .helpers import expire, make_event


class OutboxTests(TestCase):
    def setUp(self):
        self.event_id, self.seats = make_event()

    def book(self, email="a@example.com"):
        hold = services.create_hold(self.event_id, self.seats[:1], email)
        return services.confirm_hold(hold["id"], "tok_visa", "k-" + email)

    def test_delivers_email_once(self):
        self.book()
        self.assertEqual(process_outbox(), 1)
        self.assertEqual(EmailLog.objects.count(), 1)
        self.assertEqual(OutboxEvent.objects.get().status, OutboxEvent.DONE)
        self.assertEqual(process_outbox(), 0)

    def test_redelivery_does_not_send_twice(self):
        self.book()
        process_outbox()
        # Simulate a crash after sending but before marking done.
        OutboxEvent.objects.update(status=OutboxEvent.PENDING)
        process_outbox()
        self.assertEqual(EmailLog.objects.count(), 1)
        self.assertEqual(OutboxEvent.objects.get().status, OutboxEvent.DONE)

    @override_settings(OUTBOX_MAX_ATTEMPTS=3)
    def test_failures_back_off_then_dead_letter(self):
        self.book("guest@bounce.test")
        event = OutboxEvent.objects.get()
        for attempt in range(1, 4):
            OutboxEvent.objects.filter(pk=event.pk).update(available_at=event.created_at)  # skip the wait
            process_outbox()
            event.refresh_from_db()
            self.assertEqual(event.attempts, attempt)
        self.assertEqual(event.status, OutboxEvent.DEAD)
        self.assertIn("mailbox unavailable", event.last_error)
        self.assertEqual(EmailLog.objects.count(), 0)

    def test_first_failure_schedules_retry_in_the_future(self):
        self.book("guest@bounce.test")
        process_outbox()
        event = OutboxEvent.objects.get()
        self.assertEqual(event.status, OutboxEvent.PENDING)
        self.assertGreater(event.available_at, event.created_at)
        self.assertEqual(process_outbox(), 0)  # not due yet

    def test_expiry_sweep_frees_seats(self):
        hold = services.create_hold(self.event_id, self.seats[:2], "a@example.com")
        expire(hold["id"])
        self.assertEqual(expire_holds(), 1)
        self.assertEqual(Hold.objects.get().status, Hold.EXPIRED)
        self.assertEqual(Seat.objects.filter(status=Seat.HELD).count(), 0)
