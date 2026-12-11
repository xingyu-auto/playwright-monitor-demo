"""Site circuit breaker (spec 3.3 circuit column + 4.3). Pure state machine, no clock needed."""

from __future__ import annotations

import pytest

from monitor.circuit import CircuitBreaker
from monitor.models import CheckStatus as S

TRIP = [S.RATE_LIMITED, S.AUTH_REQUIRED, S.ACCESS_DENIED, S.BLOCKED_CHALLENGE]
NO_TRIP = [S.OK, S.OUT_OF_STOCK, S.PARSE_ERROR, S.NOT_FOUND]


@pytest.mark.parametrize("status", TRIP)
def test_trip_statuses_open_immediately(status):
    cb = CircuitBreaker()
    opened = cb.record("a", "SKU-1", status, "why")
    assert opened is not None and cb.is_open("a")
    assert opened.trigger_sku == "SKU-1" and opened.trigger_status is status
    assert "SKU-1" in opened.describe() and str(status) in opened.describe()


@pytest.mark.parametrize("status", NO_TRIP)
def test_other_statuses_never_open(status):
    cb = CircuitBreaker()
    for i in range(5):
        assert cb.record("a", f"S{i}", status) is None
    assert not cb.is_open("a")


def test_three_consecutive_network_errors_open():
    cb = CircuitBreaker()
    assert cb.record("a", "S1", S.NETWORK_ERROR, "HTTP 503") is None
    assert cb.record("a", "S2", S.NETWORK_ERROR, "HTTP 503") is None
    opened = cb.record("a", "S3", S.NETWORK_ERROR, "HTTP 503")
    assert opened is not None and opened.trigger_sku == "S3"
    assert "3 consecutive NETWORK_ERROR" in opened.reason


@pytest.mark.parametrize("breaker", [S.OK, S.OUT_OF_STOCK, S.PARSE_ERROR, S.NOT_FOUND])
def test_non_network_result_resets_streak(breaker):
    cb = CircuitBreaker()
    cb.record("a", "S1", S.NETWORK_ERROR)
    cb.record("a", "S2", S.NETWORK_ERROR)
    cb.record("a", "S3", breaker)
    cb.record("a", "S4", S.NETWORK_ERROR)
    assert cb.record("a", "S5", S.NETWORK_ERROR) is None
    assert not cb.is_open("a")
    assert cb.record("a", "S6", S.NETWORK_ERROR) is not None


def test_streak_is_per_site():
    cb = CircuitBreaker()
    for sku, site in [("1", "a"), ("2", "b"), ("3", "a"), ("4", "b")]:
        cb.record(site, sku, S.NETWORK_ERROR)
    assert cb.open_sites == []
    cb.record("b", "5", S.NETWORK_ERROR)
    assert cb.open_sites == ["b"]


def test_open_order_and_ignore_after_open():
    cb = CircuitBreaker()
    cb.record("c", "1", S.BLOCKED_CHALLENGE)
    cb.record("b", "2", S.RATE_LIMITED)
    assert cb.record("c", "3", S.ACCESS_DENIED) is None  # already open: original trigger kept
    assert cb.get("c").trigger_sku == "1"
    assert cb.open_sites == ["c", "b"]


def test_threshold_configurable():
    cb = CircuitBreaker(network_threshold=2)
    cb.record("a", "1", S.NETWORK_ERROR)
    assert cb.record("a", "2", S.NETWORK_ERROR) is not None


def test_fresh_breaker_per_run():
    cb = CircuitBreaker()
    cb.record("a", "1", S.RATE_LIMITED)
    assert not CircuitBreaker().is_open("a")
