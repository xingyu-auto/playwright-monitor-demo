"""Data models shared across the monitor."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, Field


class CheckStatus(str, Enum):
    OK = "OK"
    OUT_OF_STOCK = "OUT_OF_STOCK"
    PARSE_ERROR = "PARSE_ERROR"
    NOT_FOUND = "NOT_FOUND"
    NETWORK_ERROR = "NETWORK_ERROR"
    RATE_LIMITED = "RATE_LIMITED"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    ACCESS_DENIED = "ACCESS_DENIED"
    BLOCKED_CHALLENGE = "BLOCKED_CHALLENGE"
    SKIPPED_CIRCUIT_OPEN = "SKIPPED_CIRCUIT_OPEN"

    def __str__(self) -> str:  # keep plain value in f-strings
        return self.value


class ChangeType(str, Enum):
    NEW = "NEW"
    WENT_OUT_OF_STOCK = "WENT_OUT_OF_STOCK"
    BACK_IN_STOCK = "BACK_IN_STOCK"
    PRICE_UP = "PRICE_UP"
    PRICE_DOWN = "PRICE_DOWN"
    UNCHANGED = "UNCHANGED"

    def __str__(self) -> str:
        return self.value


class StockState(str, Enum):
    IN_STOCK = "IN_STOCK"
    OUT_OF_STOCK = "OUT_OF_STOCK"
    UNKNOWN = "UNKNOWN"

    def __str__(self) -> str:
        return self.value


# Statuses that update the baseline (spec 3.6).
BASELINE_STATUSES = frozenset({CheckStatus.OK, CheckStatus.OUT_OF_STOCK})
# Statuses that produce a full-page screenshot (spec 3.3).
SCREENSHOT_STATUSES = frozenset(
    {
        CheckStatus.PARSE_ERROR,
        CheckStatus.AUTH_REQUIRED,
        CheckStatus.ACCESS_DENIED,
        CheckStatus.BLOCKED_CHALLENGE,
    }
)
# Statuses that open the site circuit immediately (spec 3.3).
CIRCUIT_TRIP_STATUSES = frozenset(
    {
        CheckStatus.RATE_LIMITED,
        CheckStatus.AUTH_REQUIRED,
        CheckStatus.ACCESS_DENIED,
        CheckStatus.BLOCKED_CHALLENGE,
    }
)
ALERT_CHANGE_TYPES = frozenset(
    {
        ChangeType.PRICE_UP,
        ChangeType.PRICE_DOWN,
        ChangeType.WENT_OUT_OF_STOCK,
        ChangeType.BACK_IN_STOCK,
    }
)


class TargetConfig(BaseModel):
    """One row of the customer CSV."""

    row: int = Field(description="1-based CSV line number (header is line 1)")
    sku_id: str
    name: str
    site_group: str
    url: str
    expected_currency: str
    price_selector: str
    stock_selector: str | None = None


class MonitorResult(BaseModel):
    """One output row (Results sheet / results.csv)."""

    seq: int
    sku_id: str
    name: str
    site_group: str
    status: CheckStatus
    stock_state: StockState | None = None
    current_price: Decimal | None = None
    currency: str | None = None
    prev_price: Decimal | None = None
    price_delta: Decimal | None = None
    price_delta_pct: Decimal | None = None
    change_type: ChangeType | None = None
    http_status: int | None = None
    attempts: int = 0
    elapsed_ms: int = 0
    final_url: str | None = None
    checked_at: str = ""
    screenshot_path: str | None = None
    error_detail: str | None = None


class BaselineEntry(BaseModel):
    currency: str
    stock_state: StockState
    last_observed_price: Decimal | None = None
    last_valid_price: Decimal | None = None
    checked_at: str
    run_id: str


class RunSummary(BaseModel):
    run_id: str
    mode: str
    started_at: str
    finished_at: str
    duration_s: float
    total: int
    status_counts: dict[str, int]
    change_counts: dict[str, int]
    circuit_open_sites: list[str]
    alerts_count: int
    baseline_path: str
    baseline_committed: bool
    exit_code: int
    run_dir: str = ""
    error: str | None = None


@dataclass(frozen=True)
class RunParams:
    """Timing/retry parameters (spec 4.1). All values in seconds."""

    nav_timeout_s: float
    field_timeout_s: float
    screenshot_timeout_s: float
    min_interval_s: float
    backoff_base_s: float
    retry_after_cap_s: float
    challenge_grace_s: float
    max_attempts: int = 3
    network_circuit_threshold: int = 3

    @classmethod
    def live(cls) -> "RunParams":
        return cls(30, 10, 10, 2, 2, 60, 8)

    @classmethod
    def demo(cls) -> "RunParams":
        return cls(5, 2, 5, 0, 0.2, 2, 0)

    @classmethod
    def for_mode(cls, mode: str) -> "RunParams":
        return cls.demo() if mode == "demo" else cls.live()
