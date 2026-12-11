import { apiFetch } from "../api.js";
import { formatMoney, renderNav, showToast, statusChip } from "../ui.js";

renderNav("organizer.html");

const form = document.getElementById("createEventForm");
const listEl = document.getElementById("orgEventsList");

async function loadOrganizerEvents() {
  try {
    const events = await apiFetch("/events");
    listEl.textContent = "";
    for (const ev of events) {
      const box = document.createElement("div");
      box.style.borderBottom = "1px solid var(--border)";
      box.style.padding = "10px 0";

      const title = document.createElement("strong");
      title.textContent = `${ev.name} `;
      box.appendChild(title);
      box.appendChild(statusChip(ev.status));

      const statsEl = document.createElement("p");
      statsEl.className = "muted";
      statsEl.textContent = "Loading stats...";
      box.appendChild(statsEl);

      apiFetch(`/organizer/events/${encodeURIComponent(ev.id)}/stats`)
        .then((s) => {
          statsEl.textContent = `Sold: ${s.sold} | Held: ${s.held} | Available: ${s.available} | Revenue: ${formatMoney(s.revenue_cents)}`;
        })
        .catch(() => {
          statsEl.textContent = `${ev.venue}`;
        });

      const actions = document.createElement("div");
      actions.className = "row";
      for (const action of ["publish", "pause", "resume", "cancel"]) {
        const btn = document.createElement("button");
        btn.className = "btn btn-secondary";
        btn.textContent = action;
        btn.addEventListener("click", async () => {
          try {
            await apiFetch(`/events/${encodeURIComponent(ev.id)}/${action}`, { method: "POST" });
            showToast(`Event ${action}ed`);
            loadOrganizerEvents();
          } catch (err) {
            showToast(err.message, "err");
          }
        });
        actions.appendChild(btn);
      }
      box.appendChild(actions);
      listEl.appendChild(box);
    }
  } catch (err) {
    showToast(err.message, "err");
  }
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = document.getElementById("createEvBtn");
  btn.disabled = true;
  const now = Date.now();
  try {
    await apiFetch("/events", {
      method: "POST",
      body: JSON.stringify({
        name: document.getElementById("evName").value.trim(),
        venue: document.getElementById("evVenue").value.trim(),
        starts_at: new Date(now + 7 * 86400_000).toISOString(),
        sale_starts_at: new Date(now + 60_000).toISOString(),
        sale_ends_at: new Date(now + 6 * 86400_000).toISOString(),
        waiting_room_enabled: document.getElementById("wrEnabled").checked,
        tiers: [
          {
            name: document.getElementById("tierName").value.trim(),
            total_quantity: Number(document.getElementById("tierQty").value),
            base_price_cents: Number(document.getElementById("tierPrice").value),
          },
        ],
      }),
    });
    showToast("Draft event created!");
    form.reset();
    loadOrganizerEvents();
  } catch (err) {
    showToast(err.message, "err");
  } finally {
    btn.disabled = false;
  }
});

loadOrganizerEvents();
