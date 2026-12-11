import { apiFetch } from "../api.js";
import { renderNav, statusChip, formatMoney, showToast } from "../ui.js";

renderNav("index.html");

const grid = document.getElementById("eventsGrid");
const filterEl = document.getElementById("statusFilter");

async function loadEvents() {
  try {
    const status = filterEl.value;
    const qs = status ? `?status=${encodeURIComponent(status)}` : "";
    const events = await apiFetch(`/events${qs}`);
    grid.textContent = "";

    if (!events || events.length === 0) {
      const empty = document.createElement("p");
      empty.className = "muted";
      empty.textContent = "No events found.";
      grid.appendChild(empty);
      return;
    }

    for (const ev of events) {
      const card = document.createElement("div");
      card.className = "card";

      const title = document.createElement("h3");
      title.textContent = ev.name;
      card.appendChild(title);

      card.appendChild(statusChip(ev.status));

      const meta = document.createElement("p");
      meta.className = "muted";
      meta.textContent = `${ev.venue} • Starts ${new Date(ev.starts_at).toLocaleString()}`;
      card.appendChild(meta);

      const prices = (ev.tiers || []).map((t) => t.current_price_cents || t.base_price_cents);
      if (prices.length > 0) {
        const priceEl = document.createElement("p");
        priceEl.textContent = `From ${formatMoney(Math.min(...prices))}`;
        card.appendChild(priceEl);
      }

      const link = document.createElement("a");
      link.href = `/event.html?id=${encodeURIComponent(ev.id)}`;
      link.className = "btn";
      link.textContent = "View Tickets";
      card.appendChild(link);

      grid.appendChild(card);
    }
  } catch (err) {
    showToast(err.message, "err");
  }
}

filterEl.addEventListener("change", loadEvents);
loadEvents();
