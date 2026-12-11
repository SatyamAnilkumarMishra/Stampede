import http from "k6/http";
import { check, sleep } from "k6";

export const options = {
  scenarios: {
    waiting_room_burst: {
      executor: "constant-arrival-rate",
      rate: 250,
      timeUnit: "1s",
      duration: "20s",
      preAllocatedVUs: 100,
      maxVUs: 400,
    },
  },
  thresholds: {
    http_req_duration: ["p(95)<200"],
  },
};

const BASE_URL = __ENV.BASE_URL || "http://localhost";
const EVENT_ID = __ENV.EVENT_ID || "";
const TOKEN = __ENV.TOKEN || "";

export default function () {
  const headers = {
    "Content-Type": "application/json",
    Authorization: `Bearer ${TOKEN}`,
  };

  const joinRes = http.post(`${BASE_URL}/api/events/${EVENT_ID}/waiting-room/join`, null, {
    headers,
  });
  check(joinRes, {
    "join status is 200 or 429": (r) => r.status === 200 || r.status === 429,
  });

  const statusRes = http.get(`${BASE_URL}/api/events/${EVENT_ID}/waiting-room/status`, {
    headers,
  });
  check(statusRes, {
    "status is 200": (r) => r.status === 200,
  });

  sleep(0.2);
}
