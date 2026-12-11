# Stage S1 Walkthrough: Naive Core & The Concurrency Bug

## 1. What Was Built
- **Core Domain Models & Migrations**:
  - `User` (`customer`, `organizer`, `admin`) with salted bcrypt password hashing.
  - `Event` with full date checks, per-user ticket limits, and lifecycle states (`draft`, `scheduled`, `on_sale`, `paused`, `sold_out`, `ended`, `cancelled`).
  - `TicketTier` with multiplier bounds, base prices, and quantity checks.
  - `Order` linking user, event, and tier with status tracking (`pending_payment`, `confirmed`, `failed`, `timed_out`, `cancelled`).
  - Alembic migration `0001_initial_schema.py` creating relational schemas, foreign keys, and indexes.
- **Authentication & Security (F1)**:
  - `POST /auth/register` with duplicate email rejection (`409 EMAIL_TAKEN`) and length validation.
  - `POST /auth/login` issuing signed HS256 JWT access tokens with uniform 401 error responses to eliminate username enumeration.
  - `HTTPBearer` extraction dependency and `require_role(...)` guards enforcing access boundaries.
- **Event Lifecycle State Machine (F2, F3)**:
  - Transition guard matrix rejecting illegal status jumps (`409 INVALID_TRANSITION`).
  - Tier availability calculation in PostgreSQL.
- **The Naive Ordering Endpoint**:
  - `POST /events/{id}/orders/naive`: reads committed ticket sales, checks remaining quantity in application memory, and inserts an order.
- **Concurrency Oversell Test (`tests/concurrency/test_naive_oversell.py`)**:
  - Automatically fires 100 concurrent purchase requests against 10 total available tickets to prove and measure overselling.

---

## 2. Why & Core Decisions

### The Anatomy of the Read-Modify-Write Concurrency Bug
In a naive system, buying a ticket follows three sequential steps:
1. **Read**: `SELECT COALESCE(SUM(quantity), 0) FROM orders WHERE tier_id = :tier_id AND status = 'confirmed'`
2. **Modify**: In Python memory: `available = total_quantity - sold`. If `available >= requested`: proceed.
3. **Write**: `INSERT INTO orders (..., quantity = 1, status = 'confirmed')` -> `COMMIT`

#### Why Database Transactions Do NOT Prevent This Under Default Isolation
Most developers assume wrapping this logic in a database transaction (`BEGIN ... COMMIT`) makes it safe. **It does not.**
By default, PostgreSQL and relational databases operate at the **`READ COMMITTED`** transaction isolation level. Under `READ COMMITTED`:
- A transaction only sees rows committed *before* its query began.
- It does **not** lock rows it reads unless explicitly requested.
- When 100 requests hit the server within a 50ms window:
  - Requests 1 through 100 all execute Step 1 concurrently.
  - None of them have committed Step 3 yet.
  - Therefore, all 100 requests read `sold = 0` and compute `available = 10`.
  - All 100 requests pass the `available >= 1` condition in application memory.
  - All 100 requests proceed to insert an order and commit successfully.
  - **Result: 100 tickets sold for an event with only 10 seats!**

---

### Alternative Solutions & Why They Were Rejected

#### Rejected Alternative 1: `SELECT ... FOR UPDATE` (Pessimistic Row Locking in Postgres)
- *What it does*: Queries `SELECT * FROM ticket_tiers WHERE id = :id FOR UPDATE`, which acquires an exclusive row-level lock on the tier row until the transaction commits.
- *Why it fixes the bug*: Subsequent concurrent transactions block and queue up, forced to execute serially.
- *Why it is rejected for high-traffic crowd sales*:
  - **Single Hot-Row Bottleneck**: Every single user request across all API instances must acquire an exclusive lock on the *exact same database row*.
  - **Connection Pool Starvation**: When 5,000 users arrive at 10:00:00 AM, 5,000 database connections hold open transactions waiting in line. The PostgreSQL connection pool (`max_connections=50`) is exhausted in milliseconds.
  - **Cascading Failure**: All other database queries (user login, browsing events, viewing orders) hang and time out, taking the entire platform down.

#### Rejected Alternative 2: Database Check Constraints (`CHECK (sold <= total)`) or Serializable Isolation
- *What it does*: Enforces strict serialization or serializable snapshot isolation (`SSI`).
- *Why it is rejected*: Under high contention, Serializable transactions abort with `could not serialize access due to concurrent update` (SQLSTATE `40001`). Over 90% of requests throw transaction retry errors, wasting massive CPU on doomed rollbacks.

#### The Chosen Solution (Upcoming in Stage S2): Redis Atomic Lua Scripts
- Move high-concurrency reservation out of PostgreSQL entirely.
- In-memory single-threaded execution guarantees atomic `DECRBY` with microsecond latency.
- PostgreSQL remains the durable source of truth for confirmed orders via asynchronous background processing.

---

## 3. Failure Modes & How the System Behaves

1. **Massive Overbooking Under Traffic Spikes**
   - *Behavior in S1*: 100 concurrent users easily purchase 50–90 tickets from an inventory of 10. The company oversells seats, resulting in legal liabilities, cancellations, and angry customers.
2. **Database Deadlocks Under Multi-Tier Purchases**
   - *Behavior in S1*: If a user tries to buy Tier A and Tier B in one transaction while another buys Tier B and Tier A, standard row-locking approaches deadlock.
3. **Stale Read Caching**
   - *Behavior in S1*: If an application-level cache (e.g. 5-second TTL) is placed in front of `available_quantity` to save DB reads, the overselling gets even worse because hundreds more requests read the stale cached count.
