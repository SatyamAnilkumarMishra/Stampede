import { apiFetch } from "../api.js";
import { availabilityBar, renderNav, showToast } from "../ui.js";

renderNav("simulator.html");

const eventSelect = document.getElementById("simEvent");
const simForm = document.getElementById("simForm");
const startBtn = document.getElementById("startSimBtn");
const stopBtn = document.getElementById("stopSimBtn");
const simStatusLine = document.getElementById("simStatusLine");
const stockBarBox = document.getElementById("stockBarBox");
const simMetrics = document.getElementById("simMetrics");
const oversoldBadge = document.getElementById("oversoldBadge");

let currentSimId = null;
let pollTimer = null;

async function loadEvents() {
  try {
    const events = await apiFetch("/events?status=on_sale");
    eventSelect.textContent = "";
    for (const ev of events) {
      const opt = document.createElement("option");
      opt.value = ev.id;
      opt.textContent = ev.name;
      eventSelect.appendChild(opt);
    }
  } catch (err) {
    showToast(err.message, "err");
  }
}

function renderSim(s) {
  simStatusLine.textContent = `Status: ${s.status.toUpperCase()} (${s.stock_remaining} / ${s.total_quantity} remaining)`;
  stockBarBox.textContent = "";
  stockBarBox.appendChild(availabilityBar(s.stock_remaining, s.total_quantity || 1));

  oversoldBadge.textContent = `OVERSOLD: ${s.oversold}`;
  oversoldBadge.classList.toggle("danger", s.oversold > 0);

  simMetrics.textContent = "";
  const pairs = [
    ["Joined", s.joined],
    ["Admitted", s.admitted],
    ["Held", s.held],
    ["Confirmed", s.confirmed],
    ["Failed", s.failed],
    ["Abandoned", s.abandoned],
    ["Rejected", s.rejected],
  ];
  for (const [k, v] of pairs) {
    const box = document.createElement("div");
    box.style.padding = "6px 0";
    const lbl = document.createElement("div");
    lbl.className = "muted";
    lbl.textContent = k;
    const val = document.createElement("strong");
    val.textContent = String(v);
    box.appendChild(lbl);
    box.appendChild(val);
    simMetrics.appendChild(box);
  }
}

async function pollSim() {
  if (!currentSimId) return;
  try {
    const s = await apiFetch(`/admin/simulations/${encodeURIComponent(currentSimId)}`);
    renderSim(s);
    if (s.status !== "running") {
      clearInterval(pollTimer);
      pollTimer = null;
      startBtn.disabled = false;
      stopBtn.disabled = true;
    }
  } catch (err) {
    showToast(err.message, "err");
  }
}

simForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  startBtn.disabled = true;
  try {
    const s = await apiFetch("/admin/simulations", {
      method: "POST",
      body: JSON.stringify({
        event_id: eventSelect.value,
        bot_count: Number(document.getElementById("botCount").value),
        join_spread_seconds: Number(document.getElementById("spreadSec").value),
        payment_failure_rate_override: Number(document.getElementById("failRate").value),
      }),
    });
    currentSimId = s.simulation_id;
    stopBtn.disabled = false;
    renderSim(s);
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(pollSim, 1000);
  } catch (err) {
    showToast(err.message, "err");
    startBtn.disabled = false;
  }
});

stopBtn.addEventListener("click", async () => {
  if (!currentSimId) return;
  try {
    await apiFetch(`/admin/simulations/${encodeURIComponent(currentSimId)}`, { method: "DELETE" });
    showToast("Simulation stopped.");
    if (pollTimer) clearInterval(pollTimer);
    startBtn.disabled = false;
    stopBtn.disabled = true;
  } catch (err) {
    showToast(err.message, "err");
  }
});

loadEvents();
