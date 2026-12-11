"""HTTP layer: validate input, call services, map errors to status codes."""
import hmac
import logging

from django.conf import settings
from django.db import connection
from django.http import HttpResponse, JsonResponse
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.views import exception_handler as drf_exception_handler

from . import metrics, ratelimit, services
from .models import Event

log = logging.getLogger("tickethold.api")


def exception_handler(exc, context):
    if isinstance(exc, services.BookingError):
        return Response(services.error_body(exc), status=exc.status)
    response = drf_exception_handler(exc, context)
    if response is not None:
        detail = response.data
        response.data = {"error": {"code": "invalid_request", "message": "Request was not valid", "details": detail}}
    return response


class HoldIn(serializers.Serializer):
    seat_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), min_length=1, max_length=50)
    email = serializers.EmailField()


class ConfirmIn(serializers.Serializer):
    payment_token = serializers.CharField(max_length=64)


class SectionIn(serializers.Serializer):
    name = serializers.CharField(max_length=20)
    rows = serializers.IntegerField(min_value=1, max_value=26)
    seats_per_row = serializers.IntegerField(min_value=1, max_value=100)
    price_cents = serializers.IntegerField(min_value=0)


class EventIn(serializers.Serializer):
    name = serializers.CharField(max_length=200)
    venue = serializers.CharField(max_length=200)
    starts_at = serializers.DateTimeField()
    sections = SectionIn(many=True, allow_empty=False)


class EventList(APIView):
    def get(self, request):
        events = Event.objects.values("id", "name", "venue", "starts_at")
        return Response({"events": list(events)})

    def post(self, request):
        token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if not hmac.compare_digest(token, settings.ADMIN_TOKEN):
            return Response({"error": {"code": "unauthorized", "message": "Admin token required"}}, status=401)
        data = EventIn(data=request.data)
        data.is_valid(raise_exception=True)
        return Response(services.create_event(**data.validated_data), status=201)


class SeatMap(APIView):
    def get(self, request, event_id):
        seats = services.seat_map(event_id)
        return Response({"event_id": event_id, "seats": seats})


class EventStats(APIView):
    def get(self, request, event_id):
        return Response(services.stats(event_id))


class HoldCreate(APIView):
    def post(self, request, event_id):
        allowed, retry_after = ratelimit.check(
            "hold", ratelimit.client_ip(request), settings.HOLD_RATE_LIMIT, settings.HOLD_RATE_WINDOW_SECONDS
        )
        if not allowed:
            resp = Response({"error": {"code": "rate_limited", "message": "Too many hold attempts"}}, status=429)
            resp["Retry-After"] = str(retry_after)
            return resp
        data = HoldIn(data=request.data)
        data.is_valid(raise_exception=True)
        hold = services.create_hold(event_id, data.validated_data["seat_ids"], data.validated_data["email"])
        return Response(hold, status=201)


class HoldDetail(APIView):
    def get(self, request, hold_id):
        return Response(services.get_hold(hold_id))

    def delete(self, request, hold_id):
        return Response(services.release_hold(hold_id))


class HoldConfirm(APIView):
    def post(self, request, hold_id):
        data = ConfirmIn(data=request.data)
        data.is_valid(raise_exception=True)
        result = services.confirm_hold(
            hold_id, data.validated_data["payment_token"], request.headers.get("Idempotency-Key", "")
        )
        return Response(result.body, status=result.status)


class BookingDetail(APIView):
    def get(self, request, booking_id):
        return Response(services.get_booking(booking_id))


def healthz(request):
    return JsonResponse({"status": "ok"})


def readyz(request):
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
    except Exception as exc:  # noqa: BLE001
        log.error("not_ready", extra={"error": str(exc)})
        return JsonResponse({"status": "db_unavailable"}, status=503)
    return JsonResponse({"status": "ready"})


def metrics_view(request):
    return HttpResponse(metrics.render(), content_type="text/plain; version=0.0.4")
