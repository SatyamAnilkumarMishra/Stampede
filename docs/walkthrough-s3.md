# Stage S3 Walkthrough: Virtual Waiting Room & Dynamic Pricing Engine

## 1. What Was Built
- **Virtual Waiting Room (Feature F4)**:
  - `POST /events/{id}/waiting-room/join`: Enqueues user in Redis sorted set `waitroom:{event_id}` using `ZADD NX` with microsecond timestamps for absolute FIFO fairness.
  - `GET /events/{id}/waiting-room/status`: Computes live queue rank (`ZRANK + 1`) and estimated wait time ($ETA = \lceil position / admit\_rate \rceil$). Returns signed admission token once admitted.
  - `workers/admitter.py`: Ticks every second, popping users in batches via `ZPOPMIN`, and issuing cryptographic HMAC-SHA256 tokens stored with TTL.
  - Hold protection: `POST /events/{id}/holds` verifies `X-Admission-Token` when the waiting room is enabled, answering 403 `NOT_ADMITTED` otherwise.
- **Dynamic Pricing Engine (Feature F5)**:
  - Pure mathematical formula: computes target multiplier from demand velocity ($V$ holds in last 60s) and scarcity ($1 - available / total$), clamped to organizer bounds $[min, max]$.
  - Smoothing: Multiplier changes by at most `PRICING_MAX_STEP_PERCENT` (10%) per cycle to prevent abrupt price spikes.
  - `workers/pricing_worker.py`: Recomputes prices periodically and persists historical rows to `pricing_snapshots`.
  - `GET /events/{id}/pricing`: Exposes current multiplier and historical price trend snapshots for frontend sparklines.
  - **Price Locking**: `reserve_hold.lua` writes the active price directly into the hold record at reservation time; subsequent price surges never affect active holds.

---

## 2. Why & Core Decisions

### Decision 1: Queue (Waiting Room) vs. Plain Rate Limiting
- **Why**: Traditional rate limiting (e.g. Nginx `limit_req` or Redis 429) protects backend servers by **dropping** excess user requests. Under a 50,000-person flash drop:
  - Rate limiting results in a lottery: users who spam refresh or run auto-clicker scripts win, while normal users face frustrating 429 error screens.
  - A Virtual Waiting Room absorbs the entire crowd spike into an in-memory queue. Users receive a deterministic place in line and are admitted steadily to match exact booking database capacity.
- **Rejected Alternatives**:
  - *Standard Rate Limiting (HTTP 429)*: Degrades user experience, encourages aggressive reload spam, and rewards bot refreshers.
  - *Message Broker Queue (RabbitMQ / Kafka) for HTTP requests*: Synchronous HTTP clients cannot easily block on Kafka without keeping thousands of open TCP sockets and worker threads waiting.

### Decision 2: Microsecond Timestamp Scores & `ZADD NX`
- **Why**: In high-velocity flash sales, hundreds of users click "Join" in the same millisecond. Using microsecond precision (`time.time() * 1_000_000`) provides strict FIFO tie-breaking.
- **What breaks without `NX`**: If a user has two browser tabs open or refreshes the page, a standard `ZADD` would update their score to the latest timestamp, unfairly sending them to the back of the queue! `NX` guarantees that repeat joins preserve the original arrival position.

### Decision 3: Why Price is Locked at Hold Time
- **Why**: Eliminates the "Bait and Switch" consumer anti-pattern. If a user reserves a ticket quoted at \$50, spending 2 minutes entering shipping and credit card details, it is unfair and illegal in many jurisdictions for the checkout screen to charge \$80 because demand rose in the background.
- **Implementation**: The Lua reserve script reads `pricing:{tier}` and burns `unit_price_cents` into `hold:{hold_id}`. The checkout saga (Stage S4) always reads the price from the hold, ignoring subsequent tier price increases.

### Decision 4: What Happens if the Pricing Worker Dies
- **Design: Fail Open**:
  - The pricing worker runs asynchronously in the background.
  - If the worker crashes, the last computed price remains stored in the Redis hash `pricing:{tier_id}`.
  - The booking and hold flows continue uninterrupted at the last known valid price.
  - A staleness metric alerts operators if `now - computed_at > 30s`.

---

## 3. Failure Modes & How the System Behaves

1. **Massive Polling Storm on Waiting Room Status**
   - *Behavior*: 10,000 users polling `GET /status` every second could overwhelm the API.
   - *Defense*: Queue status reads only execute `ZRANK` (an $O(\log N)$ in-memory operation in Redis) or `GET admitted:{event}:{user}` ($O(1)$). Nginx edge caching or 2-second client-side polling prevents database involvement.
2. **Admitted User Sits Idle Without Buying**
   - *Behavior*: A user is admitted from the waiting room but walks away without creating a hold.
   - *Defense*: The admission token has a strict TTL (600 seconds) in Redis. Once expired, the user loses admission privileges without consuming any ticket stock.
3. **Surge Attack on Demand Velocity Key**
   - *Behavior*: Malicious users rapidly hold and cancel to artificially drive up prices for other buyers.
   - *Defense*: Per-user sliding-window rate limiters block burst requests (429), and each user is constrained by `per_user_ticket_limit` and single-active-hold constraints in `reserve_hold.lua`.
