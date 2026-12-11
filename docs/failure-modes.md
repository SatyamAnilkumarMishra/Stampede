# Failure Modes & Recovery Matrix

| Failure Mode | Impact Without Mitigation | Stampede Mitigation | Verification / Signal |
|---|---|---|---|
| **200 concurrent buyers on 20 tickets** | Severe overselling (`15+` sold on `10` capacity) | Single-threaded `reserve_hold.lua` checks stock + user limit + active hold atomically | `tests/concurrency/test_redis_atomic_holds.py`, `oversell_detected_total == 0` |
| **Crash after checkout DB commit before Kafka publish** | Order stuck in `pending_payment` forever | `OutboxEvent` committed in same DB tx; `outbox_publisher` retries | `outbox_unpublished_count` gauge |
| **Consumer crash after DB commit before Kafka offset commit** | Duplicate processing on redelivery | `processed_events` primary key `(event_id, consumer_name)` deduplicates in same tx | `tests/concurrency/test_kafka_saga_chaos.py`, `scripts/chaos/kill_consumer.sh` |
| **Lost Kafka message / Payment consumer outage** | Hold stays `checkout_started` indefinitely | `OrderTimeoutWorker` marks stale orders `TIMED_OUT` and runs `release_hold.lua` | `test_order_timeout_sweeper_releases_hold_and_preserves_invariant` |
| **Redis `FLUSHALL` or restart** | Stock counters and holds disappear | `reconciler.py` rebuilds `stock:{tier_id}` from Postgres under `lock:rebuild:{tier_id}` | `tests/chaos/test_reconciler_and_dlq.py`, `reconciler_corrections_total` |
| **Malformed / poisoned Kafka message** | Consumer crash-loop blocks partition | `send_to_dlq` routes to `dlq.<topic>` + `dead_letters` table for admin replay | `dlq_messages_total`, `GET /api/admin/dlq` |
