// Seat picker. No framework: the page polls the seat map every few seconds,
// so seats other buyers take show up without a reload.
(function () {
  const app = document.getElementById("app");
  const eventId = app.dataset.eventId;
  const mapEl = document.getElementById("seatmap");
  const msg = document.getElementById("message");
  const MAX = 8;
  let seats = [];
  let picked = new Set();
  let hold = null;
  let countdownTimer = null;

  function say(text, kind) { msg.textContent = text; msg.className = kind || ""; }
  function money(cents) { return "EGP " + (cents / 100).toLocaleString("en-US", { minimumFractionDigits: 2 }); }
  function newKey() { return (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random()); }

  async function api(path, opts) {
    const res = await fetch(path, Object.assign({ headers: { "Content-Type": "application/json" } }, opts));
    let body = {};
    try { body = await res.json(); } catch (e) { /* empty body */ }
    return { status: res.status, body };
  }

  async function loadSeats() {
    const { status, body } = await api(`/api/events/${eventId}/seats`);
    if (status !== 200) return;
    seats = body.seats;
    // Drop picks that someone else just took.
    for (const s of seats) if (picked.has(s.id) && s.status !== "available") picked.delete(s.id);
    render();
  }

  function render() {
    mapEl.innerHTML = "";
    const bySection = {};
    for (const s of seats) ((bySection[s.section] ||= {})[s.row] ||= []).push(s);
    const order = Object.keys(bySection).sort((a, b) => (a === "VIP" ? -1 : b === "VIP" ? 1 : a.localeCompare(b)));
    for (const section of order) {
      const title = document.createElement("div");
      title.className = "section-title";
      const price = bySection[section][Object.keys(bySection[section])[0]][0].price_cents;
      title.textContent = `${section} · ${money(price)}`;
      mapEl.appendChild(title);
      for (const row of Object.keys(bySection[section]).sort()) {
        const rowEl = document.createElement("div");
        rowEl.className = "row";
        const rowLabel = document.createElement("span");
        rowLabel.className = "row-label";
        rowLabel.textContent = row;
        rowEl.appendChild(rowLabel);
        for (const s of bySection[section][row]) {
          const b = document.createElement("button");
          const mine = hold && hold.seats.some((h) => h.id === s.id);
          const state = picked.has(s.id) || mine ? "selected" : s.status;
          b.className = "seat " + state;
          b.textContent = s.number;
          b.title = `${s.label} · ${money(s.price_cents)} · ${state}`;
          b.dataset.seatId = s.id;
          b.dataset.label = s.label;
          b.dataset.status = state;
          b.disabled = !!hold || (s.status !== "available" && !picked.has(s.id));
          b.addEventListener("click", () => toggle(s));
          rowEl.appendChild(b);
        }
        mapEl.appendChild(rowEl);
      }
    }
    const list = seats.filter((s) => picked.has(s.id));
    document.getElementById("picked").textContent = list.length
      ? list.map((s) => s.label).join(", ") + " · " + money(list.reduce((t, s) => t + s.price_cents, 0))
      : "Click seats on the map (up to 8).";
    document.getElementById("hold-btn").disabled = list.length === 0;
  }

  function toggle(seat) {
    if (picked.has(seat.id)) picked.delete(seat.id);
    else if (picked.size >= MAX) return say(`You can hold up to ${MAX} seats.`, "error");
    else picked.add(seat.id);
    say("");
    render();
  }

  document.getElementById("hold-btn").addEventListener("click", async () => {
    const email = document.getElementById("email").value.trim();
    if (!email) return say("Enter your email first.", "error");
    const { status, body } = await api(`/api/events/${eventId}/holds`, {
      method: "POST", body: JSON.stringify({ seat_ids: [...picked], email }),
    });
    if (status === 201) {
      hold = body; picked.clear(); sessionStorage.setItem("hold:" + eventId, hold.id); showPay();
      say("Seats held. Pay before the timer runs out.", "ok");
    } else if (status === 409) {
      say("Sorry, someone just took: " + labels(body.error.details.seat_ids) + ". Pick other seats.", "error");
      await loadSeats();
    } else if (status === 429) {
      say("Too many attempts. Try again in a minute.", "error");
    } else {
      say(errorText(body), "error");
    }
    render();
  });

  function labels(ids) { return ids.map((id) => (seats.find((s) => s.id === id) || { label: id }).label).join(", "); }
  function errorText(body) { return (body.error && body.error.message) || "Something went wrong."; }

  function showPay() {
    document.getElementById("step-pick").hidden = true;
    document.getElementById("step-pay").hidden = false;
    document.getElementById("held-list").textContent = hold.seats.map((s) => s.label).join(", ");
    document.getElementById("total").textContent = money(hold.total_cents);
    hold.payKey = newKey();
    clearInterval(countdownTimer);
    const end = new Date(hold.expires_at).getTime();
    const tick = () => {
      const left = Math.max(0, Math.round((end - Date.now()) / 1000));
      document.getElementById("countdown").textContent = `${String(Math.floor(left / 60)).padStart(2, "0")}:${String(left % 60).padStart(2, "0")}`;
      if (left === 0) { clearInterval(countdownTimer); resetHold("Your hold ran out and the seats were released."); }
    };
    tick();
    countdownTimer = setInterval(tick, 1000);
  }

  function resetHold(text) {
    hold = null; sessionStorage.removeItem("hold:" + eventId); clearInterval(countdownTimer);
    document.getElementById("step-pick").hidden = false;
    document.getElementById("step-pay").hidden = true;
    say(text, "error");
    loadSeats();
  }

  document.getElementById("pay-btn").addEventListener("click", async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    // One idempotency key per payment attempt: a double click or a retry
    // after a network error replays the same answer instead of charging twice.
    const { status, body } = await api(`/api/holds/${hold.id}/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": hold.payKey },
      body: JSON.stringify({ payment_token: document.getElementById("card").value }),
    });
    btn.disabled = false;
    if (status === 201) {
      sessionStorage.removeItem("hold:" + eventId);
      window.location.href = `/bookings/${body.booking_id}/`;
    } else if (status === 402) {
      hold.payKey = newKey(); // a new attempt with another card gets a new key
      say("Payment declined. Try another card; your seats are still held.", "error");
    } else if (status === 409) {
      resetHold(errorText(body));
    } else {
      say(errorText(body), "error");
    }
  });

  document.getElementById("release-btn").addEventListener("click", async () => {
    await api(`/api/holds/${hold.id}`, { method: "DELETE" });
    resetHold("Seats released.");
    say("Seats released.", "ok");
  });

  async function restoreHold() {
    const id = sessionStorage.getItem("hold:" + eventId);
    if (!id) return;
    const { status, body } = await api(`/api/holds/${id}`);
    if (status === 200 && body.status === "active") { hold = body; showPay(); }
    else sessionStorage.removeItem("hold:" + eventId);
  }

  restoreHold().then(loadSeats);
  setInterval(loadSeats, 3000);
})();
