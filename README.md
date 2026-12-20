# Stampede

Stampede is a high-concurrency ticketing engine designed to preserve exact inventory correctness during flash-sale demand spikes, worker crashes, duplicate message deliveries, and Redis restarts. It is engineered to run locally in Docker Compose and deploy at zero cost on a single Oracle Cloud Infrastructure Always Free Arm VM (2 OCPUs, 12 GB RAM).

## Scope and Non-Goals

- **What it is:** A backend-focused distributed ticketing system with atomic Redis Lua inventory reservation, a virtual waiting room, velocity/scarcity-based dynamic pricing, a transactional outbox order saga over Apache Kafka, an auto-promoting waitlist, dead-letter replay, inventory reconciliation, Prometheus/Grafana observability, and a vanilla HTML/CSS/JS operational UI.
- **What it is not:** Payments and notifications are simulated in code. It is not a multi-region, highly available production deployment; all services are sized to run on one free-tier VM without paid managed services.

---

## Core Conservation Invariant

At every point in time, for every ticket tier:

```text
redis_available + sum(active holds in Redis, including checkout_started) + sum(confirmed orders in Postgres) == total_quantity
```

- Holds stay in Redis under state `checkout_started` while an order is `pending_payment`.
- On payment confirmation, `confirm_hold.lua` deletes the hold key without returning stock to `stock:{tier_id}` because the confirmed order row in PostgreSQL now accounts for those tickets.
- On payment failure, hold expiration, or order timeout, `release_hold.lua` returns the held quantity to `stock:{tier_id}` and decrements `user_qty:{event_id}:{user_id}`.
- `scripts/check_invariant.py` evaluates this equation across all tiers and exits non-zero on any mismatch.

---

## Architecture

```mermaid
flowchart LR
    Client["Browser / k6"] --> Nginx["Nginx (Static UI + Per-IP Rate Limit)"]
    Nginx --> API["FastAPI x2 (api_1, api_2)"]
    API --> Redis["Redis 7 (Lua Stock, Holds, Waitroom, Pricing)"]
    API --> PG["PostgreSQL 16 (Orders, Outbox, ProcessedEvents)"]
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

### Services and Responsibilities

| Component | Role |
|---|---|
| `nginx` | Serves static frontend from `frontend/`, load-balances `/api/` across `api_1` and `api_2`, applies per-IP `limit_req` zones, forwards `X-Request-Id`, and blocks external `/metrics` requests (`403`). |
| `api_1`, `api_2` | Stateless FastAPI + Uvicorn instances handling auth, event management, waiting room, holds, checkout, waitlist, and admin endpoints. |
| `postgres` | Source of truth for users, events, tiers, orders, outbox events, processed consumer events, waitlist entries, notifications, dead letters, and audit logs. |
| `redis` | Single-threaded Lua execution for stock counters (`stock:{tier_id}`), holds (`hold:{hold_id}`), expiry sorted set (`holds_expiry`), waiting room queues (`waitroom:{event_id}`), dynamic pricing state, and sliding-window rate limits. Configured with `noeviction`. |
| `kafka` | Single-node KRaft broker carrying `order.created`, `payment.succeeded`, `payment.failed`, `order.confirmed`, `order.failed`, `inventory.released`, `waitlist.promoted`, and `dlq.*` topics. |
| `background-workers` | Supervisor (`workers/launcher.py`) running `scheduler`, `admitter`, `pricing`, `expiry`, `order-timeout`, and `outbox-publisher` as separate child processes. |
| `payment-consumer`, `order-finalizer`, `waitlist-promoter`, `notification-consumer` | Standalone Kafka consumer containers so individual consumers can be killed and restarted during chaos testing. |
| `prometheus`, `grafana` | Scrapes `/metrics` from `api_1` and `api_2` on the internal Docker network; pre-provisioned dashboard in `infra/grafana/dashboards/stampede.json`. |

---

## Key Engineering Mechanisms

### 1. Atomic Inventory Holds (`app/redis/scripts/`)
Application-level read-modify-write stock checks fail under concurrency. Stage S1 preserves the naive endpoint (`POST /events/{id}/orders/naive`, tagged `v0-naive`) and `tests/concurrency/test_naive_oversell.py` to demonstrate overselling under parallel load.

All production hold paths execute atomically in Redis Lua:
- `reserve_hold.lua`: Verifies no active hold exists for `(tier_id, user_id)`, checks `stock:{tier_id} >= quantity`, checks `user_qty:{event_id}:{user_id} + quantity <= per_user_ticket_limit`, reads the current price from `pricing:{tier_id}`, decrements stock, increments `user_qty`, writes `hold:{hold_id}`, and adds the hold to `holds_expiry` and `demand:{tier_id}`.
- `start_checkout.lua`: Atomically transitions `hold:{hold_id}` from `active` to `checkout_started` and extends `holds_expiry` by `CHECKOUT_GRACE_SECONDS` so `expiry_worker` does not reclaim a hold while payment is in flight.
- `confirm_hold.lua` / `release_hold.lua`: Finalize or roll back holds idempotently.

### 2. Virtual Waiting Room (`app/services/waiting_room_service.py`, `workers/admitter.py`)
When `waiting_room_enabled` is true on an event:
- `POST /events/{id}/waiting-room/join` executes `ZADD NX` on `waitroom:{event_id}` with a microsecond timestamp score so repeat joins preserve original queue order.
- `workers/admitter.py` pops batches via `ZPOPMIN` at `waiting_room_admit_per_second` and stores an HMAC-SHA256 admission token in `admitted:{event_id}:{user_id}`.
- `POST /events/{id}/holds` requires and verifies `X-Admission-Token`.

### 3. Dynamic Pricing Engine (`app/services/pricing_service.py`, `workers/pricing_worker.py`)
- Computes a target multiplier from 60-second hold velocity (`demand:{tier_id}`) and remaining scarcity (`1 - available / total`), clamped within `[min_multiplier, max_multiplier]`.
- Smooths changes per tick by at most `PRICING_MAX_STEP_PERCENT` to avoid abrupt price jumps.
- Writes `pricing:{tier_id}` in Redis and persists `pricing_snapshots` in PostgreSQL.
- `reserve_hold.lua` locks the price at hold creation time; subsequent price surges do not affect existing holds.

### 4. Transactional Outbox and Idempotent Saga (`app/services/order_service.py`)
- `POST /holds/{hold_id}/checkout` requires an `Idempotency-Key` header, transitions the hold in Redis via `start_checkout.lua`, and inserts both the `orders` row (`pending_payment`) and an `outbox_events` row (`order.created`) in one PostgreSQL transaction.
- `workers/outbox_publisher.py` polls unpublished rows in `id` order, publishes to Kafka, flushes, and stamps `published_at`.
- Consumers (`payment_consumer.py`, `order_finalizer.py`, `waitlist_promoter.py`, `notification_consumer.py`) record `(event_id, consumer_name)` in `processed_events` inside the same database transaction as the business state mutation and commit Kafka offsets afterward, providing effectively-once state transitions under at-least-once delivery.
- `workers/order_timeout_worker.py` sweeps `pending_payment` orders older than `ORDER_TIMEOUT_SECONDS`, marks them `timed_out`, and invokes `release_hold.lua`.

### 5. Waitlist Auto-Promotion, DLQ, and Reconciliation
- **Waitlist (`workers/waitlist_promoter.py`):** Consumes `inventory.released`, skips FIFO entries whose `quantity` exceeds currently available stock so smaller requests are not blocked, and reserves a 120-second hold via `reserve_hold.lua`.
- **Dead-Letter Queue (`app/kafka/dlq.py`, `app/routers/admin.py`):** Failed messages are persisted to `dead_letters` and published to `dlq.<topic>` for inspection (`GET /admin/dlq`) and replay (`POST /admin/dlq/{id}/replay`).
- **Reconciler (`app/services/reconciler.py`):** Recomputes expected stock from PostgreSQL confirmed/pending orders and unlinked Redis holds under a distributed lock (`lock:rebuild:{tier_id}`), repairing missing or drifted `stock:{tier_id}` keys after a Redis restart or `FLUSHALL`.

---

## Repository Structure

```text
app/
  core/          Security (Argon2 + JWT), dependencies, error catalog, rate limiting, metrics, JSON logging
  db/            SQLAlchemy 2.x models, session management, Alembic migrations (0001 - 0004)
  kafka/         Confluent Kafka producer/consumer, InMemoryMessageBus for tests, DLQ helper
  redis/scripts/ Atomic Lua scripts (reserve, start_checkout, confirm, release, rate_limit) + SHA loader
  routers/       auth, events, pricing, waiting_room, holds, orders, waitlist, admin, health
  schemas/       Pydantic v2 request/response and Kafka envelope schemas
  services/      Domain services and reconciler
workers/         scheduler, admitter, pricing_worker, expiry_worker, order_timeout_worker,
                 outbox_publisher, payment_consumer, order_finalizer, waitlist_promoter,
                 notification_consumer, crowd_simulator, launcher
frontend/        Vanilla HTML, CSS, and ES modules (events, login, event detail, orders, organizer, admin, simulator)
infra/           nginx.conf, prometheus.yml, Grafana provisioning/dashboards, Terraform (oci, local-docker)
loadtest/        k6 waiting room and hold/checkout scripts
scripts/         check_invariant.py, seed_data.py, chaos scripts, Oracle bootstrap and pg_dump backup scripts
tests/           unit/, concurrency/, chaos/
docs/            architecture.md, decisions.md, failure-modes.md, api-examples.md, results.md, walkthrough-s0..s8.md
```

---

## Quickstart (Local Development)

### Prerequisites
- Python 3.12+
- Docker Desktop (WSL2 on Windows) or Docker Engine

### 1. Run the Automated Test Suite Locally
Tests use file-backed SQLite (WAL mode), `FakeRedis` with `lupa` Lua execution, and `InMemoryMessageBus`, so they run without external containers:

```bash
pip install -e ".[dev]"
ruff check .
ruff format --check .
pytest tests/ -v
```

### 2. Boot the Full Stack in Docker
`docker-compose.yml` is split into profiles (`dev-min`, `core`, `observability`, `ci`) to keep memory usage bounded:

```bash
cp .env.example .env

# Start core stack (Postgres, Redis, Kafka, 2x API, Nginx, background workers, 4 consumers)
docker compose --profile core up -d --build

# Apply migrations and seed sample users + a 20-ticket launch event
docker compose exec api_1 alembic upgrade head
docker compose exec api_1 python -m scripts.seed_data

# Optional: start Prometheus (127.0.0.1:9090) and Grafana (127.0.0.1:3000)
docker compose --profile core --profile observability up -d
```

- Web UI: `http://localhost`
- Grafana: `http://localhost:3000` (default `admin` / `stampede`)
- Prometheus: `http://localhost:9090`

### 3. Verify the Invariant and Run Chaos Checks
```bash
# Check conservation invariant across all tiers
python -m scripts.check_invariant

# Chaos scripts (against running Docker containers)
bash scripts/chaos/kill_consumer.sh
ADMIN_TOKEN=<jwt> bash scripts/chaos/flush_redis.sh
```

### 4. Load Testing (`k6`)
Run `k6` from your local workstation (see `loadtest/README.md`):

```bash
k6 run -e BASE_URL=http://localhost -e EVENT_ID=<uuid> -e TOKEN=<jwt> loadtest/k6_waiting_room.js
k6 run -e BASE_URL=http://localhost -e EVENT_ID=<uuid> -e TIER_ID=<uuid> -e TOKEN=<jwt> loadtest/k6_hold_checkout.js
```

---

## Oracle Cloud Always Free Deployment

Terraform definitions in `infra/terraform/oci/` provision a single `VM.Standard.A1.Flex` instance (`2` OCPUs, `12 GB` RAM) with `cloud-init.yaml` installing Docker and UFW:
- Only ports `80` and `443` are exposed publicly; SSH (`22`) is restricted to `ssh_allowed_cidr`.
- Jenkins (`8080`), Prometheus (`9090`), Grafana (`3000`), Registry (`5000`), PostgreSQL (`5432`), and Redis (`6379`) bind strictly to `127.0.0.1` and are accessed via SSH tunnels.
- `scripts/deploy/backup_postgres.sh` runs nightly `pg_dump` backups with 7-day retention; `scripts/deploy/oracle_bootstrap.sh` rebuilds the stack from Git.

---

## Verification Status

- **Automated tests:** `56 / 56` passing (`pytest tests/ -v`) and `ruff check` / `ruff format --check` clean against the latest commit.
- **Scope note:** Automated test suites validate API endpoints, Lua scripts, waiting room admission, dynamic pricing math, transactional outbox + saga consumers, duplicate message delivery, timeout recovery, Redis `FLUSHALL` reconciliation, and crowd simulation using SQLite WAL + `FakeRedis` + `InMemoryMessageBus`. Live multi-container Docker Compose execution, `k6` benchmarks, and Oracle Cloud Terraform provisioning are configured and documented for runtime execution on Docker/OCI hosts.
