"""Shared fixtures for the MVP test suite (offline only; 127.0.0.1 + OS-assigned ports).

Expectations come from the MVP specification; section numbers are cited per test.
"""

from __future__ import annotations

import csv
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from monitor.demo_site import DemoServer
from monitor.models import RunParams, TargetConfig
from monitor.runlog import RunLog

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PYTHON = sys.executable

TARGET_COLUMNS = ("sku_id", "name", "site_group", "url", "expected_currency", "price_selector", "stock_selector")


class ListLog(RunLog):
    """RunLog that keeps (tag, message) pairs in memory instead of a file."""

    def __init__(self) -> None:
        super().__init__(path=None, console=None, echo=False)
        self.records: list[tuple[str, str]] = []

    def _write(self, tag: str, msg: str) -> None:  # noqa: D401
        super()._write(tag, msg)
        self.records.append((tag, msg))

    def lines(self, tag: str) -> list[str]:
        return [m for t, m in self.records if t == tag]


class SleepRecorder:
    """Injected sleep: records requested waits, never actually sleeps."""

    def __init__(self) -> None:
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def make_target(
    url: str,
    sku: str = "T-1",
    site: str = "test_site",
    currency: str = "USD",
    price_selector: str = ".product-price",
    stock_selector: str | None = ".stock-status",
    row: int = 2,
    name: str = "Test Product",
) -> TargetConfig:
    return TargetConfig(
        row=row,
        sku_id=sku,
        name=name,
        site_group=site,
        url=url,
        expected_currency=currency,
        price_selector=price_selector,
        stock_selector=stock_selector,
    )


def write_targets_csv(path: Path, rows: list[dict[str, str]], columns=TARGET_COLUMNS, bom: bool = False) -> Path:
    with path.open("w", encoding="utf-8-sig" if bom else "utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(columns), extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return path


# Short parameters for browser tests (spec 4.1 demo column, with a shorter field wait).
TEST_PARAMS = replace(RunParams.demo(), field_timeout_s=1.0)


@pytest.fixture(scope="session")
def demo_server():
    with DemoServer(port=0) as srv:
        yield srv


@pytest.fixture
def run_dirs(tmp_path: Path) -> tuple[Path, Path]:
    out_root, state_dir = tmp_path / "runs", tmp_path / "state"
    return out_root, state_dir
