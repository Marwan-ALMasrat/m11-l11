"""YOUR tests for the observability layer.

Per the lab guide, write at least 3 substantive tests, each with at least
1 assertion. The autograder enforces only the structure (3+ test functions,
each with an `assert` and a non-stub body); the specific behaviors you
choose to verify are up to you.

You name the tests, you decide what to assert, you choose the test
strategy (TestClient + header inspection? caplog + log parsing?
/metrics scrape + counter delta?). The placeholders below show one
possible split (one test per middleware), but you are free to pick any
three behaviors that exercise meaningful properties of your
instrumentation -- e.g. test that the request-id flows across two
sequential requests with distinct ids, test that the metrics counter
reflects a 500 response status correctly, test that the structured log
line carries the X-Request-ID matching the response header.

The autograder does not import your test function names; rename them
freely.
"""

import json
import logging
import re

import pytest
from fastapi.testclient import TestClient

from api.main import app

client = TestClient(app)


def test_one():
    """X-Request-ID header is present and non-empty after a request."""
    resp = client.get("/healthz")
    header = resp.headers.get("x-request-id") or resp.headers.get("X-Request-ID")
    assert header is not None
    assert len(header) >= 8


def test_two():
    """requests_total counter increments after a request."""
    before_body = client.get("/metrics").text
    pattern = re.compile(
        r'^requests_total\{[^}]*path="/healthz"[^}]*\}\s+([0-9.eE+-]+)',
        re.MULTILINE,
    )
    m = pattern.search(before_body)
    before = float(m.group(1)) if m else 0.0

    client.get("/healthz")

    after_body = client.get("/metrics").text
    m2 = pattern.search(after_body)
    after = float(m2.group(1)) if m2 else 0.0

    assert after >= before + 1


def test_three(caplog):
    """Structured log line carries the same request_id as the response header."""
    with caplog.at_level(logging.INFO):
        resp = client.get("/healthz")

    response_rid = resp.headers.get("x-request-id") or resp.headers.get("X-Request-ID")
    assert response_rid

    found = False
    for record in caplog.records:
        try:
            obj = json.loads(record.getMessage())
        except (ValueError, TypeError):
            continue
        if obj.get("request_id") == response_rid:
            found = True
            break

    assert found