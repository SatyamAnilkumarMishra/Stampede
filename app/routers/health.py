"""Health and readiness check endpoints."""

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse

from app.db.session import check_db_ready
from app.redis.client import check_redis_ready

router = APIRouter(tags=["health"])


@router.get("/health", status_code=status.HTTP_200_OK)
def health_check() -> dict[str, str]:
    """Process liveness probe. Returns 200 if the process is responsive."""
    return {"status": "ok", "app": "stampede"}


@router.get("/ready")
def readiness_check():
    """Readiness probe. Checks external dependencies (Postgres and Redis)."""
    db_ok = check_db_ready()
    redis_ok = check_redis_ready()

    details = {
        "status": "ready" if (db_ok and redis_ok) else "degraded",
        "dependencies": {
            "postgres": "connected" if db_ok else "unreachable",
            "redis": "connected" if redis_ok else "unreachable",
        },
    }

    if not (db_ok and redis_ok):
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=details,
        )

    return details
