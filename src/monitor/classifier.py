"""Pure classification functions (spec 4.2). No browser dependency.

Two phases, mirroring the scraper:
1. classify_response(): runs right after navigation on the main-document response
   (steps 2-5 plus the 2xx gate). Returns FINAL / RETRY_SERVER / RATE_LIMIT / CONTINUE.
2. classify_page(): runs for 2xx pages after the field wait (step 6).
Navigation exceptions (step 1) are handled by the scraper's retry loop.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from urllib.parse import urlsplit

from . import signatures as sig
from .models import CheckStatus, StockState
from .pricing import PriceParse, parse_price


class ResponseAction(str, Enum):
    FINAL = "final"  # status decided, stop
    RETRY_SERVER = "retry_server"  # 5xx without signals: retry, then NETWORK_ERROR
    RATE_LIMIT = "rate_limit"  # 429 flow
    CONTINUE = "continue"  # 2xx: go to field wait + classify_page


@dataclass(frozen=True)
class Signals:
    """Signature hits extracted from a page. Names refer to signatures.py entries."""

    strong: tuple[str, ...] = ()  # e.g. "cf-mitigated=challenge"
    challenge: tuple[str, ...] = ()  # weak challenge text hits
    deny: tuple[str, ...] = ()  # weak deny text hits
    widgets: tuple[str, ...] = ()  # challenge widgets (never decisive alone)

    @property
    def any_weak(self) -> bool:
        return bool(self.challenge or self.deny or self.widgets)

    def weak_summary(self) -> str:
        names = [*self.challenge, *self.deny, *self.widgets]
        return "weak signals: " + ", ".join(names) if names else ""


@dataclass(frozen=True)
class ResponseVerdict:
    action: ResponseAction
    status: CheckStatus | None = None
    detail: str = ""
    signals: Signals = field(default_factory=Signals)


@dataclass(frozen=True)
class FieldRead:
    """What the scraper found for the price selector."""

    count: int = 0  # number of matching elements
    text: str | None = None  # text of the single match (None if count != 1)
    invalid_selector: bool = False
    error: str = ""

    @property
    def readable(self) -> bool:
        return not self.invalid_selector and self.count >= 1 and any(
            [self.count > 1, bool(self.text and self.text.strip())]
        )


@dataclass(frozen=True)
class PageVerdict:
    status: CheckStatus
    detail: str = ""
    price: Decimal | None = None
    currency: str | None = None
    stock_state: StockState | None = None
    warnings: tuple[str, ...] = ()


# --------------------------------------------------------------------------- signals


def _lower_headers(headers: dict[str, str]) -> dict[str, str]:
    return {k.lower(): (v or "") for k, v in headers.items()}


def strong_signals(
    status: int | None,
    headers: dict[str, str],
    cookie_names: list[str] | tuple[str, ...] = (),
    body_text: str = "",
    iframe_srcs: list[str] | tuple[str, ...] = (),
) -> tuple[str, ...]:
    h = _lower_headers(headers)
    hits: list[str] = []
    for s in sig.STRONG_HEADERS:
        value = h.get(s.header, "").strip().lower()
        if value and value in s.values:
            hits.append(f"{s.header}={value}")
    if status == 403:
        has_dd_marker = sig.DATADOME_HEADER in h or any(c.lower() == sig.DATADOME_COOKIE for c in cookie_names)
        has_dd_captcha = sig.DATADOME_CAPTCHA_HOST in body_text.lower() or any(
            sig.DATADOME_CAPTCHA_HOST in src.lower() for src in iframe_srcs
        )
        if has_dd_marker and has_dd_captcha:
            hits.append("datadome=captcha")
    return tuple(hits)


def weak_signals(
    title: str = "",
    body_text: str = "",
    iframe_srcs: list[str] | tuple[str, ...] = (),
    widget_markers: list[str] | tuple[str, ...] = (),
) -> Signals:
    """Text / widget hits. widget_markers: names of WIDGETS whose DOM selector matched."""
    haystack = f"{title}\n{body_text}".lower()
    challenge, deny = [], []
    for s in sig.WEAK_TEXT:
        if all(p in haystack for p in s.all_of):
            (challenge if s.category == "challenge" else deny).append(s.name)
    widgets = list(dict.fromkeys(widget_markers))
    for w in sig.WIDGETS:
        if w.name not in widgets and any(p in src.lower() for src in iframe_srcs for p in w.iframe_src_contains):
            widgets.append(w.name)
    return Signals(challenge=tuple(challenge), deny=tuple(deny), widgets=tuple(widgets))


# --------------------------------------------------------------------------- phase 0

# Navigation errors that are decisive (no retry). Chromium turns a 401 carrying
# WWW-Authenticate into net::ERR_INVALID_AUTH_CREDENTIALS instead of a response.
NAV_ERROR_STATUS: tuple[tuple[str, CheckStatus, str], ...] = (
    ("ERR_INVALID_AUTH_CREDENTIALS", CheckStatus.AUTH_REQUIRED, "HTTP 401 auth challenge (WWW-Authenticate)"),
)


def classify_navigation_error(message: str) -> tuple[CheckStatus, str] | None:
    """Map a navigation exception to a final status, or None if it is a retryable network error."""
    for marker, status, detail in NAV_ERROR_STATUS:
        if marker in message:
            return status, detail
    return None


# --------------------------------------------------------------------------- phase 1


def classify_response(
    http_status: int,
    headers: dict[str, str],
    cookie_names: list[str] | tuple[str, ...] = (),
    title: str = "",
    body_text: str = "",
    iframe_srcs: list[str] | tuple[str, ...] = (),
    widget_markers: list[str] | tuple[str, ...] = (),
) -> ResponseVerdict:
    """Steps 2-5 of spec 4.2 for the main-document response."""
    strong = strong_signals(http_status, headers, cookie_names, body_text, iframe_srcs)
    weak = weak_signals(title, body_text, iframe_srcs, widget_markers)
    signals = Signals(strong, weak.challenge, weak.deny, weak.widgets)

    # Step 2: documented vendor challenge markers.
    if strong:
        return ResponseVerdict(ResponseAction.FINAL, CheckStatus.BLOCKED_CHALLENGE, ", ".join(strong), signals)
    # Step 3: rate limiting wins over weak signals.
    if http_status == 429:
        return ResponseVerdict(ResponseAction.RATE_LIMIT, None, weak.weak_summary(), signals)
    # Step 4.
    if http_status == 401:
        return ResponseVerdict(ResponseAction.FINAL, CheckStatus.AUTH_REQUIRED, "HTTP 401", signals)
    if http_status in (404, 410):
        return ResponseVerdict(ResponseAction.FINAL, CheckStatus.NOT_FOUND, f"HTTP {http_status}", signals)
    # Step 5: other non-2xx.
    if not 200 <= http_status < 300:
        if weak.challenge:
            return ResponseVerdict(
                ResponseAction.FINAL,
                CheckStatus.BLOCKED_CHALLENGE,
                f"HTTP {http_status}; {weak.weak_summary()}",
                signals,
            )
        if weak.deny:
            return ResponseVerdict(
                ResponseAction.FINAL,
                CheckStatus.ACCESS_DENIED,
                f"HTTP {http_status}; {weak.weak_summary()}",
                signals,
            )
        if http_status == 403:
            return ResponseVerdict(ResponseAction.FINAL, CheckStatus.ACCESS_DENIED, "HTTP 403", signals)
        if 500 <= http_status < 600:
            return ResponseVerdict(ResponseAction.RETRY_SERVER, None, f"HTTP {http_status}", signals)
        # Not covered by the spec (e.g. 400, 405 without WAF header, unfollowed 3xx).
        return ResponseVerdict(
            ResponseAction.FINAL, CheckStatus.NETWORK_ERROR, f"HTTP {http_status} unexpected status", signals
        )
    return ResponseVerdict(ResponseAction.CONTINUE, None, "", signals)


# --------------------------------------------------------------------------- phase 2


def _comparable_url(url: str) -> tuple[str, str, str]:
    """(host[:port], path without trailing slash, query); default ports dropped."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    if port is not None and not (parts.scheme, port) in (("http", 80), ("https", 443)):
        host = f"{host}:{port}"
    return host, parts.path.rstrip("/") or "/", parts.query


def is_substantive_redirect(original_url: str, final_url: str) -> bool:
    """False when the URLs differ only by http->https (same host) and/or a trailing slash."""
    if not final_url or final_url == original_url:
        return False
    orig_scheme, final_scheme = urlsplit(original_url).scheme, urlsplit(final_url).scheme
    if orig_scheme != final_scheme and not (orig_scheme == "http" and final_scheme == "https"):
        return True
    return _comparable_url(original_url) != _comparable_url(final_url)


def is_login_path(url: str) -> bool:
    segments = [seg.lower() for seg in urlsplit(url).path.split("/") if seg]
    return any(seg in sig.LOGIN_PATH_SEGMENTS for seg in segments)


def is_login_redirect(original_url: str, final_url: str) -> bool:
    """Substantive redirect AND a final path segment equal to a login segment (spec 4.2)."""
    return is_substantive_redirect(original_url, final_url) and is_login_path(final_url)


_OOS_RE = re.compile(sig.OUT_OF_STOCK_PATTERN)
_AMBIGUOUS_RE = re.compile(sig.AMBIGUOUS_STOCK_PATTERN)
_IN_STOCK_RE = re.compile(sig.IN_STOCK_PATTERN)


def normalize_stock_text(text: str) -> str:
    return " ".join(text.lower().split())


def stock_from_text(text: str | None) -> StockState:
    """Spec 3.4: negations first, then ambiguous wording, then whole positive phrases."""
    if not text or not text.strip():
        return StockState.UNKNOWN
    t = normalize_stock_text(text)
    if _OOS_RE.search(t):
        return StockState.OUT_OF_STOCK
    if _AMBIGUOUS_RE.search(t):
        return StockState.UNKNOWN
    if _IN_STOCK_RE.search(t):
        return StockState.IN_STOCK
    return StockState.UNKNOWN


def classify_page(
    original_url: str,
    final_url: str,
    expected_currency: str,
    price: FieldRead,
    stock_text: str | None = None,
    has_password_input: bool = False,
    title: str = "",
    body_text: str = "",
    iframe_srcs: list[str] | tuple[str, ...] = (),
    widget_markers: list[str] | tuple[str, ...] = (),
) -> PageVerdict:
    """Step 6 of spec 4.2 for a 2xx page after the field wait."""
    warnings: list[str] = []
    if is_login_redirect(original_url, final_url):
        return PageVerdict(CheckStatus.AUTH_REQUIRED, f"redirected to login page {final_url}")

    if price.invalid_selector:
        return PageVerdict(CheckStatus.PARSE_ERROR, f"SELECTOR_INVALID: {price.error}".rstrip(": "))

    weak = weak_signals(title, body_text, iframe_srcs, widget_markers)
    stock_state = stock_from_text(stock_text)

    parsed: PriceParse | None = None
    if price.count == 1 and price.text and price.text.strip():
        parsed = parse_price(price.text, expected_currency)

    # Explicit out-of-stock wins; price is optional.
    if stock_state is StockState.OUT_OF_STOCK:
        if weak.any_weak:
            warnings.append(f"page data readable, ignoring {weak.weak_summary()}")
        value = parsed.value if parsed and parsed.ok else None
        if parsed is not None and not parsed.ok:
            warnings.append(f"out of stock; price not recorded ({parsed.error}: {parsed.detail})")
        return PageVerdict(
            CheckStatus.OUT_OF_STOCK,
            "",
            value,
            expected_currency,
            StockState.OUT_OF_STOCK,
            tuple(warnings),
        )

    if price.count > 1:
        return PageVerdict(
            CheckStatus.PARSE_ERROR, f"SELECTOR_AMBIGUOUS: price selector matched {price.count} elements"
        )

    if parsed is not None:
        if not parsed.ok:
            return PageVerdict(CheckStatus.PARSE_ERROR, f"{parsed.error}: {parsed.detail}")
        if weak.any_weak:
            warnings.append(f"page data readable, ignoring {weak.weak_summary()}")
        return PageVerdict(CheckStatus.OK, "", parsed.value, expected_currency, stock_state, tuple(warnings))

    # Price not readable.
    if has_password_input:
        return PageVerdict(CheckStatus.AUTH_REQUIRED, "login form (password input) and no price")
    if weak.challenge:
        return PageVerdict(CheckStatus.BLOCKED_CHALLENGE, f"HTTP 2xx soft block; {weak.weak_summary()}")
    if weak.deny:
        return PageVerdict(CheckStatus.ACCESS_DENIED, f"HTTP 2xx denial page; {weak.weak_summary()}")
    reason = "price element not found" if price.count == 0 else "price element is empty"
    if weak.widgets:
        warnings.append(f"challenge widget present but not decisive: {', '.join(weak.widgets)}")
    return PageVerdict(CheckStatus.PARSE_ERROR, f"SELECTOR_MISSING: {reason}", warnings=tuple(warnings))
