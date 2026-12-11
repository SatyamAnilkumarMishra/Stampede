# Stampede Verification & Test Results

## Environment
- **Host:** Windows 11, 16 GB RAM, 16 logical processors, Python 3.13.5
- **Test Backend:** File-backed SQLite (WAL mode) + FakeRedis with `lupa` Lua engine + `InMemoryMessageBus`

## Verified Test Suites (56 / 56 Passing)
| Suite | Scope | Outcome |
|---|---|---|
| `tests/concurrency/test_naive_oversell.py` | Stage S1 read-modify-write oversell demo (`v0-naive` baseline) | **PASS** (proves naive oversells > 10 on 10 capacity) |
| `tests/concurrency/test_redis_atomic_holds.py` | 200 parallel buyers competing for 20 tickets | **PASS** (0 oversold, invariant PASS) |
| `tests/concurrency/test_waiting_room_and_pricing.py` | 1,000-user FIFO queue + dynamic pricing surge/decay | **PASS** |
| `tests/concurrency/test_kafka_saga_chaos.py` | End-to-end saga, 5x duplicate delivery, timeout sweeper | **PASS** (invariant PASS) |
| `tests/chaos/test_reconciler_and_dlq.py` | Redis `FLUSHALL` recovery, DLQ replay, audit log | **PASS** (invariant PASS) |
| `tests/unit/test_scheduler_and_simulator.py` | Conditional scheduler, 50-bot simulation on 10 tickets | **PASS** (`oversold == 0`) |
| `tests/unit/test_metrics_and_logging.py` | Prometheus `/metrics` & JSON correlation logs | **PASS** |

## Docker & Oracle VM Measurements
Record `docker stats` memory usage and `k6` p95 latency numbers here when running the full `core` + `observability` stack.
