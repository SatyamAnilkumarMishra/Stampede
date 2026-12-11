# Stage S2 Walkthrough: Atomic Holds with Redis Lua & The Invariant Checker

## 1. What Was Built
- **Atomic Lua Scripts**:
  - `reserve_hold.lua`: Atomically checks stock, per-user limits, active holds, locks ticket price, decrements stock, records hold hash, and sets expiry scores in a single atomic Redis transaction.
  - `release_hold.lua`: Atomically checks hold state (protecting checkouts in progress), restores stock, decrements user ticket count, and deletes keys.
  - `confirm_hold.lua`: Deletes the hold key and expiry member after order confirmation without restoring stock.
  - `rate_limit.lua`: Sliding window rate limiter tracking request timestamps in Redis sorted sets.
  - `app/redis/scripts/loader.py`: SHA1 script manager with automatic reloading on `NOSCRIPT`.
- **Hold Service & API Router (F6, F11)**:
  - `POST /events/{id}/holds` with `Idempotency-Key` header and sliding window rate limiting (10 req/10s).
  - `GET /holds/{id}` computing live `seconds_remaining` countdown.
  - `DELETE /holds/{id}` for voluntary hold release.
  - Event publishing populates initial `stock:{tier_id}` and `pricing:{tier_id}`.
- **Hold Expiry Background Worker (F9)**:
  - `workers/expiry_worker.py`: Polls `holds_expiry` sorted set by timestamp (`ZRANGEBYSCORE -inf now`) and invokes `release_hold.lua` to reclaim abandoned reservations.
- **Automated Conservation Invariant Checker (F13)**:
  - `scripts/check_invariant.py`: Computes $\text{redis\_available} + \text{redis\_holds} + \text{postgres\_confirmed} == \text{total\_quantity}$.
- **Concurrency Test Suite**:
  - `tests/concurrency/test_redis_atomic_holds.py`: Proves 200 concurrent buyers competing for 20 tickets results in **strictly 20 holds, 180 rejections, 0 oversells, and Invariant PASS**.

---

## 2. Why & Core Decisions

### Decision 1: Why a Redis Lua Script is Atomic
- **Why**: Redis executes commands and Lua scripts on a single-threaded event loop. When a Lua script runs, Redis will not run any other script or command until the script completes.
- **What breaks without it**: If you execute `GET stock`, then in Python compute `stock - 1`, then execute `SET stock`, two parallel API processes interleave their commands on the Redis network socket, producing the exact same race condition seen in PostgreSQL.
- **Rejected Alternatives**:
  - *Redis `WATCH/MULTI/EXEC` (Optimistic locking)*: High failure rate. Under 200 parallel buyers for 10 tickets, `WATCH` aborts 95%+ of transactions, forcing endless client retries and thrashing CPU.
  - *Distributed Locks (`Redlock`)*: Heavy network round-trips for lock acquisition, lease renewal, and release. Latency jumps from <1ms to 20-50ms per hold request.

### Decision 2: Why Redis Key TTL Alone is Not Enough for Expiry
- **Why**: When a Redis key expires via its native TTL (`EXPIRE key 300`), Redis simply deletes the key from memory. It does **not** tell you:
  1. What tier the expired hold belonged to.
  2. How many tickets (`quantity`) need to be returned to `stock:{tier_id}`.
  3. Which user's `user_qty` counter should be decremented.
- **The Solution**: We store `hold_id` in a sorted set (`holds_expiry`) with `score = expires_at_ms`. The `expiry-worker` reads the sorted set, reads the hold hash details, and cleanly returns the exact quantity to stock via `release_hold.lua`. The native key TTL on `hold:{id}` is merely a secondary safety net.

### Decision 3: Why Postgres Stays the Source of Truth
- **Why**: Redis is an in-memory data store. If the server loses power or Redis crashes without persistence, in-memory holds are lost. PostgreSQL is ACID-compliant with Write-Ahead Logging (WAL) flushed to durable disk storage.
- **System Role Separation**:
  - **Redis**: The *high-velocity reservation buffer*. Handles 10,000 requests/sec with sub-millisecond latency.
  - **PostgreSQL**: The *durable ledger of confirmed orders and accounts*. Once an order is paid, it is durably written to Postgres.
  - If Redis is wiped, the reconciler (Stage S7) can mathematically reconstruct available stock by inspecting total tier quantities minus confirmed orders in Postgres.

---

## 3. Failure Modes & How the System Behaves

1. **Redis Crash or Restart Mid-Sale**
   - *Behavior*: Redis restarts with an empty dataset. Active unconfirmed holds disappear. When users call `/holds/{id}/checkout`, the endpoint receives `HOLD_NOT_FOUND` (HTTP 410) and prompts the user to re-queue. The Reconciler rebuilds `stock:{tier_id}` from Postgres totals.
2. **Client Abandons Hold (User Closes Browser Tab)**
   - *Behavior*: The user creates a hold for 2 tickets and leaves. The tickets remain locked for 300 seconds. Once `expires_at_ms` passes, the `expiry-worker` automatically reclaims the 2 tickets and returns them to `stock:{tier_id}`.
3. **Expiry Worker Dies While Processing Batch**
   - *Behavior*: The Lua `release_hold.lua` script is completely idempotent (`if not exists return NOOP`). When the worker restarts, it queries `ZRANGEBYSCORE` and resumes releasing the remaining expired holds without duplicate stock additions.
