import { getUser, clearAuth } from "./auth.js";

export function formatMoney(cents) {
  return `$${(Number(cents || 0) / 100).toFixed(2)}`;
}

export function showToast(message, kind = "ok") {
  let box = document.querySelector(".toast-box");
  if (!box) {
    box = document.createElement("div");
    box.className = "toast-box";
    document.body.appendChild(box);
  }
  const toast = document.createElement("div");
  toast.className = `toast ${kind}`;
  toast.textContent = message;
  box.appendChild(toast);
  setTimeout(() => toast.remove(), 4000);
}

export function statusChip(status) {
  const span = document.createElement("span");
  const s = String(status || "").toLowerCase();
  let cls = "chip";
  if (["on_sale", "confirmed", "admitted", "pass", "completed"].includes(s)) {
    cls += " chip-ok";
  } else if (["scheduled", "queued", "pending_payment", "paused", "running"].includes(s)) {
    cls += " chip-warn";
  } else if (["sold_out", "failed", "cancelled", "timed_out", "fail"].includes(s)) {
    cls += " chip-err";
  }
  span.className = cls;
  span.textContent = s.replaceAll("_", " ");
  return span;
}

export function availabilityBar(available, total) {
  const wrap = document.createElement("div");
  const track = document.createElement("div");
  track.className = "bar-track";
  const fill = document.createElement("div");
  fill.className = "bar-fill";
  const pct = total > 0 ? Math.max(0, Math.min(100, (available / total) * 100)) : 0;
  fill.style.width = `${pct.toFixed(1)}%`;
  track.appendChild(fill);
  wrap.appendChild(track);
  return wrap;
}

export function renderNav(activePath = "") {
  const header = document.getElementById("topnav");
  if (!header) return;
  header.textContent = "";

  const brand = document.createElement("a");
  brand.href = "/index.html";
  brand.className = "brand";
  brand.textContent = "Stampede";
  header.appendChild(brand);

  const nav = document.createElement("nav");
  nav.className = "nav-links";

  const user = getUser();
  const links = [{ href: "/index.html", label: "Events" }];
  if (user) {
    links.push({ href: "/orders.html", label: "My Orders" });
    if (user.role === "organizer" || user.role === "admin") {
      links.push({ href: "/organizer.html", label: "Organizer" });
    }
    if (user.role === "admin") {
      links.push({ href: "/admin.html", label: "Admin" });
      links.push({ href: "/simulator.html", label: "Simulator" });
    }
  } else {
    links.push({ href: "/login.html", label: "Login" });
  }

  for (const item of links) {
    const a = document.createElement("a");
    a.href = item.href;
    a.textContent = item.label;
    if (activePath && item.href.endsWith(activePath)) {
      a.className = "active";
    }
    nav.appendChild(a);
  }

  if (user) {
    const badge = document.createElement("span");
    badge.className = "muted";
    badge.textContent = `${user.email} (${user.role})`;
    nav.appendChild(badge);

    const logoutBtn = document.createElement("button");
    logoutBtn.className = "btn btn-secondary";
    logoutBtn.textContent = "Logout";
    logoutBtn.addEventListener("click", () => {
      clearAuth();
      window.location.href = "/login.html";
    });
    nav.appendChild(logoutBtn);
  }

  header.appendChild(nav);
}

export function pollWithVisibility(fn, intervalMs = 1500) {
  let timer = null;
  const start = () => {
    if (timer) return;
    timer = setInterval(() => {
      if (document.visibilityState !== "hidden") {
        fn();
      }
    }, intervalMs);
  };
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "hidden") {
      fn();
    }
  });
  fn();
  start();
  return () => clearInterval(timer);
}
