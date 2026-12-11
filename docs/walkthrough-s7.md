# Stage S7 Walkthrough: Nginx Edge, Observability & k6 Load Tests (Features F11 & F15)

## 1. What Was Built
1. **Prometheus Metrics & `/metrics` (`app/core/metrics.py`):**
   - Instrumented HTTP requests/latencies, hold creations/rejections, Redis Lua durations, DLQ messages, and reconciler corrections.
2. **Structured JSON Logging (`app/core/logging.py`):**
   - `JsonLogFormatter` with `contextvars`-backed `correlation_id` bound per HTTP request in `app/main.py`.
3. **Nginx Reverse Proxy & Outer Rate Limiting (`infra/nginx/nginx.conf`):**
   - Serves `frontend/` static assets at `/`, load-balances `/api/` across `api_1` and `api_2`, enforces per-IP `limit_req` zones (`api_general` and stricter `auth_login`), forwards `X-Request-Id`, and blocks external `/metrics` access (`403`).
4. **Prometheus & Grafana Provisioning (`infra/prometheus/prometheus.yml`, `infra/grafana/`):**
   - Auto-provisioned Prometheus datasource and `stampede.json` dashboard.
5. **k6 Load Tests (`loadtest/`):**
   - `k6_waiting_room.js`, `k6_hold_checkout.js`, and `loadtest/README.md`.
6. **Full `docker-compose.yml` Profiles:**
   - Added `kafka`, `nginx`, `background-workers`, 4 Kafka consumer containers (`core` profile), plus `prometheus` and `grafana` (`observability` profile).

---

## 2. Design Decisions & Rejected Alternatives

### Decision A: Two-Layer Rate Limiting (Nginx `limit_req` + Redis `rate_limit.lua`)
- **Chosen:** Outer IP rate limit at Nginx + inner per-user/per-email sliding window in Redis.
- **Rejected Alternative 1 (Nginx-only):** Shared NAT/corporate IPs would get unfairly throttled while a single user rotating IPs could bypass per-user limits.
- **Rejected Alternative 2 (App-only):** Floods of unauthenticated requests still hit Python/Uvicorn workers before being rejected.

### Decision B: Blocking `/metrics` at Nginx
- **Chosen:** Prometheus scrapes `api_1:8000/metrics` and `api_2:8000/metrics` on the internal Docker network while Nginx returns `403` for `/metrics` and `/api/metrics`.
- **Rejected Alternative (Public `/metrics`):** Exposes internal traffic rates, route names, and failure counts to unauthenticated visitors.

---

## 3. Failure Modes & System Behavior
1. **One API Replica Crashes (`api_1` down):**
   - *Behavior:* Nginx routes `/api/` traffic to `api_2`, while Redis holds/rate-limits remain consistent across instances.
2. **Prometheus Unavailable:**
   - *Behavior:* `/metrics` continues updating in-process counters in memory without blocking API requests.
3. **Request Flood on `/api/auth/login`:**
   - *Behavior:* Nginx's `auth_login` zone (`5r/m`) sheds excess IP bursts with `429` before Argon2 password hashing consumes CPU.
