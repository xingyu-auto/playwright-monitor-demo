"""Change detection against the baseline (spec 3.4) and baseline persistence (spec 3.6).

compute_change() and update_baseline() are pure; load/save touch the filesystem.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from .models import BASELINE_STATUSES, BaselineEntry, ChangeType, CheckStatus, StockState

BASELINE_VERSION = 1
PCT_QUANT = Decimal("0.1")


@dataclass(frozen=True)
class ChangeResult:
    change_type: ChangeType | None
    prev_price: Decimal | None
    price_delta: Decimal | None
    price_delta_pct: Decimal | None
    warnings: tuple[str, ...] = ()


def price_delta(current: Decimal | None, prev: Decimal | None) -> tuple[Decimal | None, Decimal | None]:
    """Return (delta, pct). pct uses ROUND_HALF_UP to 1 decimal; empty when prev is 0."""
    if current is None or prev is None:
        return None, None
    delta = current - prev
    if prev == 0:
        return delta, None
    pct = ((current - prev) / prev * 100).quantize(PCT_QUANT, rounding=ROUND_HALF_UP)
    return delta, pct


def compute_change(
    base: BaselineEntry | None,
    status: CheckStatus,
    current_price: Decimal | None,
    currency: str | None,
    stock_state: StockState | None,
) -> ChangeResult:
    prev_valid = base.last_valid_price if base else None
    if status not in BASELINE_STATUSES:
        return ChangeResult(None, prev_valid, None, None)
    if base is None:
        return ChangeResult(ChangeType.NEW, None, None, None)
    if currency and base.currency and currency.upper() != base.currency.upper():
        return ChangeResult(
            ChangeType.NEW,
            None,
            None,
            None,
            (f"currency changed {base.currency} -> {currency}; baseline rebuilt, no cross-currency compare",),
        )

    warnings: list[str] = []
    cur_stock = stock_state or StockState.UNKNOWN
    base_stock = base.stock_state
    delta, pct = price_delta(current_price, prev_valid)

    if cur_stock is StockState.OUT_OF_STOCK and base_stock in (StockState.IN_STOCK, StockState.UNKNOWN):
        return ChangeResult(ChangeType.WENT_OUT_OF_STOCK, prev_valid, delta, pct)
    if cur_stock is StockState.IN_STOCK and base_stock is StockState.OUT_OF_STOCK:
        return ChangeResult(ChangeType.BACK_IN_STOCK, prev_valid, delta, pct)
    if cur_stock is StockState.UNKNOWN and base_stock is StockState.OUT_OF_STOCK:
        warnings.append("stock went from OUT_OF_STOCK to UNKNOWN; comparing price only")

    if current_price is None or prev_valid is None or current_price == prev_valid:
        change = ChangeType.UNCHANGED
    elif current_price > prev_valid:
        change = ChangeType.PRICE_UP
    else:
        change = ChangeType.PRICE_DOWN
    return ChangeResult(change, prev_valid, delta, pct, tuple(warnings))


def update_baseline(
    baseline: dict[str, BaselineEntry],
    sku_id: str,
    status: CheckStatus,
    current_price: Decimal | None,
    currency: str,
    stock_state: StockState | None,
    checked_at: str,
    run_id: str,
) -> dict[str, BaselineEntry]:
    """Return a new baseline dict with this observation applied (only OK/OUT_OF_STOCK)."""
    if status not in BASELINE_STATUSES:
        return baseline
    old = baseline.get(sku_id)
    same_currency = old is not None and old.currency.upper() == currency.upper()
    last_valid = current_price if current_price is not None else (old.last_valid_price if same_currency else None)
    new = dict(baseline)
    new[sku_id] = BaselineEntry(
        currency=currency,
        stock_state=stock_state or StockState.UNKNOWN,
        last_observed_price=current_price,
        last_valid_price=last_valid,
        checked_at=checked_at,
        run_id=run_id,
    )
    return new


class BaselineError(Exception):
    pass


def load_baseline(path: str | Path) -> dict[str, BaselineEntry]:
    path = Path(path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("entries", {})
        return {sku: BaselineEntry.model_validate(v) for sku, v in entries.items()}
    except (OSError, ValueError, AttributeError) as exc:
        raise BaselineError(f"cannot read baseline {path}: {exc}") from exc


def load_baseline_meta(path: str | Path) -> dict:
    """The baseline's `last_run` record ({"run_id", "run_dir"}), or {} if absent/unreadable."""
    path = Path(path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        last = data.get("last_run") or {}
        return last if isinstance(last, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def save_baseline(
    path: str | Path,
    baseline: dict[str, BaselineEntry],
    mode: str,
    updated_at: str,
    last_run: dict | None = None,
) -> None:
    """Write to a temp file in the same directory, then os.replace (atomic per file).

    last_run records the run that committed this baseline ({"run_id", "run_dir"}) so the next
    run can finish publishing its summary.json if that step failed (spec 3.6).
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": BASELINE_VERSION,
        "mode": mode,
        "updated_at": updated_at,
        "last_run": last_run or {},
        "entries": {sku: e.model_dump(mode="json") for sku, e in baseline.items()},
    }
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
