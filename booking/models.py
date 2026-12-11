"""Data model.

The schema itself guards the most important rule: a seat can appear in at
most one booking (UniqueConstraint on BookingItem.seat). Application code
should never get there, but if a bug ever slips through, the database
refuses the second sale instead of selling the seat twice.
"""
import uuid

from django.db import models
from django.db.models import Q


class Event(models.Model):
    name = models.CharField(max_length=200)
    venue = models.CharField(max_length=200)
    starts_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["starts_at"]

    def __str__(self):
        return self.name


class Seat(models.Model):
    AVAILABLE = "available"
    HELD = "held"
    SOLD = "sold"
    STATUS_CHOICES = [(AVAILABLE, AVAILABLE), (HELD, HELD), (SOLD, SOLD)]

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="seats")
    section = models.CharField(max_length=20)
    row = models.CharField(max_length=5)
    number = models.PositiveIntegerField()
    price_cents = models.PositiveIntegerField()
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=AVAILABLE)
    # Denormalised from Hold so the "is this seat free?" check is a single
    # row condition and needs no join: status='held' AND held_until < now().
    hold = models.ForeignKey("Hold", null=True, blank=True, on_delete=models.SET_NULL, related_name="seats")
    held_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["section", "row", "number"]
        constraints = [
            models.UniqueConstraint(fields=["event", "section", "row", "number"], name="uniq_seat_position"),
            # A held seat must say who holds it and until when; other states must not.
            models.CheckConstraint(
                condition=(
                    Q(status="held", hold__isnull=False, held_until__isnull=False)
                    | Q(status="available", hold__isnull=True, held_until__isnull=True)
                    | Q(status="sold", held_until__isnull=True)
                ),
                name="seat_status_consistent",
            ),
        ]
        indexes = [models.Index(fields=["event", "status"])]

    @property
    def label(self):
        return f"{self.section}-{self.row}{self.number}"


class Hold(models.Model):
    ACTIVE = "active"
    CONFIRMED = "confirmed"
    EXPIRED = "expired"
    RELEASED = "released"
    STATUS_CHOICES = [(s, s) for s in (ACTIVE, CONFIRMED, EXPIRED, RELEASED)]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="holds")
    email = models.EmailField()
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=ACTIVE)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["status", "expires_at"])]


class Booking(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    hold = models.OneToOneField(Hold, on_delete=models.PROTECT, related_name="booking")
    event = models.ForeignKey(Event, on_delete=models.PROTECT, related_name="bookings")
    email = models.EmailField()
    total_cents = models.PositiveIntegerField()
    payment_reference = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)


class BookingItem(models.Model):
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="items")
    seat = models.ForeignKey(Seat, on_delete=models.PROTECT, related_name="+")
    price_cents = models.PositiveIntegerField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["seat"], name="seat_sold_once")]


class IdempotencyRecord(models.Model):
    """Stored response for a client-supplied Idempotency-Key.

    The row is inserted at the start of the request's transaction. A second
    request with the same key blocks on the unique index until the first one
    commits, then replays the stored response instead of charging twice.
    """

    key = models.CharField(max_length=100)
    scope = models.CharField(max_length=100)  # e.g. "confirm:<hold id>"
    request_hash = models.CharField(max_length=64)
    response_status = models.PositiveSmallIntegerField(null=True)
    response_body = models.JSONField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["key", "scope"], name="uniq_idempotency_key")]


class OutboxEvent(models.Model):
    """Transactional outbox: written in the same transaction as the business
    change, delivered later by the worker. Delivery is at-least-once."""

    PENDING = "pending"
    DONE = "done"
    DEAD = "dead"
    STATUS_CHOICES = [(s, s) for s in (PENDING, DONE, DEAD)]

    topic = models.CharField(max_length=50)
    payload = models.JSONField()
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=PENDING)
    attempts = models.PositiveIntegerField(default=0)
    available_at = models.DateTimeField()
    last_error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["available_at"], name="outbox_pending_idx", condition=Q(status="pending")),
        ]


class EmailLog(models.Model):
    """Stand-in for an email provider. The unique outbox_event makes the
    consumer idempotent: a redelivered event cannot send a second email."""

    outbox_event = models.OneToOneField(OutboxEvent, on_delete=models.CASCADE, related_name="email")
    to = models.EmailField()
    subject = models.CharField(max_length=200)
    body = models.TextField()
    sent_at = models.DateTimeField(auto_now_add=True)
