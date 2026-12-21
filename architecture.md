# Stampede Architecture

Stampede is a high-concurrency ticketing engine designed to maintain exact inventory conservation under flash-sale load, worker crashes, duplicate Kafka deliveries, and Redis restarts, while operating within the resource bounds of a single Oracle Cloud Always Free Arm VM (2 OCPUs, 12 GB RAM).

---

## 1. System Topology

```mermaid
flowchart LR
    Client["Browser / k6"] --> Nginx["Nginx Edge (Static UI + Per-IP Limit)"]
    Nginx --> API["FastAPI x2 (api_1, api_2)"]
    API --> Redis["Redis 7 (Lua Stock, Holds, Waitroom, Pricing)"]
    API --> PG["PostgreSQL 16 (Source of Truth + Outbox)"]
    PG --> Outbox["Outbox Publisher"]
    Outbox --> Kafka["Apache Kafka (KRaft)"]
    Kafka --> Payment["Payment Consumer"]
    Payment --> Kafka
    Kafka --> Finalizer["Order Finalizer"]
    Finalizer --> PG
    Finalizer --> Redis
    Kafka --> Waitlist["Waitlist Promoter"]
    Kafka --> Notify["Notification Consumer"]
    Prom["Prometheus"] --> API
    Graf["Grafana"] --> Prom
```

### Layer Breakdown

1. **Edge (`nginx`):**
   - Serves the vanilla HTML/CSS/ES module frontend at `/`.
   - Load-balances `/api/` across stateless `api_1` and `api_2` containers.
   - Enforces outer-layer per-IP `limit_req_zone` rate limits (`api_general` and stricter `auth_login`).
   - Propagates `X-Request-Id` and `X-Forwarded-For`, and blocks external access to `/metrics` (`403`).
2. **Stateless API (`api_1`, `api_2`):**
   - FastAPI + Uvicorn (1 worker per container) exposing REST endpoints for auth, events, waiting room, holds, checkout, waitlist, notifications, organizer stats, and admin operations.
   - All horizontal scaling relies on Redis and PostgreSQL for shared state; no sticky sessions are required.
3. **In-Memory Atomic Store (`redis`):**
   - Configured with `maxmemory 128mb` and `maxmemory-policy noeviction` so active stock and hold keys are never evicted under memory pressure.
   - Executes all inventory-mutating operations via preloaded Lua scripts (`SCRIPT LOAD` + `EVALSHA`).
4. **Durable Store (`postgres`):**
   - PostgreSQL 16 (`shared_buffers=64MB`, `max_connections=50`) holds durable records: `users`, `events`, `ticket_tiers`, `orders`, `pricing_snapshots`, `outbox_events`, `processed_events`, `waitlist_entries`, `notifications`, `dead_letters`, and `audit_log`.
5. **Event Broker (`kafka`):**
   - Single-node Apache Kafka in KRaft mode (`3` partitions per primary topic, `1` for `event.cancelled` and `dlq.*`), keyed by `order_id` (for order saga ordering) or `tier_id` (for inventory release events).
6. **Background Workers & Consumers:**
   - `workers/launcher.py` supervises `scheduler`, `admitter`, `pricing_worker`, `expiry_worker`, `order_timeout_worker`, and `outbox_publisher` as separate OS processes.
   - `payment_consumer`, `order_finalizer`, `waitlist_promoter`, and `notification_consumer` run as independent containers so individual consumers can be killed and restarted during chaos tests.

---

## 2. Core Conservation Invariant

For every ticket tier at every point in time:

```text
redis_available + sum(active holds in Redis, including checkout_started) + sum(confirmed orders in Postgres) == total_quantity
```

- When a hold is reserved, `stock:{tier_id}` decrements and `hold:{hold_id}` is created in state `active`.
- When checkout begins, `start_checkout.lua` flips the hold state to `checkout_started` and extends its score in `holds_expiry` by `CHECKOUT_GRACE_SECONDS`.
- When payment succeeds, `order_finalizer` commits `orders.status = confirmed` in Postgres and calls `confirm_hold.lua`, which deletes `hold:{hold_id}` without returning stock to `stock:{tier_id}`.
- When payment fails, a hold expires, or an order times out, `release_hold.lua` deletes `hold:{hold_id}`, increments `stock:{tier_id}`, and decrements `user_qty:{event_id}:{user_id}`.

---

## 3. Data and Control Flows

### 3.1 Virtual Waiting Room and Admission
1. When `waiting_room_enabled` is true, `POST /events/{id}/waiting-room/join` runs `ZADD NX` on `waitroom:{event_id}` with the server timestamp in microseconds as the score, guaranteeing FIFO order and preventing position resets on duplicate joins.
2. `workers/admitter.py` ticks every second, popping up to `waiting_room_admit_per_second` users via `ZPOPMIN` and storing an HMAC-SHA256 token (`v1.<user_id>.<event_id>.<exp>.<sig>`) under `admitted:{event_id}:{user_id}` with TTL `ADMISSION_TTL_SECONDS`.
3. `POST /events/{id}/holds` verifies `X-Admission-Token` in constant time before invoking `reserve_hold.lua`.

### 3.2 Atomic Hold Reservation (`reserve_hold.lua`)
Executing in Redis's single-threaded Lua runtime prevents read-modify-write races without Postgres row lock contention:
1. Rejects if `user_active_hold:{tier_id}:{user_id}` already exists (`ACTIVE_HOLD_EXISTS`).
2. Checks `stock:{tier_id} >= quantity` (`SOLD_OUT` / `INSUFFICIENT_STOCK`).
3. Checks `user_qty:{event_id}:{user_id} + quantity <= per_user_ticket_limit` (`USER_LIMIT_EXCEEDED`).
4. Reads the current locked price from `pricing:{tier_id}` (falling back to tier base price if uninitialized).
5. Atomically decrements `stock:{tier_id}`, increments `user_qty`, sets `user_active_hold`, creates `hold:{hold_id}`, and records scores in `holds_expiry` and `demand:{tier_id}`.

### 3.3 Dynamic Pricing Engine
1. `workers/pricing_worker.py` reads 60-second hold velocity from `demand:{tier_id}` (`ZREMRANGEBYSCORE` + `ZCARD`) and scarcity `1 - available / total`.
2. Computes `target_multiplier = clamp(1 + ALPHA * min(velocity / TARGET_VELOCITY, 1) + BETA * scarcity, min_multiplier, max_multiplier)`.
3. Applies bounded smoothing (`<= PRICING_MAX_STEP_PERCENT` per tick) and writes `pricing:{tier_id}` in Redis plus `pricing_snapshots` in Postgres.
4. Because `reserve_hold.lua` copies `unit_price_cents` into `hold:{hold_id}`, price changes after hold creation never alter a user's quoted checkout price.

### 3.4 Transactional Outbox and Idempotent Saga
1. `POST /holds/{hold_id}/checkout` requires `Idempotency-Key`, runs `start_checkout.lua`, and inserts `orders` (`pending_payment`) and `outbox_events` (`order.created`) inside one ACID transaction.
2. `workers/outbox_publisher.py` polls `outbox_events WHERE published_at IS NULL ORDER BY id ASC`, publishes to Kafka (`acks=all`, `enable.idempotence=True`), flushes, and stamps `published_at`.
3. `workers/payment_consumer.py` consumes `order.created`, deduplicates via `processed_events`, simulates gateway latency/failure, and emits `payment.succeeded` or `payment.failed`.
4. `workers/order_finalizer.py` consumes payment outcomes, deduplicates via `processed_events` in the same Postgres transaction as the `Order` status update, invokes `confirm_hold.lua` or `release_hold.lua`, and emits `order.confirmed` or `order.failed` + `inventory.released`.
5. Kafka offsets are committed strictly after the Postgres transaction commits.

---

## 4. Failure Recovery and Self-Healing

| Failure Scenario | Recovery Mechanism |
|---|---|
| **API crash after checkout commit before Kafka publish** | `outbox_events` row remains unpublished in Postgres; `outbox_publisher` relays it on the next poll. |
| **Consumer crash after DB commit before offset commit** | Redelivered message matches `(event_id, consumer_name)` in `processed_events` and is skipped without side effects. |
| **Abandoned hold (user never checks out)** | `expiry_worker` sweeps `holds_expiry` (`ZRANGEBYSCORE -inf now`), runs `release_hold.lua` (ignoring `checkout_started`), and emits `inventory.released`. |
| **Lost Kafka message / Payment outage** | `order_timeout_worker` sweeps `pending_payment` orders older than `ORDER_TIMEOUT_SECONDS`, marks them `timed_out`, and runs `release_hold.lua`. |
| **Poisoned / malformed Kafka event** | Sent to `dlq.<topic>` with error headers and persisted in `dead_letters` for operator replay (`POST /admin/dlq/{id}/replay`). |
| **Redis restart / `FLUSHALL`** | `app/services/reconciler.py` acquires `lock:rebuild:{tier_id}` (`SET NX PX 5000`), recomputes `total - confirmed - pending - unlinked_holds` from Postgres, and restores `stock:{tier_id}`. |

---

## 5. Security and Deployment Boundaries

- **Network Exposure:** On the Oracle Always Free VM, only ports `80` and `443` are public (plus restricted SSH on `22`). PostgreSQL, Redis, Kafka, Prometheus, Grafana, Jenkins, and `registry:2` bind to `127.0.0.1` and are accessed only via SSH tunnels.
- **Auth and Tokens:** Passwords hashed with Argon2; JWTs signed with `JWT_SECRET`; waiting-room tokens signed with HMAC-SHA256 (`ADMISSION_TOKEN_SECRET`).
- **Two-Layer Rate Limiting:** Nginx `limit_req` sheds IP floods at the edge; Redis `rate_limit.lua` enforces per-user sliding windows across all API instances.
