"""Export read-back (spec 3.5, 6 item 4 export read-back): columns, fills, injection guards, names, summary."""

from __future__ import annotations

import csv
import json
from decimal import Decimal as D
from pathlib import Path

import pytest
from openpyxl import load_workbook

from monitor.exporter import COLUMNS, safe_screenshot_name, write_report_xlsx, write_results_csv, write_summary_json
from monitor.models import ChangeType as C, CheckStatus as S, MonitorResult, RunSummary, StockState as K
from monitor.runner import execute_run
from monitor.models import RunParams

from conftest import make_target

SPEC_COLUMNS = [
    "sku_id", "name", "site_group", "status", "stock_state", "current_price", "currency", "prev_price",
    "price_delta", "price_delta_pct", "change_type", "http_status", "attempts", "elapsed_ms", "final_url",
    "checked_at", "screenshot_path", "error_detail",
]  # spec 3.5 Results, in order
SUMMARY_FIELDS = {
    "run_id", "mode", "started_at", "finished_at", "duration_s", "total", "status_counts", "change_counts",
    "circuit_open_sites", "alerts_count", "baseline_path", "baseline_committed", "exit_code",
}

EVIL = [
    "=HYPERLINK(\"http://evil\",\"x\")",
    "+SUM(1,2)",
    "-2+3",
    "@cmd",
    "\tTAB",
    "\rCR",
    "line1\r\nline2",
]


def res(seq, sku, status, change=None, **kw):
    base = dict(seq=seq, sku_id=sku, name="n", site_group="g", status=status, change_type=change,
                checked_at="2026-12-11T12:00:00+08:00")
    base.update(kw)
    return MonitorResult(**base)


RESULTS = [
    res(1, "UP", S.OK, C.PRICE_UP, current_price=D("132.00"), prev_price=D("120.00"), price_delta=D("12.00"), price_delta_pct=D("10.0"), stock_state=K.IN_STOCK, currency="USD"),
    res(2, "DOWN", S.OK, C.PRICE_DOWN, current_price=D("79.00"), prev_price=D("85.50"), price_delta=D("-6.50"), price_delta_pct=D("-7.6"), stock_state=K.IN_STOCK, currency="USD"),
    res(3, "OOS", S.OUT_OF_STOCK, C.WENT_OUT_OF_STOCK, stock_state=K.OUT_OF_STOCK),
    res(4, "BACK", S.OK, C.BACK_IN_STOCK, stock_state=K.IN_STOCK),
    res(5, "SAME", S.OK, C.UNCHANGED, stock_state=K.IN_STOCK),
    res(6, "NEWONE", S.OK, C.NEW, stock_state=K.IN_STOCK),
    res(7, "PARSE", S.PARSE_ERROR),
    res(8, "GONE", S.NOT_FOUND),
    res(9, "NET", S.NETWORK_ERROR),
    res(10, "RATE", S.RATE_LIMITED),
    res(11, "AUTH", S.AUTH_REQUIRED),
    res(12, "DENY", S.ACCESS_DENIED),
    res(13, "CHAL", S.BLOCKED_CHALLENGE),
    res(14, "SKIP", S.SKIPPED_CIRCUIT_OPEN),
] + [
    res(15 + i, f"EVIL{i}", S.PARSE_ERROR, name=t, final_url=t, error_detail=t) for i, t in enumerate(EVIL)
]

RED, GREEN, ORANGE, YELLOW, GRAY = "FFC7CE", "C6EFCE", "FFD8A8", "FFEB9C", "D9D9D9"
EXPECTED_FILL = {
    "UP": RED, "DOWN": GREEN, "OOS": ORANGE,
    "PARSE": YELLOW, "GONE": YELLOW,
    "NET": GRAY, "RATE": GRAY, "AUTH": GRAY, "DENY": GRAY, "CHAL": GRAY, "SKIP": GRAY,
    "SAME": None, "NEWONE": None,
}


def summary(**kw) -> RunSummary:
    base = dict(run_id="r" * 32, mode="demo", started_at="a", finished_at="b", duration_s=1.0, total=len(RESULTS),
                status_counts={s.value: 0 for s in S}, change_counts={c.value: 0 for c in C}, circuit_open_sites=[],
                alerts_count=0, baseline_path="p", baseline_committed=True, exit_code=0)
    base.update(kw)
    return RunSummary(**base)


@pytest.fixture(scope="module")
def exported(tmp_path_factory):
    d = tmp_path_factory.mktemp("export")
    write_results_csv(d / "results.csv", RESULTS)
    write_report_xlsx(d / "report.xlsx", summary(), RESULTS, [])
    return d


def _fill(cell) -> str | None:
    if cell.fill is None or cell.fill.fill_type != "solid":
        return None
    return (cell.fill.fgColor.rgb or "")[-6:]


def test_column_order(exported):
    assert list(COLUMNS) == SPEC_COLUMNS
    ws = load_workbook(exported / "report.xlsx")["Results"]
    assert [c.value for c in ws[1]] == SPEC_COLUMNS
    with (exported / "results.csv").open(encoding="utf-8-sig", newline="") as fh:
        assert next(csv.reader(fh)) == SPEC_COLUMNS


def test_row_fills(exported):
    ws = load_workbook(exported / "report.xlsx")["Results"]
    by_sku = {ws.cell(row=i, column=1).value: i for i in range(2, ws.max_row + 1)}
    for sku, rgb in EXPECTED_FILL.items():
        row = by_sku[sku]
        fills = {_fill(ws.cell(row=row, column=c)) for c in range(1, len(SPEC_COLUMNS) + 1)}
        assert fills == {rgb}, (sku, fills)  # whole row, fixed fill (no conditional formatting)
    assert not list(ws.conditional_formatting)


def test_back_in_stock_row_is_coloured(exported):
    ws = load_workbook(exported / "report.xlsx")["Results"]
    row = next(i for i in range(2, ws.max_row + 1) if ws.cell(row=i, column=1).value == "BACK")
    assert _fill(ws.cell(row=row, column=1)) not in (None, RED, GREEN)


# The CR cases are regressions for the fix in 9a5a6e6 (raw CR used to read back as LF).
@pytest.mark.parametrize("idx", [pytest.param(i, id=repr(t)[:14]) for i, t in enumerate(EVIL)])
def test_xlsx_formula_text_stays_string(exported, idx):
    text = EVIL[idx]
    ws = load_workbook(exported / "report.xlsx")["Results"]
    col = {name: i for i, name in enumerate(SPEC_COLUMNS, start=1)}
    rows = {ws.cell(row=i, column=1).value: i for i in range(2, ws.max_row + 1)}
    r = rows[f"EVIL{idx}"]
    for name in ("name", "final_url", "error_detail"):
        cell = ws.cell(row=r, column=col[name])
        assert cell.data_type == "s", (text, name, cell.data_type)
        assert cell.value == text  # verbatim, no prefix added in XLSX


# Private-use string an earlier exporter used as a CR placeholder. Spec 3.5 (review 2026-12-11): XLSX
# fidelity holds for ANY input, including text that happens to contain an internal placeholder.
# The implementation's placeholder value is deliberately not asserted (it may become dynamic).
OLD_SENTINEL = "\uf8ff\ue00d\uf8ff"
PLACEHOLDER_LIKE = [
    f"a{OLD_SENTINEL}b",
    f"x\r{OLD_SENTINEL}y",
    f"{OLD_SENTINEL}",
    "&#13; literal",
    "_x000D_ literal",
    "\uf8ff\ue00d",
]


@pytest.mark.parametrize("text", PLACEHOLDER_LIKE, ids=range(len(PLACEHOLDER_LIKE)))
def test_xlsx_placeholder_like_text_reads_back_verbatim(tmp_path, text):
    rows = [res(1, "SENT", S.PARSE_ERROR, name=text, final_url=text, error_detail=text)]
    write_report_xlsx(tmp_path / "r.xlsx", summary(total=1), rows, [])
    ws = load_workbook(tmp_path / "r.xlsx")["Results"]
    col = {name: i for i, name in enumerate(SPEC_COLUMNS, start=1)}
    for name in ("name", "final_url", "error_detail"):
        assert ws.cell(row=2, column=col[name]).value == text, name
    write_results_csv(tmp_path / "r.csv", rows)
    with (tmp_path / "r.csv").open(encoding="utf-8-sig", newline="") as fh:
        assert next(csv.DictReader(fh))["name"] == text


def test_xlsx_export_leaves_no_temp_files(tmp_path):
    rows = [res(1, "CR", S.PARSE_ERROR, name="a\rb", error_detail="c\r\nd")]
    write_report_xlsx(tmp_path / "report.xlsx", summary(total=1), rows, [])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["report.xlsx"]


def test_xlsx_numbers_stay_numeric(exported):
    ws = load_workbook(exported / "report.xlsx")["Results"]
    col = {name: i for i, name in enumerate(SPEC_COLUMNS, start=1)}
    r = next(i for i in range(2, ws.max_row + 1) if ws.cell(row=i, column=1).value == "DOWN")
    delta = ws.cell(row=r, column=col["price_delta"])
    pct = ws.cell(row=r, column=col["price_delta_pct"])
    assert delta.data_type == "n" and delta.value == pytest.approx(-6.5)
    assert pct.data_type == "n" and pct.value == pytest.approx(-7.6)
    assert ws.cell(row=r, column=col["current_price"]).data_type == "n"


def test_csv_bom_and_prefix_rules(exported):
    raw = (exported / "results.csv").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    with (exported / "results.csv").open(encoding="utf-8-sig", newline="") as fh:
        rows = {r["sku_id"]: r for r in csv.DictReader(fh)}
    for i, text in enumerate(EVIL):
        r = rows[f"EVIL{i}"]
        for name in ("name", "final_url", "error_detail"):
            expected = "'" + text if text[0] in "=+-@\t\r" else text
            assert r[name] == expected, (name, r[name])
    assert rows["DOWN"]["price_delta"] == "-6.50"  # numeric column: no prefix
    assert rows["DOWN"]["price_delta_pct"] == "-7.6"
    assert rows["UP"]["name"] == "n"  # ordinary text untouched


@pytest.mark.parametrize(
    "seq,sku,expected",
    [
        (1, "SKU-101", "001_SKU-101.png"),
        (5, "CON", "005_CON.png"),  # Windows reserved name neutralised by the prefix
        (6, "nul", "006_nul.png"),
        (7, "../../etc/passwd", "007_etcpasswd.png"),
        (8, "a b:c*d?e\"f<g>h|i\\j/k", "008_abcdefghijk.png"),
        (9, "!!!", "009_item.png"),
        (10, "X" * 60, "010_" + "X" * 40 + ".png"),
        (11, "\u540d\u79f0-1", "011_-1.png"),  # non-ASCII (CJK) characters are dropped
    ],
)
def test_screenshot_name_safe(seq, sku, expected):
    name = safe_screenshot_name(seq, sku)
    assert name == expected
    assert all(ch.isalnum() and ch.isascii() or ch in "-_." for ch in name)


def test_screenshot_names_unique_case_insensitively():
    skus = ["abc", "ABC", "Abc", "CON", "con", "a/b", "ab"]
    names = [safe_screenshot_name(i, s) for i, s in enumerate(skus, start=1)]
    assert len({n.lower() for n in names}) == len(names)


def test_summary_json_fields(tmp_path):
    write_summary_json(tmp_path / "summary.json", summary())
    data = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert SUMMARY_FIELDS <= set(data)
    assert set(data["status_counts"]) == {s.value for s in S}  # all 10 statuses, zeros included


def test_screenshots_with_colliding_skus_in_real_run(tmp_path, demo_server):
    """CON / abc / ABC all hit a PARSE_ERROR page: three distinct, readable screenshot files."""
    url = demo_server.url("/test/field/nan")
    targets = [make_target(url, sku=s, site=f"g{i}", row=i + 2) for i, s in enumerate(["CON", "abc", "ABC"])]
    s = execute_run(targets, "demo", RunParams.demo(), tmp_path / "runs", tmp_path / "state")
    assert s.exit_code == 0 and s.status_counts["PARSE_ERROR"] == 3
    shots = sorted(p.name for p in (Path(s.run_dir) / "screenshots").iterdir())
    assert shots == ["001_CON.png", "002_abc.png", "003_ABC.png"]
    with (Path(s.run_dir) / "results.csv").open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert [r["sku_id"] for r in rows] == ["CON", "abc", "ABC"]  # original SKU kept in the report
    assert [r["screenshot_path"] for r in rows] == [f"screenshots/{n}" for n in shots]
    sj = json.loads((Path(s.run_dir) / "summary.json").read_text(encoding="utf-8"))
    assert SUMMARY_FIELDS <= set(sj)


def test_xlsx_commercial_layout_readback(tmp_path):
    from openpyxl.utils import get_column_letter

    from monitor.circuit import CircuitOpen
    from monitor.exporter import (
        ALERT_COLUMNS,
        FONT_FAMILY,
        MAX_COL_WIDTH,
        MAX_ROW_HEIGHT,
        MAX_WIDE_COL_WIDTH,
        RESULTS_BUSINESS_COL_COUNT,
        WIDE_COLUMNS,
        WRAP_COLUMNS,
    )

    long_url = "https://example.com/catalog/" + "very-long-segment/" * 10
    long_err = "HTTP 429; Retry-After=120 exceeded cap; " + "extra diagnostic details " * 8
    rows = [
        res(1, "SKU-UP", S.OK, C.PRICE_UP, name="Relay 24V Industrial Module", current_price=D("1200.00"),
            prev_price=D("1000.00"), price_delta=D("200.00"), price_delta_pct=D("20.0"),
            stock_state=K.IN_STOCK, currency="USD", final_url=long_url),
        res(2, "SKU-PARSE", S.PARSE_ERROR, error_detail="Missing price selector"),
        res(3, "SKU-RATE", S.RATE_LIMITED, error_detail=long_err, screenshot_path="screenshots/003_SKU-RATE.png"),
    ]
    circuits = [CircuitOpen(site_group="supplier_x", trigger_sku="SKU-RATE", trigger_status=S.RATE_LIMITED, reason="HTTP 429")]
    status_counts = {s.value: 0 for s in S}
    status_counts["OK"] = 1
    status_counts["PARSE_ERROR"] = 1
    status_counts["RATE_LIMITED"] = 1
    change_counts = {c.value: 0 for c in C}
    change_counts["PRICE_UP"] = 1

    out_path = tmp_path / "styled_report.xlsx"
    write_report_xlsx(
        out_path,
        summary(
            total=3,
            status_counts=status_counts,
            change_counts=change_counts,
            circuit_open_sites=["supplier_x"],
            alerts_count=4,
        ),
        rows,
        circuits,
    )

    wb = load_workbook(out_path)
    for sheet_name, cols in (("Results", COLUMNS), ("Alerts", ALERT_COLUMNS)):
        ws = wb[sheet_name]
        assert ws.views.sheetView[0].showGridLines is False, sheet_name
        assert ws.freeze_panes == "A2", sheet_name
        assert ws.auto_filter.ref, sheet_name
        assert ws.row_dimensions[1].height == 24, sheet_name
        for c_idx, col_name in enumerate(cols, start=1):
            hdr = ws.cell(row=1, column=c_idx)
            assert hdr.font.name == FONT_FAMILY, (sheet_name, col_name)
            assert hdr.font.bold is True, (sheet_name, col_name)
            expected_hdr_fill = "5B7A99" if (sheet_name == "Results" and c_idx > RESULTS_BUSINESS_COL_COUNT) else "1F4E78"
            assert _fill(hdr) == expected_hdr_fill, (sheet_name, col_name)
            width = ws.column_dimensions[get_column_letter(c_idx)].width
            cap = MAX_WIDE_COL_WIDTH if col_name in WIDE_COLUMNS else MAX_COL_WIDTH
            assert width is not None and width > len(col_name), (sheet_name, col_name, width)
            assert width <= cap, (sheet_name, col_name, width, cap)
            if col_name in WRAP_COLUMNS:
                assert ws.cell(row=3, column=c_idx).alignment.wrap_text is True, (sheet_name, col_name)
        heights = [ws.row_dimensions[r].height for r in range(2, ws.max_row + 1)]
        assert all(20 <= h <= MAX_ROW_HEIGHT for h in heights), (sheet_name, heights)
        assert any(h > 20 for h in heights), (sheet_name, heights)

    # Number formats on Results (thousand separators, signed delta, quoted % so 20.0 stays 20.0%, None preserved)
    ws_res = wb["Results"]
    res_col = {name: i for i, name in enumerate(COLUMNS, start=1)}
    assert ws_res.cell(row=2, column=res_col["current_price"]).number_format == "#,##0.00"
    assert ws_res.cell(row=2, column=res_col["price_delta"]).number_format == "+#,##0.00;-#,##0.00;0.00"
    assert ws_res.cell(row=2, column=res_col["price_delta_pct"]).number_format == '+0.0"%";-0.0"%";0.0"%"'
    assert ws_res.cell(row=2, column=res_col["price_delta_pct"]).value == pytest.approx(20.0)
    assert ws_res.cell(row=3, column=res_col["current_price"]).value is None
    assert ws_res.cell(row=2, column=1).font.name == FONT_FAMILY

    # Alerts priority order: CIRCUIT_OPEN -> RATE_LIMITED -> PARSE_ERROR -> PRICE_UP, plus recommended_action
    ws_alerts = wb["Alerts"]
    assert ALERT_COLUMNS.index("recommended_action") == ALERT_COLUMNS.index("error_detail") + 1
    assert ALERT_COLUMNS.index("screenshot_path") == ALERT_COLUMNS.index("recommended_action") + 1
    assert [ws_alerts.cell(row=r, column=1).value for r in range(2, ws_alerts.max_row + 1)] == [
        "CIRCUIT:supplier_x",
        "SKU-RATE",
        "SKU-PARSE",
        "SKU-UP",
    ]
    assert ws_alerts.cell(row=2, column=3).value == "CIRCUIT_OPEN"
    assert ws_alerts.cell(row=2, column=1).font.bold is True
    assert _fill(ws_alerts.cell(row=2, column=1)) == "EDEDED"
    rec_col = ALERT_COLUMNS.index("recommended_action") + 1
    for r in range(2, ws_alerts.max_row + 1):
        action = ws_alerts.cell(row=r, column=rec_col).value
        assert isinstance(action, str) and len(action) > 10, r

    # Summary executive dashboard: banner + 5 KPI cards + grouped breakdown (0-count muted, non-zero bold)
    ws_sum = wb["Summary"]
    assert ws_sum.views.sheetView[0].showGridLines is False
    assert "Run Report" in ws_sum.cell(row=1, column=1).value
    assert ws_sum.cell(row=1, column=1).font.name == FONT_FAMILY
    assert ws_sum.cell(row=1, column=1).font.size == 14
    assert _fill(ws_sum.cell(row=1, column=1)) == "1F4E78"
    assert _fill(ws_sum.cell(row=2, column=1)) == "EAF1F8"
    assert [ws_sum.cell(row=4, column=c).value for c in range(1, 6)] == [
        "Total Checked",
        "Collected",
        "Failed / Skipped",
        "Price / Stock Changes",
        "Circuit-Broken Sites",
    ]
    assert [ws_sum.cell(row=5, column=c).value for c in range(1, 6)] == [3, 1, 2, 1, 1]
    assert ws_sum.cell(row=6, column=2).value == "1 OK · 0 Out of Stock"
    assert ws_sum.cell(row=6, column=3).value == "2 Errors/Blocks · 0 Skipped"
    assert ws_sum.cell(row=6, column=4).value == "Among 1 collected SKUs"
    assert ws_sum.cell(row=6, column=5).value == "supplier_x"

    breakdown = {ws_sum.cell(row=r, column=2).value: r for r in range(10, ws_sum.max_row + 1)}
    assert ws_sum.cell(row=breakdown["OUT_OF_STOCK"], column=3).value == 0
    assert (ws_sum.cell(row=breakdown["OUT_OF_STOCK"], column=2).font.color.rgb or "")[-6:] == "A6A6A6"
    assert ws_sum.cell(row=breakdown["RATE_LIMITED"], column=3).value == 1
    assert ws_sum.cell(row=breakdown["RATE_LIMITED"], column=2).font.bold is True

