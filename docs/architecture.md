# Stampede Architecture

Stampede is a high-concurrency ticketing engine designed to preserve exact inventory conservation (`available + held + confirmed == total_quantity`) under flash-sale traffic, worker crashes, duplicate Kafka deliveries, and Redis restarts — while running at zero cost on local Docker or a single Oracle Cloud Always Free Arm VM.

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

## Core Guarantees
1. **Zero Oversell:** Stock decrements, per-user limits, and price locking execute inside single-threaded Redis Lua scripts (`reserve_hold.lua`).
2. **No Dual-Write:** Checkout commits `Order` (`PENDING_PAYMENT`) and `OutboxEvent` (`order.created`) in one PostgreSQL transaction.
3. **At-Least-Once Safety:** Consumers record `(event_id, consumer_name)` in `processed_events` within the same transaction as the state change.
4. **Self-Healing:** `OrderTimeoutWorker`, `ExpiryWorker`, and `reconciler.py` recover abandoned holds, lost messages, and Redis `FLUSHALL`.
