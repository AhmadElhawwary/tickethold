// End-to-end test of the website itself, without a real browser.
//
// It loads the real pages from a running server, runs the real app.js in
// jsdom (scripts, timers, fetch, sessionStorage) and clicks the real buttons,
// as two buyers in two separate "tabs". Every API call goes over HTTP to the
// live server, and the worker process must be running for the email check.
//
// Usage: BASE_URL=http://127.0.0.1:8000 HOLD_TTL_SECONDS=15 node ui_flow.mjs
// (HOLD_TTL_SECONDS must match the server's setting; the expiry check waits for it.)
import { JSDOM, VirtualConsole } from "jsdom";
import { webcrypto } from "node:crypto";

const BASE = process.env.BASE_URL || "http://127.0.0.1:8000";
const TTL = Number(process.env.HOLD_TTL_SECONDS || 15);
const results = [];
let failed = false;

function check(name, ok, detail = "") {
  results.push(`${ok ? "PASS" : "FAIL"}  ${name}${detail ? "  (" + detail + ")" : ""}`);
  if (!ok) failed = true;
}

async function waitFor(fn, { timeout = 8000, every = 100, what = "condition" } = {}) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    const v = await fn();
    if (v) return v;
    await new Promise((r) => setTimeout(r, every));
  }
  throw new Error(`timed out waiting for ${what}`);
}

// Opens a page like a browser tab: real HTML, real scripts, fetch over HTTP.
async function openTab(path, label) {
  const calls = [];
  const navigations = [];
  const vc = new VirtualConsole();
  vc.on("jsdomError", (e) => {
    if (!String(e.message).includes("navigation")) console.error(`[${label}] page error:`, e.message);
  });
  vc.on("error", (...a) => console.error(`[${label}] console.error:`, ...a));
  const html = await (await fetch(BASE + path)).text();
  const dom = new JSDOM(html, {
    url: BASE + path,
    runScripts: "dangerously",
    resources: "usable",
    pretendToBeVisual: true,
    virtualConsole: vc,
    beforeParse(window) {
      window.fetch = async (url, opts = {}) => {
        const res = await fetch(new URL(url, window.location.href), opts);
        const text = await res.text();
        calls.push({ url: String(url), method: opts.method || "GET", status: res.status, body: text });
        return new Response(text, { status: res.status, headers: res.headers }); // Node's Response; jsdom has none
      };
      if (!window.crypto?.randomUUID) Object.defineProperty(window, "crypto", { value: webcrypto });
    },
  });
  await new Promise((r) => dom.window.addEventListener("load", r));
  return { dom, doc: dom.window.document, win: dom.window, calls, navigations };
}

const $ = (tab, sel) => tab.doc.querySelector(sel);
const seatBtn = (tab, label) => tab.doc.querySelector(`#seatmap button[data-label="${label}"]`);
const msg = (tab) => $(tab, "#message").textContent;

async function main() {
  // Fresh event so reruns don't collide with earlier data.
  const created = await fetch(BASE + "/api/events", {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: "Bearer " + (process.env.ADMIN_TOKEN || "dev-admin-token") },
    body: JSON.stringify({
      name: "E2E Concert " + Date.now(), venue: "Test Hall", starts_at: "2030-05-01T19:00:00Z",
      sections: [{ name: "VIP", rows: 1, seats_per_row: 6, price_cents: 150000 }, { name: "Main", rows: 2, seats_per_row: 8, price_cents: 60000 }],
    }),
  }).then((r) => r.json());
  const eventPath = `/events/${created.id}/`;

  // 1. Home page links to the event.
  const home = await openTab("/", "home");
  const link = [...home.doc.querySelectorAll('[data-testid="event-link"]')].find((a) => a.getAttribute("href") === eventPath);
  check("home page lists the new event", !!link);
  home.win.close();

  // 2. Two buyers open the event page at the same time.
  const a = await openTab(eventPath, "buyer A");
  const b = await openTab(eventPath, "buyer B");
  await waitFor(() => seatBtn(a, "VIP-A1") && seatBtn(b, "VIP-A1"), { what: "seat maps" });
  check("seat map renders all seats", a.doc.querySelectorAll("#seatmap button").length === 22, `${a.doc.querySelectorAll("#seatmap button").length} seats`);
  check("VIP section is drawn first", a.doc.querySelector(".section-title").textContent.startsWith("VIP"));

  // 3. Both pick VIP-A2; A also picks VIP-A1.
  seatBtn(a, "VIP-A1").click();
  seatBtn(a, "VIP-A2").click();
  seatBtn(b, "VIP-A2").click();
  check("picked seats show as selected", seatBtn(a, "VIP-A1").dataset.status === "selected" && seatBtn(a, "VIP-A2").dataset.status === "selected");
  check("hold button enabled after picking", !$(a, "#hold-btn").disabled);
  check("panel shows picks and total", $(a, "#picked").textContent.includes("VIP-A1, VIP-A2") && $(a, "#picked").textContent.includes("3,000.00"), $(a, "#picked").textContent);

  // 4. Hold without email is refused in the page.
  $(a, "#hold-btn").click();
  check("email is required", msg(a).includes("email"));

  // 5. A holds first.
  $(a, "#email").value = "buyer.a@example.com";
  $(a, "#hold-btn").click();
  await waitFor(() => !$(a, "#step-pay").hidden, { what: "A's payment step" });
  check("A gets the payment step", true);
  check("held seats listed", $(a, "#held-list").textContent === "VIP-A1, VIP-A2", $(a, "#held-list").textContent);
  await waitFor(() => /^\d\d:\d\d$/.test($(a, "#countdown").textContent) && $(a, "#countdown").textContent !== "00:00", { what: "countdown" });
  check("countdown is running", true, $(a, "#countdown").textContent);

  // 6. B, who had VIP-A2 selected before the poll caught up, tries to hold it.
  $(b, "#email").value = "buyer.b@example.com";
  $(b, "#hold-btn").click();
  await waitFor(() => msg(b).includes("someone just took"), { what: "B's conflict message" });
  check("B is told the seat was just taken", msg(b).includes("VIP-A2"), msg(b));
  await waitFor(() => seatBtn(b, "VIP-A1").dataset.status === "held", { what: "B's map refresh" });
  check("B's map shows A's seats as held and not clickable", seatBtn(b, "VIP-A2").dataset.status === "held" && seatBtn(b, "VIP-A2").disabled);

  // 7. A's first card is declined; seats stay held.
  $(a, "#card").value = "tok_decline";
  $(a, "#pay-btn").click();
  await waitFor(() => msg(a).includes("declined"), { what: "decline message" });
  check("declined card shows a clear message and keeps the hold", !$(a, "#step-pay").hidden, msg(a));

  // 8. A pays with the good card; double-clicking Pay sends only one request.
  $(a, "#card").value = "tok_visa";
  const before = a.calls.filter((c) => c.url.endsWith("/confirm")).length;
  $(a, "#pay-btn").click();
  $(a, "#pay-btn").click();
  const confirm = await waitFor(() => a.calls.find((c) => c.url.endsWith("/confirm") && c.status === 201), { what: "successful confirm" });
  await new Promise((r) => setTimeout(r, 300));
  const sent = a.calls.filter((c) => c.url.endsWith("/confirm")).length - before;
  check("double-click on Pay sends one request", sent === 1, `${sent} request(s)`);
  const booking = JSON.parse(confirm.body);
  check("payment creates a booking for both seats", booking.seats.join(",") === "VIP-A1,VIP-A2" && booking.total_cents === 300000);

  // 9. Booking page shows the booking, and the worker sends the email.
  const page = await openTab(`/bookings/${booking.booking_id}/`, "booking page");
  await waitFor(() => page.doc.querySelector('[data-field="Confirmation email"]')?.textContent === "sent", { timeout: 15000, what: "confirmation email" });
  check("booking page shows seats and total", page.doc.querySelector('[data-field="Seats"]').textContent === "VIP-A1, VIP-A2" && page.doc.querySelector('[data-field="Total"]').textContent.includes("3,000.00"));
  check("worker delivered the confirmation email", true);
  page.win.close();

  // 10. Everyone else now sees the seats as sold.
  await waitFor(() => seatBtn(b, "VIP-A1").dataset.status === "sold", { what: "sold seats on B's map" });
  check("B's map shows the seats as sold", true);

  // 11. B holds a seat, then releases it.
  seatBtn(b, "Main-A3").click();
  $(b, "#hold-btn").click();
  await waitFor(() => !$(b, "#step-pay").hidden, { what: "B's payment step" });
  $(b, "#release-btn").click();
  await waitFor(() => msg(b) === "Seats released." && seatBtn(b, "Main-A3")?.dataset.status === "available", { what: "release" });
  check("releasing a hold frees the seat", true);

  // 12. B holds another seat and leaves the page open.
  seatBtn(b, "Main-B1").click();
  $(b, "#hold-btn").click();
  await waitFor(() => !$(b, "#step-pay").hidden, { what: "B's second hold" });
  check("B can hold a different seat", $(b, "#held-list").textContent === "Main-B1");

  // 13. Letting the timer run out releases the seats in the page and on the server.
  console.log(`waiting ${TTL}s for B's hold to run out...`);
  await waitFor(() => msg(b).includes("ran out"), { timeout: (TTL + 10) * 1000, every: 500, what: "expiry message" });
  check("expired hold returns the buyer to seat picking", !$(b, "#step-pick").hidden, msg(b));
  await waitFor(() => seatBtn(a, "Main-B1")?.dataset.status === "available", { timeout: 8000, what: "seat freed for others" });
  check("expired seat is available again for others", true);

  a.win.close();
  b.win.close();
  console.log(results.join("\n"));
  console.log(failed ? "\nE2E FAILED" : `\nE2E PASSED (${results.length} checks)`);
  process.exit(failed ? 1 : 0);
}

main().catch((e) => {
  console.log(results.join("\n"));
  console.error("E2E FAILED:", e.message);
  process.exit(1);
});
