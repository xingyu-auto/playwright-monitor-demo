"""Two-round demo end to end (spec 2.1 demo list + 6 item 2), packaged demo list, temp dirs.

Per-round duration (<= 20 s target) is recorded as a junit property, not asserted.
"""

from __future__ import annotations

import csv
import json
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import load_workbook

from monitor import cli
from monitor.demo_site import DemoServer, demo_targets_file
from monitor.exporter import COLUMNS
from monitor.loader import load_targets, rewrite_origin
from monitor.models import ChangeType, CheckStatus, RunParams
from monitor.runner import execute_run

ALL_STATUSES = [s.value for s in CheckStatus]
ALL_CHANGES = [c.value for c in ChangeType]


def counts(**nonzero: int) -> dict[str, int]:
    return {k: nonzero.get(k, 0) for k in ALL_STATUSES}


def changes(**nonzero: int) -> dict[str, int]:
    return {k: nonzero.get(k, 0) for k in ALL_CHANGES}


EXPECTED_STATUS = {
    1: counts(OK=4, PARSE_ERROR=1, NETWORK_ERROR=1, RATE_LIMITED=1, BLOCKED_CHALLENGE=1, SKIPPED_CIRCUIT_OPEN=1),
    2: counts(OK=3, OUT_OF_STOCK=1, PARSE_ERROR=1, NETWORK_ERROR=1, RATE_LIMITED=1, BLOCKED_CHALLENGE=1, SKIPPED_CIRCUIT_OPEN=1),
}
EXPECTED_CHANGE = {
    1: changes(NEW=4),
    2: changes(PRICE_UP=1, PRICE_DOWN=1, UNCHANGED=1, WENT_OUT_OF_STOCK=1),
}
# sku -> (status, change_type, price_delta_pct) per round (spec 2.1 table)
EXPECTED_ROWS = {
    1: {
        "SKU-101": ("OK", "NEW", ""),
        "SKU-102": ("OK", "NEW", ""),
        "SKU-103": ("OK", "NEW", ""),
        "SKU-104": ("OK", "NEW", ""),
        "SKU-105": ("PARSE_ERROR", "", ""),
        "SKU-201": ("NETWORK_ERROR", "", ""),
        "SKU-202": ("RATE_LIMITED", "", ""),
        "SKU-301": ("BLOCKED_CHALLENGE", "", ""),
        "SKU-302": ("SKIPPED_CIRCUIT_OPEN", "", ""),
    },
    2: {
        "SKU-101": ("OK", "PRICE_UP", "10.0"),
        "SKU-102": ("OK", "PRICE_DOWN", "-7.6"),
        "SKU-103": ("OK", "UNCHANGED", "0.0"),
        "SKU-104": ("OUT_OF_STOCK", "WENT_OUT_OF_STOCK", "0.0"),
        "SKU-105": ("PARSE_ERROR", "", ""),
        "SKU-201": ("NETWORK_ERROR", "", ""),
        "SKU-202": ("RATE_LIMITED", "", ""),
        "SKU-301": ("BLOCKED_CHALLENGE", "", ""),
        "SKU-302": ("SKIPPED_CIRCUIT_OPEN", "", ""),
    },
}
EXPECTED_SHOTS = ["005_SKU-105.png", "008_SKU-301.png"]
EXPECTED_ALERT_ROWS = {1: 6, 2: 9}


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


@pytest.fixture(scope="module")
def demo_runs(tmp_path_factory):
    root = tmp_path_factory.mktemp("e2e")
    out_root, state_dir = root / "runs", root / "state"
    rounds: dict[int, dict] = {}
    with DemoServer(port=0) as srv:
        with demo_targets_file() as p:
            targets = rewrite_origin(load_targets(p), srv.origin)
        for n in (1, 2):
            srv.set_round(n)
            s = execute_run(targets, "demo", RunParams.demo(), out_root, state_dir, label=f"round{n}")
            run_dir = Path(s.run_dir)
            baseline_file = state_dir / "baseline_demo.json"
            rounds[n] = {
                "summary": s,
                "run_dir": run_dir,
                "summary_json": json.loads((run_dir / "summary.json").read_text(encoding="utf-8")),
                "rows": {r["sku_id"]: r for r in read_csv(run_dir / "results.csv")},
                "baseline": json.loads(baseline_file.read_text(encoding="utf-8")),
            }
    return rounds


@pytest.mark.parametrize("n", [1, 2])
def test_round_counts(demo_runs, n, record_property):
    r = demo_runs[n]
    sj = r["summary_json"]
    record_property(f"round{n}_duration_s", sj["duration_s"])
    assert sj["exit_code"] == 0
    assert sj["total"] == 9
    assert sj["status_counts"] == EXPECTED_STATUS[n]
    assert sj["change_counts"] == EXPECTED_CHANGE[n]
    assert sj["circuit_open_sites"] == ["supplier_b", "supplier_c"]
    assert sj["baseline_committed"] is True
    assert sj["alerts_count"] == EXPECTED_ALERT_ROWS[n]


@pytest.mark.parametrize("n", [1, 2])
def test_round_rows(demo_runs, n):
    rows = demo_runs[n]["rows"]
    assert list(rows) == list(EXPECTED_ROWS[n])  # CSV order kept
    for sku, (status, change, pct) in EXPECTED_ROWS[n].items():
        got = rows[sku]
        assert (got["status"], got["change_type"], got["price_delta_pct"]) == (status, change, pct), sku


@pytest.mark.parametrize("n", [1, 2])
def test_round_screenshots_attempts_details(demo_runs, n):
    r = demo_runs[n]
    shots = sorted(p.name for p in (r["run_dir"] / "screenshots").glob("*.png"))
    assert shots == EXPECTED_SHOTS
    rows = r["rows"]
    assert rows["SKU-105"]["screenshot_path"] == "screenshots/005_SKU-105.png"
    assert rows["SKU-301"]["screenshot_path"] == "screenshots/008_SKU-301.png"
    assert all(rows[s]["screenshot_path"] == "" for s in rows if s not in ("SKU-105", "SKU-301"))
    assert rows["SKU-105"]["error_detail"].startswith("SELECTOR_MISSING")
    assert rows["SKU-201"]["attempts"] == "3"
    assert "HTTP 503" in rows["SKU-201"]["error_detail"]
    d202 = rows["SKU-202"]["error_detail"]
    assert rows["SKU-202"]["attempts"] == "3"
    assert "retry-after=1s" in d202 and "after 3 attempts" in d202 and "2 retries" in d202, d202
    assert "SKU-301" in rows["SKU-302"]["error_detail"]  # skipped row names the trigger
    assert rows["SKU-103"]["current_price"] == "45.00"  # JS-delayed price waited for


def test_round2_prices(demo_runs):
    rows = demo_runs[2]["rows"]
    assert (rows["SKU-101"]["prev_price"], rows["SKU-101"]["current_price"], rows["SKU-101"]["price_delta"]) == ("120.00", "132.00", "12.00")
    assert (rows["SKU-102"]["prev_price"], rows["SKU-102"]["current_price"], rows["SKU-102"]["price_delta"]) == ("85.50", "79.00", "-6.50")
    assert rows["SKU-104"]["stock_state"] == "OUT_OF_STOCK" and rows["SKU-104"]["current_price"] == "210.00"


def test_baseline_contents(demo_runs):
    b1, b2 = demo_runs[1]["baseline"]["entries"], demo_runs[2]["baseline"]["entries"]
    expected_skus = {"SKU-101", "SKU-102", "SKU-103", "SKU-104"}  # failures never enter the baseline
    assert set(b1) == expected_skus and set(b2) == expected_skus
    e = b2["SKU-104"]
    assert e["stock_state"] == "OUT_OF_STOCK"
    assert Decimal(e["last_valid_price"]) == Decimal("210.00")
    assert Decimal(b2["SKU-101"]["last_valid_price"]) == Decimal("132.00")
    assert Decimal(b2["SKU-102"]["last_valid_price"]) == Decimal("79.00")
    assert b2["SKU-101"]["run_id"] == demo_runs[2]["summary"].run_id
    assert all(v["currency"] == "USD" for v in b2.values())


@pytest.mark.parametrize("n", [1, 2])
def test_alerts_sheet_rows(demo_runs, n):
    wb = load_workbook(demo_runs[n]["run_dir"] / "report.xlsx")
    ws = wb["Alerts"]
    data_rows = [row for row in ws.iter_rows(min_row=2, values_only=True) if any(v is not None for v in row)]
    assert len(data_rows) == EXPECTED_ALERT_ROWS[n]
    circuit_rows = [r for r in data_rows if str(r[0]).startswith("CIRCUIT:")]
    assert [r[1] for r in circuit_rows] == ["supplier_b", "supplier_c"]
    assert "SKU-302" not in [r[0] for r in data_rows]  # skipped rows are not alerts


def test_round2_xlsx_columns_and_fills(demo_runs):
    wb = load_workbook(demo_runs[2]["run_dir"] / "report.xlsx")
    assert wb.sheetnames == ["Summary", "Results", "Alerts"]
    ws = wb["Results"]
    assert [c.value for c in ws[1]] == list(COLUMNS)
    fills = {ws.cell(row=i, column=1).value: (ws.cell(row=i, column=1).fill.fgColor.rgb or "")[-6:] for i in range(2, ws.max_row + 1)}
    assert fills["SKU-101"] == "FFC7CE"  # price up: red
    assert fills["SKU-102"] == "C6EFCE"  # price down: green
    assert fills["SKU-104"] == "FFD8A8"  # out of stock: orange
    assert fills["SKU-105"] == "FFEB9C"  # parse error: yellow
    for sku in ("SKU-201", "SKU-202", "SKU-301", "SKU-302"):
        assert fills[sku] == "D9D9D9", sku  # access/network failures: gray
    assert fills["SKU-103"] in ("000000", "")  # unchanged OK: no fill


def test_monitor_demo_command(tmp_path, record_property):
    """`monitor demo` itself: one command, clears a stale baseline, both rounds exit 0."""
    out_root, state_dir = tmp_path / "runs", tmp_path / "state"
    state_dir.mkdir()
    stale = {"version": 1, "mode": "demo", "updated_at": "x", "entries": {
        "SKU-101": {"currency": "USD", "stock_state": "IN_STOCK", "last_observed_price": "1", "last_valid_price": "1",
                    "checked_at": "2026-01-01T00:00:00+00:00", "run_id": "old"}}}
    (state_dir / "baseline_demo.json").write_text(json.dumps(stale), encoding="utf-8")

    rc = cli.main(["demo", "--port", "0", "--out-root", str(out_root), "--state-dir", str(state_dir)])
    assert rc == 0
    summaries = [json.loads(p.read_text(encoding="utf-8")) for p in out_root.glob("*/summary.json")]
    assert len(summaries) == 2
    summaries.sort(key=lambda s: s["started_at"])
    for n, s in enumerate(summaries, start=1):
        record_property(f"cli_round{n}_duration_s", s["duration_s"])
        assert s["status_counts"] == EXPECTED_STATUS[n]
        assert s["change_counts"] == EXPECTED_CHANGE[n]  # round 1 NEW=4 proves the stale baseline was cleared
        assert s["baseline_committed"] is True
