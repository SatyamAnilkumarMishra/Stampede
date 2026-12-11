"""Unit tests for Stage S7: Prometheus /metrics endpoint and structured JSON logging."""

import json
import logging

from fastapi.testclient import TestClient

from app.core.logging import JsonLogFormatter, correlation_id_var


def test_prometheus_metrics_endpoint_exposes_counters(client: TestClient):
    # Hit health endpoint so http_requests_total increments
    r_health = client.get("/health")
    assert r_health.status_code == 200

    r_metrics = client.get("/metrics")
    assert r_metrics.status_code == 200
    body = r_metrics.text
    assert "http_requests_total" in body
    assert "http_request_duration_seconds" in body
    assert "oversell_detected_total" in body


def test_json_log_formatter_includes_correlation_id():
    formatter = JsonLogFormatter()
    token = correlation_id_var.set("req-corr-42")
    try:
        record = logging.LogRecord(
            name="stampede.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="hold created",
            args=(),
            exc_info=None,
        )
        parsed = json.loads(formatter.format(record))
        assert parsed["level"] == "INFO"
        assert parsed["message"] == "hold created"
        assert parsed["correlation_id"] == "req-corr-42"
        assert "timestamp" in parsed
    finally:
        correlation_id_var.reset(token)
