from datetime import timedelta

from django.utils import timezone

from booking.models import Hold, Seat
from booking.services import create_event


def make_event(rows=2, seats_per_row=5, price=10000):
    result = create_event(
        name="Test Night",
        venue="Hall",
        starts_at=timezone.now() + timedelta(days=7),
        sections=[{"name": "Main", "rows": rows, "seats_per_row": seats_per_row, "price_cents": price}],
    )
    seat_ids = list(Seat.objects.filter(event_id=result["id"]).order_by("id").values_list("id", flat=True))
    return result["id"], seat_ids


def expire(hold_id):
    """Move a hold into the past without waiting for real time to pass."""
    past = timezone.now() - timedelta(seconds=5)
    Hold.objects.filter(pk=hold_id).update(expires_at=past)
    Seat.objects.filter(hold_id=hold_id, status=Seat.HELD).update(held_until=past)
