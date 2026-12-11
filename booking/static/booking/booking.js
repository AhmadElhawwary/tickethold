(function () {
  const el = document.getElementById("booking");
  const id = el.dataset.bookingId;
  const dl = document.getElementById("booking-details");
  const money = (c) => "EGP " + (c / 100).toLocaleString("en-US", { minimumFractionDigits: 2 });
  async function load() {
    const res = await fetch(`/api/bookings/${id}`);
    if (!res.ok) { dl.innerHTML = "<dt>Not found</dt>"; return; }
    const b = await res.json();
    const rows = [
      ["Booking", b.booking_id], ["Seats", b.seats.join(", ")], ["Total", money(b.total_cents)],
      ["Email", b.email], ["Payment", b.payment_reference],
      ["Confirmation email", b.confirmation_email === "done" ? "sent" : b.confirmation_email === "pending" ? "sending…" : b.confirmation_email],
    ];
    dl.innerHTML = "";
    for (const [k, v] of rows) {
      const dt = document.createElement("dt"); dt.textContent = k;
      const dd = document.createElement("dd"); dd.textContent = v; dd.dataset.field = k;
      dl.append(dt, dd);
    }
    if (b.confirmation_email === "pending") setTimeout(load, 1000);
  }
  load();
})();
