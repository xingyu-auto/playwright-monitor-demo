"""Standard-library HTTP target range bound to 127.0.0.1.

Round state (1/2) and per-key counters live in the server process.
"""

from __future__ import annotations

import contextlib
import sys
import threading
import time
from dataclasses import dataclass, field
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from string import Template
from typing import Callable, Iterator
from urllib.parse import parse_qs, urlsplit

PACKAGE = "monitor.demo_site"
DEFAULT_PORT = 8765


@dataclass
class Resp:
    status: int = 200
    body: str = ""
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class Ctx:
    path: str
    query: dict[str, str]
    state: "_State"

    def q(self, key: str, default: str = "") -> str:
        return self.query.get(key, default)


class _State:
    def __init__(self, round_no: int):
        self.round = round_no
        self.counters: dict[str, int] = {}
        self.lock = threading.Lock()

    def bump(self, key: str) -> int:
        with self.lock:
            self.counters[key] = self.counters.get(key, 0) + 1
            return self.counters[key]


# --------------------------------------------------------------------------- templates

_TEMPLATE_CACHE: dict[str, Template] = {}


def _template(name: str) -> Template:
    if name not in _TEMPLATE_CACHE:
        text = resources.files(PACKAGE).joinpath("pages", name).read_text(encoding="utf-8")
        _TEMPLATE_CACHE[name] = Template(text)
    return _TEMPLATE_CACHE[name]


SUPPLIER_STYLE = {
    "supplier_a": ("Supplier A Industrial", "#1f6feb"),
    "supplier_b": ("Supplier B Pneumatics", "#8250df"),
    "supplier_c": ("Supplier C Motion", "#bf3989"),
    "test": ("Test Range", "#57606a"),
}


def product_page(
    sku: str,
    name: str,
    price: str | None,
    stock: str = "In Stock",
    supplier: str = "test",
    round_no: int = 1,
    extra: str = "",
    delayed_ms: int = 0,
    price_html: str | None = None,
) -> str:
    """Render a product page. price=None omits the price element entirely."""
    label, accent = SUPPLIER_STYLE.get(supplier, SUPPLIER_STYLE["test"])
    script = ""
    if price_html is not None:
        block = price_html
    elif price is None:
        block = '<div class="price-box-v2">Price available on request. Contact sales.</div>'
    elif delayed_ms:
        block = '<span class="product-price"></span>'
        script = (
            "<script>setTimeout(function(){document.querySelector('.product-price').textContent="
            f"{price!r};}}, {int(delayed_ms)});</script>"
        )
    else:
        block = f'<span class="product-price">{price}</span>'
    return _template("product.html").safe_substitute(
        sku=sku,
        name=name,
        supplier=label,
        accent=accent,
        round=round_no,
        price_block=block,
        stock=stock,
        extra=extra,
        script=script,
    )


def challenge_page(title: str, heading: str, message: str, extra: str = "", script: str = "") -> str:
    return _template("challenge.html").safe_substitute(
        title=title, heading=heading, message=message, extra=extra, script=script
    )


def _html(body: str, status: int = 200, **headers: str) -> Resp:
    return Resp(status, body, {k.replace("_", "-"): v for k, v in headers.items()})


# --------------------------------------------------------------------------- demo routes

_DEMO_PRODUCTS = {
    # path: (sku, name, supplier, round1 (price, stock), round2 (price, stock))
    "/supplier-a/p/101": ("SKU-101", "Industrial Relay 24V", "supplier_a", ("$120.00", "In Stock"), ("$132.00", "In Stock")),
    "/supplier-a/p/102": ("SKU-102", "Proximity Sensor M12", "supplier_a", ("$85.50", "In Stock"), ("$79.00", "In Stock")),
    "/supplier-a/p/104": ("SKU-104", "Servo Drive 400W", "supplier_a", ("$210.00", "In Stock"), ("$210.00", "Out of Stock")),
    "/supplier-c/p/302": ("SKU-302", "Ball Screw 1605", "supplier_c", ("$64.00", "In Stock"), ("$64.00", "In Stock")),
}


def _demo_product(ctx: Ctx) -> Resp:
    sku, name, supplier, r1, r2 = _DEMO_PRODUCTS[ctx.path]
    price, stock = r1 if ctx.state.round == 1 else r2
    return _html(product_page(sku, name, price, stock, supplier, ctx.state.round))


def _demo_103(ctx: Ctx) -> Resp:
    return _html(
        product_page("SKU-103", "PLC Expansion Module", "$45.00", "In Stock", "supplier_a", ctx.state.round, delayed_ms=1000)
    )


def _demo_105(ctx: Ctx) -> Resp:
    return _html(product_page("SKU-105", "Cable Gland M20", None, "In Stock", "supplier_a", ctx.state.round))


def _demo_201(ctx: Ctx) -> Resp:
    return _html(
        "<!DOCTYPE html><html><head><title>503 Service Temporarily Down</title></head>"
        "<body><h1>Service Temporarily Down</h1><p>The upstream catalog server did not respond.</p></body></html>",
        503,
    )


def _demo_202(ctx: Ctx) -> Resp:
    return _html(
        "<!DOCTYPE html><html><head><title>429 Too Many Requests</title></head>"
        "<body><h1>Too Many Requests</h1><p>Slow down and retry later.</p></body></html>",
        429,
        Retry_After="1",
    )


def _soft_block(ctx: Ctx) -> Resp:
    return _html(
        challenge_page(
            "Security check",
            "Verify you are human",
            "Our system detected unusual traffic. Please complete the security check to continue.",
        )
    )


DEMO_HANDLERS: dict[str, Callable[[Ctx], Resp]] = {
    "/supplier-a/p/101": _demo_product,
    "/supplier-a/p/102": _demo_product,
    "/supplier-a/p/103": _demo_103,
    "/supplier-a/p/104": _demo_product,
    "/supplier-a/p/105": _demo_105,
    "/supplier-b/p/201": _demo_201,
    "/supplier-b/p/202": _demo_202,
    "/supplier-c/p/301": _soft_block,
    "/supplier-c/p/302": _demo_product,
}
DEMO_ROUTES: tuple[str, ...] = tuple(DEMO_HANDLERS)


# --------------------------------------------------------------------------- test routes


def _test_product(ctx: Ctx, extra: str = "") -> Resp:
    price = ctx.q("price", "$45.00")
    stock = ctx.q("stock", "In Stock")
    return _html(product_page(ctx.q("sku", "TEST-1"), "Test Product", price, stock, extra=extra))


def _retry_after_value(variant: str, ctx: Ctx) -> str:
    s = ctx.q("s", "1")
    now = time.time()
    return {
        "empty": "",
        "invalid": "abc",
        "negative": "-5",
        "past-date": formatdate(now - 3600, usegmt=True),
        "over-cap": ctx.q("s", "120"),
        "http-date": formatdate(now + float(s), usegmt=True),
        "seconds": s,
    }[variant]


def _make_retry_after(variant: str) -> Callable[[Ctx], Resp]:
    def handler(ctx: Ctx) -> Resp:
        status = int(ctx.q("status", "429"))
        body = f"<html><head><title>{status}</title></head><body><h1>HTTP {status}</h1><p>Try again later.</p></body></html>"
        return _html(body, status, Retry_After=_retry_after_value(variant, ctx))

    return handler


def _flaky(ctx: Ctx) -> Resp:
    key = ctx.q("key", "default")
    fail = int(ctx.q("fail", "2"))
    status = int(ctx.q("status", "503"))
    n = ctx.state.bump(f"flaky:{key}")
    if n <= fail:
        headers = {"Retry-After": ctx.q("retry_after")} if "retry_after" in ctx.query else {}
        return Resp(status, f"<html><body><h1>HTTP {status}</h1><p>call {n}</p></body></html>", headers)
    return _test_product(ctx)


def _slow(ctx: Ctx) -> Resp:
    time.sleep(float(ctx.q("delay", "3")))
    return _test_product(ctx)


def _self_redirect(ctx: Ctx) -> Resp:
    to = ctx.q("to", "/test/product")
    ms = int(ctx.q("ms", "3000"))
    status = int(ctx.q("status", "200"))
    script = f"<script>setTimeout(function(){{location.href={to!r};}}, {ms});</script>"
    return _html(
        challenge_page("Just a moment...", "Just a moment...", "Checking your browser before accessing.", script=script),
        status,
    )


def _sidebar_oos(ctx: Ctx) -> Resp:
    """Main product says In Stock; a sidebar card below also matches .stock-status with
    Out of Stock. The price is filled by JS after ?ms. Only the FIRST stock element counts."""
    ms = int(ctx.q("ms", "800"))
    sidebar = (
        '<aside class="related"><h2>Customers also viewed</h2>'
        '<div class="card"><p>Cable Gland M25</p><p class="stock-status">Out of Stock</p></div></aside>'
    )
    return _html(product_page("TEST-SIDEBAR", "Sidebar Stock Test", "$45.00", "In Stock", extra=sidebar, delayed_ms=ms))


def _login_page(_: Ctx) -> Resp:
    return _html(_template("login.html").safe_substitute())


def _denied_page(ctx: Ctx) -> Resp:
    return _html(_template("denied.html").safe_substitute(path=ctx.path, ref="7d2a1b4c.1733900000.5e8f"))


def _field(price_html: str | None = None, price: str | None = "$45.00", stock: str = "In Stock") -> Callable[[Ctx], Resp]:
    def handler(ctx: Ctx) -> Resp:
        return _html(product_page("TEST-FIELD", "Field Test Product", price, stock, price_html=price_html))

    return handler


def _delayed(ctx: Ctx) -> Resp:
    ms = int(ctx.q("ms", "1000"))
    return _html(product_page("TEST-DELAY", "Delayed Product", ctx.q("price", "$45.00"), "In Stock", delayed_ms=ms))


def _unknown_stock(ctx: Ctx) -> Resp:
    page = product_page("TEST-NOSTOCK", "No Stock Element", "$45.00", "")
    return _html(page.replace('<p class="stock-status"></p>', ""))


_CF_BODY = challenge_page("Just a moment...", "Just a moment...", "Checking your browser before accessing the site.")

TEST_HANDLERS: dict[str, Callable[[Ctx], Resp]] = {
    # utilities
    "/test/product": lambda c: _test_product(c),
    "/test/reset": lambda c: _html("<html><body>reset</body></html>"),  # handled in server
    # auth
    "/test/auth/401-bare": lambda c: _html("<html><body><h1>401 Unauthorized</h1></body></html>", 401),
    "/test/auth/401": lambda c: _html("<html><body><h1>401 Unauthorized</h1></body></html>", 401, WWW_Authenticate='Basic realm="demo"'),
    "/test/auth/redirect": lambda c: Resp(302, "", {"Location": "/test/auth/login?next=/test/auth/redirect"}),
    "/test/auth/login": _login_page,
    "/test/auth/password-form": _login_page,
    # strong challenge markers
    "/test/challenge/cf-403": lambda c: _html(_CF_BODY, 403, cf_mitigated="challenge"),
    "/test/challenge/aws-202": lambda c: _html("<html><body><div id='challenge-container'></div></body></html>", 202, x_amzn_waf_action="challenge"),
    "/test/challenge/aws-405": lambda c: _html("<html><body><div id='captcha-container'></div></body></html>", 405, x_amzn_waf_action="captcha"),
    "/test/challenge/datadome-403": lambda c: _html(
        "<html><body><iframe src='/test/_frame/geo.captcha-delivery.com/captcha/' width='300' height='200'></iframe></body></html>",
        403,
        x_datadome="protected",
    ),
    "/test/_frame/geo.captcha-delivery.com/captcha/": lambda c: _html("<html><body>frame</body></html>"),
    # weak challenge on non-2xx (no retry)
    "/test/challenge/just-a-moment-503": lambda c: _html(_CF_BODY, 503),
    # challenge page that navigates away by itself (challenge_grace_s)
    "/test/challenge/self-redirect": _self_redirect,
    # 200 soft block
    "/test/challenge/soft-200": _soft_block,
    # denial
    "/test/deny/403": lambda c: _html("<html><head><title>403 Forbidden</title></head><body><h1>Forbidden</h1></body></html>", 403),
    "/test/deny/akamai-200": _denied_page,
    "/test/deny/geo-200": lambda c: _html("<html><body><h1>Sorry</h1><p>This store is not available in your country.</p></body></html>"),
    # false-positive controls (price readable)
    "/test/control/turnstile-footer": lambda c: _test_product(
        c, extra='<form class="newsletter"><input type="email"><div class="cf-turnstile" data-sitekey="1x00000000000000000000AA"></div></form>'
    ),
    "/test/control/captcha-text": lambda c: _test_product(c, extra="<p>Checkout is protected by a captcha to stop bots.</p>"),
    # rate limit priority
    "/test/ratelimit/429-verify": lambda c: _html(
        challenge_page("Too Many Requests", "Verify you are human", "Too many requests from your network."), 429, Retry_After=c.q("s", "1")
    ),
    # retry-after variants (?status=429|503, ?s=seconds)
    **{f"/test/retry-after/{v}": _make_retry_after(v) for v in ("empty", "invalid", "negative", "past-date", "over-cap", "http-date", "seconds")},
    "/test/flaky": _flaky,
    # gone
    "/test/gone/404": lambda c: _html("<html><body><h1>404 Not Found</h1></body></html>", 404),
    "/test/gone/410": lambda c: _html("<html><body><h1>410 Gone</h1></body></html>", 410),
    # empty-body 4xx/5xx (Content-Length: 0; triggers Chromium net::ERR_HTTP_RESPONSE_CODE_FAILURE)
    "/test/empty-body/429": lambda c: Resp(429, "", {"Retry-After": c.q("s", "1")}),
    "/test/empty-body/403": lambda c: Resp(403, ""),
    "/test/empty-body/404": lambda c: Resp(404, ""),
    # timeout
    "/test/slow": _slow,
    # field problems
    "/test/field/multi-price": _field(price_html='<span class="product-price">$45.00</span> <span class="product-price">$39.00</span>'),
    "/test/field/bad-grouping": _field(price="$1,23,4"),
    "/test/field/nan": _field(price="$NaN"),
    "/test/field/infinity": _field(price="$Infinity"),
    "/test/field/negative": _field(price="-$5.00"),
    "/test/field/zero": _field(price="$0.00"),
    "/test/field/currency-mismatch": _field(price="€45.00"),
    "/test/field/eu-format": _field(price="€1.234,56"),
    "/test/field/empty-price": _field(price_html='<span class="product-price"> </span>'),
    "/test/field/out-of-stock-no-price": _field(price=None, stock="Out of Stock"),
    "/test/field/unknown-stock": _unknown_stock,
    "/test/field/delayed": _delayed,
    "/test/field/sidebar-oos": _sidebar_oos,
}

# Catalogue for the test session: path -> (expected status / detail, notes).
TEST_ROUTES: dict[str, tuple[str, str]] = {
    "/test/product": ("OK", "?price=$45.00&stock=In%20Stock&sku=..; generic configurable product page"),
    "/test/reset": ("-", "clears /test/flaky counters (also DemoServer.reset())"),
    "/test/auth/401": (
        "AUTH_REQUIRED",
        "401 + WWW-Authenticate; browser-dependent: bundled headless Chromium returns a normal 401 "
        "(http_status=401), installed Chrome raises ERR_INVALID_AUTH_CREDENTIALS (http_status empty); "
        "both paths are AUTH_REQUIRED",
    ),
    "/test/auth/401-bare": ("AUTH_REQUIRED", "401 without WWW-Authenticate; http_status=401"),
    "/test/auth/redirect": ("AUTH_REQUIRED", "302 -> /test/auth/login"),
    "/test/auth/login": ("AUTH_REQUIRED", "200 login page (path contains 'login', password box)"),
    "/test/auth/password-form": ("AUTH_REQUIRED", "200, same URL, password input, no price"),
    "/test/challenge/cf-403": ("BLOCKED_CHALLENGE", "403 + cf-mitigated: challenge"),
    "/test/challenge/aws-202": ("BLOCKED_CHALLENGE", "202 + x-amzn-waf-action: challenge"),
    "/test/challenge/aws-405": ("BLOCKED_CHALLENGE", "405 + x-amzn-waf-action: captcha"),
    "/test/challenge/datadome-403": ("BLOCKED_CHALLENGE", "403 + x-datadome + captcha-delivery.com iframe (local)"),
    "/test/challenge/just-a-moment-503": ("BLOCKED_CHALLENGE", "503 + 'Just a moment...'; must NOT retry (attempts=1)"),
    "/test/challenge/self-redirect": (
        "BLOCKED_CHALLENGE (grace=0) / OK (grace>ms)",
        "?ms=3000&to=/test/product&status=200; 'Just a moment...' page served with ?status (default 200) that "
        "JS-navigates to ?to after ?ms. With status=200, ms must exceed field_timeout_s, else the field wait already "
        "sees the product page (OK). Non-2xx (e.g. status=503&ms=50) skips the field wait and goes straight to the "
        "grace period, so total time should be far below challenge_grace_s",
    ),
    "/test/challenge/soft-200": ("BLOCKED_CHALLENGE", "200 'Verify you are human', no price"),
    "/test/deny/403": ("ACCESS_DENIED", "plain 403"),
    "/test/deny/akamai-200": ("ACCESS_DENIED", "200 'Access Denied' + 'Reference #', no price"),
    "/test/deny/geo-200": ("ACCESS_DENIED", "200 regional block text, no price"),
    "/test/control/turnstile-footer": ("OK + [WARN]", "price readable + .cf-turnstile widget in footer form"),
    "/test/control/captcha-text": ("OK + [WARN]", "price readable + body mentions 'captcha'"),
    "/test/ratelimit/429-verify": ("RATE_LIMITED", "429 + 'Verify you are human' + Retry-After ?s=1"),
    "/test/retry-after/empty": ("RATE_LIMITED", "Retry-After '' -> backoff, [WARN], detail keeps raw"),
    "/test/retry-after/invalid": ("RATE_LIMITED", "Retry-After 'abc' -> backoff, [WARN]"),
    "/test/retry-after/negative": ("RATE_LIMITED", "Retry-After '-5' -> backoff, [WARN]"),
    "/test/retry-after/past-date": ("RATE_LIMITED", "HTTP date in the past -> wait 0s"),
    "/test/retry-after/over-cap": ("RATE_LIMITED", "Retry-After ?s=120 > cap -> no wait, attempts=1"),
    "/test/retry-after/http-date": ("RATE_LIMITED", "HTTP date now+?s=1"),
    "/test/retry-after/seconds": ("RATE_LIMITED", "Retry-After ?s=1; all variants accept ?status=503 -> NETWORK_ERROR"),
    "/test/flaky": ("OK", "?key=k&fail=2&status=503[&retry_after=1]; fails N times then serves product"),
    "/test/gone/404": ("NOT_FOUND", "HTTP 404"),
    "/test/gone/410": ("NOT_FOUND", "HTTP 410"),
    "/test/empty-body/429": ("RATE_LIMITED", "empty body (Content-Length: 0) HTTP 429 + Retry-After ?s=1"),
    "/test/empty-body/403": ("ACCESS_DENIED", "empty body (Content-Length: 0) HTTP 403"),
    "/test/empty-body/404": ("NOT_FOUND", "empty body (Content-Length: 0) HTTP 404"),
    "/test/slow": ("NETWORK_ERROR", "?delay=3 seconds before responding; use a short nav_timeout_s"),
    "/test/field/multi-price": ("PARSE_ERROR", "SELECTOR_AMBIGUOUS"),
    "/test/field/bad-grouping": ("PARSE_ERROR", "PRICE_UNPARSEABLE ($1,23,4)"),
    "/test/field/nan": ("PARSE_ERROR", "PRICE_NOT_FINITE"),
    "/test/field/infinity": ("PARSE_ERROR", "PRICE_NOT_FINITE"),
    "/test/field/negative": ("PARSE_ERROR", "PRICE_NEGATIVE"),
    "/test/field/zero": ("OK", "price 0.00 is valid"),
    "/test/field/currency-mismatch": ("PARSE_ERROR", "CURRENCY_MISMATCH (EUR text, USD expected)"),
    "/test/field/eu-format": ("OK", "EUR expected -> 1234.56"),
    "/test/field/empty-price": ("PARSE_ERROR", "SELECTOR_MISSING (element present, empty text)"),
    "/test/field/out-of-stock-no-price": ("OUT_OF_STOCK", "no price element, stock 'Out of Stock'"),
    "/test/field/unknown-stock": ("OK", "no stock element -> stock UNKNOWN + [WARN]"),
    "/test/field/delayed": ("OK", "?ms=1000 JS fills price later"),
    "/test/field/sidebar-oos": (
        "OK",
        "?ms=800; first .stock-status 'In Stock', sidebar .stock-status 'Out of Stock', price $45.00 filled by JS "
        "after ms -> OK, IN_STOCK, 45.00 (only the first stock element counts; the wait lasts until the price)",
    ),
}
# Invalid CSS selector (SELECTOR_INVALID) needs no route: use any page with price_selector like 'div[['.


# --------------------------------------------------------------------------- server


class _Handler(BaseHTTPRequestHandler):
    server_version = "DemoRange/1.0"
    state: _State  # injected per server class

    def do_GET(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        query = {k: v[-1] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        path = parts.path
        if path == "/test/reset":
            with self.state.lock:
                self.state.counters.clear()
        handler = DEMO_HANDLERS.get(path) or TEST_HANDLERS.get(path)
        if handler is None:
            resp = _html("<html><body><h1>404 Not Found</h1></body></html>", 404)
        else:
            try:
                resp = handler(Ctx(path, query, self.state))
            except Exception as exc:  # keep the range alive for the next request
                resp = _html(f"<html><body>handler error: {exc}</body></html>", 500)
        body = resp.body.encode("utf-8")
        try:
            self.send_response(resp.status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in resp.headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def log_message(self, format: str, *args: object) -> None:  # silence stderr
        return


class _RangeHTTPServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second socket bind a port already in use,
    # which would defeat the 8765 -> OS-port fallback. Keep it only on POSIX.
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True


class DemoServer:
    """Threaded HTTP server on 127.0.0.1. port=0 lets the OS choose."""

    def __init__(self, port: int = 0, round_no: int = 1, host: str = "127.0.0.1"):
        self.state = _State(round_no)
        handler = type("BoundHandler", (_Handler,), {"state": self.state})
        self._httpd = _RangeHTTPServer((host, port), handler)
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self._httpd.server_address[1]

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def url(self, path: str) -> str:
        return self.origin + path

    def set_round(self, round_no: int) -> None:
        self.state.round = round_no

    def reset(self) -> None:
        with self.state.lock:
            self.state.counters.clear()

    def start(self) -> "DemoServer":
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="demo-range", daemon=True)
        self._thread.start()
        return self

    def serve_forever(self) -> None:
        self._httpd.serve_forever()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread:
            self._thread.join(timeout=5)

    def __enter__(self) -> "DemoServer":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()


def start_demo_server(preferred_port: int = DEFAULT_PORT, round_no: int = 1) -> tuple[DemoServer, bool]:
    """Bind preferred_port, falling back to an OS-assigned port. Returns (server, fell_back)."""
    try:
        return DemoServer(preferred_port, round_no).start(), False
    except OSError:
        return DemoServer(0, round_no).start(), True


@contextlib.contextmanager
def demo_targets_file() -> Iterator[Path]:
    """Filesystem path of the packaged targets_demo.csv (works from an installed wheel)."""
    with resources.as_file(resources.files(PACKAGE).joinpath("targets_demo.csv")) as p:
        yield p
