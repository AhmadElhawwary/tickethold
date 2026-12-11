"""Real-browser version of the main flow (Playwright + pytest).

Run against a live server:
    pip install pytest playwright && python -m playwright install chromium
    BASE_URL=http://127.0.0.1:8000 pytest e2e/test_browser.py
"""
import os
import time
import uuid

import httpx
import pytest
from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8000")
ADMIN = os.environ.get("ADMIN_TOKEN", "dev-admin-token")


@pytest.fixture(scope="module")
def event_id():
    r = httpx.post(
        f"{BASE}/api/events",
        headers={"Authorization": f"Bearer {ADMIN}"},
        json={
            "name": f"Browser E2E {uuid.uuid4().hex[:6]}",
            "venue": "Test Hall",
            "starts_at": "2030-05-01T19:00:00Z",
            "sections": [{"name": "VIP", "rows": 1, "seats_per_row": 6, "price_cents": 150000}],
        },
    )
    r.raise_for_status()
    return r.json()["id"]


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def seat(page, label):
    return page.locator(f'#seatmap button[data-label="{label}"]')


def test_two_buyers_one_seat_then_checkout(browser, event_id):
    a = browser.new_context().new_page()
    b = browser.new_context().new_page()
    a.goto(f"{BASE}/events/{event_id}/")
    b.goto(f"{BASE}/events/{event_id}/")

    seat(a, "VIP-A1").click()
    seat(a, "VIP-A2").click()
    seat(b, "VIP-A2").click()

    a.fill("#email", "buyer.a@example.com")
    a.click("#hold-btn")
    expect(a.locator("#held-list")).to_have_text("VIP-A1, VIP-A2")

    b.fill("#email", "buyer.b@example.com")
    b.click("#hold-btn")
    expect(b.locator("#message")).to_contain_text("someone just took: VIP-A2")
    expect(seat(b, "VIP-A2")).to_have_attribute("data-status", "held")

    a.select_option("#card", "tok_decline")
    a.click("#pay-btn")
    expect(a.locator("#message")).to_contain_text("declined")

    a.select_option("#card", "tok_visa")
    a.click("#pay-btn")
    a.wait_for_url(f"{BASE}/bookings/**")
    expect(a.locator('[data-field="Seats"]')).to_have_text("VIP-A1, VIP-A2")
    expect(a.locator('[data-field="Confirmation email"]')).to_have_text("sent", timeout=15000)

    expect(seat(b, "VIP-A1")).to_have_attribute("data-status", "sold", timeout=8000)


def test_release_frees_seat(browser, event_id):
    page = browser.new_context().new_page()
    page.goto(f"{BASE}/events/{event_id}/")
    seat(page, "VIP-A5").click()
    page.fill("#email", "c@example.com")
    page.click("#hold-btn")
    expect(page.locator("#step-pay")).to_be_visible()
    page.click("#release-btn")
    expect(seat(page, "VIP-A5")).to_have_attribute("data-status", "available")
