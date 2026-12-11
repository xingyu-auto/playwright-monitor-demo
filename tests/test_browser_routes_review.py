"""Browser / runner regressions from the 2026-12-11 development review (2026-12-11).

Spec: §3.4 price expressions + stock wording, §4.1 field wait, §4.2 login detection and challenge grace.
New demo routes requested from the code session: /test/challenge/self-redirect?status=,
/test/field/sidebar-oos?ms=.
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import replace
from decimal import Decimal
from urllib.parse import quote

import pytest

from monitor.models import CheckStatus as S, StockState as K
from monitor.scraper import Scraper

from conftest import TEST_PARAMS, ListLog, SleepRecorder, make_target

BACKOFF2 = [0.2, 0.4]


@pytest.fixture(scope="module")
def scraper():
    s = Scraper(TEST_PARAMS, ListLog())
    s.start()
    yield s
    s.close()


def check(scraper, url, tmp_path, **params):
    scraper.log, scraper.sleep = ListLog(), SleepRecorder()
    scraper.params = replace(TEST_PARAMS, **params)
    t0 = time.monotonic()
    out = scraper.check(make_target(url), tmp_path / "shot.png")
    return out, time.monotonic() - t0, scraper.sleep.calls


def attempt_urls(log: ListLog) -> dict[int, str]:
    """attempt number -> response URL, from the scraper's 'attempt N: HTTP ... (url)' INFO lines."""
    out = {}
    for m in log.lines("INFO"):
        hit = re.search(r"attempt (\d+): HTTP \d+ in \d+ms \((.+)\)$", m)
        if hit:
            out[int(hit.group(1))] = hit.group(2)
    return out


def product(srv, price: str, stock: str) -> str:
    return srv.url(f"/test/product?price={quote(price)}&stock={quote(stock)}")


# ------------------------------------------------------------------ stock wording in the browser (P1)
@pytest.mark.parametrize(
    "stock,status,state,price",
    [
        ("Not available", S.OUT_OF_STOCK, K.OUT_OF_STOCK, "45.00"),
        ("Currently not available", S.OUT_OF_STOCK, K.OUT_OF_STOCK, "45.00"),
        ("In stock (22 available)", S.OK, K.IN_STOCK, "45.00"),
        ("Available soon", S.OK, K.UNKNOWN, "45.00"),
        ("Pre-order", S.OK, K.UNKNOWN, "45.00"),
    ],
)
def test_stock_wording_in_page(scraper, demo_server, tmp_path, stock, status, state, price):
    out, _, _ = check(scraper, product(demo_server, "$45.00", stock), tmp_path)
    assert (out.status, out.stock_state, out.price) == (status, state, Decimal(price)), out.detail


def test_only_first_stock_element_counts(scraper, demo_server, tmp_path):
    """A sidebar 'Out of Stock' (second .stock-status) must not end the field wait before the price renders."""
    out, _, _ = check(scraper, demo_server.url("/test/field/sidebar-oos?ms=600"), tmp_path)
    assert out.status is S.OK, out.detail
    assert out.stock_state is K.IN_STOCK and out.price == Decimal("45.00")


# ------------------------------------------------------------------ challenge grace period (P2)
def test_quick_self_redirect_is_caught_without_waiting_grace(scraper, demo_server, tmp_path):
    """Non-2xx challenge (no field wait) that navigates away after 50 ms: grace must not run to its end."""
    url = demo_server.url("/test/challenge/self-redirect?status=503&ms=50&to=/test/product")
    out, elapsed, _ = check(scraper, url, tmp_path, challenge_grace_s=5)
    assert out.status is S.OK, out.detail
    assert out.price == Decimal("45.00")
    assert elapsed < 2.5, f"took {elapsed:.2f}s, grace is 5s"


def _redirect_to(srv, target_path: str, ms: int = 1500) -> str:
    return srv.url(f"/test/challenge/self-redirect?ms={ms}&to={quote(target_path, safe='')}")


@pytest.mark.parametrize(
    "status,expected,sleeps",
    [("503", S.NETWORK_ERROR, BACKOFF2), ("429", S.RATE_LIMITED, [0.0, 0.0])],
)
def test_redirect_to_retryable_status_uses_retry_flow(scraper, demo_server, tmp_path, status, expected, sleeps):
    key = uuid.uuid4().hex[:8]
    ra = "&retry_after=0" if status == "429" else ""
    url = _redirect_to(demo_server, f"/test/flaky?key={key}&fail=99&status={status}{ra}")
    out, _, calls = check(scraper, url, tmp_path, challenge_grace_s=5)
    assert out.status is expected, out.detail
    assert out.attempts == 3, out.detail  # attempts before and after the redirect share the budget of 3
    assert calls == pytest.approx(sleeps)
    # spec 4.2 (41ad05a): retries request the redirected URL, not the original challenge URL
    urls = attempt_urls(scraper.log)
    assert {2, 3} <= set(urls) and 4 not in urls, urls
    assert all("/test/flaky" in urls[n] and "self-redirect" not in urls[n] for n in (2, 3)), urls


def test_redirect_to_flaky_recovers_within_budget(scraper, demo_server, tmp_path):
    key = uuid.uuid4().hex[:8]
    url = _redirect_to(demo_server, f"/test/flaky?key={key}&fail=1&status=503")
    out, _, _ = check(scraper, url, tmp_path, challenge_grace_s=5)
    assert out.status is S.OK, out.detail
    assert out.attempts == 2, out.detail  # 1: challenge -> redirect -> 503; 2: redirected URL directly -> OK
    urls = attempt_urls(scraper.log)
    assert "/test/flaky" in urls[2] and "self-redirect" not in urls[2], urls


def test_grace_used_once_per_target(scraper, demo_server, tmp_path):
    """Challenge -> (grace) -> second challenge that would also leave quickly: no second grace (spec 4.2, 41ad05a)."""
    # inner challenge leaves after 1 s: a second grace would catch that and end OK
    inner = "/test/challenge/self-redirect?status=503&ms=1000&to=/test/product"
    url = demo_server.url(f"/test/challenge/self-redirect?status=503&ms=50&to={quote(inner, safe='')}")
    out, elapsed, _ = check(scraper, url, tmp_path, challenge_grace_s=5)
    assert out.status is S.BLOCKED_CHALLENGE, out.detail
    assert "self-redirect" in (out.final_url or ""), out.final_url
    assert out.attempts == 1
    assert elapsed < 5, f"took {elapsed:.2f}s; grace (5s) must not be spent twice"


def test_challenge_without_redirect_waits_grace_once(scraper, demo_server, tmp_path):
    """A challenge that never leaves: BLOCKED after one grace period, not one per attempt."""
    url = demo_server.url("/test/challenge/self-redirect?status=503&ms=60000&to=/test/product")
    out, elapsed, _ = check(scraper, url, tmp_path, challenge_grace_s=2)
    assert out.status is S.BLOCKED_CHALLENGE and out.attempts == 1, out.detail
    assert 1.5 <= elapsed < 4, f"took {elapsed:.2f}s with grace 2s"
