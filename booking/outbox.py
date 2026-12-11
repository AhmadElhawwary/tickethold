"""Outbox delivery and hold expiry, run by `manage.py run_worker`.

Several workers can run at once: SELECT ... FOR UPDATE SKIP LOCKED hands
each worker a different batch of rows instead of making them wait on each
other. Delivery is at-least-once; handlers must be idempotent.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Value

from .models import Booking, EmailLog, Hold, OutboxEvent, Seat
from .services import DbNow

log = logging.getLogger("tickethold.worker")


class DeliveryError(Exception):
    pass


def send_booking_email(event: OutboxEvent):
    booking = Booking.objects.select_related("event").get(pk=event.payload["booking_id"])
    if booking.email.endswith("@bounce.test"):
        # Lets tests and demos exercise the retry and dead-letter path.
        raise DeliveryError("mailbox unavailable")
    seats = ", ".join(i.seat.label for i in booking.items.select_related("seat").order_by("seat_id"))
    try:
        with transaction.atomic():
            EmailLog.objects.create(
                outbox_event=event,
                to=booking.email,
                subject=f"Your tickets for {booking.event.name}",
                body=f"Booking {booking.id}: seats {seats}. Total {booking.total_cents / 100:.2f}.",
            )
    except IntegrityError:
        # Already sent on an earlier delivery attempt: idempotent consumer.
        log.info("email_already_sent", extra={"outbox_id": event.id})


HANDLERS = {"booking.confirmed": send_booking_email}


def backoff_seconds(attempts: int) -> int:
    return min(2 ** attempts, 300)


def process_outbox(batch_size=20) -> int:
    """Deliver one batch. Returns how many events were attempted."""
    with transaction.atomic():
        events = list(
            OutboxEvent.objects.select_for_update(skip_locked=True)
            .filter(status=OutboxEvent.PENDING, available_at__lte=DbNow())
            .order_by("id")[:batch_size]
        )
        for event in events:
            handler = HANDLERS.get(event.topic)
            try:
                if handler is None:
                    raise DeliveryError(f"no handler for {event.topic}")
                with transaction.atomic():
                    handler(event)
                event.status = OutboxEvent.DONE
                event.processed_at = DbNow()
                log.info("outbox_delivered", extra={"outbox_id": event.id, "topic": event.topic})
            except Exception as exc:  # noqa: BLE001 - any handler failure is retried
                event.attempts += 1
                event.last_error = f"{type(exc).__name__}: {exc}"[:500]
                if event.attempts >= settings.OUTBOX_MAX_ATTEMPTS:
                    event.status = OutboxEvent.DEAD
                    log.error("outbox_dead_letter", extra={"outbox_id": event.id, "error": event.last_error})
                else:
                    event.available_at = DbNow() + Value(timedelta(seconds=backoff_seconds(event.attempts)))
                    log.warning("outbox_retry", extra={"outbox_id": event.id, "attempts": event.attempts})
            event.save(update_fields=["status", "attempts", "last_error", "available_at", "processed_at"])
    return len(events)


def expire_holds(batch_size=100) -> int:
    """Mark lapsed holds expired and give their seats back."""
    with transaction.atomic():
        holds = list(
            Hold.objects.select_for_update(skip_locked=True)
            .filter(status=Hold.ACTIVE, expires_at__lt=DbNow())
            .order_by("expires_at")[:batch_size]
        )
        for hold in holds:
            Seat.objects.filter(hold=hold, status=Seat.HELD).update(status=Seat.AVAILABLE, hold=None, held_until=None)
            hold.status = Hold.EXPIRED
            hold.save(update_fields=["status"])
    if holds:
        log.info("holds_expired", extra={"count": len(holds)})
    return len(holds)
