"""Decision order (spec 4.2 steps 1-6, 3.3 unlisted non-2xx). Pure functions, no browser."""

from __future__ import annotations

from decimal import Decimal

import pytest

from monitor.classifier import (
    FieldRead,
    ResponseAction as A,
    classify_navigation_error,
    classify_page,
    classify_response,
)
from monitor.models import CheckStatus as S, StockState as K

CF_TEXT = "Just a moment... Checking your browser before accessing the site."
VERIFY = "Verify you are human"
AKAMAI = "Access Denied. You don't have permission. Reference #18.7d2a1b4c"
TURNSTILE_SRC = "https://challenges.cloudflare.com/turnstile/v0/abc"


# ------------------------------------------------------------------ step 1: navigation errors
@pytest.mark.parametrize(
    "message,expected",
    [
        ("net::ERR_INVALID_AUTH_CREDENTIALS at http://x/", S.AUTH_REQUIRED),  # 401 + WWW-Authenticate exception
        ("Timeout 5000ms exceeded.", None),
        ("net::ERR_CONNECTION_REFUSED at http://x/", None),
        ("net::ERR_NAME_NOT_RESOLVED at http://x/", None),
    ],
)
def test_navigation_error(message, expected):
    r = classify_navigation_error(message)
    if expected is None:
        assert r is None  # retryable -> NETWORK_ERROR after retries (scraper)
    else:
        assert r[0] is expected


# ------------------------------------------------------------------ steps 2-5 + 2xx gate
RESPONSE_CASES = [
    # id, status, headers, kwargs, action, status, detail substring
    # step 2: strong markers decide on any status code
    ("cf 403", 403, {"cf-mitigated": "challenge"}, {}, A.FINAL, S.BLOCKED_CHALLENGE, "cf-mitigated=challenge"),
    ("cf header case", 403, {"CF-Mitigated": "Challenge"}, {}, A.FINAL, S.BLOCKED_CHALLENGE, "cf-mitigated"),
    ("aws 202", 202, {"x-amzn-waf-action": "challenge"}, {}, A.FINAL, S.BLOCKED_CHALLENGE, "x-amzn-waf-action=challenge"),
    ("aws 405", 405, {"x-amzn-waf-action": "captcha"}, {}, A.FINAL, S.BLOCKED_CHALLENGE, "x-amzn-waf-action=captcha"),
    ("strong before 429", 429, {"cf-mitigated": "challenge"}, {}, A.FINAL, S.BLOCKED_CHALLENGE, "cf-mitigated"),
    ("strong before 401", 401, {"x-amzn-waf-action": "captcha"}, {}, A.FINAL, S.BLOCKED_CHALLENGE, "x-amzn-waf-action"),
    ("cf other value", 403, {"cf-mitigated": "block"}, {}, A.FINAL, S.ACCESS_DENIED, "HTTP 403"),
    # DataDome: 403 + (header or cookie) + captcha-delivery.com, all three needed
    ("dd header+iframe", 403, {"x-datadome": "protected"}, {"iframe_srcs": ["https://geo.captcha-delivery.com/captcha/?x"]}, A.FINAL, S.BLOCKED_CHALLENGE, "datadome=captcha"),
    ("dd cookie+body", 403, {}, {"cookie_names": ["datadome"], "body_text": "see geo.captcha-delivery.com"}, A.FINAL, S.BLOCKED_CHALLENGE, "datadome=captcha"),
    ("dd no captcha host", 403, {"x-datadome": "protected"}, {}, A.FINAL, S.ACCESS_DENIED, "HTTP 403"),
    ("dd no marker", 403, {}, {"iframe_srcs": ["https://geo.captcha-delivery.com/captcha/"]}, A.FINAL, S.ACCESS_DENIED, "HTTP 403"),
    ("dd not 403", 200, {"x-datadome": "protected"}, {"iframe_srcs": ["https://geo.captcha-delivery.com/c"]}, A.CONTINUE, None, ""),
    # step 3: 429 -> rate-limit flow; weak text only noted in detail
    ("429 plain", 429, {"retry-after": "1"}, {}, A.RATE_LIMIT, None, ""),
    ("429 + verify", 429, {}, {"title": "Too Many Requests", "body_text": VERIFY}, A.RATE_LIMIT, None, "verify-human"),
    # step 4
    ("401", 401, {}, {}, A.FINAL, S.AUTH_REQUIRED, "HTTP 401"),
    ("401 + challenge text", 401, {}, {"body_text": CF_TEXT}, A.FINAL, S.AUTH_REQUIRED, "HTTP 401"),
    ("404", 404, {}, {}, A.FINAL, S.NOT_FOUND, "HTTP 404"),
    ("410", 410, {}, {}, A.FINAL, S.NOT_FOUND, "HTTP 410"),
    ("404 + deny text", 404, {}, {"body_text": AKAMAI}, A.FINAL, S.NOT_FOUND, "HTTP 404"),
    # step 5: other non-2xx
    ("503 just a moment", 503, {}, {"title": "Just a moment...", "body_text": CF_TEXT}, A.FINAL, S.BLOCKED_CHALLENGE, "just-a-moment"),
    ("403 verify", 403, {}, {"body_text": VERIFY}, A.FINAL, S.BLOCKED_CHALLENGE, "verify-human"),
    ("403 press&hold", 403, {}, {"body_text": "Press & Hold to confirm"}, A.FINAL, S.BLOCKED_CHALLENGE, "press-and-hold"),
    ("403 akamai", 403, {}, {"body_text": AKAMAI}, A.FINAL, S.ACCESS_DENIED, "akamai-denied"),
    ("503 akamai", 503, {}, {"body_text": AKAMAI}, A.FINAL, S.ACCESS_DENIED, "akamai-denied"),
    ("403 plain", 403, {}, {"body_text": "Forbidden"}, A.FINAL, S.ACCESS_DENIED, "HTTP 403"),
    ("403 widget only", 403, {}, {"iframe_srcs": [TURNSTILE_SRC]}, A.FINAL, S.ACCESS_DENIED, "HTTP 403"),
    ("500", 500, {}, {}, A.RETRY_SERVER, None, "HTTP 500"),
    ("502", 502, {}, {}, A.RETRY_SERVER, None, "HTTP 502"),
    ("503", 503, {}, {"body_text": "Service Temporarily Down"}, A.RETRY_SERVER, None, "HTTP 503"),
    ("503 widget only", 503, {}, {"widget_markers": ["turnstile-widget"]}, A.RETRY_SERVER, None, "HTTP 503"),
    # spec 3.3: unlisted non-2xx -> NETWORK_ERROR "HTTP xxx unexpected status", no retry
    ("400", 400, {}, {}, A.FINAL, S.NETWORK_ERROR, "HTTP 400 unexpected status"),
    ("405 no waf header", 405, {}, {}, A.FINAL, S.NETWORK_ERROR, "HTTP 405 unexpected status"),
    ("418", 418, {}, {}, A.FINAL, S.NETWORK_ERROR, "HTTP 418 unexpected status"),
    # step 6 gate: 2xx continues to field wait, even with weak signals
    ("200", 200, {}, {}, A.CONTINUE, None, ""),
    ("200 soft block text", 200, {}, {"body_text": VERIFY}, A.CONTINUE, None, ""),
    ("204", 204, {}, {}, A.CONTINUE, None, ""),
]


@pytest.mark.parametrize(
    "http,headers,kw,action,status,detail", [c[1:] for c in RESPONSE_CASES], ids=[c[0] for c in RESPONSE_CASES]
)
def test_classify_response(http, headers, kw, action, status, detail):
    v = classify_response(http, headers, **kw)
    assert v.action is action
    assert v.status == status
    assert detail in v.detail


# ------------------------------------------------------------------ step 6: 2xx pages
URL = "http://127.0.0.1:1/p/1"
PRICE = FieldRead(count=1, text="$45.00")
NO_PRICE = FieldRead(count=0)

PAGE_CASES = [
    # id, kwargs, status, detail substring, price, stock, warn?
    ("ok", dict(price=PRICE, stock_text="In Stock"), S.OK, "", "45.00", K.IN_STOCK, False),
    ("ok stock unknown", dict(price=PRICE, stock_text=None), S.OK, "", "45.00", K.UNKNOWN, False),
    ("login redirect", dict(final_url="http://127.0.0.1:1/account/login?next=/p/1", price=NO_PRICE), S.AUTH_REQUIRED, "login", None, None, False),
    ("signin redirect even with price", dict(final_url="http://127.0.0.1:1/signin", price=PRICE), S.AUTH_REQUIRED, "login", None, None, False),
    ("auth path redirect", dict(final_url="http://127.0.0.1:1/auth/start", price=NO_PRICE), S.AUTH_REQUIRED, "login", None, None, False),
    ("password no price", dict(price=NO_PRICE, has_password_input=True), S.AUTH_REQUIRED, "password", None, None, False),
    ("password with price", dict(price=PRICE, has_password_input=True, stock_text="In Stock"), S.OK, "", "45.00", K.IN_STOCK, False),
    ("oos with price", dict(price=PRICE, stock_text="Out of Stock"), S.OUT_OF_STOCK, "", "45.00", K.OUT_OF_STOCK, False),
    ("oos no price", dict(price=NO_PRICE, stock_text="Sold out"), S.OUT_OF_STOCK, "", None, K.OUT_OF_STOCK, False),
    ("oos unparseable price", dict(price=FieldRead(count=1, text="$NaN"), stock_text="Out of stock"), S.OUT_OF_STOCK, "", None, K.OUT_OF_STOCK, True),
    ("oos beats ambiguous", dict(price=FieldRead(count=2), stock_text="Currently unavailable"), S.OUT_OF_STOCK, "", None, K.OUT_OF_STOCK, False),
    ("ambiguous", dict(price=FieldRead(count=2), stock_text="In Stock"), S.PARSE_ERROR, "SELECTOR_AMBIGUOUS", None, None, False),
    ("invalid selector", dict(price=FieldRead(invalid_selector=True, error="bad")), S.PARSE_ERROR, "SELECTOR_INVALID", None, None, False),
    ("missing", dict(price=NO_PRICE), S.PARSE_ERROR, "SELECTOR_MISSING", None, None, False),
    ("empty text", dict(price=FieldRead(count=1, text="  ")), S.PARSE_ERROR, "SELECTOR_MISSING", None, None, False),
    ("unparseable", dict(price=FieldRead(count=1, text="$1,23,4")), S.PARSE_ERROR, "PRICE_UNPARSEABLE", None, None, False),
    ("not finite", dict(price=FieldRead(count=1, text="$NaN")), S.PARSE_ERROR, "PRICE_NOT_FINITE", None, None, False),
    ("negative", dict(price=FieldRead(count=1, text="-$5.00")), S.PARSE_ERROR, "PRICE_NEGATIVE", None, None, False),
    ("currency", dict(price=FieldRead(count=1, text="€45.00")), S.PARSE_ERROR, "CURRENCY_MISMATCH", None, None, False),
    # weak signals do not override readable data, only [WARN]
    ("ok + turnstile", dict(price=PRICE, stock_text="In Stock", iframe_srcs=[TURNSTILE_SRC]), S.OK, "", "45.00", K.IN_STOCK, True),
    ("ok + captcha text", dict(price=PRICE, stock_text="In Stock", body_text="protected by a captcha"), S.OK, "", "45.00", K.IN_STOCK, True),
    ("ok + verify text", dict(price=PRICE, body_text=VERIFY), S.OK, "", "45.00", K.UNKNOWN, True),
    # price not readable
    ("soft block 200", dict(price=NO_PRICE, title="Security check", body_text=VERIFY), S.BLOCKED_CHALLENGE, "soft block", None, None, False),
    ("akamai 200", dict(price=NO_PRICE, body_text=AKAMAI), S.ACCESS_DENIED, "akamai-denied", None, None, False),
    ("geo 200", dict(price=NO_PRICE, body_text="This store is not available in your country."), S.ACCESS_DENIED, "geo-blocked", None, None, False),
    ("widget only -> PARSE_ERROR", dict(price=NO_PRICE, widget_markers=["turnstile-widget"]), S.PARSE_ERROR, "SELECTOR_MISSING", None, None, True),
    ("password beats challenge", dict(price=NO_PRICE, has_password_input=True, body_text=VERIFY), S.AUTH_REQUIRED, "password", None, None, False),
]


@pytest.mark.parametrize("kw,status,detail,price,stock,warn", [c[1:] for c in PAGE_CASES], ids=[c[0] for c in PAGE_CASES])
def test_classify_page(kw, status, detail, price, stock, warn):
    kw = dict(kw)
    final_url = kw.pop("final_url", URL)
    v = classify_page(URL, final_url, "USD", **kw)
    assert v.status is status
    assert detail in v.detail
    assert v.price == (None if price is None else Decimal(price))
    if stock is not None:
        assert v.stock_state is stock
    assert bool(v.warnings) is warn


def test_same_url_with_login_in_path_is_not_a_redirect():
    v = classify_page("http://h/login-help/p1", "http://h/login-help/p1", "USD", PRICE, "In Stock")
    assert v.status is S.OK


# ------------------------------------------------------------------ review 2026-12-11: stock wording (spec 3.4)
from monitor.classifier import is_login_redirect, stock_from_text  # noqa: E402


@pytest.mark.parametrize(
    "text,expected",
    [
        ("In Stock", K.IN_STOCK),
        ("In stock (22 available)", K.IN_STOCK),  # books.toscrape style
        ("Ships within 2 days", K.IN_STOCK),
        ("Ready to ship", K.IN_STOCK),
        ("Out of Stock", K.OUT_OF_STOCK),
        ("Sold out", K.OUT_OF_STOCK),
        ("Unavailable", K.OUT_OF_STOCK),
        ("Currently unavailable", K.OUT_OF_STOCK),
        ("No longer available", K.OUT_OF_STOCK),
        ("Not available", K.OUT_OF_STOCK),  # was IN_STOCK via substring 'available'
        ("Currently not available", K.OUT_OF_STOCK),
        ("Available", K.UNKNOWN),  # bare 'available' is not a positive phrase
        ("Available soon", K.UNKNOWN),
        ("Pre-order", K.UNKNOWN),
        ("Backorder", K.UNKNOWN),
        ("Limited quantities", K.UNKNOWN),
        ("", K.UNKNOWN),
        (None, K.UNKNOWN),
    ],
)
def test_stock_wording(text, expected):
    assert stock_from_text(text) is expected


def test_not_available_with_price_is_out_of_stock():
    v = classify_page(URL, URL, "USD", PRICE, "Not available")
    assert v.status is S.OUT_OF_STOCK and v.stock_state is K.OUT_OF_STOCK
    assert v.price == Decimal("45.00")


# ------------------------------------------------------------------ review 2026-12-11: login detection (spec 4.2 step 6)
@pytest.mark.parametrize(
    "original,final,expected",
    [
        ("http://shop.test/author/book-1", "https://shop.test/author/book-1", False),  # scheme upgrade only
        ("http://shop.test/products/authentic-jacket", "https://shop.test/products/authentic-jacket/", False),
        ("https://shop.test/products/authentic-jacket", "https://shop.test/products/authentic-jacket/", False),  # trailing slash only
        ("https://shop.test/p/1/", "https://shop.test/p/1", False),
        ("https://shop.test/author/book-1", "https://shop.test/author/book-1", False),
        ("https://shop.test/p/1", "https://shop.test/unauthorized-sale/p/1", False),  # 'auth' substring, not a segment
        ("https://shop.test/p/1", "https://shop.test/authors/p/1", False),
        ("http://shop.test/p/1", "https://shop.test/auth/login?next=/p/1", True),  # real redirect
        ("https://shop.test/p/1", "https://shop.test/auth/login", True),
        ("https://shop.test/p/1", "https://shop.test/account/LOGIN", True),  # case-insensitive
        ("https://shop.test/p/1", "https://shop.test/signin", True),
        ("https://shop.test/p/1", "https://shop.test/sign-in/", True),
        ("https://shop.test/p/1", "https://shop.test/oauth/authorize", True),
        ("https://shop.test/login", "https://shop.test/login", False),  # no redirect at all
    ],
)
def test_login_redirect_segments(original, final, expected):
    assert is_login_redirect(original, final) is expected


@pytest.mark.parametrize(
    "original,final",
    [
        ("http://shop.test/author/book-1", "https://shop.test/author/book-1"),
        ("http://shop.test/products/authentic-jacket", "https://shop.test/products/authentic-jacket/"),
    ],
)
def test_upgraded_product_page_is_normal(original, final):
    v = classify_page(original, final, "USD", PRICE, "In stock (22 available)")
    assert v.status is S.OK and v.stock_state is K.IN_STOCK
