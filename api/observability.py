"""Observability layer for the M10 backend.

This module is where you (the learner) declare the three Prometheus metric
families and implement the three ASGI middleware classes that the autograder
exercises through the FastAPI app.

What lives here, and why:

  - Three metric families. A counter for request volume by (path, status), a
    histogram for request latency by path, and a gauge for in-flight requests.
    Together they answer "how much traffic, how slow, how concurrent."

  - Three middlewares. A request-id layer that attaches a per-request
    correlation id to the response and to the logging context. A
    structured-logging layer that emits one JSON line per response. A metrics
    layer that increments the counter, observes the latency histogram, and
    brackets the request with the in-flight gauge.

  Ordering matters: request-id is outermost (so it wraps the logging line),
  logging is middle, metrics is innermost (closest to the route).

Where to put what:

  - Declarations at MODULE SCOPE. If you declare a Counter / Histogram / Gauge
    inside a function or inside a middleware __call__, you will hit
    `Duplicated timeseries in CollectorRegistry` on the second request --
    every request re-runs the function. Module scope means the registry sees
    the declaration once at import time.

  - Label cardinality matters. The Lab's `requests_total` Counter uses
    exactly two labels: {path, status}. Do NOT add user-id, query-text,
    full-URL, or any other unbounded label.

Methodology pointers:

  - Reading sections 6-10 cover middleware, metric types, label cardinality.
  - See Common Pitfalls #1-#4 in the lab guide.
"""

import contextvars
import json
import logging
import time
import uuid

from prometheus_client import Counter, Gauge, Histogram

# ---------------------------------------------------------------------------
# Module-level ContextVar for request-id propagation
# ---------------------------------------------------------------------------
request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "request_id", default=""
)

# ---------------------------------------------------------------------------
# Three metric families at module scope
# ---------------------------------------------------------------------------
requests_total = Counter(
    "requests_total",
    "Total HTTP requests",
    ["path", "status"],
)

request_latency_seconds = Histogram(
    "request_latency_seconds",
    "Request latency in seconds",
    ["path"],
)

inflight_requests = Gauge(
    "inflight_requests",
    "In-flight requests",
)

# ---------------------------------------------------------------------------
# Middlewares — pure ASGI classes (not BaseHTTPMiddleware)
# ---------------------------------------------------------------------------

class RequestIdMiddleware:
    """Outermost middleware: generates a unique request-id per request."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        rid = uuid.uuid4().hex
        token = request_id_var.set(rid)

        async def send_with_header(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append(
                    (b"x-request-id", rid.encode())
                )
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_header)
        finally:
            request_id_var.reset(token)


class StructuredLoggingMiddleware:
    """Middle layer: emits one JSON log line per request."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        status_code = 500
        path = scope.get("path", "")

        async def send_capturing_status(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_capturing_status)
        finally:
            latency_ms = round((time.perf_counter() - started) * 1000, 2)
            log_line = json.dumps({
                "ts": time.time(),
                "level": "INFO",
                "request_id": request_id_var.get(),
                "path": path,
                "status": status_code,
                "latency_ms": latency_ms,
            })
            logging.getLogger("m11.api").info(log_line)


class MetricsMiddleware:
    """Innermost middleware: records Prometheus metrics."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        is_metrics = path.rstrip("/") == "/metrics"

        if not is_metrics:
            inflight_requests.inc()

        started = time.perf_counter()
        status_code = 500

        async def send_capturing_status(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_capturing_status)
        finally:
            if not is_metrics:
                inflight_requests.dec()
                elapsed = time.perf_counter() - started
                requests_total.labels(
                    path=path, status=str(status_code)
                ).inc()
                request_latency_seconds.labels(path=path).observe(elapsed)