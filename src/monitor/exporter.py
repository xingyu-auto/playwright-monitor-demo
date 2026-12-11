"""Exports: report.xlsx, results.csv, summary.json (spec 3.5), with injection guards."""

from __future__ import annotations

import csv
import json
import math
import os
import re
import tempfile
import zipfile
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .circuit import CircuitOpen
from .models import ALERT_CHANGE_TYPES, ChangeType, CheckStatus, MonitorResult, RunSummary

COLUMNS: tuple[str, ...] = (
    "sku_id",
    "name",
    "site_group",
    "status",
    "stock_state",
    "current_price",
    "currency",
    "prev_price",
    "price_delta",
    "price_delta_pct",
    "change_type",
    "http_status",
    "attempts",
    "elapsed_ms",
    "final_url",
    "checked_at",
    "screenshot_path",
    "error_detail",
)
NUMERIC_COLUMNS = frozenset(
    {"current_price", "prev_price", "price_delta", "price_delta_pct", "http_status", "attempts", "elapsed_ms"}
)
NUMBER_FORMATS = {
    "current_price": "#,##0.00",
    "prev_price": "#,##0.00",
    "price_delta": "+#,##0.00;-#,##0.00;0.00",
    "price_delta_pct": '+0.0"%";-0.0"%";0.0"%"',
}
ALERT_COLUMNS: tuple[str, ...] = (
    "sku_id",
    "site_group",
    "status",
    "change_type",
    "current_price",
    "prev_price",
    "price_delta_pct",
    "error_detail",
    "recommended_action",
    "screenshot_path",
)
RESULTS_BUSINESS_COL_COUNT = 11  # sku_id .. change_type; remaining 7 are technical diagnostics

# Fixed row fills (RGB). Change-based colours win over status colours.
FILL_PRICE_UP = "FFC7CE"  # red
FILL_PRICE_DOWN = "C6EFCE"  # green
FILL_OUT_OF_STOCK = "FFD8A8"  # orange
FILL_BACK_IN_STOCK = "BDD7EE"  # blue
FILL_DATA_ISSUE = "FFEB9C"  # yellow: PARSE_ERROR, NOT_FOUND
FILL_ACCESS_ISSUE = "D9D9D9"  # gray: network / rate limit / auth / denied / challenge / skipped
CHANGE_FILLS = {
    ChangeType.PRICE_UP: FILL_PRICE_UP,
    ChangeType.PRICE_DOWN: FILL_PRICE_DOWN,
    ChangeType.WENT_OUT_OF_STOCK: FILL_OUT_OF_STOCK,
    ChangeType.BACK_IN_STOCK: FILL_BACK_IN_STOCK,
}
STATUS_FILLS = {
    CheckStatus.OUT_OF_STOCK: FILL_OUT_OF_STOCK,
    CheckStatus.PARSE_ERROR: FILL_DATA_ISSUE,
    CheckStatus.NOT_FOUND: FILL_DATA_ISSUE,
    CheckStatus.NETWORK_ERROR: FILL_ACCESS_ISSUE,
    CheckStatus.RATE_LIMITED: FILL_ACCESS_ISSUE,
    CheckStatus.AUTH_REQUIRED: FILL_ACCESS_ISSUE,
    CheckStatus.ACCESS_DENIED: FILL_ACCESS_ISSUE,
    CheckStatus.BLOCKED_CHALLENGE: FILL_ACCESS_ISSUE,
    CheckStatus.SKIPPED_CIRCUIT_OPEN: FILL_ACCESS_ISSUE,
}
ALERT_EXCLUDED_STATUSES = frozenset({CheckStatus.OK, CheckStatus.OUT_OF_STOCK, CheckStatus.SKIPPED_CIRCUIT_OPEN})

# Commercial workbook styling constants (does not alter FILL_* data-row semantics)
FONT_FAMILY = "Segoe UI"
FONT_TITLE = Font(name=FONT_FAMILY, size=14, bold=True, color="FFFFFF")
FONT_META = Font(name=FONT_FAMILY, size=9.5, color="333333")
FONT_SECTION = Font(name=FONT_FAMILY, size=11, bold=True, color="1F4E78")
FONT_KPI_LABEL = Font(name=FONT_FAMILY, size=9, bold=True, color="1F4E78")
FONT_KPI_SUB = Font(name=FONT_FAMILY, size=8.5, color="595959")
FONT_KPI_VAL_DEFAULT = Font(name=FONT_FAMILY, size=14, bold=True, color="1F1F1F")
FONT_KPI_VAL_OK = Font(name=FONT_FAMILY, size=14, bold=True, color="1E6B3A")
FONT_KPI_VAL_CHANGE = Font(name=FONT_FAMILY, size=14, bold=True, color="C55A11")
FONT_KPI_VAL_ERR = Font(name=FONT_FAMILY, size=14, bold=True, color="9C0006")
FONT_HEADER = Font(name=FONT_FAMILY, size=10, bold=True, color="FFFFFF")
FONT_BODY = Font(name=FONT_FAMILY, size=10, color="1F1F1F")
FONT_BODY_BOLD = Font(name=FONT_FAMILY, size=10, bold=True, color="1F1F1F")
FONT_BODY_MUTED = Font(name=FONT_FAMILY, size=10, color="A6A6A6")
FONT_BODY_OK = Font(name=FONT_FAMILY, size=10, bold=True, color="1E6B3A")
FONT_BODY_ERR = Font(name=FONT_FAMILY, size=10, bold=True, color="9C0006")
FONT_CIRCUIT = Font(name=FONT_FAMILY, size=10, bold=True, color="1F1F1F")

FILL_HEADER = PatternFill(fill_type="solid", start_color="1F4E78", end_color="1F4E78")
FILL_HEADER_TECH = PatternFill(fill_type="solid", start_color="5B7A99", end_color="5B7A99")
FILL_META_BANNER = PatternFill(fill_type="solid", start_color="EAF1F8", end_color="EAF1F8")
FILL_KPI_HEADER = PatternFill(fill_type="solid", start_color="F2F4F8", end_color="F2F4F8")
FILL_CIRCUIT_SUMMARY = PatternFill(fill_type="solid", start_color="EDEDED", end_color="EDEDED")

_THIN_GRAY_SIDE = Side(style="thin", color="D9D9D9")
_HEADER_BOTTOM_SIDE = Side(style="medium", color="0F2C4C")
BORDER_DATA = Border(left=_THIN_GRAY_SIDE, right=_THIN_GRAY_SIDE, top=_THIN_GRAY_SIDE, bottom=_THIN_GRAY_SIDE)
BORDER_HEADER = Border(left=_THIN_GRAY_SIDE, right=_THIN_GRAY_SIDE, top=_THIN_GRAY_SIDE, bottom=_HEADER_BOTTOM_SIDE)

ALIGN_TITLE = Alignment(horizontal="left", vertical="center")
ALIGN_HEADER = Alignment(horizontal="center", vertical="center", wrap_text=True)
ALIGN_LEFT = Alignment(horizontal="left", vertical="center")
ALIGN_LEFT_WRAP = Alignment(horizontal="left", vertical="center", wrap_text=True)
ALIGN_CENTER = Alignment(horizontal="center", vertical="center")
ALIGN_CENTER_WRAP = Alignment(horizontal="center", vertical="center", wrap_text=True)
ALIGN_RIGHT = Alignment(horizontal="right", vertical="center")

CENTER_COLUMNS = frozenset({"status", "stock_state", "currency", "change_type"})
WRAP_COLUMNS = frozenset({"name", "final_url", "error_detail", "recommended_action", "screenshot_path"})
WIDE_COLUMNS = frozenset({"final_url", "error_detail", "recommended_action"})

MIN_COL_WIDTH = 12
MAX_COL_WIDTH = 36
MAX_WIDE_COL_WIDTH = 52
HEADER_ROW_HEIGHT = 24
DEFAULT_ROW_HEIGHT = 20
MAX_ROW_HEIGHT = 54

CSV_INJECTION_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
# Prefix of the per-workbook CR placeholder; see _choose_cr_placeholder().
CR_SENTINEL = "\uf8ff\ue00d\uf8ff"
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_-]")


# --------------------------------------------------------------------------- helpers


def row_fill(result: MonitorResult) -> str | None:
    if result.change_type in CHANGE_FILLS:
        return CHANGE_FILLS[result.change_type]
    return STATUS_FILLS.get(result.status)


_RECOMMENDED_ACTIONS: dict[str, str] = {
    "CIRCUIT_OPEN": "Site paused for this run; inspect trigger item before next schedule",
    "BLOCKED_CHALLENGE": "Review screenshot; reduce crawl frequency or verify official API/export",
    "ACCESS_DENIED": "Review screenshot; confirm the site permits automated access, request allowlisting or use an official feed",
    "AUTH_REQUIRED": "Page requires login; this tool does not sign in - remove the SKU or use an authorized export",
    "RATE_LIMITED": "Target rate-limited; run less often (widen the schedule)",
    "PARSE_ERROR": "Review screenshot; page layout, currency, or CSS selector may have changed",
    "NOT_FOUND": "Product page removed (404/410); verify if SKU is discontinued and update CSV",
    "NETWORK_ERROR": "Network or server error after retries; if it repeats, check the URL and host",
    "WENT_OUT_OF_STOCK": "Inventory status changed; verify replenishment or listing",
    "BACK_IN_STOCK": "Inventory status changed; verify replenishment or listing",
    "PRICE_UP": "Price changed vs. last run; review margin or supplier quote",
    "PRICE_DOWN": "Price changed vs. last run; review margin or supplier quote",
}

_ALERT_ACCESS_STATUSES = frozenset(
    {
        CheckStatus.BLOCKED_CHALLENGE,
        CheckStatus.ACCESS_DENIED,
        CheckStatus.AUTH_REQUIRED,
        CheckStatus.RATE_LIMITED,
        CheckStatus.NETWORK_ERROR,
    }
)
_ALERT_DATA_STATUSES = frozenset({CheckStatus.PARSE_ERROR, CheckStatus.NOT_FOUND})

_DECIMAL_PLACES_RE = re.compile(r"\.(\d+)")


def recommended_action(status: CheckStatus | str, change_type: ChangeType | str | None = None) -> str:
    """Return human-readable guidance for an alert row."""
    s_val = status.value if hasattr(status, "value") else str(status)
    if s_val in _RECOMMENDED_ACTIONS:
        return _RECOMMENDED_ACTIONS[s_val]
    if change_type is not None:
        c_val = change_type.value if hasattr(change_type, "value") else str(change_type)
        if c_val in _RECOMMENDED_ACTIONS:
            return _RECOMMENDED_ACTIONS[c_val]
    return "Review item details and screenshot"


def alert_priority(result: MonitorResult) -> int:
    """Sort key for Alerts sheet: 1=access/network blocks, 2=data/page issues, 3=business changes."""
    if result.status in _ALERT_ACCESS_STATUSES:
        return 1
    if result.status in _ALERT_DATA_STATUSES:
        return 2
    if result.change_type in ALERT_CHANGE_TYPES:
        return 3
    return 2


def is_alert(result: MonitorResult) -> bool:
    if result.change_type in ALERT_CHANGE_TYPES:
        return True
    return result.status not in ALERT_EXCLUDED_STATUSES


def safe_screenshot_name(seq: int, sku_id: str) -> str:
    """'{seq:03d}_{sanitized sku}.png'; keeps [A-Za-z0-9_-], truncates to 40 chars."""
    cleaned = _SAFE_NAME_RE.sub("", sku_id)[:40] or "item"
    return f"{seq:03d}_{cleaned}.png"


def csv_safe(value: str) -> str:
    """OWASP CSV injection guard for text cells."""
    if value and value.startswith(CSV_INJECTION_PREFIXES):
        return "'" + value
    return value


def _cell_value(result: MonitorResult, column: str) -> Any:
    value = getattr(result, column)
    if value is None:
        return None
    if hasattr(value, "value") and not isinstance(value, (Decimal, int, float)):  # Enum
        return value.value
    return value


def _atomic_write(path: Path, write: Any) -> None:
    """Call write(tmp_path) then os.replace onto path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    os.close(fd)
    try:
        write(Path(tmp))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# Placeholder used by _set_text for the workbook being written (chosen per file).
_cr_placeholder: str = CR_SENTINEL


def _choose_cr_placeholder(texts: Iterable[str]) -> str:
    """A CR placeholder that occurs in none of the texts, so the CR round trip is lossless
    for any input (spec 3.5), including text that happens to contain CR_SENTINEL."""
    texts = list(texts)
    corpus = "\x00".join(texts)
    n = 0
    while True:
        candidate = f"{CR_SENTINEL}{n:x}\uf8ff"
        # Absent from the input, and no new occurrence can form across a replaced CR.
        if candidate not in corpus and all(
            t.replace("\r", candidate).count(candidate) == t.count("\r") for t in texts if "\r" in t
        ):
            return candidate
        n += 1


def _set_text(cell: Any, text: str) -> None:
    """Force a string cell so '=...' is never stored as a formula. Text kept verbatim."""
    cell.value = text.replace("\r", _cr_placeholder) if "\r" in text else text
    cell.data_type = "s"


def _write_cell(ws: Any, row: int, col: int, column: str, value: Any) -> Any:
    cell = ws.cell(row=row, column=col)
    if value is None:
        return cell
    if column in NUMERIC_COLUMNS and isinstance(value, (Decimal, int, float)):
        cell.value = value
        if column in NUMBER_FORMATS:
            cell.number_format = NUMBER_FORMATS[column]
    else:
        _set_text(cell, str(value))
    return cell


# --------------------------------------------------------------------------- writers


def write_results_csv(path: str | Path, results: Iterable[MonitorResult]) -> None:
    def write(tmp: Path) -> None:
        with tmp.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(COLUMNS)
            for r in results:
                row = []
                for col in COLUMNS:
                    v = _cell_value(r, col)
                    if v is None:
                        row.append("")
                    elif col in NUMERIC_COLUMNS:
                        row.append(str(v))
                    else:
                        row.append(csv_safe(str(v)))
                writer.writerow(row)

    _atomic_write(Path(path), write)


def write_report_xlsx(
    path: str | Path,
    summary: RunSummary,
    results: list[MonitorResult],
    circuits: list[CircuitOpen],
) -> None:
    global _cr_placeholder
    texts: list[str] = [str(v) for v in summary.model_dump().values()]
    for r in results:
        texts.extend(str(v) for v in r.model_dump().values() if v is not None)
    texts.extend(c.describe() for c in circuits)
    texts.extend(c.site_group for c in circuits)
    placeholder = _choose_cr_placeholder(texts)
    _cr_placeholder = placeholder
    try:
        _build_and_save_xlsx(Path(path), summary, results, circuits, placeholder)
    finally:
        _cr_placeholder = CR_SENTINEL


def _column_alignment(column: str) -> Alignment:
    if column in NUMERIC_COLUMNS:
        return ALIGN_RIGHT
    if column in CENTER_COLUMNS:
        return ALIGN_CENTER
    if column in WRAP_COLUMNS:
        return ALIGN_LEFT_WRAP
    return ALIGN_LEFT


def _raw_cell_text(cell: Any, column: str | None, placeholder: str) -> str:
    val = cell.value
    if val is None:
        return ""
    if isinstance(val, (Decimal, float)) and column in NUMBER_FORMATS:
        fmt = NUMBER_FORMATS[column]
        m = _DECIMAL_PLACES_RE.search(fmt)
        decimals = len(m.group(1)) if m else 0
        if column == "price_delta_pct":
            return f"{val:+.{decimals}f}%"
        if column == "price_delta":
            return f"{val:+,.{decimals}f}"
        return f"{val:,.{decimals}f}"
    text = str(val)
    if placeholder and placeholder in text:
        text = text.replace(placeholder, "\r")
    return text


def _line_display_width(line: str) -> int:
    return sum(2 if ord(ch) > 127 else 1 for ch in line)


def _split_lines(text: str) -> list[str]:
    if not text:
        return [""]
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _autofit_table(
    ws: Any,
    col_names: tuple[str, ...],
    placeholder: str,
    *,
    min_width: int = MIN_COL_WIDTH,
    max_width: int = MAX_COL_WIDTH,
    max_wide_width: int = MAX_WIDE_COL_WIDTH,
    wrap_columns: frozenset[str] = WRAP_COLUMNS,
) -> dict[int, float]:
    col_widths: dict[int, float] = {}
    for c_idx, col_name in enumerate(col_names, start=1):
        best = _line_display_width(col_name)
        for r_idx in range(2, ws.max_row + 1):
            text = _raw_cell_text(ws.cell(row=r_idx, column=c_idx), col_name, placeholder)
            if not text:
                continue
            for line in _split_lines(text):
                w = _line_display_width(line)
                if w > best:
                    best = w
        cap = max_wide_width if col_name in WIDE_COLUMNS else max_width
        width = float(max(min_width, min(cap, best + 4)))
        ws.column_dimensions[get_column_letter(c_idx)].width = width
        col_widths[c_idx] = width

    ws.row_dimensions[1].height = HEADER_ROW_HEIGHT
    for r_idx in range(2, ws.max_row + 1):
        max_lines = 1
        for c_idx, col_name in enumerate(col_names, start=1):
            if col_name not in wrap_columns:
                continue
            text = _raw_cell_text(ws.cell(row=r_idx, column=c_idx), col_name, placeholder)
            if not text:
                continue
            usable = max(8.0, col_widths[c_idx] - 2.0)
            lines = 0
            for seg in _split_lines(text):
                seg_w = _line_display_width(seg)
                lines += max(1, math.ceil(seg_w / usable)) if seg_w else 1
            if lines > max_lines:
                max_lines = lines
        height = DEFAULT_ROW_HEIGHT if max_lines <= 1 else min(MAX_ROW_HEIGHT, max(DEFAULT_ROW_HEIGHT, max_lines * 15 + 6))
        ws.row_dimensions[r_idx].height = height
    return col_widths


_SUMMARY_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("Healthy / Inventory", "status", ("OK", "OUT_OF_STOCK")),
    ("Data / Page Issues", "status", ("PARSE_ERROR", "NOT_FOUND")),
    (
        "Access / Network Blocks",
        "status",
        ("BLOCKED_CHALLENGE", "ACCESS_DENIED", "AUTH_REQUIRED", "RATE_LIMITED", "NETWORK_ERROR", "SKIPPED_CIRCUIT_OPEN"),
    ),
    ("Price & Stock Changes", "change", ("PRICE_UP", "PRICE_DOWN", "WENT_OUT_OF_STOCK", "BACK_IN_STOCK")),
)
_SUMMARY_ERROR_KEYS = frozenset(
    {
        "PARSE_ERROR",
        "NOT_FOUND",
        "BLOCKED_CHALLENGE",
        "ACCESS_DENIED",
        "AUTH_REQUIRED",
        "RATE_LIMITED",
        "NETWORK_ERROR",
    }
)


def _write_summary_sheet(ws: Any, summary: RunSummary) -> None:
    ws.views.sheetView[0].showGridLines = False

    # 1. Top banner (Rows 1-2)
    ws.merge_cells("A1:E1")
    ws.merge_cells("A2:E2")
    title_cell = ws.cell(row=1, column=1)
    _set_text(title_cell, "Automated Price & Site Monitor — Run Report")
    title_cell.font = FONT_TITLE
    title_cell.fill = FILL_HEADER
    title_cell.alignment = ALIGN_TITLE
    ws.row_dimensions[1].height = 30

    meta_cell = ws.cell(row=2, column=1)
    meta_text = (
        f"Mode: {summary.mode}  |  Run ID: {summary.run_id}  |  Alerts: {summary.alerts_count}  |  "
        f"Window: {summary.started_at} → {summary.finished_at} ({summary.duration_s}s)"
    )
    _set_text(meta_cell, meta_text)
    meta_cell.font = FONT_META
    meta_cell.fill = FILL_META_BANNER
    meta_cell.alignment = ALIGN_LEFT_WRAP  # full run_id makes the line wider than A:E
    ws.row_dimensions[2].height = 32
    ws.row_dimensions[3].height = 10

    # 2. Core KPI cards (Rows 4-6): Left 3 sum to Total (Collected + Failed/Skipped = Total).
    ok_count = summary.status_counts.get("OK", 0)
    oos_count = summary.status_counts.get("OUT_OF_STOCK", 0)
    collected_count = ok_count + oos_count
    skipped_count = summary.status_counts.get("SKIPPED_CIRCUIT_OPEN", 0)
    error_count = sum(
        v for k, v in summary.status_counts.items() if k not in ("OK", "OUT_OF_STOCK", "SKIPPED_CIRCUIT_OPEN")
    )
    failed_skipped_count = error_count + skipped_count
    change_count = sum(
        summary.change_counts.get(k, 0)
        for k in ("PRICE_UP", "PRICE_DOWN", "WENT_OUT_OF_STOCK", "BACK_IN_STOCK")
    )
    circuit_count = len(summary.circuit_open_sites)
    circuit_names = ", ".join(summary.circuit_open_sites) if summary.circuit_open_sites else "None"

    kpis = [
        ("Total Checked", summary.total, FONT_KPI_VAL_DEFAULT, "SKUs in run"),
        (
            "Collected",
            collected_count,
            FONT_KPI_VAL_OK if collected_count > 0 else FONT_KPI_VAL_DEFAULT,
            f"{ok_count} OK · {oos_count} Out of Stock",
        ),
        (
            "Failed / Skipped",
            failed_skipped_count,
            FONT_KPI_VAL_ERR if failed_skipped_count > 0 else FONT_KPI_VAL_DEFAULT,
            f"{error_count} Errors/Blocks · {skipped_count} Skipped",
        ),
        (
            "Price / Stock Changes",
            change_count,
            FONT_KPI_VAL_CHANGE if change_count > 0 else FONT_KPI_VAL_DEFAULT,
            f"Among {collected_count} collected SKUs",
        ),
        (
            "Circuit-Broken Sites",
            circuit_count,
            FONT_KPI_VAL_ERR if circuit_count > 0 else FONT_KPI_VAL_DEFAULT,
            circuit_names,
        ),
    ]
    ws.row_dimensions[4].height = 20
    ws.row_dimensions[5].height = 28
    ws.row_dimensions[6].height = 22 if len(circuit_names) <= 24 else 32
    for c_idx, (label, val, val_font, note) in enumerate(kpis, start=1):
        lbl_cell = ws.cell(row=4, column=c_idx)
        _set_text(lbl_cell, label)
        lbl_cell.font = FONT_KPI_LABEL
        lbl_cell.fill = FILL_KPI_HEADER
        lbl_cell.alignment = ALIGN_CENTER
        lbl_cell.border = BORDER_DATA

        val_cell = ws.cell(row=5, column=c_idx)
        val_cell.value = val
        val_cell.number_format = "#,##0"
        val_cell.font = val_font
        val_cell.alignment = ALIGN_CENTER
        val_cell.border = BORDER_DATA

        sub_cell = ws.cell(row=6, column=c_idx)
        _set_text(sub_cell, note)
        sub_cell.font = FONT_KPI_SUB
        sub_cell.alignment = ALIGN_CENTER_WRAP
        sub_cell.border = BORDER_DATA

    ws.row_dimensions[7].height = 12

    # 3. Grouped Status & Change Breakdown (Row 8+)
    ws.merge_cells("A8:E8")
    sec_cell = ws.cell(row=8, column=1)
    _set_text(sec_cell, "Status & Change Breakdown")
    sec_cell.font = FONT_SECTION
    sec_cell.alignment = ALIGN_LEFT
    ws.row_dimensions[8].height = 22

    headers = ("Category", "Status / Change", "Count", "Share", "Notes")
    ws.row_dimensions[9].height = HEADER_ROW_HEIGHT
    for c_idx, h_text in enumerate(headers, start=1):
        h_cell = ws.cell(row=9, column=c_idx)
        _set_text(h_cell, h_text)
        h_cell.font = FONT_HEADER
        h_cell.fill = FILL_HEADER
        h_cell.alignment = ALIGN_HEADER
        h_cell.border = BORDER_HEADER

    r_idx = 10
    total_den = summary.total if summary.total > 0 else 0
    for cat_name, source, keys in _SUMMARY_GROUPS:
        counts_map = summary.status_counts if source == "status" else summary.change_counts
        for key in keys:
            cnt = counts_map.get(key, 0)
            if cnt == 0:
                row_font = FONT_BODY_MUTED
            elif key == "OK":
                row_font = FONT_BODY_OK
            elif key in _SUMMARY_ERROR_KEYS:
                row_font = FONT_BODY_ERR
            else:
                row_font = FONT_BODY_BOLD

            c1 = ws.cell(row=r_idx, column=1)
            _set_text(c1, cat_name)
            c1.font = row_font
            c1.alignment = ALIGN_LEFT
            c1.border = BORDER_DATA

            c2 = ws.cell(row=r_idx, column=2)
            _set_text(c2, key)
            c2.font = row_font
            c2.alignment = ALIGN_LEFT
            c2.border = BORDER_DATA

            c3 = ws.cell(row=r_idx, column=3)
            c3.value = cnt
            c3.number_format = "#,##0"
            c3.font = row_font
            c3.alignment = ALIGN_RIGHT
            c3.border = BORDER_DATA

            c4 = ws.cell(row=r_idx, column=4)
            c4.value = (cnt / total_den) if total_den else 0.0
            c4.number_format = "0.0%"
            c4.font = row_font
            c4.alignment = ALIGN_RIGHT
            c4.border = BORDER_DATA

            note_text = "Action needed" if (cnt > 0 and key in _SUMMARY_ERROR_KEYS) else ("Changed" if (cnt > 0 and source == "change") else "")
            c5 = ws.cell(row=r_idx, column=5)
            _set_text(c5, note_text)
            c5.font = row_font
            c5.alignment = ALIGN_LEFT
            c5.border = BORDER_DATA

            ws.row_dimensions[r_idx].height = DEFAULT_ROW_HEIGHT
            r_idx += 1

    for col_letter, width in (("A", 24.0), ("B", 24.0), ("C", 22.0), ("D", 18.0), ("E", 26.0)):
        ws.column_dimensions[col_letter].width = width


def _build_and_save_xlsx(
    path: Path,
    summary: RunSummary,
    results: list[MonitorResult],
    circuits: list[CircuitOpen],
    placeholder: str,
) -> None:
    wb = Workbook()

    # Summary sheet
    ws = wb.active
    ws.title = "Summary"
    _write_summary_sheet(ws, summary)

    # Results sheet
    ws = wb.create_sheet("Results")
    ws.views.sheetView[0].showGridLines = False
    for col_idx, name in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=col_idx)
        _set_text(cell, name)
        cell.font = FONT_HEADER
        cell.fill = FILL_HEADER if col_idx <= RESULTS_BUSINESS_COL_COUNT else FILL_HEADER_TECH
        cell.alignment = ALIGN_HEADER
        cell.border = BORDER_HEADER
    for r_idx, result in enumerate(results, start=2):
        fill_rgb = row_fill(result)
        fill = PatternFill(fill_type="solid", start_color=fill_rgb, end_color=fill_rgb) if fill_rgb else None
        for c_idx, col in enumerate(COLUMNS, start=1):
            cell = _write_cell(ws, r_idx, c_idx, col, _cell_value(result, col))
            cell.font = FONT_BODY
            cell.alignment = _column_alignment(col)
            cell.border = BORDER_DATA
            if fill is not None:
                cell.fill = fill
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    _autofit_table(ws, COLUMNS, placeholder)

    # Alerts sheet (sorted by urgency: CircuitOpen -> Access/Network -> Data/Page -> Business changes)
    ws = wb.create_sheet("Alerts")
    ws.views.sheetView[0].showGridLines = False
    for col_idx, name in enumerate(ALERT_COLUMNS, start=1):
        cell = ws.cell(row=1, column=col_idx)
        _set_text(cell, name)
        cell.font = FONT_HEADER
        cell.fill = FILL_HEADER
        cell.alignment = ALIGN_HEADER
        cell.border = BORDER_HEADER

    alert_col_index = {name: idx for idx, name in enumerate(ALERT_COLUMNS, start=1)}
    r_idx = 2
    for circuit in circuits:
        _set_text(ws.cell(row=r_idx, column=alert_col_index["sku_id"]), f"CIRCUIT:{circuit.site_group}")
        _set_text(ws.cell(row=r_idx, column=alert_col_index["site_group"]), circuit.site_group)
        _set_text(ws.cell(row=r_idx, column=alert_col_index["status"]), "CIRCUIT_OPEN")
        _set_text(ws.cell(row=r_idx, column=alert_col_index["error_detail"]), circuit.describe())
        _set_text(ws.cell(row=r_idx, column=alert_col_index["recommended_action"]), recommended_action("CIRCUIT_OPEN"))
        for c_idx, col in enumerate(ALERT_COLUMNS, start=1):
            cell = ws.cell(row=r_idx, column=c_idx)
            cell.font = FONT_CIRCUIT
            cell.fill = FILL_CIRCUIT_SUMMARY
            cell.alignment = _column_alignment(col)
            cell.border = BORDER_DATA
        r_idx += 1

    sorted_alerts = sorted((r for r in results if is_alert(r)), key=alert_priority)
    for result in sorted_alerts:
        fill_rgb = row_fill(result)
        fill = PatternFill(fill_type="solid", start_color=fill_rgb, end_color=fill_rgb) if fill_rgb else None
        for c_idx, col in enumerate(ALERT_COLUMNS, start=1):
            val = (
                recommended_action(result.status, result.change_type)
                if col == "recommended_action"
                else _cell_value(result, col)
            )
            cell = _write_cell(ws, r_idx, c_idx, col, val)
            cell.font = FONT_BODY
            cell.alignment = _column_alignment(col)
            cell.border = BORDER_DATA
            if fill is not None:
                cell.fill = fill
        r_idx += 1

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    _autofit_table(ws, ALERT_COLUMNS, placeholder)

    def write(tmp: Path) -> None:
        wb.save(tmp)
        _escape_cr_in_sheets(tmp, placeholder)

    _atomic_write(path, write)


def _escape_cr_in_sheets(xlsx: Path, placeholder: str = CR_SENTINEL) -> None:
    """Keep carriage returns verbatim (spec 3.5).

    XML parsers (openpyxl, Excel) normalise a raw CR / CRLF in text to LF, and on Windows
    openpyxl's writer also turns LF into CRLF, so raw CR bytes in the file are ambiguous.
    _set_text() therefore stores CR as a placeholder that is absent from every exported
    text; here the placeholder becomes the character reference &#13;, which every XML
    parser returns as a real CR. The temporary file is removed on any failure.
    """
    token = placeholder.encode("utf-8")
    with zipfile.ZipFile(xlsx) as zin:
        items = [(info, zin.read(info.filename)) for info in zin.infolist()]
    if not any(token in data for _, data in items):
        return
    tmp = xlsx.with_name(xlsx.name + ".cr")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
            for info, data in items:
                if info.filename.endswith(".xml"):
                    data = data.replace(token, b"&#13;")
                zout.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
        os.replace(tmp, xlsx)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def count_alerts(results: list[MonitorResult], circuits: list[CircuitOpen]) -> int:
    return sum(1 for r in results if is_alert(r)) + len(circuits)


def write_summary_json(path: str | Path, summary: RunSummary) -> None:
    def write(tmp: Path) -> None:
        tmp.write_text(json.dumps(summary.model_dump(mode="json"), ensure_ascii=False, indent=2), encoding="utf-8")

    _atomic_write(Path(path), write)
