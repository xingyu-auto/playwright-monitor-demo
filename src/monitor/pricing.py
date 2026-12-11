"""Price and currency parsing (spec 3.4). Pure functions, Decimal only.

The raw text is never handed to Decimal directly (Decimal accepts 'NaN'/'Infinity');
digits are extracted by rule first and the result is checked with is_finite().
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .loader import ISO_4217

# Symbol -> currencies it may denote. Ambiguous symbols defer to expected_currency.
SYMBOLS: dict[str, frozenset[str]] = {
    "US$": frozenset({"USD"}),
    "C$": frozenset({"CAD"}),
    "A$": frozenset({"AUD"}),
    "NZ$": frozenset({"NZD"}),
    "HK$": frozenset({"HKD"}),
    "S$": frozenset({"SGD"}),
    "$": frozenset({"USD", "CAD", "AUD", "NZD", "HKD", "SGD", "MXN", "TWD"}),
    "£": frozenset({"GBP", "EGP", "GIP", "FKP", "SHP"}),
    "€": frozenset({"EUR"}),
    "¥": frozenset({"JPY", "CNY"}),
    "₹": frozenset({"INR"}),
    "₩": frozenset({"KRW"}),
    "₽": frozenset({"RUB"}),
    "₺": frozenset({"TRY"}),
    "zł": frozenset({"PLN"}),
    "kr": frozenset({"SEK", "NOK", "DKK", "ISK"}),
    "CHF": frozenset({"CHF"}),
}


def _symbol_pattern(sym: str) -> str:
    # alphabetic markers ("kr", "CHF", "zł") must not be part of a longer word
    pat = re.escape(sym)
    if sym[0].isalpha():
        pat = r"(?<![A-Za-z])" + pat
    if sym[-1].isalpha():
        pat = pat + r"(?![A-Za-z])"
    return pat


_SYMBOL_RE = re.compile("|".join(_symbol_pattern(s) for s in sorted(SYMBOLS, key=len, reverse=True)))
_CODE_RE = re.compile(r"\b[A-Z]{3}\b")
_SIGN = "-\u2212"
# A number starts and ends with a digit; separators only inside ("$.99" is not a number).
_NUM = r"\d(?:[\d.,]*\d)?"
_AFTER_MARKER_RE = re.compile(rf"\s*(?P<sign>[{_SIGN}]\s*)?(?P<num>{_NUM})")
_BEFORE_MARKER_RE = re.compile(rf"(?P<sign>[{_SIGN}]\s*)?(?P<num>{_NUM})\s*$")
_SIGN_BEFORE_RE = re.compile(rf"[{_SIGN}]\s*$")
_BARE_NUMBER_RE = re.compile(rf"(?P<sign>[{_SIGN}]\s*)?(?P<num>{_NUM})")
_NOT_FINITE_RE = re.compile(r"(?i)(?<![a-z])(nan|[+-]?inf(inity)?)(?![a-z])")

PRICE_UNPARSEABLE = "PRICE_UNPARSEABLE"
PRICE_NOT_FINITE = "PRICE_NOT_FINITE"
PRICE_NEGATIVE = "PRICE_NEGATIVE"
CURRENCY_MISMATCH = "CURRENCY_MISMATCH"


@dataclass(frozen=True)
class PriceParse:
    value: Decimal | None
    error: str | None = None  # one of the PRICE_* / CURRENCY_MISMATCH codes
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass(frozen=True)
class CurrencyMarker:
    text: str
    start: int
    end: int
    currencies: frozenset[str]


def find_markers(text: str, known_codes: frozenset[str] | None = ISO_4217) -> list[CurrencyMarker]:
    """Every currency marker (symbol or ISO code) in text, in order of position."""
    found = [CurrencyMarker(m.group(0), m.start(), m.end(), SYMBOLS[m.group(0)]) for m in _SYMBOL_RE.finditer(text)]
    if known_codes:
        for m in _CODE_RE.finditer(text):
            code = m.group(0)
            if code in known_codes and code not in SYMBOLS:
                found.append(CurrencyMarker(code, m.start(), m.end(), frozenset({code})))
    return sorted(found, key=lambda mk: mk.start)


def detect_currencies(text: str, known_codes: frozenset[str] | None = ISO_4217) -> list[tuple[str, frozenset[str]]]:
    """Return (marker, possible currencies) for every currency marker found in text."""
    return [(mk.text, mk.currencies) for mk in find_markers(text, known_codes)]


def _normalize_number(token: str) -> str | None:
    """Turn '1,234.56' / '1.234,56' / '1234' into '1234.56'. None if grouping is invalid."""
    last_dot, last_comma = token.rfind("."), token.rfind(",")
    last = max(last_dot, last_comma)
    if last == -1:
        return token
    tail = token[last + 1 :]
    if 1 <= len(tail) <= 2 and tail.isdigit():
        dec_char = token[last]
        int_part, frac = token[:last], tail
    else:
        dec_char, int_part, frac = None, token, ""
    seps = {c for c in int_part if c in ".,"}
    if seps:
        if len(seps) > 1 or (dec_char is not None and dec_char in seps):
            return None
        groups = int_part.split(seps.pop())
        if not (1 <= len(groups[0]) <= 3) or any(len(g) != 3 for g in groups[1:]):
            return None
        if not all(g.isdigit() for g in groups):
            return None
        int_part = "".join(groups)
    if not int_part.isdigit():
        return None
    return f"{int_part}.{frac}" if frac else int_part


def _amounts_next_to_markers(raw: str, markers: list[CurrencyMarker]) -> dict[tuple[int, int], bool]:
    """Numbers directly adjacent to a marker (only whitespace between). Value: negative sign seen."""
    amounts: dict[tuple[int, int], bool] = {}
    for mk in markers:
        after = _AFTER_MARKER_RE.match(raw, mk.end)
        if after:
            negative = bool(after.group("sign")) or bool(_SIGN_BEFORE_RE.search(raw[: mk.start]))
            span = after.span("num")
            amounts[span] = amounts.get(span, False) or negative
        before = _BEFORE_MARKER_RE.search(raw[: mk.start])
        if before:
            span = before.span("num")
            amounts[span] = amounts.get(span, False) or bool(before.group("sign"))
    return amounts


def parse_price(text: str | None, expected_currency: str, known_codes: frozenset[str] | None = ISO_4217) -> PriceParse:
    """Parse a price text (spec 3.4). The amount must be a complete expression:

    - with a currency marker: the single number directly adjacent to it (whitespace and a
      sign allowed in between); other numbers such as "(pack of 10)" are ignored;
    - without a marker: the whole text must be one number.
    """
    if text is None or not text.strip():
        return PriceParse(None, PRICE_UNPARSEABLE, "empty price text")
    raw = " ".join(text.split())
    expected = expected_currency.upper()

    markers = find_markers(raw, known_codes)
    for mk in markers:
        if expected not in mk.currencies:
            return PriceParse(None, CURRENCY_MISMATCH, f"found {mk.text!r}, expected {expected}")

    if markers:
        amounts = _amounts_next_to_markers(raw, markers)
        if not amounts:
            if _NOT_FINITE_RE.search(raw):
                return PriceParse(None, PRICE_NOT_FINITE, f"non-finite value in {raw!r}")
            return PriceParse(None, PRICE_UNPARSEABLE, f"no number next to the currency marker in {raw!r}")
        if len(amounts) > 1:
            return PriceParse(None, PRICE_UNPARSEABLE, f"several amounts next to currency markers in {raw!r}")
        (start, end), negative = next(iter(amounts.items()))
        token = raw[start:end]
    else:
        m = _BARE_NUMBER_RE.fullmatch(raw)
        if m is None:
            if _NOT_FINITE_RE.fullmatch(raw.strip()):
                return PriceParse(None, PRICE_NOT_FINITE, f"non-finite value in {raw!r}")
            return PriceParse(None, PRICE_UNPARSEABLE, f"not a single number: {raw!r}")
        token, negative = m.group("num"), bool(m.group("sign"))

    normalized = _normalize_number(token)
    if normalized is None:
        return PriceParse(None, PRICE_UNPARSEABLE, f"invalid digit grouping in {raw!r}")
    try:
        value = Decimal(normalized)
    except InvalidOperation:
        return PriceParse(None, PRICE_UNPARSEABLE, f"cannot convert {raw!r}")
    if not value.is_finite():
        return PriceParse(None, PRICE_NOT_FINITE, f"non-finite value in {raw!r}")
    if negative and value != 0:
        return PriceParse(None, PRICE_NEGATIVE, f"negative price {raw!r}")
    return PriceParse(value)
