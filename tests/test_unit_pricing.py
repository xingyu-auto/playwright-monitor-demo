"""Price parsing (spec 3.4 price parsing). Table driven."""

from __future__ import annotations

from decimal import Decimal

import pytest

from monitor.pricing import parse_price

OK_CASES = [
    # text, expected_currency, value
    ("$1,234.56", "USD", "1234.56"),  # comma thousands
    ("€1.234,56", "EUR", "1234.56"),  # dot thousands, comma decimal
    ("1.234.567,89 €", "EUR", "1234567.89"),
    ("$1,234,567.89", "USD", "1234567.89"),
    ("$1,234", "USD", "1234"),  # 3 digits after last separator -> thousands
    ("€12,5", "EUR", "12.5"),  # 1 decimal digit
    ("$45", "USD", "45"),
    ("£51.77", "GBP", "51.77"),
    ("USD 45.00", "USD", "45.00"),
    ("$10.00", "CAD", "10.00"),  # ambiguous '$' defers to expected_currency
    ("$0.00", "USD", "0.00"),  # zero is a valid price
    ("0", "USD", "0"),
    ("  $ 99.90  ", "USD", "99.90"),
    # review 2026-12-11 (spec 3.4 complete amount expression): numbers not adjacent to the marker are ignored
    ("$12.00 (pack of 10)", "USD", "12.00"),
]


@pytest.mark.parametrize("text,currency,value", OK_CASES)
def test_parse_ok(text, currency, value):
    r = parse_price(text, currency)
    assert r.ok, r
    assert r.value == Decimal(value)
    assert r.value.is_finite()


ERR_CASES = [
    # text, expected_currency, error code
    ("$1,23,4", "USD", "PRICE_UNPARSEABLE"),  # spec example: bad grouping
    ("$12,34,567.00", "USD", "PRICE_UNPARSEABLE"),  # 2-digit group
    ("1.2.3", "USD", "PRICE_UNPARSEABLE"),
    ("1,234.567,89", "USD", "PRICE_UNPARSEABLE"),  # mixed separators in integer part
    ("$NaN", "USD", "PRICE_NOT_FINITE"),
    ("NaN", "USD", "PRICE_NOT_FINITE"),
    ("$Infinity", "USD", "PRICE_NOT_FINITE"),
    ("-Infinity", "USD", "PRICE_NOT_FINITE"),
    ("-$5.00", "USD", "PRICE_NEGATIVE"),
    ("$-5.00", "USD", "PRICE_NEGATIVE"),
    ("−5.00 USD", "USD", "PRICE_NEGATIVE"),  # unicode minus
    ("€45.00", "USD", "CURRENCY_MISMATCH"),
    ("45.00 EUR", "USD", "CURRENCY_MISMATCH"),
    ("US$10", "CAD", "CURRENCY_MISMATCH"),
    ("£10", "USD", "CURRENCY_MISMATCH"),
    ("$45.00 $39.00", "USD", "PRICE_UNPARSEABLE"),  # multiple numbers
    ("Was $50 now $45", "USD", "PRICE_UNPARSEABLE"),
    ("1E3", "USD", "PRICE_UNPARSEABLE"),  # never handed to Decimal as-is
    ("Call for price", "USD", "PRICE_UNPARSEABLE"),
    ("", "USD", "PRICE_UNPARSEABLE"),
    ("   ", "USD", "PRICE_UNPARSEABLE"),
    (None, "USD", "PRICE_UNPARSEABLE"),
    # review 2026-12-11 (spec 3.4): amount must be a complete expression
    ("$.99", "USD", "PRICE_UNPARSEABLE"),  # must start with a digit, no guessing 0.99
    ("Call for price (pack of 10)", "USD", "PRICE_UNPARSEABLE"),  # no marker -> whole text must be a number
    ("Pack of 10", "USD", "PRICE_UNPARSEABLE"),
    ("$- 5.00", "USD", "PRICE_NEGATIVE"),  # sign between marker and number, with space
    ("-$5", "USD", "PRICE_NEGATIVE"),
    ("$-5", "USD", "PRICE_NEGATIVE"),
]


@pytest.mark.parametrize("text,currency,code", ERR_CASES)
def test_parse_errors(text, currency, code):
    r = parse_price(text, currency)
    assert not r.ok
    assert r.value is None
    assert r.error == code, r
