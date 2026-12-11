"""Browser integration over every test-only route of spec 2.1 (real Chromium, local DemoServer).

Each case asserts status, error_detail keyword(s), screenshot yes/no, circuit trip yes/no,
attempts, http_status and the waits requested from the injected sleep (no real backoff waits).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from decimal import Decimal

import pytest

from monitor.circuit import CircuitBreaker
from monitor.demo_site import TEST_ROUTES
from monitor.models import CheckStatus as S, StockState as K
from monitor.scraper import Scraper

from conftest import TEST_PARAMS, ListLog, SleepRecorder, make_target

ANY = object()


@dataclass
class Case:
    id: str
    path: str  # route incl. query; "{key}" is replaced by a unique key
    status: S
    detail: tuple[str, ...] = ()
    shot: bool = False
    circuit: bool = False
    attempts: int = 1
    http: object = ANY
    sleeps: object = ANY  # list[float] or callable(list) -> bool
    price: object = ANY
    stock: object = ANY
    warn: tuple[str, ...] = ()  # substrings that must appear in [WARN] lines
    final_path: str | None = None
    target: dict = field(default_factory=dict)  # make_target overrides
    params: dict = field(default_factory=dict)  # RunParams overrides


TRIP = (S.RATE_LIMITED, S.AUTH_REQUIRED, S.ACCESS_DENIED, S.BLOCKED_CHALLENGE)
BACKOFF2 = [0.2, 0.4]  # backoff_base_s=0.2 -> 0.2 * 2^n

CASES: list[Case] = [
    # ---- auth
    # Spec 4.2 step 1 expects net::ERR_INVALID_AUTH_CREDENTIALS with empty http_status; bundled headless
    # Chromium 160 returns the 401 response instead (step 4 path). Status is right either way; the
    # exception path itself is unit-tested. Reported as a spec premise mismatch.
    Case("auth-401-www-auth", "/test/auth/401", S.AUTH_REQUIRED, ("401",), True, True, 1, ANY, []),
    Case("auth-401-bare", "/test/auth/401-bare", S.AUTH_REQUIRED, ("HTTP 401",), True, True, 1, 401, []),
    Case("auth-redirect", "/test/auth/redirect", S.AUTH_REQUIRED, ("redirected to login page",), True, True, 1, 200, [], final_path="/test/auth/login"),
    Case("auth-login-page", "/test/auth/login", S.AUTH_REQUIRED, ("password",), True, True, 1, 200, []),
    Case("auth-password-form", "/test/auth/password-form", S.AUTH_REQUIRED, ("password",), True, True, 1, 200, []),
    # ---- strong challenge markers
    Case("challenge-cf-403", "/test/challenge/cf-403", S.BLOCKED_CHALLENGE, ("cf-mitigated=challenge",), True, True, 1, 403, []),
    Case("challenge-aws-202", "/test/challenge/aws-202", S.BLOCKED_CHALLENGE, ("x-amzn-waf-action=challenge",), True, True, 1, 202, []),
    Case("challenge-aws-405", "/test/challenge/aws-405", S.BLOCKED_CHALLENGE, ("x-amzn-waf-action=captcha",), True, True, 1, 405, []),
    Case("challenge-datadome-403", "/test/challenge/datadome-403", S.BLOCKED_CHALLENGE, ("datadome=captcha",), True, True, 1, 403, []),
    # ---- weak challenge on 503: no retry
    Case("challenge-just-a-moment-503", "/test/challenge/just-a-moment-503", S.BLOCKED_CHALLENGE, ("HTTP 503", "just-a-moment"), True, True, 1, 503, []),
    Case("challenge-soft-200", "/test/challenge/soft-200", S.BLOCKED_CHALLENGE, ("soft block", "verify-human"), True, True, 1, 200, []),
    # ---- challenge page that leaves by itself
    Case("self-redirect-grace0", "/test/challenge/self-redirect?ms=3000&to=/test/product", S.BLOCKED_CHALLENGE, ("just-a-moment",), True, True, 1, 200, []),
    Case("self-redirect-within-grace", "/test/challenge/self-redirect?ms=1500&to=/test/product", S.OK, (), False, False, 1, 200, [], Decimal("45.00"), K.IN_STOCK, ("navigated by itself",), "/test/product", params={"challenge_grace_s": 5}),
    Case("self-redirect-during-field-wait", "/test/challenge/self-redirect?ms=300&to=/test/product", S.OK, (), False, False, 1, ANY, [], Decimal("45.00"), K.IN_STOCK, final_path="/test/product"),
    # ---- denial
    Case("deny-403", "/test/deny/403", S.ACCESS_DENIED, ("HTTP 403",), True, True, 1, 403, []),
    Case("deny-akamai-200", "/test/deny/akamai-200", S.ACCESS_DENIED, ("akamai-denied",), True, True, 1, 200, []),
    Case("deny-geo-200", "/test/deny/geo-200", S.ACCESS_DENIED, ("geo-blocked",), True, True, 1, 200, []),
    # ---- false-positive controls: OK + [WARN]
    Case("control-turnstile-footer", "/test/control/turnstile-footer", S.OK, (), False, False, 1, 200, [], Decimal("45.00"), K.IN_STOCK, ("turnstile-widget",)),
    Case("control-captcha-text", "/test/control/captcha-text", S.OK, (), False, False, 1, 200, [], Decimal("45.00"), K.IN_STOCK, ("captcha-keyword",)),
    # ---- rate limit priority: 429 + challenge text stays in the 429 flow
    Case("ratelimit-429-verify", "/test/ratelimit/429-verify?s=1", S.RATE_LIMITED, ("HTTP 429", "after 3 attempts", "retry-after=1s", "verify-human"), False, True, 3, 429, [1.0, 1.0]),
    # ---- Retry-After variants, 429
    Case("ra429-empty", "/test/retry-after/empty?status=429", S.RATE_LIMITED, ('retry-after invalid: ""', "after 3 attempts"), False, True, 3, 429, BACKOFF2, warn=("retry-after invalid",)),
    Case("ra429-invalid", "/test/retry-after/invalid?status=429", S.RATE_LIMITED, ('retry-after invalid: "abc"',), False, True, 3, 429, BACKOFF2, warn=("retry-after invalid",)),
    Case("ra429-negative", "/test/retry-after/negative?status=429", S.RATE_LIMITED, ('retry-after invalid: "-5"',), False, True, 3, 429, BACKOFF2, warn=("retry-after invalid",)),
    Case("ra429-past-date", "/test/retry-after/past-date?status=429", S.RATE_LIMITED, ("after 3 attempts", "retry-after="), False, True, 3, 429, [0.0, 0.0]),
    Case("ra429-over-cap", "/test/retry-after/over-cap?status=429&s=120", S.RATE_LIMITED, ("retry-after 120s exceeds cap 2s",), False, True, 1, 429, []),
    Case("ra429-http-date", "/test/retry-after/http-date?status=429&s=1", S.RATE_LIMITED, ("after 3 attempts", "retry-after="), False, True, 3, 429, lambda w: len(w) == 2 and all(0 <= x <= 2 for x in w)),
    Case("ra429-seconds", "/test/retry-after/seconds?status=429&s=1", S.RATE_LIMITED, ("after 3 attempts", "retry-after=1s"), False, True, 3, 429, [1.0, 1.0]),
    # ---- Retry-After variants, 503 -> NETWORK_ERROR, single target does not trip the circuit
    Case("ra503-empty", "/test/retry-after/empty?status=503", S.NETWORK_ERROR, ('retry-after invalid: ""', "after 3 attempts"), False, False, 3, 503, BACKOFF2, warn=("retry-after invalid",)),
    Case("ra503-invalid", "/test/retry-after/invalid?status=503", S.NETWORK_ERROR, ('retry-after invalid: "abc"',), False, False, 3, 503, BACKOFF2, warn=("retry-after invalid",)),
    Case("ra503-negative", "/test/retry-after/negative?status=503", S.NETWORK_ERROR, ('retry-after invalid: "-5"',), False, False, 3, 503, BACKOFF2, warn=("retry-after invalid",)),
    Case("ra503-past-date", "/test/retry-after/past-date?status=503", S.NETWORK_ERROR, ("after 3 attempts",), False, False, 3, 503, [0.0, 0.0]),
    Case("ra503-over-cap", "/test/retry-after/over-cap?status=503&s=120", S.NETWORK_ERROR, ("retry-after 120s exceeds cap 2s",), False, False, 1, 503, []),
    Case("ra503-http-date", "/test/retry-after/http-date?status=503&s=1", S.NETWORK_ERROR, ("after 3 attempts",), False, False, 3, 503, lambda w: len(w) == 2 and all(0 <= x <= 2 for x in w)),
    Case("ra503-seconds", "/test/retry-after/seconds?status=503&s=1", S.NETWORK_ERROR, ("after 3 attempts", "retry-after=1s"), False, False, 3, 503, [1.0, 1.0]),
    # ---- flaky: recovers within the retry budget
    Case("flaky-503-recovers", "/test/flaky?key={key}&fail=2&status=503", S.OK, (), False, False, 3, 200, BACKOFF2, Decimal("45.00")),
    Case("flaky-429-retry-after", "/test/flaky?key={key}&fail=1&status=429&retry_after=1", S.OK, (), False, False, 2, 200, [1.0], Decimal("45.00")),
    # ---- spec 3.3: unlisted non-2xx -> NETWORK_ERROR, no retry
    Case("unexpected-400", "/test/flaky?key={key}&fail=9&status=400", S.NETWORK_ERROR, ("HTTP 400 unexpected status",), False, False, 1, 400, []),
    Case("unexpected-405-no-waf", "/test/flaky?key={key}&fail=9&status=405", S.NETWORK_ERROR, ("HTTP 405 unexpected status",), False, False, 1, 405, []),
    # ---- gone
    Case("gone-404", "/test/gone/404", S.NOT_FOUND, ("HTTP 404",), False, False, 1, 404, []),
    Case("gone-410", "/test/gone/410", S.NOT_FOUND, ("HTTP 410",), False, False, 1, 410, []),
    # ---- empty-body 4xx (Content-Length: 0 -> Chromium ERR_HTTP_RESPONSE_CODE_FAILURE recovery)
    Case("empty-body-429", "/test/empty-body/429", S.RATE_LIMITED, ("HTTP 429", "after 3 attempts", "retry-after=1s"), False, True, 3, 429, [1.0, 1.0]),
    Case("empty-body-403", "/test/empty-body/403", S.ACCESS_DENIED, ("HTTP 403",), True, True, 1, 403, []),
    Case("empty-body-404", "/test/empty-body/404", S.NOT_FOUND, ("HTTP 404",), False, False, 1, 404, []),
    # ---- navigation timeout -> retried -> NETWORK_ERROR
    Case("slow-timeout", "/test/slow?delay=2", S.NETWORK_ERROR, ("navigation failed after 3 attempts",), False, False, 3, None, BACKOFF2, params={"nav_timeout_s": 0.5}),
    # ---- fields
    Case("field-multi-price", "/test/field/multi-price", S.PARSE_ERROR, ("SELECTOR_AMBIGUOUS",), True, False, 1, 200, []),
    Case("field-bad-grouping", "/test/field/bad-grouping", S.PARSE_ERROR, ("PRICE_UNPARSEABLE",), True, False, 1, 200, []),
    Case("field-nan", "/test/field/nan", S.PARSE_ERROR, ("PRICE_NOT_FINITE",), True, False, 1, 200, []),
    Case("field-infinity", "/test/field/infinity", S.PARSE_ERROR, ("PRICE_NOT_FINITE",), True, False, 1, 200, []),
    Case("field-negative", "/test/field/negative", S.PARSE_ERROR, ("PRICE_NEGATIVE",), True, False, 1, 200, []),
    Case("field-zero", "/test/field/zero", S.OK, (), False, False, 1, 200, [], Decimal("0.00"), K.IN_STOCK),
    Case("field-currency-mismatch", "/test/field/currency-mismatch", S.PARSE_ERROR, ("CURRENCY_MISMATCH",), True, False, 1, 200, []),
    Case("field-eu-format", "/test/field/eu-format", S.OK, (), False, False, 1, 200, [], Decimal("1234.56"), K.IN_STOCK, target={"currency": "EUR"}),
    Case("field-empty-price", "/test/field/empty-price", S.PARSE_ERROR, ("SELECTOR_MISSING",), True, False, 1, 200, []),
    Case("field-oos-no-price", "/test/field/out-of-stock-no-price", S.OUT_OF_STOCK, (), False, False, 1, 200, [], None, K.OUT_OF_STOCK),
    Case("field-unknown-stock", "/test/field/unknown-stock", S.OK, (), False, False, 1, 200, [], Decimal("45.00"), K.UNKNOWN, ("matched nothing",)),
    Case("field-delayed", "/test/field/delayed?ms=500", S.OK, (), False, False, 1, 200, [], Decimal("45.00"), K.IN_STOCK),
    Case("field-invalid-selector", "/test/product", S.PARSE_ERROR, ("SELECTOR_INVALID",), True, False, 1, 200, [], target={"price_selector": "div[["}),
    Case("field-no-stock-selector", "/test/product", S.OK, (), False, False, 1, 200, [], Decimal("45.00"), K.UNKNOWN, target={"stock_selector": None}),
    # ---- utility page
    Case("product", "/test/product?price=%24120.00&stock=In%20Stock&sku=X", S.OK, (), False, False, 1, 200, [], Decimal("120.00"), K.IN_STOCK),
]

# Every catalogued test route must be exercised (only /test/reset is a pure utility).
COVERED_ROUTES = {c.path.split("?")[0] for c in CASES}
UTILITY_ROUTES = {"/test/reset"}
# covered in test_browser_routes_review.py (review 2026-12-11)
COVERED_ELSEWHERE = {"/test/field/sidebar-oos"}


def test_every_test_route_is_covered():
    missing = set(TEST_ROUTES) - COVERED_ROUTES - UTILITY_ROUTES - COVERED_ELSEWHERE
    assert not missing, f"routes without an integration case: {sorted(missing)}"


@pytest.fixture(scope="module")
def scraper():
    s = Scraper(TEST_PARAMS, ListLog())
    s.start()
    yield s
    s.close()


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_route(case: Case, scraper: Scraper, demo_server, tmp_path):
    log, sleeper = ListLog(), SleepRecorder()
    scraper.log, scraper.sleep = log, sleeper
    scraper.params = replace(TEST_PARAMS, **case.params)
    path = case.path.replace("{key}", uuid.uuid4().hex[:8])
    target = make_target(demo_server.url(path), **case.target)
    shot = tmp_path / "screenshots" / "001_T-1.png"

    out = scraper.check(target, shot)
    ctx = f"{case.id}: status={out.status} detail={out.detail!r} attempts={out.attempts} http={out.http_status} sleeps={sleeper.calls}"

    assert out.status is case.status, ctx
    for kw in case.detail:
        assert kw in (out.detail or ""), ctx
    assert out.attempts == case.attempts, ctx
    if case.http is not ANY:
        assert out.http_status == case.http, ctx
    if case.sleeps is not ANY:
        if callable(case.sleeps):
            assert case.sleeps(sleeper.calls), ctx
        else:
            assert sleeper.calls == pytest.approx(case.sleeps), ctx
    # screenshot only for the statuses marked in spec 3.3
    if case.shot:
        assert out.screenshot_file == shot and shot.is_file() and shot.stat().st_size > 0, ctx
    else:
        assert out.screenshot_file is None and not shot.exists(), ctx
    # circuit: feed the outcome to a fresh breaker as the runner does
    tripped = CircuitBreaker().record(target.site_group, target.sku_id, out.status, out.detail)
    assert (tripped is not None) is case.circuit, ctx
    assert (out.status in TRIP) is case.circuit, ctx
    if case.price is not ANY:
        assert out.price == case.price, ctx
    if case.stock is not ANY:
        assert out.stock_state is case.stock, ctx
    warns = " | ".join([*log.lines("WARN"), *out.warnings])
    for kw in case.warn:
        assert kw in warns, f"{ctx} warns={warns!r}"
    if case.final_path:
        assert (out.final_url or "").split("?")[0].endswith(case.final_path), ctx


# Regression for the retry no-op fixed in 9a5a6e6 (attempts 2-3 used to abort in ~1ms with net::ERR_ABORTED).
def test_navigation_timeout_retries_really_navigate(scraper: Scraper, demo_server, tmp_path):
    log = ListLog()
    scraper.log, scraper.sleep = log, SleepRecorder()
    scraper.params = replace(TEST_PARAMS, nav_timeout_s=0.5)
    out = scraper.check(make_target(demo_server.url("/test/slow?delay=2")), tmp_path / "x.png")
    attempts = [m for m in log.lines("INFO") if "navigation failed in" in m]
    assert out.attempts == 3 and len(attempts) == 3
    for line in attempts:  # every attempt must spend its navigation budget on the server, not abort at once
        assert "Timeout" in line, attempts


def test_reset_route_clears_flaky_counters(scraper: Scraper, demo_server, tmp_path):
    scraper.log, scraper.sleep, scraper.params = ListLog(), SleepRecorder(), TEST_PARAMS
    key = uuid.uuid4().hex[:8]
    t = make_target(demo_server.url(f"/test/flaky?key={key}&fail=1&status=400"))
    assert scraper.check(t, tmp_path / "a.png").status is S.NETWORK_ERROR
    assert scraper.check(t, tmp_path / "b.png").status is S.OK  # counter past fail
    scraper.check(make_target(demo_server.url("/test/reset"), price_selector="h1"), tmp_path / "c.png")
    assert scraper.check(t, tmp_path / "d.png").status is S.NETWORK_ERROR  # counter cleared
