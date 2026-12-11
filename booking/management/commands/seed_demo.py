from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from booking.models import Event
from booking.services import create_event


class Command(BaseCommand):
    help = "Create a demo event with a small seat map (idempotent)."

    def handle(self, *args, **opts):
        name = "Cairo Jazz Night"
        if Event.objects.filter(name=name).exists():
            self.stdout.write("Demo event already exists")
            return
        result = create_event(
            name=name,
            venue="Cairo Opera House, Small Hall",
            starts_at=timezone.now() + timedelta(days=30),
            sections=[
                {"name": "VIP", "rows": 2, "seats_per_row": 8, "price_cents": 150000},
                {"name": "Main", "rows": 5, "seats_per_row": 12, "price_cents": 60000},
            ],
        )
        self.stdout.write(f"Created event {result['id']} with {result['seats']} seats")
