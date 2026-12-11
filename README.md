# Stampede

> **A ticketing engine that stays correct when the whole crowd shows up at once.**

When thousands of users try to buy a few hundred tickets at the exact same moment, naive systems oversell, collapse under database lock contention, charge twice, or let bots drain the inventory. Stampede keeps inventory mathematically correct under extreme concurrency, queues users fairly, dynamically adjusts tier prices with demand velocity, and self-heals under process crashes and duplicate message delivery.

---

## The Core Invariant

At every moment, across the entire system:
$$\text{redis\_available} + \sum(\text{active holds in Redis}) + \sum(\text{confirmed orders in Postgres}) = \text{total\_quantity}$$

Any violation of this invariant constitutes system failure. An automated checker script (`scripts/check_invariant.py`) evaluates this equation against live state after every concurrency and chaos test.

---

## Architectural Highlights

- **Atomic Inventory Holds (Redis + Lua):** Zero read-modify-write race conditions in application code. Inventory reservation, per-user limits, and price locking execute in a single atomic Lua transaction.
- **Virtual Waiting Room:** Fair token-bucket admission queues users in Redis sorted sets during demand spikes to shield core booking paths.
- **Transactional Outbox Saga:** Kafka order events and PostgreSQL order state changes commit in the same local ACID transaction, eliminating dual-write inconsistencies.
- **Idempotent Consumers:** Exactly-once business state transitions via a durable `processed_events` table and deterministic message keys.
- **Dynamic Pricing Engine:** Multiplier computed from demand velocity and scarcity, strictly locked at hold time so customers are never bait-and-switched.
- **Chaos-Hardened:** Self-recovers when consumer containers are killed mid-flight, Redis state is flushed, or duplicate delivery occurs.

---

## Quickstart (Local Development)

### Prerequisites
- Python 3.12+
- Docker Desktop with WSL2 backend (or Docker Engine)
- Git

### Start the Stack
```bash
# Copy default environment variables
cp .env.example .env

# Start dev-min profile (Postgres, Redis, API)
make up

# Check health
curl http://localhost:8000/health
curl http://localhost:8000/ready
```

### Run Tests
```bash
make test
```

---

## Hardware & Deployment Note
Stampede is engineered to run end-to-end at zero cost. Development and testing run locally in Docker, and the production target is a single Oracle Cloud Infrastructure Always Free Ampere A1 VM (2 OCPUs, 12 GB RAM). It does not rely on paid managed services.
