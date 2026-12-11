from pathlib import Path

from django.urls import path, re_path
from django.views.static import serve

from booking import api, views

STATIC_DIR = Path(__file__).resolve().parent.parent / "booking" / "static"

urlpatterns = [
    path("", views.home, name="home"),
    path("events/<int:event_id>/", views.event_page, name="event"),
    path("bookings/<uuid:booking_id>/", views.booking_page, name="booking"),
    path("api/events", api.EventList.as_view()),
    path("api/events/<int:event_id>/seats", api.SeatMap.as_view()),
    path("api/events/<int:event_id>/stats", api.EventStats.as_view()),
    path("api/events/<int:event_id>/holds", api.HoldCreate.as_view()),
    path("api/holds/<uuid:hold_id>", api.HoldDetail.as_view()),
    path("api/holds/<uuid:hold_id>/confirm", api.HoldConfirm.as_view()),
    path("api/bookings/<uuid:booking_id>", api.BookingDetail.as_view()),
    path("healthz", api.healthz),
    path("readyz", api.readyz),
    path("metrics", api.metrics_view),
    # Static files straight from Django keep the demo to one process. In
    # production put a CDN or nginx in front of /static/.
    re_path(r"^static/(?P<path>.*)$", serve, {"document_root": STATIC_DIR}),
]
