import { apiFetch } from "../api.js";
import { pollWithVisibility, renderNav, showToast, statusChip } from "../ui.js";

renderNav("admin.html");

const statsCards = document.getElementById("statsCards");
const invariantBody = document.getElementById("invariantBody");
const dlqBody = document.getElementById("dlqBody");
const reconcileBtn = document.getElementById("reconcileBtn");

async function loadAdmin() {
  try {
    const [stats, dlq] = await Promise.all([apiFetch("/admin/stats"), apiFetch("/admin/dlq")]);

    statsCards.textContent = "";
    const cardData = [
      ["Active Holds", stats.active_holds],
      ["Unresolved DLQ", stats.unresolved_dlq_count],
      ["Invariant", stats.invariant_passed ? "PASS" : "FAIL"],
      ["Orders", JSON.stringify(stats.orders_by_status)],
    ];
    for (const [label, value] of cardData) {
      const card = document.createElement("div");
      card.className = "card";
      const h = document.createElement("div");
      h.className = "muted";
      h.textContent = label;
      const v = document.createElement("div");
      v.style.fontSize = "1.25rem";
      v.style.fontWeight = "700";
      v.textContent = String(value);
      card.appendChild(h);
      card.appendChild(v);
      statsCards.appendChild(card);
    }

    invariantBody.textContent = "";
    for (const row of stats.invariant || []) {
      const tr = document.createElement("tr");
      for (const val of [row.tier_name, row.available, row.held, row.confirmed, row.expected_total]) {
        const td = document.createElement("td");
        td.textContent = String(val);
        tr.appendChild(td);
      }
      const stTd = document.createElement("td");
      stTd.appendChild(statusChip(row.status));
      tr.appendChild(stTd);
      invariantBody.appendChild(tr);
    }

    dlqBody.textContent = "";
    for (const item of dlq.items || []) {
      const tr = document.createElement("tr");
      for (const val of [
        item.id,
        item.original_topic,
        `${item.error_type}: ${item.error_message}`,
        new Date(item.failed_at).toLocaleString(),
      ]) {
        const td = document.createElement("td");
        td.textContent = String(val);
        tr.appendChild(td);
      }
      const actTd = document.createElement("td");
      if (item.replayed_at) {
        actTd.appendChild(statusChip("replayed"));
      } else {
        const btn = document.createElement("button");
        btn.className = "btn btn-secondary";
        btn.textContent = "Replay";
        btn.addEventListener("click", async () => {
          btn.disabled = true;
          try {
            await apiFetch(`/admin/dlq/${item.id}/replay`, { method: "POST" });
            showToast(`Replayed DLQ #${item.id}`);
            loadAdmin();
          } catch (err) {
            showToast(err.message, "err");
          }
        });
        actTd.appendChild(btn);
      }
      tr.appendChild(actTd);
      dlqBody.appendChild(tr);
    }
  } catch (err) {
    showToast(err.message, "err");
  }
}

reconcileBtn.addEventListener("click", async () => {
  reconcileBtn.disabled = true;
  try {
    const res = await apiFetch("/admin/reconcile", { method: "POST" });
    showToast(`Reconciled (${res.corrections.length} corrections)`);
    loadAdmin();
  } catch (err) {
    showToast(err.message, "err");
  } finally {
    reconcileBtn.disabled = false;
  }
});

pollWithVisibility(loadAdmin, 3000);
