"""Change detection and baseline update (spec 3.4 change-type table + 3.6). Table driven."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from monitor.diff import compute_change, price_delta, update_baseline
from monitor.models import BaselineEntry, ChangeType as C, CheckStatus as S, StockState as K


def base(price, stock=K.IN_STOCK, currency="USD", observed="same") -> BaselineEntry:
    p = None if price is None else D(price)
    return BaselineEntry(
        currency=currency,
        stock_state=stock,
        last_observed_price=p if observed == "same" else observed,
        last_valid_price=p,
        checked_at="2026-12-11T10:00:00+08:00",
        run_id="r0",
    )


def d(x):
    return None if x is None else D(x)


CASES = [
    # id, baseline, status, price, currency, stock, change, prev, delta, pct, warn?
    ("new sku", None, S.OK, "120.00", "USD", K.IN_STOCK, C.NEW, None, None, None, False),
    ("price up", base("120.00"), S.OK, "132.00", "USD", K.IN_STOCK, C.PRICE_UP, "120.00", "12.00", "10.0", False),
    ("price down", base("85.50"), S.OK, "79.00", "USD", K.IN_STOCK, C.PRICE_DOWN, "85.50", "-6.50", "-7.6", False),
    ("unchanged", base("45.00"), S.OK, "45.00", "USD", K.IN_STOCK, C.UNCHANGED, "45.00", "0.00", "0.0", False),
    ("in->oos", base("210.00"), S.OUT_OF_STOCK, "210.00", "USD", K.OUT_OF_STOCK, C.WENT_OUT_OF_STOCK, "210.00", "0.00", "0.0", False),
    ("unknown->oos", base("10", K.UNKNOWN), S.OUT_OF_STOCK, "10", "USD", K.OUT_OF_STOCK, C.WENT_OUT_OF_STOCK, "10", "0", "0.0", False),
    ("oos no price", base("210.00"), S.OUT_OF_STOCK, None, "USD", K.OUT_OF_STOCK, C.WENT_OUT_OF_STOCK, "210.00", None, None, False),
    ("oos->in", base("210.00", K.OUT_OF_STOCK), S.OK, "220.00", "USD", K.IN_STOCK, C.BACK_IN_STOCK, "210.00", "10.00", "4.8", False),
    # stock change wins over price change
    ("oos->in same price", base("50", K.OUT_OF_STOCK), S.OK, "50", "USD", K.IN_STOCK, C.BACK_IN_STOCK, "50", "0", "0.0", False),
    ("unknown->unknown down", base("50", K.UNKNOWN), S.OK, "40", "USD", K.UNKNOWN, C.PRICE_DOWN, "50", "-10", "-20.0", False),
    # Spec 3.4 (UNKNOWN ruling): IN_STOCK <-> UNKNOWN and OUT_OF_STOCK -> UNKNOWN are not stock changes,
    # compare price only; OUT_OF_STOCK -> UNKNOWN also logs [WARN]. UNKNOWN -> OUT_OF_STOCK is WENT_OUT_OF_STOCK.
    ("in->unknown same", base("50"), S.OK, "50", "USD", K.UNKNOWN, C.UNCHANGED, "50", "0", "0.0", False),
    ("in->unknown up", base("50"), S.OK, "55", "USD", K.UNKNOWN, C.PRICE_UP, "50", "5", "10.0", False),
    ("in->unknown down", base("50"), S.OK, "45", "USD", K.UNKNOWN, C.PRICE_DOWN, "50", "-5", "-10.0", False),
    ("unknown->in same", base("50", K.UNKNOWN), S.OK, "50", "USD", K.IN_STOCK, C.UNCHANGED, "50", "0", "0.0", False),
    ("unknown->in up", base("50", K.UNKNOWN), S.OK, "55", "USD", K.IN_STOCK, C.PRICE_UP, "50", "5", "10.0", False),
    ("unknown->in down", base("50", K.UNKNOWN), S.OK, "45", "USD", K.IN_STOCK, C.PRICE_DOWN, "50", "-5", "-10.0", False),
    ("oos->unknown same", base("50", K.OUT_OF_STOCK), S.OK, "50", "USD", K.UNKNOWN, C.UNCHANGED, "50", "0", "0.0", True),
    ("oos->unknown up", base("50", K.OUT_OF_STOCK), S.OK, "55", "USD", K.UNKNOWN, C.PRICE_UP, "50", "5", "10.0", True),
    ("oos->unknown down", base("50", K.OUT_OF_STOCK), S.OK, "45", "USD", K.UNKNOWN, C.PRICE_DOWN, "50", "-5", "-10.0", True),
    ("unknown->oos up", base("50", K.UNKNOWN), S.OUT_OF_STOCK, "55", "USD", K.OUT_OF_STOCK, C.WENT_OUT_OF_STOCK, "50", "5", "10.0", False),
    ("unknown->oos down", base("50", K.UNKNOWN), S.OUT_OF_STOCK, "45", "USD", K.OUT_OF_STOCK, C.WENT_OUT_OF_STOCK, "50", "-5", "-10.0", False),
    ("oos->oos no price", base(None, K.OUT_OF_STOCK), S.OUT_OF_STOCK, None, "USD", K.OUT_OF_STOCK, C.UNCHANGED, None, None, None, False),
    # baseline has no valid price -> cannot compare -> UNCHANGED
    ("prev empty", base(None, K.OUT_OF_STOCK), S.OUT_OF_STOCK, "30", "USD", K.OUT_OF_STOCK, C.UNCHANGED, None, None, None, False),
    # old price 0: delta kept, pct empty
    ("prev zero", base("0"), S.OK, "5.00", "USD", K.IN_STOCK, C.PRICE_UP, "0", "5.00", None, False),
    ("zero->zero", base("0"), S.OK, "0", "USD", K.IN_STOCK, C.UNCHANGED, "0", "0", None, False),
    # currency change -> NEW, no prev/delta/pct, [WARN]
    ("currency change", base("120.00", currency="USD"), S.OK, "100.00", "EUR", K.IN_STOCK, C.NEW, None, None, None, True),
    # non-baseline statuses: no change_type, prev_price = last_valid_price for reference
    ("parse error", base("45.00"), S.PARSE_ERROR, None, None, None, None, "45.00", None, None, False),
    ("network error", base("45.00"), S.NETWORK_ERROR, None, None, None, None, "45.00", None, None, False),
    ("skipped", base("45.00"), S.SKIPPED_CIRCUIT_OPEN, None, None, None, None, "45.00", None, None, False),
    ("failure new sku", None, S.BLOCKED_CHALLENGE, None, None, None, None, None, None, None, False),
]


@pytest.mark.parametrize(
    "b,status,price,cur,stock,change,prev,delta,pct,warn", [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_compute_change(b, status, price, cur, stock, change, prev, delta, pct, warn):
    r = compute_change(b, status, d(price), cur, stock)
    assert r.change_type == change
    assert r.prev_price == d(prev)
    assert r.price_delta == d(delta)
    assert r.price_delta_pct == d(pct)
    assert bool(r.warnings) is warn


@pytest.mark.parametrize(
    "current,prev,delta,pct",
    [
        ("79.00", "85.50", "-6.50", "-7.6"),  # spec example -7.602...% -> -7.6
        ("132.00", "120.00", "12.00", "10.0"),
        ("100.05", "100", "0.05", "0.1"),  # 0.05% -> ROUND_HALF_UP gives 0.1 (banker's would give 0.0)
        ("99.95", "100", "-0.05", "-0.1"),
        ("5", "0", "5", None),  # prev = 0 -> pct empty only
        (None, "10", None, None),
        ("10", None, None, None),
    ],
)
def test_price_delta(current, prev, delta, pct):
    assert price_delta(d(current), d(prev)) == (d(delta), d(pct))


# ------------------------------------------------------------------ baseline update (3.4 baseline fields / 3.6)

def _upd(bl, status, price, stock, currency="USD", run="r1"):
    return update_baseline(bl, "SKU-1", status, d(price), currency, stock, "2026-12-11T12:00:00+08:00", run)


def test_oos_without_price_then_recovery_compares_last_valid_price():
    bl = _upd({}, S.OK, "210.00", K.IN_STOCK)
    bl = _upd(bl, S.OUT_OF_STOCK, None, K.OUT_OF_STOCK, run="r2")
    e = bl["SKU-1"]
    assert e.stock_state is K.OUT_OF_STOCK
    assert e.last_observed_price is None
    assert e.last_valid_price == D("210.00")
    # back in stock at 220 -> compared with the pre-outage valid price
    r = compute_change(e, S.OK, D("220.00"), "USD", K.IN_STOCK)
    assert (r.change_type, r.prev_price, r.price_delta, r.price_delta_pct) == (C.BACK_IN_STOCK, D("210.00"), D("10.00"), D("4.8"))
    # back to UNKNOWN stock at 200 -> price-only compare against 210
    r = compute_change(e, S.OK, D("200.00"), "USD", K.UNKNOWN)
    assert (r.change_type, r.prev_price) == (C.PRICE_DOWN, D("210.00"))
    assert r.warnings


@pytest.mark.parametrize("status", [s for s in S if s not in (S.OK, S.OUT_OF_STOCK)])
def test_failures_keep_old_baseline(status):
    bl = _upd({}, S.OK, "45.00", K.IN_STOCK)
    assert _upd(bl, status, None, None, run="r2") is bl


def test_currency_change_rebuilds_baseline():
    bl = _upd({}, S.OK, "120.00", K.IN_STOCK, "USD")
    bl = _upd(bl, S.OUT_OF_STOCK, None, K.OUT_OF_STOCK, "EUR", run="r2")
    e = bl["SKU-1"]
    assert e.currency == "EUR"
    assert e.last_valid_price is None  # no USD price carried into EUR baseline


def test_missing_stock_recorded_unknown():
    bl = _upd({}, S.OK, "1", None)
    assert bl["SKU-1"].stock_state is K.UNKNOWN


def test_update_is_pure():
    bl = _upd({}, S.OK, "1", K.IN_STOCK)
    before = dict(bl)
    _upd(bl, S.OK, "2", K.IN_STOCK, run="r2")
    assert bl == before
