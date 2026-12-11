# Architecture Decision Records (ADR)

## ADR-01: Redis Lua Scripts for Inventory Holds vs. Postgres `SELECT ... FOR UPDATE`
- **Decision:** Execute hold reservation (`reserve_hold.lua`), checkout transition (`start_checkout.lua`), confirmation (`confirm_hold.lua`), and release (`release_hold.lua`) atomically in Redis Lua.
- **Rejected Alternatives:**
  1. *Application Read-Modify-Write:* Race conditions under concurrency cause overselling (proven in `tests/concurrency/test_naive_oversell.py`, tag `v0-naive`).
  2. *Postgres Row Locks (`FOR UPDATE`):* Serializes all buyers on a single hot tier row, exhausting connection pools under flash-sale bursts.

## ADR-02: Transactional Outbox vs. Direct Kafka Publish
- **Decision:** Write `Order` + `OutboxEvent` in one Postgres transaction; relay via `outbox_publisher.py`.
- **Rejected Alternatives:**
  1. *Publish after commit:* A process crash between `COMMIT` and `produce()` leaves orders permanently stuck in `PENDING_PAYMENT`.
  2. *Distributed 2PC / XA:* Unnecessarily complex and slow across Postgres + Kafka.

## ADR-03: Virtual Waiting Room (`ZSET`) vs. Rate Limiting Alone
- **Decision:** Queue burst traffic in Redis sorted sets (`waitroom:{event_id}`) with `ZADD NX` microsecond timestamps, admitting at a controlled rate via HMAC-signed tokens.
- **Rejected Alternatives:**
  1. *Rate Limiting Only:* Drops legitimate early users with `429` and rewards aggressive retry bots.
  2. *In-Memory Queue:* Breaks horizontal scaling across `api_1` and `api_2`.

## ADR-04: Vanilla HTML/CSS/JS vs. React/SPA Bundler
- **Decision:** Zero-build ES modules served by Nginx at `/`.
- **Rejected Alternatives:** React/Vite adds Node toolchain overhead and slows container builds on a 2-OCPU Always Free VM.
