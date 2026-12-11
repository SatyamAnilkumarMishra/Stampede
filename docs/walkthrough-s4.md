# Stage S4 Walkthrough: Kafka Saga with Transactional Outbox (Features F7 & F8)

## 1. What Was Built
Stage S4 replaced synchronous order confirmation with an asynchronous, fault-tolerant event-driven saga backed by PostgreSQL, Redis Lua scripts, and Apache Kafka:

1. **Database Schema (`app/db/models.py`, `app/db/migrations/versions/0003_s4_outbox_and_saga.py`):**
   - `outbox_events`: Stores `topic`, `message_key`, `payload` (JSONB/JSON), `headers`, `created_at`, and `published_at`. Indexed on `(published_at, id)` for fast unpublished polling.
   - `processed_events`: Composite primary key `(event_id, consumer_name)` for consumer-side idempotent deduplication.
2. **Checkout State Transition (`app/redis/scripts/start_checkout.lua`):**
   - Atomically transitions a hold in Redis from `active` to `checkout_started`, records `checkout_started_at`, and extends its score in `holds_expiry` by `CHECKOUT_GRACE_SECONDS`.
   - Prevents the `expiry_worker` from prematurely releasing a hold while payment is in flight.
3. **Idempotent Checkout & Outbox Write (`app/services/order_service.py`, `app/routers/orders.py`):**
   - `POST /holds/{hold_id}/checkout` requires an `Idempotency-Key` header.
   - Checks `(user_id, idempotency_key)` and `hold_id` uniqueness in Postgres, runs `start_checkout.lua`, and inserts both the `Order` (`PENDING_PAYMENT`) and `OutboxEvent` (`order.created`) in **one atomic Postgres transaction**.
   - Added `GET /orders/{order_id}` with ownership verification.
4. **Outbox Publisher (`workers/outbox_publisher.py`):**
   - Polls unpublished rows in `id` order, publishes to Kafka (or `InMemoryMessageBus` in test mode), flushes, and marks `published_at`.
5. **Payment Consumer (`workers/payment_consumer.py`):**
   - Consumes `order.created`, deduplicates via `processed_events`, simulates payment latency (`PAYMENT_MIN_LATENCY_MS`..`PAYMENT_MAX_LATENCY_MS`) and failures (`PAYMENT_FAILURE_RATE`), and emits `payment.succeeded` or `payment.failed`.
6. **Order Finalizer (`workers/order_finalizer.py`):**
   - Consumes `payment.succeeded` / `payment.failed` with `processed_events` deduplication.
   - On success: updates `Order.status = CONFIRMED` and runs `confirm_hold.lua` (deletes hold without returning stock).
   - On failure: updates `Order.status = FAILED` and runs `release_hold.lua` with `caller_scope="order_saga"` (returns stock and decrements `user_qty`).
7. **Order Timeout Worker (`workers/order_timeout_worker.py`):**
   - Sweeps `PENDING_PAYMENT` orders older than `ORDER_TIMEOUT_SECONDS`, marks them `TIMED_OUT`, and runs `release_hold.lua` so abandoned checkouts never leak inventory.
8. **Kafka Abstractions (`app/kafka/producer.py`, `app/kafka/consumer.py`, `app/schemas/kafka_events.py`):**
   - `ConfluentKafkaProducer` (`acks=all`, `enable.idempotence=True`) and `ConfluentKafkaConsumer` (manual offset commits after handler success), paired with `InMemoryMessageBus` / `InMemoryConsumer` for deterministic unit and chaos tests.

---

## 2. Design Decisions & Rejected Alternatives

### Decision A: Transactional Outbox vs. Dual-Write (DB Commit + Direct Kafka Produce)
- **Chosen:** Insert `Order` and `OutboxEvent` in the same Postgres transaction, then relay asynchronously via `OutboxPublisher`.
- **Rejected Alternative 1 (Direct Kafka produce after DB commit):** If the API process crashes after `db.commit()` and before `producer.produce()`, the order stays stuck in `PENDING_PAYMENT` forever with no event emitted.
- **Rejected Alternative 2 (2-Phase Commit / XA across Postgres and Kafka):** High latency, operational complexity, and unsupported by standard Kafka/Postgres setups without an external coordinator.

### Decision B: `processed_events` Table vs. Relying Only on Kafka Consumer Offsets
- **Chosen:** Record `(event_id, consumer_name)` in `processed_events` inside the same DB transaction as the `Order` status update, and commit the Kafka offset afterward.
- **Rejected Alternative 1 (Auto-commit offsets before DB write):** If the worker crashes after auto-commit but before DB commit, the message is permanently lost.
- **Rejected Alternative 2 (Manual offset commit without DB deduplication):** A crash after DB commit and before offset commit causes Kafka to redeliver the message; without `processed_events` (and idempotent Lua), `release_hold.lua` or downstream side effects could be re-triggered.

### Decision C: Separate `checkout_started` Hold State + `OrderTimeoutWorker`
- **Chosen:** `start_checkout.lua` marks the hold `checkout_started` and extends `holds_expiry` by `CHECKOUT_GRACE_SECONDS`. `expiry_worker` skips `checkout_started` holds; `OrderTimeoutWorker` owns them.
- **Rejected Alternative (Let `expiry_worker` release any expired hold):** If payment takes slightly longer than the original hold TTL, `expiry_worker` would return the stock to Redis while `payment_consumer` still succeeds, causing overselling.

---

## 3. Failure Modes & System Behavior

1. **API Crashes Immediately After Postgres Commit During Checkout:**
   - *Behavior:* `Order` (`PENDING_PAYMENT`) and `OutboxEvent` (`published_at=NULL`) are both durable in Postgres. `OutboxPublisher` picks up the row on its next poll and emits `order.created`, so the saga completes normally.
2. **Order Finalizer Crashes After DB Commit Before Kafka Offset Commit (Redelivery):**
   - *Behavior:* Kafka redelivers `payment.succeeded` or `payment.failed`. `OrderFinalizer` sees `(event_id, "order_finalizer")` in `processed_events`, skips the mutation, and commits the offset cleanly. Inventory invariant remains intact.
3. **Kafka Event Lost or Payment Consumer Down Beyond `ORDER_TIMEOUT_SECONDS`:**
   - *Behavior:* `OrderTimeoutWorker` finds the stale `PENDING_PAYMENT` order, marks it `TIMED_OUT`, and invokes `release_hold.lua` with `caller_scope="order_saga"`, returning the tickets to `stock:{tier_id}` and preserving `available + held + confirmed == total_quantity`.
