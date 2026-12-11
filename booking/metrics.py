"""Prometheus text format, computed from the database at scrape time.

Reading from the database (not in-process counters) keeps the numbers right
when several gunicorn workers serve traffic.
"""
from django.db import connection

QUERIES = {
    "tickethold_seats": (
        "gauge",
        "Seats by status",
        "SELECT status, count(*) FROM booking_seat GROUP BY status",
        "status",
    ),
    "tickethold_holds": ("gauge", "Holds by status", "SELECT status, count(*) FROM booking_hold GROUP BY status", "status"),
    "tickethold_bookings_total": ("counter", "Confirmed bookings", "SELECT count(*) FROM booking_booking", None),
    "tickethold_outbox_events": (
        "gauge",
        "Outbox events by status",
        "SELECT status, count(*) FROM booking_outboxevent GROUP BY status",
        "status",
    ),
    "tickethold_outbox_oldest_pending_seconds": (
        "gauge",
        "Age of the oldest undelivered outbox event (delivery lag)",
        "SELECT COALESCE(EXTRACT(EPOCH FROM clock_timestamp() - min(created_at)), 0) FROM booking_outboxevent WHERE status = 'pending'",
        None,
    ),
}


def render() -> str:
    lines = []
    with connection.cursor() as cur:
        for name, (kind, help_text, sql, label) in QUERIES.items():
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} {kind}")
            cur.execute(sql)
            for row in cur.fetchall():
                if label:
                    lines.append(f'{name}{{{label}="{row[0]}"}} {float(row[1])}')
                else:
                    lines.append(f"{name} {float(row[0])}")
    return "\n".join(lines) + "\n"
