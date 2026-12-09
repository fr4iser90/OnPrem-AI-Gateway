"""Tests for app/metrics_registry.py (GET /metrics). No prior test file.
User: "jo kannst du alles implementieren?"
"""

from __future__ import annotations

from app.metrics_registry import record_request, render_prometheus, reset_for_tests


def test_record_and_render():
    reset_for_tests()
    record_request(
        result="ok",
        status=200,
        service="gufo",
        duration_ms=12.5,
        tokens_in=10,
        tokens_out=20,
    )
    text = render_prometheus()
    assert "onprem_up 1" in text
    assert "onprem_requests_total" in text
    assert 'service="gufo"' in text
    assert "onprem_tokens_total" in text
