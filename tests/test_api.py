from django.core.cache import cache
from django.test import TestCase, override_settings

from .helpers import make_event


@override_settings(ALLOWED_HOSTS=["testserver"])
class ApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.event_id, self.seats = make_event()

    def post(self, url, data, **headers):
        return self.client.post(url, data, content_type="application/json", headers=headers)

    def test_full_flow_over_http(self):
        hold = self.post(f"/api/events/{self.event_id}/holds", {"seat_ids": self.seats[:2], "email": "a@example.com"})
        self.assertEqual(hold.status_code, 201)
        hold_id = hold.json()["id"]
        confirm = self.post(f"/api/holds/{hold_id}/confirm", {"payment_token": "tok_visa"}, **{"Idempotency-Key": "abc"})
        self.assertEqual(confirm.status_code, 201)
        booking = self.client.get(f"/api/bookings/{confirm.json()['booking_id']}")
        self.assertEqual(booking.json()["confirmation_email"], "pending")

    def test_confirm_requires_idempotency_key(self):
        hold = self.post(f"/api/events/{self.event_id}/holds", {"seat_ids": self.seats[:1], "email": "a@example.com"}).json()
        resp = self.post(f"/api/holds/{hold['id']}/confirm", {"payment_token": "tok_visa"})
        self.assertEqual(resp.status_code, 400)

    def test_validation_errors_use_one_error_shape(self):
        resp = self.post(f"/api/events/{self.event_id}/holds", {"seat_ids": [], "email": "nope"})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"]["code"], "invalid_request")

    @override_settings(HOLD_RATE_LIMIT=3)
    def test_rate_limit(self):
        codes = [
            self.post(f"/api/events/{self.event_id}/holds", {"seat_ids": [self.seats[i]], "email": "a@example.com"}).status_code
            for i in range(5)
        ]
        self.assertEqual(codes, [201, 201, 201, 429, 429])

    def test_admin_create_event_needs_token(self):
        body = {"name": "X", "venue": "Y", "starts_at": "2030-01-01T19:00:00Z",
                "sections": [{"name": "A", "rows": 1, "seats_per_row": 3, "price_cents": 100}]}
        self.assertEqual(self.post("/api/events", body).status_code, 401)
        resp = self.post("/api/events", body, Authorization="Bearer dev-admin-token")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.json()["seats"], 3)

    def test_ops_endpoints(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.assertEqual(self.client.get("/readyz").status_code, 200)
        metrics = self.client.get("/metrics").content.decode()
        self.assertIn('tickethold_seats{status="available"} 10.0', metrics)

    def test_request_id_is_echoed(self):
        resp = self.client.get("/healthz", headers={"X-Request-ID": "trace-123"})
        self.assertEqual(resp["X-Request-ID"], "trace-123")
        resp = self.client.get("/healthz", headers={"X-Request-ID": "bad id with spaces"})
        self.assertNotEqual(resp["X-Request-ID"], "bad id with spaces")

    def test_pages_render(self):
        self.assertContains(self.client.get("/"), "Test Night")
        self.assertContains(self.client.get(f"/events/{self.event_id}/"), "seatmap")
