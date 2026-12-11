"""Retry-After parsing and retry planning (spec 4.1 table). Clock injected, no real waits.

plan_retry() is status-agnostic: the 429 -> RATE_LIMITED / 503 -> NETWORK_ERROR mapping
is done by the scraper and is covered for both codes in test_browser_routes.py.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest

from monitor.retry import RetryAction, RetryAfterKind, backoff_delay, parse_retry_after, plan_retry

NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
CAP = 60.0
BASE = 2.0


def http_date(delta_s: float) -> str:
    return format_datetime(NOW + timedelta(seconds=delta_s), usegmt=True)


# ------------------------------------------------------------------ parse_retry_after
PARSE_CASES = [
    # raw, kind, seconds
    (None, RetryAfterKind.ABSENT, None),
    ("", RetryAfterKind.INVALID, None),
    ("   ", RetryAfterKind.INVALID, None),
    ("abc", RetryAfterKind.INVALID, None),
    ("-5", RetryAfterKind.INVALID, None),
    ("1.5", RetryAfterKind.INVALID, None),
    ("0", RetryAfterKind.SECONDS, 0.0),
    ("1", RetryAfterKind.SECONDS, 1.0),
    (" 30 ", RetryAfterKind.SECONDS, 30.0),
    ("120", RetryAfterKind.SECONDS, 120.0),
    (http_date(10), RetryAfterKind.SECONDS, 10.0),
    (http_date(-3600), RetryAfterKind.SECONDS, 0.0),  # past date -> 0
]


@pytest.mark.parametrize("raw,kind,seconds", PARSE_CASES)
def test_parse_retry_after(raw, kind, seconds):
    ra = parse_retry_after(raw, NOW)
    assert ra.kind is kind
    assert ra.seconds == seconds


# ------------------------------------------------------------------ plan_retry (spec 4.1 table)
PLAN_CASES = [
    # id, attempt, raw, action, wait, warning substring, detail substring
    ("seconds<=cap", 1, "5", RetryAction.RETRY, 5.0, None, ""),
    ("seconds==cap", 1, "60", RetryAction.RETRY, 60.0, None, ""),
    ("http-date<=cap", 1, http_date(20), RetryAction.RETRY, 20.0, None, ""),
    ("past-date", 1, http_date(-3600), RetryAction.RETRY, 0.0, None, ""),
    ("empty->backoff", 1, "", RetryAction.RETRY, 2.0, 'retry-after invalid: ""', ""),
    ("negative->backoff", 2, "-5", RetryAction.RETRY, 4.0, 'retry-after invalid: "-5"', ""),
    ("invalid->backoff", 1, "abc", RetryAction.RETRY, 2.0, 'retry-after invalid: "abc"', ""),
    ("absent->backoff#1", 1, None, RetryAction.RETRY, 2.0, None, ""),
    ("absent->backoff#2", 2, None, RetryAction.RETRY, 4.0, None, ""),
    ("over-cap seconds", 1, "120", RetryAction.GIVE_UP_CAP, 0.0, None, "retry-after 120s exceeds cap 60s"),
    ("over-cap http-date", 1, http_date(600), RetryAction.GIVE_UP_CAP, 0.0, None, "exceeds cap 60s"),
    ("exhausted", 3, "1", RetryAction.GIVE_UP_EXHAUSTED, 0.0, None, "after 3 attempts"),
    ("exhausted-invalid", 3, "abc", RetryAction.GIVE_UP_EXHAUSTED, 0.0, 'retry-after invalid: "abc"', "after 3 attempts"),
    ("over-cap wins over exhausted", 3, "120", RetryAction.GIVE_UP_CAP, 0.0, None, "exceeds cap"),
]


@pytest.mark.parametrize(
    "attempt,raw,action,wait,warning,detail", [c[1:] for c in PLAN_CASES], ids=[c[0] for c in PLAN_CASES]
)
def test_plan_retry(attempt, raw, action, wait, warning, detail):
    plan = plan_retry(attempt, 3, BASE, CAP, raw, NOW)
    assert plan.action is action
    assert plan.wait_s == pytest.approx(wait)
    if warning is None:
        assert plan.warning is None
    else:
        assert plan.warning is not None and warning in plan.warning
    assert detail in plan.detail


def test_backoff_is_exponential():
    assert [backoff_delay(n, 0.2) for n in range(3)] == pytest.approx([0.2, 0.4, 0.8])


def test_retry_after_raw_kept_in_describe():
    assert parse_retry_after("abc", NOW).describe() == 'retry-after invalid: "abc"'
    assert parse_retry_after("1", NOW).describe() == "retry-after=1s"
