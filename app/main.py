"""FastAPI application factory and middleware configuration."""

import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.core.errors import StampedeException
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

    # Middleware: Request ID and latency headers
    @app.middleware("http")
    async def request_context_middleware(request: Request, call_next):
        request_id = request.headers.get("X-Request-Id") or str(uuid.uuid4())
        start_time = time.perf_counter()

        response = await call_next(request)

        duration_ms = (time.perf_counter() - start_time) * 1000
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

    return app


app = create_app()
