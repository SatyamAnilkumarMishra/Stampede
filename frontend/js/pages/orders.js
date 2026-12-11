import { apiFetch } from "../api.js";
import { formatMoney, pollWithVisibility, renderNav, showToast, statusChip } from "../ui.js";

renderNav("orders.html");

const tbody = document.getElementById("ordersBody");

async function loadOrders() {
  try {
    const data = await apiFetch("/orders");
    tbody.textContent = "";
    const items = data.items || [];
    if (items.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 6;
      td.className = "muted";
      td.textContent = "No orders yet.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    for (const o of items) {
      const tr = document.createElement("tr");
      for (const val of [
        o.id,
        String(o.quantity),
        formatMoney(o.unit_price_cents),
        formatMoney(o.total_cents),
      ]) {
        const td = document.createElement("td");
        td.textContent = val;
        tr.appendChild(td);
      }
      const statusTd = document.createElement("td");
      statusTd.appendChild(statusChip(o.status));
      tr.appendChild(statusTd);

      const dateTd = document.createElement("td");
      dateTd.textContent = new Date(o.created_at).toLocaleString();
      tr.appendChild(dateTd);

      tbody.appendChild(tr);
    }
  } catch (err) {
    showToast(err.message, "err");
  }
}

pollWithVisibility(loadOrders, 3000);
