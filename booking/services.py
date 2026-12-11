"""Business logic. Views stay thin; everything that touches money or seats
lives here so it can be tested without HTTP.

Time: every "is it expired?" decision uses the database clock
(clock_timestamp()), never the web server's clock, so several app servers
with slightly different clocks still agree.
"""
import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Case, DateTimeField, F, Func, Q, Sum, Value, When
from django.db.models import CharField as CharFieldType

from . import payments
from .models import Booking, BookingItem, Event, Hold, IdempotencyRecord, OutboxEvent, Seat

log = logging.getLogger("tickethold.booking")


class DbNow(Func):
    """clock_timestamp(): the real current time, unlike now(), which is
    frozen at the start of the transaction."""

    template = "clock_timestamp()"
    output_field = DateTimeField()


class BookingError(Exception):
    status = 400
    code = "bad_request"

    def __init__(self, message, **details):
        super().__init__(message)
        self.message = message
        self.details = details


class NotFound(BookingError):
    status = 404
    code = "not_found"


class SeatsUnavailable(BookingError):
    status = 409
    code = "seats_unavailable"


class HoldNotActive(BookingError):
    status = 409
    code = "hold_not_active"


class HoldExpired(BookingError):
    status = 409
    code = "hold_expired"


class IdempotencyKeyReused(BookingError):
    status = 422
    code = "idempotency_key_reused"


class PaymentFailed(BookingError):
    status = 402
    code = "payment_declined"


@dataclass
class Result:
    status: int
    body: dict


def error_body(err: BookingError):
    body = {"error": {"code": err.code, "message": err.message}}
    if err.details:
        body["error"]["details"] = err.details
    return body


# ---------------------------------------------------------------- seat map


def seat_map(event_id):
    if not Event.objects.filter(pk=event_id).exists():
        raise NotFound("Event not found")
    # A held seat whose hold has lapsed is shown as available straight away,
    # even before the worker's sweep has tidied it up.
    seats = (
        Seat.objects.filter(event_id=event_id)
        .annotate(
            effective_status=Case(
                When(status=Seat.HELD, held_until__lt=DbNow(), then=Value(Seat.AVAILABLE)),
                default=F("status"),
                output_field=CharFieldType(),
            )
        )
        .values("id", "section", "row", "number", "price_cents", "effective_status")
        .order_by("section", "row", "number")
    )
    return [
        {
            "id": s["id"],
            "label": f'{s["section"]}-{s["row"]}{s["number"]}',
            "section": s["section"],
            "row": s["row"],
            "number": s["number"],
            "price_cents": s["price_cents"],
            "status": s["effective_status"],
        }
        for s in seats
    ]


# ---------------------------------------------------------------- holds


def create_hold(event_id, seat_ids, email):
    seat_ids = sorted(set(int(s) for s in seat_ids))
    if not seat_ids:
        raise BookingError("Pick at least one seat")
    if len(seat_ids) > settings.MAX_SEATS_PER_HOLD:
        raise BookingError(f"At most {settings.MAX_SEATS_PER_HOLD} seats per hold")
    if not Event.objects.filter(pk=event_id).exists():
        raise NotFound("Event not found")

    try:
        with transaction.atomic():
            # 1. Lock the requested seats in a fixed order (by id). Two buyers
            #    asking for overlapping seats then queue up instead of
            #    deadlocking each other.
            locked = list(
                Seat.objects.select_for_update().filter(event_id=event_id, id__in=seat_ids).order_by("id").values_list("id", flat=True)
            )
            missing = sorted(set(seat_ids) - set(locked))
            if missing:
                raise NotFound("Some seats do not belong to this event", seat_ids=missing)

            hold = Hold.objects.create(
                event_id=event_id,
                email=email,
                expires_at=DbNow() + Value(timedelta(seconds=settings.HOLD_TTL_SECONDS)),
            )
            hold.refresh_from_db(fields=["expires_at"])

            # 2. Claim them with one conditional UPDATE. The rule "a seat is
            #    free if it is available, or its hold has lapsed" lives in the
            #    WHERE clause, so the check and the write cannot be split.
            claimed = (
                Seat.objects.filter(event_id=event_id, id__in=seat_ids)
                .filter(Q(status=Seat.AVAILABLE) | Q(status=Seat.HELD, held_until__lt=DbNow()))
                .update(status=Seat.HELD, hold=hold, held_until=hold.expires_at)
            )
            if claimed != len(seat_ids):
                # All-or-nothing: roll back and tell the buyer which seats went.
                raise SeatsUnavailable("Some seats were just taken by someone else")
    except SeatsUnavailable as err:
        taken = list(
            Seat.objects.filter(event_id=event_id, id__in=seat_ids)
            .exclude(Q(status=Seat.AVAILABLE) | Q(status=Seat.HELD, held_until__lt=DbNow()))
            .values_list("id", flat=True)
        )
        err.details = {"seat_ids": sorted(taken)}
        log.info("hold_conflict", extra={"event_id": event_id, "seat_ids": seat_ids, "taken": taken})
        raise

    log.info("hold_created", extra={"hold_id": str(hold.id), "event_id": event_id, "seats": len(seat_ids)})
    return hold_summary(hold)


def hold_summary(hold):
    seats = list(Seat.objects.filter(hold=hold).order_by("section", "row", "number"))
    return {
        "id": str(hold.id),
        "event_id": hold.event_id,
        "email": hold.email,
        "status": hold.status,
        "expires_at": hold.expires_at.isoformat(),
        "seats": [{"id": s.id, "label": s.label, "price_cents": s.price_cents} for s in seats],
        "total_cents": sum(s.price_cents for s in seats),
    }


def get_hold(hold_id):
    hold = Hold.objects.filter(pk=hold_id).first()
    if not hold:
        raise NotFound("Hold not found")
    summary = hold_summary(hold)
    if hold.status == Hold.ACTIVE:
        expired = Hold.objects.filter(pk=hold.pk, expires_at__lt=DbNow()).exists()
        if expired:
            summary["status"] = Hold.EXPIRED
    if hold.status == Hold.CONFIRMED:
        summary["booking_id"] = str(hold.booking.id)
    return summary


def release_hold(hold_id):
    with transaction.atomic():
        hold = Hold.objects.select_for_update().filter(pk=hold_id).first()
        if not hold:
            raise NotFound("Hold not found")
        if hold.status != Hold.ACTIVE:
            raise HoldNotActive(f"Hold is {hold.status}")
        _free_seats(hold)
        hold.status = Hold.RELEASED
        hold.save(update_fields=["status"])
    log.info("hold_released", extra={"hold_id": str(hold.id)})
    return {"id": str(hold.id), "status": hold.status}


def _free_seats(hold):
    # Only seats still held by *this* hold; a lapsed hold's seats may already
    # belong to someone else.
    return Seat.objects.filter(hold=hold, status=Seat.HELD).update(status=Seat.AVAILABLE, hold=None, held_until=None)


# ---------------------------------------------------------------- confirm


def _request_hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def confirm_hold(hold_id, payment_token, idempotency_key) -> Result:
    """Charge and turn a hold into a booking, exactly once per idempotency key.

    Flow inside ONE transaction:
      1. insert the idempotency record (a concurrent duplicate blocks here on
         the unique index, then replays our stored answer)
      2. savepoint: lock hold, check it, charge, write booking + outbox event
      3. store the response next to the key and commit everything together
    """
    if not idempotency_key or len(idempotency_key) > 100:
        raise BookingError("Send an Idempotency-Key header (1-100 characters)")
    scope = f"confirm:{hold_id}"
    req_hash = _request_hash({"payment_token": payment_token})

    with transaction.atomic():
        try:
            with transaction.atomic():
                record = IdempotencyRecord.objects.create(key=idempotency_key, scope=scope, request_hash=req_hash)
        except IntegrityError:
            existing = IdempotencyRecord.objects.get(key=idempotency_key, scope=scope)
            if existing.request_hash != req_hash:
                raise IdempotencyKeyReused("This Idempotency-Key was already used with a different request")
            log.info("idempotent_replay", extra={"hold_id": str(hold_id)})
            return Result(existing.response_status, {**existing.response_body, "replayed": True})

        try:
            with transaction.atomic():
                result = _confirm(hold_id, payment_token, idempotency_key)
        except BookingError as err:
            result = Result(err.status, error_body(err))

        record.response_status = result.status
        record.response_body = result.body
        record.save(update_fields=["response_status", "response_body"])
        return result


def _confirm(hold_id, payment_token, idempotency_key) -> Result:
    hold = Hold.objects.select_for_update().filter(pk=hold_id).first()
    if not hold:
        raise NotFound("Hold not found")
    if hold.status != Hold.ACTIVE:
        raise HoldNotActive(f"Hold is {hold.status}")
    if Hold.objects.filter(pk=hold.pk, expires_at__lt=DbNow()).exists():
        raise HoldExpired("This hold has expired; pick your seats again")

    seats = list(Seat.objects.select_for_update().filter(hold=hold, status=Seat.HELD).order_by("id"))
    if not seats:
        raise HoldExpired("These seats are no longer held for you")
    total = sum(s.price_cents for s in seats)

    # Trade-off: the charge happens while row locks are held. Fine for a fast
    # gateway; see docs/ARCHITECTURE.md for the payment-intent alternative.
    try:
        charge = payments.charge(payment_token, total, idempotency_key)
    except payments.PaymentDeclined as exc:
        log.info("payment_declined", extra={"hold_id": str(hold.id), "reason": str(exc)})
        raise PaymentFailed("The payment was declined", reason=str(exc))

    booking = Booking.objects.create(
        hold=hold, event_id=hold.event_id, email=hold.email, total_cents=total, payment_reference=charge.reference
    )
    BookingItem.objects.bulk_create([BookingItem(booking=booking, seat=s, price_cents=s.price_cents) for s in seats])
    Seat.objects.filter(id__in=[s.id for s in seats]).update(status=Seat.SOLD, held_until=None)
    hold.status = Hold.CONFIRMED
    hold.save(update_fields=["status"])

    # Same transaction as the booking: either both exist or neither does.
    OutboxEvent.objects.create(
        topic="booking.confirmed",
        payload={"booking_id": str(booking.id)},
        available_at=DbNow(),
    )
    log.info("booking_confirmed", extra={"booking_id": str(booking.id), "hold_id": str(hold.id), "total_cents": total})
    return Result(201, booking_summary(booking))


def booking_summary(booking):
    items = booking.items.select_related("seat").order_by("seat__section", "seat__row", "seat__number")
    return {
        "booking_id": str(booking.id),
        "hold_id": str(booking.hold_id),
        "event_id": booking.event_id,
        "email": booking.email,
        "total_cents": booking.total_cents,
        "payment_reference": booking.payment_reference,
        "seats": [i.seat.label for i in items],
        "created_at": booking.created_at.isoformat(),
    }


def get_booking(booking_id):
    booking = Booking.objects.filter(pk=booking_id).first()
    if not booking:
        raise NotFound("Booking not found")
    body = booking_summary(booking)
    email = OutboxEvent.objects.filter(topic="booking.confirmed", payload__booking_id=str(booking.id)).values("status").first()
    body["confirmation_email"] = email["status"] if email else "unknown"
    return body


# ---------------------------------------------------------------- admin


def create_event(name, venue, starts_at, sections):
    """sections: [{"name": "A", "rows": 5, "seats_per_row": 10, "price_cents": 25000}]"""
    with transaction.atomic():
        event = Event.objects.create(name=name, venue=venue, starts_at=starts_at)
        seats = []
        for sec in sections:
            for r in range(sec["rows"]):
                row = chr(ord("A") + r)
                for n in range(1, sec["seats_per_row"] + 1):
                    seats.append(Seat(event=event, section=sec["name"], row=row, number=n, price_cents=sec["price_cents"]))
        Seat.objects.bulk_create(seats)
    return {"id": event.id, "name": event.name, "seats": len(seats)}


def stats(event_id):
    counts = {s: 0 for s in (Seat.AVAILABLE, Seat.HELD, Seat.SOLD)}
    for row in seat_map(event_id):
        counts[row["status"]] += 1
    sold_items = BookingItem.objects.filter(booking__event_id=event_id).count()
    revenue = Booking.objects.filter(event_id=event_id).aggregate(t=Sum("total_cents"))["t"] or 0
    return {"seats": counts, "booking_items": sold_items, "revenue_cents": revenue}
