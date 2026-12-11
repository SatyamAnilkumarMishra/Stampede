import { apiFetch, newIdempotencyKey } from "../api.js";
import { getUser } from "../auth.js";
import { renderSparkline } from "../charts.js";
import {
  availabilityBar,
  formatMoney,
  pollWithVisibility,
  renderNav,
  showToast,
  statusChip,
} from "../ui.js";

renderNav("event.html");

const params = new URLSearchParams(window.location.search);
const eventId = params.get("id");
const headerEl = document.getElementById("eventHeader");
const tiersGrid = document.getElementById("tiersGrid");
const wrPanel = document.getElementById("waitingRoomPanel");
const wrStatusText = document.getElementById("wrStatusText");
const joinWrBtn = document.getElementById("joinWrBtn");
const holdPanel = document.getElementById("holdPanel");
const holdSummary = document.getElementById("holdSummary");
const checkoutBtn = document.getElementById("checkoutBtn");
const releaseHoldBtn = document.getElementById("releaseHoldBtn");
const orderStatusText = document.getElementById("orderStatusText");

let admissionToken = null;
let activeHold = null;
let activeOrderId = null;

async function refreshEvent() {
  if (!eventId) return;
  try {
    const [ev, pricing] = await Promise.all([
      apiFetch(`/events/${encodeURIComponent(eventId)}`),
      apiFetch(`/events/${encodeURIComponent(eventId)}/pricing`).catch(() => null),
    ]);

    headerEl.textContent = "";
    const h1 = document.createElement("h1");
    h1.textContent = ev.name;
    headerEl.appendChild(h1);
    headerEl.appendChild(statusChip(ev.status));
    const sub = document.createElement("p");
    sub.className = "muted";
    sub.textContent = `${ev.venue} • Limit ${ev.per_user_ticket_limit} per user`;
    headerEl.appendChild(sub);

    if (ev.waiting_room_enabled && getUser()) {
      wrPanel.classList.remove("hidden");
      await refreshWaitingRoom();
    }

    const historyByTier = {};
    if (pricing && pricing.tiers) {
      for (const pt of pricing.tiers) {
        historyByTier[pt.tier_id] = pt.history || [];
      }
    }

    tiersGrid.textContent = "";
    for (const tier of ev.tiers || []) {
      const card = document.createElement("div");
      card.className = "card";

      const title = document.createElement("h3");
      title.textContent = tier.name;
      card.appendChild(title);

      const price = document.createElement("p");
      const currentPrice = tier.current_price_cents || tier.base_price_cents;
      price.textContent = `${formatMoney(currentPrice)} (${Number(tier.multiplier || 1).toFixed(2)}x)`;
      card.appendChild(price);

      const avail = tier.available ?? tier.total_quantity;
      const availText = document.createElement("p");
      availText.className = "muted";
      availText.textContent = `${avail} / ${tier.total_quantity} available`;
      card.appendChild(availText);
      card.appendChild(availabilityBar(avail, tier.total_quantity));

      const sparkBox = document.createElement("div");
      sparkBox.style.margin = "10px 0";
      renderSparkline(sparkBox, historyByTier[tier.id] || []);
      card.appendChild(sparkBox);

      if (avail > 0) {
        const qtyInput = document.createElement("input");
        qtyInput.type = "number";
        qtyInput.min = "1";
        qtyInput.max = String(ev.per_user_ticket_limit || 4);
        qtyInput.value = "1";
        card.appendChild(qtyInput);

        const holdBtn = document.createElement("button");
        holdBtn.className = "btn";
        holdBtn.textContent = "Hold Tickets";
        holdBtn.addEventListener("click", async () => {
          holdBtn.disabled = true;
          try {
            const headers = { "Idempotency-Key": newIdempotencyKey() };
            if (admissionToken) headers["X-Admission-Token"] = admissionToken;
            const hold = await apiFetch(`/events/${encodeURIComponent(eventId)}/holds`, {
              method: "POST",
              headers,
              body: JSON.stringify({ tier_id: tier.id, quantity: Number(qtyInput.value) }),
            });
            activeHold = hold;
            activeOrderId = null;
            showToast("Hold created! Complete checkout before expiry.");
            renderActiveHold();
          } catch (err) {
            showToast(err.message, "err");
          } finally {
            holdBtn.disabled = false;
          }
        });
        card.appendChild(holdBtn);
      } else {
        const waitBtn = document.createElement("button");
        waitBtn.className = "btn btn-secondary";
        waitBtn.textContent = "Join Waitlist";
        waitBtn.addEventListener("click", async () => {
          waitBtn.disabled = true;
          try {
            const res = await apiFetch(`/events/${encodeURIComponent(eventId)}/waitlist`, {
              method: "POST",
              body: JSON.stringify({ tier_id: tier.id, quantity: 1 }),
            });
            showToast(`Joined waitlist at position #${res.position}`);
          } catch (err) {
            showToast(err.message, "err");
          } finally {
            waitBtn.disabled = false;
          }
        });
        card.appendChild(waitBtn);
      }

      tiersGrid.appendChild(card);
    }
  } catch (err) {
    showToast(err.message, "err");
  }
}

async function refreshWaitingRoom() {
  try {
    const st = await apiFetch(`/events/${encodeURIComponent(eventId)}/waiting-room/status`);
    if (st.state === "admitted") {
      admissionToken = st.admission_token;
      wrStatusText.textContent = "Admitted! You can now hold tickets.";
      joinWrBtn.classList.add("hidden");
    } else if (st.state === "queued") {
      wrStatusText.textContent = `Queued at position #${st.position} (ETA ~${st.eta_seconds}s)`;
      joinWrBtn.disabled = true;
    } else {
      wrStatusText.textContent = "Not in waiting room yet.";
      joinWrBtn.disabled = false;
    }
  } catch {
    // ignore if unauthenticated
  }
}

joinWrBtn.addEventListener("click", async () => {
  joinWrBtn.disabled = true;
  try {
    const res = await apiFetch(`/events/${encodeURIComponent(eventId)}/waiting-room/join`, {
      method: "POST",
    });
    showToast(`Joined waiting room (#${res.position})`);
    await refreshWaitingRoom();
  } catch (err) {
    showToast(err.message, "err");
    joinWrBtn.disabled = false;
  }
});

function renderActiveHold() {
  if (!activeHold) {
    holdPanel.classList.add("hidden");
    return;
  }
  holdPanel.classList.remove("hidden");
  holdSummary.textContent = `Holding ${activeHold.quantity} ticket(s) at locked price ${formatMoney(activeHold.unit_price_cents)} each (Total: ${formatMoney(activeHold.total_cents)})`;
}

checkoutBtn.addEventListener("click", async () => {
  if (!activeHold) return;
  checkoutBtn.disabled = true;
  try {
    const order = await apiFetch(`/holds/${encodeURIComponent(activeHold.hold_id)}/checkout`, {
      method: "POST",
      headers: { "Idempotency-Key": newIdempotencyKey() },
    });
    activeOrderId = order.id;
    orderStatusText.textContent = `Order ${order.id} status: ${order.status}`;
    showToast("Checkout submitted! Waiting for payment confirmation.");
  } catch (err) {
    showToast(err.message, "err");
  } finally {
    checkoutBtn.disabled = false;
  }
});

releaseHoldBtn.addEventListener("click", async () => {
  if (!activeHold) return;
  try {
    await apiFetch(`/holds/${encodeURIComponent(activeHold.hold_id)}`, { method: "DELETE" });
    activeHold = null;
    renderActiveHold();
    showToast("Hold released.");
    refreshEvent();
  } catch (err) {
    showToast(err.message, "err");
  }
});

pollWithVisibility(async () => {
  await refreshEvent();
  if (activeOrderId) {
    try {
      const ord = await apiFetch(`/orders/${encodeURIComponent(activeOrderId)}`);
      orderStatusText.textContent = `Order ${ord.id} status: ${ord.status}`;
    } catch {
      // ignore
    }
  }
}, 2000);
