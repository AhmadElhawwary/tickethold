from django.shortcuts import get_object_or_404, render

from .models import Event


def home(request):
    return render(request, "booking/home.html", {"events": Event.objects.all()})


def event_page(request, event_id):
    event = get_object_or_404(Event, pk=event_id)
    return render(request, "booking/event.html", {"event": event})


def booking_page(request, booking_id):
    return render(request, "booking/booking.html", {"booking_id": booking_id})
