"""Runner-level regressions from the 2026-12-11 review: wrong data must never reach the baseline.

Kept apart from test_browser_routes_review.py because execute_run starts its own Playwright
(one sync Playwright per thread at a time). Spec: §3.4, §3.6.
"""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

import pytest

from monitor.diff import save_baseline
from monitor.models import BaselineEntry, RunParams, StockState as K
from monitor.runner import execute_run

from conftest import make_target


def product(srv, price: str, stock: str) -> str:
    return srv.url(f"/test/product?price={quote(price)}&stock={quote(stock)}")


# ------------------------------------------------------------------ runner level: baseline protection (P1)
def _seed(state_dir: Path, sku: str, price: str, stock: K) -> bytes:
    entry = BaselineEntry(currency="USD", stock_state=stock, last_observed_price=Decimal(price),
                          last_valid_price=Decimal(price), checked_at="2026-12-10T10:00:00+08:00", run_id="seed")
    save_baseline(state_dir / "baseline_demo.json", {sku: entry}, "demo", "2026-12-10T10:00:00+08:00")
    return (state_dir / "baseline_demo.json").read_bytes()


@pytest.mark.parametrize("bad_price", ["$.99", "$- 5.00", "-$5", "Call for price (pack of 10)"])
def test_bad_price_is_parse_error_and_keeps_baseline(demo_server, tmp_path, bad_price):
    state_dir = tmp_path / "state"
    before = _seed(state_dir, "SKU-1", "45.00", K.IN_STOCK)
    t = make_target(product(demo_server, bad_price, "In Stock"), sku="SKU-1")
    s = execute_run([t], "demo", replace(RunParams.demo(), field_timeout_s=1.0), tmp_path / "runs", state_dir)
    assert s.exit_code == 0 and s.status_counts["PARSE_ERROR"] == 1, s.status_counts
    entry = json.loads((state_dir / "baseline_demo.json").read_text(encoding="utf-8"))["entries"]["SKU-1"]
    old = json.loads(before.decode("utf-8"))["entries"]["SKU-1"]
    assert entry == old  # untouched: same price, stock, run_id


def test_not_available_after_oos_is_no_back_in_stock(demo_server, tmp_path):
    state_dir = tmp_path / "state"
    _seed(state_dir, "SKU-1", "45.00", K.OUT_OF_STOCK)
    t = make_target(product(demo_server, "$45.00", "Not available"), sku="SKU-1")
    s = execute_run([t], "demo", replace(RunParams.demo(), field_timeout_s=1.0), tmp_path / "runs", state_dir)
    assert s.exit_code == 0
    assert s.status_counts["OUT_OF_STOCK"] == 1
    assert s.change_counts["BACK_IN_STOCK"] == 0
    assert s.change_counts["UNCHANGED"] == 1
    assert s.alerts_count == 0


