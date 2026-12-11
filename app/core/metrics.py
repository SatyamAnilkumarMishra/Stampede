"""Prometheus metrics definitions and /metrics endpoint (Feature F15)."""

from fastapi import APIRouter, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

router = APIRouter(tags=["observability"])

http_requests_total = Counter(
    "http_requests_total",
    "Total HTTP requests processed",
    ["method", "route", "status"],
)

http_request_duration_seconds = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency in seconds",
    ["method", "route"],
)

holds_created_total = Counter(
    "holds_created_total",
    "Total atomic holds created",
    ["tier_id"],
)

holds_rejected_total = Counter(
    "holds_rejected_total",
    "Total hold attempts rejected",
    ["reason"],
)

orders_total = Counter(
    "orders_total",
    "Total orders transitioning to terminal or pending statuses",
    ["status"],
)

oversell_detected_total = Counter(
    "oversell_detected_total",
    "Count of oversell invariant violations detected (must remain 0)",
)

redis_script_duration_seconds = Histogram(
    "redis_script_duration_seconds",
    "Execution duration of Redis Lua scripts",
    ["script_name"],
)

dlq_messages_total = Counter(
    "dlq_messages_total",
    "Total messages routed to dead-letter queues",
    ["original_topic"],
)

waiting_room_queue_length = Gauge(
    "waiting_room_queue_length",
    "Current number of users queued in waiting room",
    ["event_id"],
)

price_multiplier = Gauge(
    "price_multiplier",
    "Current dynamic pricing multiplier per tier",
    ["tier_id"],
)

reconciler_corrections_total = Counter(
    "reconciler_corrections_total",
    "Total Redis stock corrections applied by the reconciler",
)

outbox_unpublished_count = Gauge(
    "outbox_unpublished_count",
    "Current backlog of unpublished outbox rows",
)

pricing_staleness_seconds = Gauge(
    "pricing_staleness_seconds",
    "Seconds since last dynamic pricing recompute",
    ["tier_id"],
)


@router.get("/metrics", include_in_schema=False)
def prometheus_metrics() -> Response:
    """Expose Prometheus metrics in text exposition format."""
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
