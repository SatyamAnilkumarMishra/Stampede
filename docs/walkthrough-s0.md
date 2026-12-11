# Stage S0 Walkthrough: Skeleton & Tooling

## 1. What Was Built
- **Project Structure**: Created root configuration and directory scaffolding following `repository_structure`.
- **Environment & Settings**: Configured `pydantic-settings` in `app/config.py` enforcing type-safe configuration reading with defaults matching business targets.
- **FastAPI Core**:
  - App factory pattern (`create_app()`) in `app/main.py`.
  - Correlation context middleware attaching `X-Request-Id` and execution latency `X-Response-Time-Ms` to every request.
  - Standardized JSON exception envelope matching `{"error": {"code": ..., "message": ..., "request_id": ...}}`.
  - Liveness probe (`GET /health`) returning process responsiveness.
  - Readiness probe (`GET /ready`) actively probing PostgreSQL and Redis connectivity.
- **Datastore Clients**:
  - `app/db/session.py`: Thread-safe SQLAlchemy 2.0 synchronous engine with connection pre-pinging.
  - `app/redis/client.py`: Redis client with connection timeouts and ping capability.
- **Database Migrations**: Initialized Alembic (`alembic.ini`, `app/db/migrations/env.py`) dynamically reading configuration from `app.config`.
- **Packaging & Containers**:
  - `pyproject.toml` with `ruff` and `pytest` configs.
  - Multi-stage `Dockerfile` (builder and runtime, unprivileged non-root user `stampede`).
  - `docker-compose.yml` supporting profile isolation (`dev-min`, `core`).
- **Unit Test Suite**: `tests/unit/test_health.py` asserting `/health`, `/ready` status codes under both healthy and degraded scenarios, and middleware header injection.

---

## 2. Why & Core Decisions

### Decision 1: Dedicated `/health` vs `/ready` Separation
- **Why**: Container orchestrators (Docker, Kubernetes, VM supervisor) need to distinguish whether a process has crashed (`/health`) versus whether it is temporarily waiting on external dependencies (`/ready`).
- **What breaks without it**: If a combined healthcheck fails when Postgres is momentarily overloaded, the orchestrator kills the API container, triggering cascading restarts and thundering herds across the cluster.
- **Rejected Alternatives**:
  - *Single combined `/health` probe checking all datastores*: Cascades downstream datastore blips into application restarts.
  - *No probes / static port listening check*: Leaves zombie containers in routing pools when datastore connections deadlock.

### Decision 2: `pydantic-settings` with Explicit Type Validation
- **Why**: Fail-fast on boot. An invalid database URL, malformed pricing float, or missing secret stops the service before accepting any customer requests.
- **What breaks without it**: Runtime `KeyError` or `ValueError` crashes user transactions in flight hours after deployment.
- **Rejected Alternatives**:
  - *`os.getenv()` scattered in handlers*: Lack of centralized default values, silent `None` bugs, untyped strings requiring ad-hoc casting.
  - *Custom JSON/YAML parser*: Introduces non-standard dependencies without automatic schema validation or `.env` hierarchy support.

### Decision 3: Multi-Stage Container Build with Non-Root User
- **Why**: Python packages requiring C-extensions (like `psycopg2`, `confluent-kafka`) require `build-essential` and development headers to compile, which are bloat and security attack surfaces in production. The final image contains only runtime wheels and executes as UID `1000:1000`.
- **What breaks without it**: Fat container images (800MB+ vs <200MB) slow down deployment, consume limited Oracle VM storage, and expose compile tools to remote execution vulnerabilities.
- **Rejected Alternatives**:
  - *Single-stage build running as `root`*: Violates principle of least privilege; insecure for multi-tenant environments.
  - *Installing packages directly in the host OS*: Causes environment drift between local development and the Oracle Cloud ARM VM.

---

## 3. Failure Modes & How the System Behaves

1. **Database Unreachable on Boot or During Operation**
   - *Behavior*: `check_db_ready()` catches the connection exception; `/ready` returns HTTP 503 `{"status": "degraded", "dependencies": {"postgres": "unreachable", ...}}`. The process remains alive (`/health` returns 200), preventing the container manager from endlessly restarting it while Postgres recovers.

2. **Redis Unreachable or Maxmemory Flushed**
   - *Behavior*: `check_redis_ready()` fails; `/ready` immediately returns HTTP 503. Edge proxies (Nginx) using health probes stop forwarding traffic to the degraded instance.

3. **Missing or Corrupted Environment Variables**
   - *Behavior*: If an invalid type is passed (e.g., `JWT_EXPIRE_MINUTES="half-hour"`), Pydantic's `ValidationError` halts process startup with a fatal log indicating the exact offending variable.
