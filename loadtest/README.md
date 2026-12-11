# Stampede Load Tests (`k6`)

## Prerequisites
- Install [k6](https://k6.io/docs/get-started/installation/) locally on your laptop (never run `k6` on the 2-OCPU Oracle VM itself).
- Start the `core` profile (`docker compose --profile core up -d`) and seed/publish a test event.

## Running
```powershell
# 1. Waiting room burst test
k6 run -e BASE_URL=http://localhost -e EVENT_ID=<uuid> -e TOKEN=<jwt> loadtest/k6_waiting_room.js

# 2. Hold + Checkout contention test
k6 run -e BASE_URL=http://localhost -e EVENT_ID=<uuid> -e TIER_ID=<uuid> -e TOKEN=<jwt> loadtest/k6_hold_checkout.js
```

## Verification
After every load test run, verify the conservation invariant:
```powershell
python -m scripts.check_invariant
```
Record hardware specs (CPU, RAM) and p95 latency numbers in `docs/results.md`.
