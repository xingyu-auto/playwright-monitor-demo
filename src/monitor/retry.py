"""Retry-After parsing and retry decisions (spec 4.1). Pure functions; clock injected.

Usage in the scraper: after attempt N (1-based) fails with a retryable outcome, call
plan_retry(...). If action == RETRY, sleep(plan.wait_s) via the injected sleeper.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from enum import Enum

_INT_RE = re.compile(r"^\s*-?\d+\s*$")


class RetryAfterKind(str, Enum):
    ABSENT = "absent"  # header not sent
    SECONDS = "seconds"  # valid delta-seconds or HTTP date (date already converted)
    INVALID = "invalid"  # empty, negative or unparseable -> treated as absent


@dataclass(frozen=True)
class RetryAfter:
    kind: RetryAfterKind
    seconds: float | None = None
    raw: str | None = None
    is_date: bool = False

    def describe(self) -> str:
        if self.kind is RetryAfterKind.ABSENT:
            return "no retry-after"
        if self.kind is RetryAfterKind.INVALID:
            return f'retry-after invalid: "{self.raw}"'
        if self.is_date:
            return f"retry-after={self.raw!r} ({self.seconds:.1f}s)"
        return f"retry-after={self.seconds:g}s"


def parse_retry_after(raw: str | None, now: datetime) -> RetryAfter:
    """Parse a Retry-After header value. `now` must be timezone-aware."""
    if raw is None:
        return RetryAfter(RetryAfterKind.ABSENT)
    value = raw.strip()
    if not value:
        return RetryAfter(RetryAfterKind.INVALID, raw=raw)
    if _INT_RE.match(value):
        seconds = int(value)
        if seconds < 0:
            return RetryAfter(RetryAfterKind.INVALID, raw=raw)
        return RetryAfter(RetryAfterKind.SECONDS, float(seconds), raw=raw)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return RetryAfter(RetryAfterKind.INVALID, raw=raw)
    if when is None:
        return RetryAfter(RetryAfterKind.INVALID, raw=raw)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    delta = (when - now).total_seconds()
    return RetryAfter(RetryAfterKind.SECONDS, max(0.0, delta), raw=raw, is_date=True)


class RetryAction(str, Enum):
    RETRY = "retry"
    GIVE_UP_EXHAUSTED = "give_up_exhausted"
    GIVE_UP_CAP = "give_up_cap"  # Retry-After above cap: do not wait, do not retry


@dataclass(frozen=True)
class RetryPlan:
    action: RetryAction
    wait_s: float = 0.0
    retry_after: RetryAfter | None = None
    warning: str | None = None  # set when the header was present but invalid
    detail: str = ""


def backoff_delay(retry_index: int, backoff_base_s: float) -> float:
    """Exponential backoff: base * 2^n, n = 0 for the first retry."""
    return backoff_base_s * (2**retry_index)


def plan_retry(
    attempt: int,
    max_attempts: int,
    backoff_base_s: float,
    retry_after_cap_s: float,
    retry_after_raw: str | None,
    now: datetime,
) -> RetryPlan:
    """Decide what to do after failed attempt number `attempt` (1-based)."""
    ra = parse_retry_after(retry_after_raw, now)
    warning = ra.describe() if ra.kind is RetryAfterKind.INVALID else None
    if ra.kind is RetryAfterKind.SECONDS and ra.seconds is not None and ra.seconds > retry_after_cap_s:
        return RetryPlan(
            RetryAction.GIVE_UP_CAP,
            retry_after=ra,
            warning=warning,
            detail=f"retry-after {ra.seconds:g}s exceeds cap {retry_after_cap_s:g}s",
        )
    if attempt >= max_attempts:
        return RetryPlan(
            RetryAction.GIVE_UP_EXHAUSTED,
            retry_after=ra,
            warning=warning,
            detail=f"after {attempt} attempts",
        )
    if ra.kind is RetryAfterKind.SECONDS and ra.seconds is not None:
        wait = ra.seconds
    else:
        wait = backoff_delay(attempt - 1, backoff_base_s)
    return RetryPlan(RetryAction.RETRY, wait_s=wait, retry_after=ra, warning=warning)
