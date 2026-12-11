"""FastAPI application factory and middleware configuration."""

import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.core.errors import StampedeException
from app.core.logging import correlation_id_var
from app.core.metrics import (
    http_request_duration_seconds,
    http_requests_total,
)
from app.core.metrics import (
    router as metrics_router,
)
from app.routers import (
    admin,
    auth,
    events,
    health,
    holds,
    orders,
    pricing,
    waiting_room,
    waitlist,
)

settings = get_settings()


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    app = FastAPI(
        title="Stampede API",
        description="High-concurrency ticketing engine that stays correct under extreme load.",
        version="0.1.0",
    )

    # Middleware: Request ID, correlation context, and Prometheus metrics
    @app.middleware("http")
    async def request_context_middleware(request: Request, call_next):
        request_id = request.headers.get("X-Request-Id") or str(uuid.uuid4())
        token = correlation_id_var.set(request_id)
        start_time = time.perf_counter()

        try:
            response = await call_next(request)
        finally:
            correlation_id_var.reset(token)

        elapsed = time.perf_counter() - start_time
        duration_ms = elapsed * 1000
        route_obj = request.scope.get("route")
        route_path = getattr(route_obj, "path", request.url.path)

        http_requests_total.labels(
            method=request.method,
            route=route_path,
            status=str(response.status_code),
        ).inc()
        http_request_duration_seconds.labels(
            method=request.method,
            route=route_path,
        ).observe(elapsed)

        response.headers["X-Request-Id"] = request_id
        response.headers["X-Response-Time-Ms"] = f"{duration_ms:.2f}"
        return response

    # Global standardized error handlers
    @app.exception_handler(StampedeException)
    async def stampede_exception_handler(request: Request, exc: StampedeException):
        request_id = request.headers.get("X-Request-Id", str(uuid.uuid4()))
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "request_id": request_id,
                    "details": exc.details,
                }
            },
        )

    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception):
        request_id = request.headers.get("X-Request-Id", str(uuid.uuid4()))
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "INTERNAL_SERVER_ERROR",
                    "message": "An unexpected error occurred.",
                    "request_id": request_id,
                }
            },
        )

    # Register routers
    app.include_router(health.router)
    app.include_router(health.router, prefix="/api")

    app.include_router(auth.router)
    app.include_router(auth.router, prefix="/api")

    app.include_router(events.router)
    app.include_router(events.router, prefix="/api")
    app.include_router(events.organizer_router)
    app.include_router(events.organizer_router, prefix="/api")

    app.include_router(holds.router)
    app.include_router(holds.router, prefix="/api")

    app.include_router(waiting_room.router)
    app.include_router(waiting_room.router, prefix="/api")

    app.include_router(pricing.router)
    app.include_router(pricing.router, prefix="/api")

    app.include_router(orders.router)
    app.include_router(orders.router, prefix="/api")

    app.include_router(waitlist.router)
    app.include_router(waitlist.router, prefix="/api")

    app.include_router(admin.router)
    app.include_router(admin.router, prefix="/api")

    app.include_router(metrics_router)

    return app


app = create_app()
