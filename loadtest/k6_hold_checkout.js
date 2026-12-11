import http from "k6/http";
import { check } from "k6";

export const options = {
  vus: 50,
  duration: "20s",
  thresholds: {
    http_req_duration: ["p(95)<150"],
  },
};

const BASE_URL = __ENV.BASE_URL || "http://localhost";
const EVENT_ID = __ENV.EVENT_ID || "";
const TIER_ID = __ENV.TIER_ID || "";
const TOKEN = __ENV.TOKEN || "";

function uuidv4() {
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    const v = c === "x" ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

export default function () {
  const headers = {
    "Content-Type": "application/json",
    Authorization: `Bearer ${TOKEN}`,
    "Idempotency-Key": uuidv4(),
  };

  const holdRes = http.post(
    `${BASE_URL}/api/events/${EVENT_ID}/holds`,
    JSON.stringify({ tier_id: TIER_ID, quantity: 1 }),
    { headers }
  );

  check(holdRes, {
    "hold created or cleanly rejected": (r) =>
      r.status === 201 || r.status === 409 || r.status === 429,
  });

  if (holdRes.status === 201) {
    const holdId = holdRes.json("hold_id");
    const chkRes = http.post(`${BASE_URL}/api/holds/${holdId}/checkout`, null, {
      headers: {
        Authorization: `Bearer ${TOKEN}`,
        "Idempotency-Key": uuidv4(),
      },
    });
    check(chkRes, {
      "checkout accepted": (r) => r.status === 201 || r.status === 202,
    });
  }
}
