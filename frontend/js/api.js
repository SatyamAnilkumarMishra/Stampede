import { getToken, clearAuth } from "./auth.js";

const ERROR_MESSAGES = {
  SOLD_OUT: "This ticket tier is completely sold out.",
  INSUFFICIENT_STOCK: "Not enough tickets remain for that quantity.",
  USER_LIMIT_EXCEEDED: "You have reached the per-user ticket limit for this event.",
  ACTIVE_HOLD_EXISTS: "You already have an active hold on this tier.",
  EVENT_NOT_ON_SALE: "This event is not currently on sale.",
  NOT_ADMITTED: "Please join the waiting room and wait for admission first.",
  RATE_LIMITED: "Too many requests. Please wait a moment and try again.",
  INVALID_CREDENTIALS: "Invalid email or password.",
  EMAIL_TAKEN: "An account with that email already exists.",
  HOLD_NOT_FOUND: "Your hold has expired or been released.",
};

export function newIdempotencyKey() {
  return crypto.randomUUID();
}

export async function apiFetch(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (!headers.has("Content-Type") && options.body && typeof options.body === "string") {
    headers.set("Content-Type", "application/json");
  }
  const token = getToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const res = await fetch(`/api${path}`, {
    ...options,
    headers,
  });

  if (res.status === 204) {
    return null;
  }

  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }

  if (!res.ok) {
    if (res.status === 401) {
      clearAuth();
    }
    const errObj = data && data.error ? data.error : {};
    const code = errObj.code || `HTTP_${res.status}`;
    const friendly = ERROR_MESSAGES[code] || errObj.message || `Request failed (${res.status})`;
    const err = new Error(friendly);
    err.code = code;
    err.status = res.status;
    throw err;
  }

  return data;
}
