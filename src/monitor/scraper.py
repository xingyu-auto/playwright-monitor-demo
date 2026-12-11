"""Playwright collection (spec 4.1): navigation, field wait and screenshot timed separately.

One browser per run, one new BrowserContext per target. Sleep, monotonic clock and
wall clock are injectable so retry behaviour can be tested without real waiting.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from playwright.sync_api import Browser, Error as PlaywrightError, Page, Playwright, sync_playwright

from . import signatures as sig
from .classifier import (
    FieldRead,
    ResponseAction,
    ResponseVerdict,
    classify_navigation_error,
    classify_page,
    classify_response,
    is_login_redirect,
)
from .models import SCREENSHOT_STATUSES, CheckStatus, RunParams, StockState, TargetConfig
from .retry import RetryAction, plan_retry
from .runlog import RunLog

BODY_TEXT_LIMIT = 20_000
# Optional: use an installed browser ("chrome", "msedge") instead of the bundled Chromium.
BROWSER_CHANNEL_ENV = "MONITOR_BROWSER_CHANNEL"

# Field wait (spec 4.1): the price element has text, or the FIRST stock element reads as
# out of stock. oosPattern is signatures.OUT_OF_STOCK_PATTERN, the same regex that
# classifier.stock_from_text uses, so the wait and the final classification agree.
_FIELD_READY_JS = """
({priceSel, stockSel, oosPattern}) => {
  for (const el of document.querySelectorAll(priceSel)) {
    if ((el.textContent || '').trim()) return true;
  }
  if (stockSel) {
    const el = document.querySelector(stockSel);
    if (el) {
      const t = (el.innerText || el.textContent || '').toLowerCase().replace(/\\s+/g, ' ').trim();
      if (new RegExp(oosPattern).test(t)) return true;
    }
  }
  return false;
}
"""
# Poll interval while waiting out a challenge page (spec 4.2 grace period).
GRACE_POLL_MS = 100
_SELECTOR_CHECK_JS = """
(sel) => { try { document.querySelectorAll(sel); return ''; } catch (e) { return String(e.message || e); } }
"""
_READ_FIELDS_JS = """
({priceSel, stockSel, widgetSels}) => {
  const prices = Array.from(document.querySelectorAll(priceSel));
  const stocks = stockSel ? Array.from(document.querySelectorAll(stockSel)) : [];
  const norm = (el) => (el.innerText || el.textContent || '').trim();
  return {
    priceCount: prices.length,
    priceText: prices.length === 1 ? norm(prices[0]) : null,
    stockCount: stocks.length,
    stockText: stocks.length ? norm(stocks[0]) : null,
    hasPassword: !!document.querySelector('input[type=password]'),
    iframes: Array.from(document.querySelectorAll('iframe')).map(f => f.src || ''),
    widgets: widgetSels.filter(([name, s]) => !!document.querySelector(s)).map(([name, s]) => name),
    title: document.title || '',
    body: (document.body ? (document.body.innerText || '') : '').slice(0, %d),
  };
}
""" % BODY_TEXT_LIMIT


@dataclass
class ScrapeOutcome:
    status: CheckStatus
    detail: str = ""
    http_status: int | None = None
    attempts: int = 0
    final_url: str | None = None
    price: Decimal | None = None
    currency: str | None = None
    stock_state: StockState | None = None
    screenshot_file: Path | None = None
    elapsed_ms: int = 0
    warnings: list[str] = field(default_factory=list)


@dataclass
class _PageSnapshot:
    title: str = ""
    body: str = ""
    iframes: list[str] = field(default_factory=list)
    widgets: list[str] = field(default_factory=list)
    price: FieldRead = field(default_factory=FieldRead)
    stock_text: str | None = None
    stock_count: int = 0
    has_password: bool = False


class Scraper:
    def __init__(
        self,
        params: RunParams,
        log: RunLog,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
        headless: bool = True,
    ):
        self.params = params
        self.log = log
        self.sleep = sleep
        self.monotonic = monotonic
        self.now = now
        self.headless = headless
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._last_visit: dict[str, float] = {}
        self._main_responses: list[Any] = []

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._pw = sync_playwright().start()
        channel = os.environ.get(BROWSER_CHANNEL_ENV, "").strip() or None
        self._browser = self._pw.chromium.launch(headless=self.headless, channel=channel)
        self.log.info(f"browser: chromium channel={channel or 'bundled'} version={self._browser.version}")

    def close(self) -> None:
        try:
            if self._browser is not None:
                self._browser.close()
        finally:
            self._browser = None
            if self._pw is not None:
                self._pw.stop()
            self._pw = None

    def __enter__(self) -> "Scraper":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ main entry
    def check(self, target: TargetConfig, screenshot_path: Path) -> ScrapeOutcome:
        assert self._browser is not None, "Scraper.start() not called"
        t_start = self.monotonic()
        self._polite_wait(target.site_group)
        context = self._browser.new_context()
        try:
            page = context.new_page()
            self._main_responses = []
            page.on("response", lambda r: self._track_main_response(page, r))
            outcome = self._check_with_retries(target, page, context)
            if outcome.status in SCREENSHOT_STATUSES:
                outcome.screenshot_file = self._screenshot(page, screenshot_path, target.sku_id)
        finally:
            try:
                context.close()
            except PlaywrightError:
                pass
            self._last_visit[target.site_group] = self.monotonic()
        outcome.elapsed_ms = int((self.monotonic() - t_start) * 1000)
        return outcome

    # ------------------------------------------------------------------ internals
    def _polite_wait(self, site_group: str) -> None:
        last = self._last_visit.get(site_group)
        if last is None or self.params.min_interval_s <= 0:
            return
        remaining = self.params.min_interval_s - (self.monotonic() - last)
        if remaining > 0:
            self.log.info(f"polite wait {remaining:.2f}s for {site_group}")
            self.sleep(remaining)

    def _track_main_response(self, page: Page, response: Any) -> None:
        try:
            if response.request.is_navigation_request() and response.frame == page.main_frame:
                self._main_responses.append(response)
        except PlaywrightError:
            pass

    def _check_with_retries(self, target: TargetConfig, page: Page, context: Any) -> ScrapeOutcome:
        p = self.params
        attempt = 0
        waited: list[float] = []
        retry_after_notes: list[str] = []
        warnings: list[str] = []
        pending: Any = None  # response of a challenge page that navigated by itself
        grace_used = False
        # URL that retries request: the target, or the page a challenge redirected to
        # (a 5xx/429 there is retried on that page, not by re-entering the challenge).
        nav_url = target.url
        while True:
            recovered_response = False
            if pending is not None:
                # Re-run steps 2-6 on the page the challenge navigated to; same attempt number.
                response, pending, nav_error = pending, None, None
                nav_ms = 0
            else:
                attempt += 1
                if attempt > 1:
                    # A timed-out navigation may still be pending on this page; a second goto to the
                    # same URL would then abort at once (net::ERR_ABORTED) without reaching the server.
                    # Reset to about:blank so every retry is a real, fresh navigation (spec 4.2 step 1).
                    self._reset_page(page, target.sku_id)
                nav_t0 = self.monotonic()
                seen = len(self._main_responses)
                try:
                    response = page.goto(nav_url, wait_until="domcontentloaded", timeout=p.nav_timeout_s * 1000)
                    nav_error = None if response is not None else "no response for main document"
                except PlaywrightError as exc:
                    err_text = _short_error(exc)
                    # Chromium refuses to render an empty-body 4xx/5xx main document and goto() raises
                    # ERR_HTTP_RESPONSE_CODE_FAILURE; the response itself was still received, so classify
                    # it by status code and headers like any other response (spec 4.2).
                    if "ERR_HTTP_RESPONSE_CODE_FAILURE" in err_text and len(self._main_responses) > seen:
                        response, nav_error = self._main_responses[-1], None
                        recovered_response = True
                        self.log.info(
                            f"{target.sku_id} attempt {attempt}: recovered HTTP {response.status} "
                            f"from {err_text} ({response.url})"
                        )
                    else:
                        response, nav_error = None, err_text
                nav_ms = int((self.monotonic() - nav_t0) * 1000)

            if nav_error is not None:
                self.log.info(f"{target.sku_id} attempt {attempt}: navigation failed in {nav_ms}ms: {nav_error}")
                decisive = classify_navigation_error(nav_error)
                if decisive is not None:
                    return ScrapeOutcome(
                        decisive[0], f"{decisive[1]}; {nav_error}", None, attempt, page.url or None, warnings=warnings
                    )
                plan = plan_retry(attempt, p.max_attempts, p.backoff_base_s, p.retry_after_cap_s, None, self.now())
                if plan.action is RetryAction.RETRY:
                    self.log.warn(f"{target.sku_id} navigation error, retry in {plan.wait_s:.2f}s ({nav_error})")
                    waited.append(plan.wait_s)
                    self.sleep(plan.wait_s)
                    continue
                return ScrapeOutcome(
                    CheckStatus.NETWORK_ERROR,
                    f"navigation failed after {attempt} attempts: {nav_error}",
                    None,
                    attempt,
                    page.url or None,
                    warnings=warnings,
                )

            assert response is not None
            status_code = response.status
            final_url = page.url
            if recovered_response or final_url in ("", "about:blank") or final_url.startswith("chrome-error://"):
                final_url = response.url
            self.log.info(f"{target.sku_id} attempt {attempt}: HTTP {status_code} in {nav_ms}ms ({response.url})")
            verdict, snap = self._evaluate_response(response, page, context)

            if verdict.action in (ResponseAction.RETRY_SERVER, ResponseAction.RATE_LIMIT):
                is_429 = verdict.action is ResponseAction.RATE_LIMIT
                headers = _safe_headers(response)
                plan = plan_retry(
                    attempt, p.max_attempts, p.backoff_base_s, p.retry_after_cap_s, headers.get("retry-after"), self.now()
                )
                if plan.warning:
                    self.log.warn(f"{target.sku_id} {plan.warning}; using exponential backoff")
                    if plan.warning not in retry_after_notes:
                        retry_after_notes.append(plan.warning)
                elif plan.retry_after is not None and plan.retry_after.raw is not None:
                    note = plan.retry_after.describe()
                    if note not in retry_after_notes:
                        retry_after_notes.append(note)
                if plan.action is RetryAction.RETRY:
                    self.log.warn(f"{target.sku_id} HTTP {status_code}, retry {attempt} in {plan.wait_s:.2f}s")
                    waited.append(plan.wait_s)
                    self.sleep(plan.wait_s)
                    continue
                parts = [f"HTTP {status_code}"]
                if plan.action is RetryAction.GIVE_UP_CAP:
                    parts.append(plan.detail + f" (attempt {attempt})")
                else:
                    parts.append(plan.detail)
                parts.extend(retry_after_notes)
                if waited:
                    parts.append(f"waited {', '.join(f'{w:g}s' for w in waited)} over {len(waited)} retries")
                if verdict.detail and verdict.detail != parts[0]:
                    parts.append(verdict.detail)
                return ScrapeOutcome(
                    CheckStatus.RATE_LIMITED if is_429 else CheckStatus.NETWORK_ERROR,
                    "; ".join(parts),
                    status_code,
                    attempt,
                    final_url,
                    warnings=warnings,
                )

            if verdict.action is ResponseAction.FINAL:
                outcome = ScrapeOutcome(verdict.status, verdict.detail, status_code, attempt, final_url, warnings=warnings)
            else:
                outcome = self._classify_2xx(target, page, status_code, attempt, snap, warnings)

            if outcome.status is CheckStatus.BLOCKED_CHALLENGE and p.challenge_grace_s > 0 and not grace_used:
                grace_used = True
                redirected = self._wait_challenge_grace(target, page)
                if redirected is not None:
                    # 5xx / 429 after the redirect go through the normal retry rules above,
                    # still capped at max_attempts in total.
                    pending = redirected
                    nav_url = redirected.url
                    continue
            return outcome

    def _reset_page(self, page: Page, sku_id: str) -> None:
        try:
            page.goto("about:blank", wait_until="commit", timeout=self.params.nav_timeout_s * 1000)
        except PlaywrightError as exc:
            self.log.warn(f"{sku_id} reset to about:blank before retry failed: {_short_error(exc)}")

    def _evaluate_response(self, response: Any, page: Page, context: Any) -> tuple[ResponseVerdict, _PageSnapshot]:
        headers = _safe_headers(response)
        try:
            cookies = [c.get("name", "") for c in context.cookies()]
        except PlaywrightError:
            cookies = []
        snap = self._read_page(page, None, None)
        verdict = classify_response(
            response.status, headers, cookies, snap.title, snap.body, snap.iframes, snap.widgets
        )
        return verdict, snap

    def _classify_2xx(
        self,
        target: TargetConfig,
        page: Page,
        status_code: int,
        attempt: int,
        snap: _PageSnapshot,
        warnings: list[str],
    ) -> ScrapeOutcome:
        final_url = page.url
        if is_login_redirect(target.url, final_url):
            return ScrapeOutcome(
                CheckStatus.AUTH_REQUIRED, f"redirected to login page {final_url}", status_code, attempt, final_url
            )
        invalid = self._selector_error(page, target.price_selector)
        if invalid:
            return ScrapeOutcome(
                CheckStatus.PARSE_ERROR, f"SELECTOR_INVALID: price_selector: {invalid}", status_code, attempt, final_url
            )
        stock_sel = target.stock_selector
        if stock_sel:
            stock_invalid = self._selector_error(page, stock_sel)
            if stock_invalid:
                return ScrapeOutcome(
                    CheckStatus.PARSE_ERROR,
                    f"SELECTOR_INVALID: stock_selector: {stock_invalid}",
                    status_code,
                    attempt,
                    final_url,
                )

        field_t0 = self.monotonic()
        ready = True
        try:
            page.wait_for_function(
                _FIELD_READY_JS,
                arg=self._field_args(target),
                timeout=self.params.field_timeout_s * 1000,
                polling=100,
            )
        except PlaywrightError as exc:
            ready = False
            self.log.info(f"{target.sku_id} field wait ended without data: {_short_error(exc)}")
        field_ms = int((self.monotonic() - field_t0) * 1000)
        self.log.info(f"{target.sku_id} field wait {'ready' if ready else 'timeout'} in {field_ms}ms")

        snap = self._read_page(page, target.price_selector, stock_sel)
        verdict = classify_page(
            target.url,
            page.url,
            target.expected_currency,
            snap.price,
            snap.stock_text,
            snap.has_password,
            snap.title,
            snap.body,
            snap.iframes,
            snap.widgets,
        )
        warnings.extend(verdict.warnings)
        if verdict.status is CheckStatus.OK:
            if stock_sel and snap.stock_count == 0:
                warnings.append(f"stock selector {stock_sel!r} matched nothing; stock recorded as UNKNOWN")
            elif snap.stock_count > 1:
                warnings.append(f"stock selector matched {snap.stock_count} elements; used the first")
        return ScrapeOutcome(
            verdict.status,
            verdict.detail,
            status_code,
            attempt,
            page.url,
            verdict.price,
            verdict.currency,
            verdict.stock_state,
            warnings=warnings,
        )

    def _fields_ready(self, page: Page, target: TargetConfig) -> bool:
        try:
            return bool(page.evaluate(_FIELD_READY_JS, self._field_args(target)))
        except PlaywrightError:
            return False

    @staticmethod
    def _field_args(target: TargetConfig) -> dict[str, Any]:
        return {
            "priceSel": target.price_selector,
            "stockSel": target.stock_selector,
            "oosPattern": sig.OUT_OF_STOCK_PATTERN,
        }

    def _wait_challenge_grace(self, target: TargetConfig, page: Page) -> Any | None:
        """Passively wait for a challenge page to clear by itself (no interaction, spec 4.2).

        Polls for a URL change or target fields becoming ready, so a navigation that already
        happened while the page was being read is not missed. Returns the main-document
        response to re-evaluate, or None when nothing changed within challenge_grace_s.
        """
        grace = self.params.challenge_grace_s
        start_url = page.url
        seen = len(self._main_responses)
        self.log.info(f"{target.sku_id} challenge detected, polling up to {grace:g}s for it to clear")
        deadline = time.monotonic() + grace
        while True:
            navigated = page.url != start_url or len(self._main_responses) > seen
            if navigated:
                remaining_ms = max(1.0, (deadline - time.monotonic()) * 1000)
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=remaining_ms)
                except PlaywrightError as exc:
                    self.log.info(f"{target.sku_id} redirected page did not finish loading: {_short_error(exc)}")
                if len(self._main_responses) > seen:
                    self.log.warn(f"{target.sku_id} challenge page navigated by itself to {page.url}; re-evaluating")
                    return self._main_responses[-1]
            elif self._fields_ready(page, target) and self._main_responses:
                self.log.warn(f"{target.sku_id} target fields appeared on the challenge page; re-evaluating")
                return self._main_responses[-1]
            if time.monotonic() >= deadline:
                self.log.info(f"{target.sku_id} challenge did not clear within {grace:g}s")
                return None
            try:
                page.wait_for_timeout(GRACE_POLL_MS)
            except PlaywrightError:
                return None

    def _selector_error(self, page: Page, selector: str) -> str:
        try:
            return page.evaluate(_SELECTOR_CHECK_JS, selector) or ""
        except PlaywrightError as exc:
            return _short_error(exc)

    def _read_page(self, page: Page, price_sel: str | None, stock_sel: str | None) -> _PageSnapshot:
        widget_sels = [[w.name, w.dom_selector] for w in sig.WIDGETS]
        try:
            data = page.evaluate(
                _READ_FIELDS_JS,
                {"priceSel": price_sel or ":not(*)", "stockSel": stock_sel, "widgetSels": widget_sels},
            )
        except PlaywrightError as exc:
            self.log.info(f"page read failed: {_short_error(exc)}")
            return _PageSnapshot()
        price = FieldRead(count=data["priceCount"], text=data["priceText"]) if price_sel else FieldRead()
        return _PageSnapshot(
            title=data["title"],
            body=data["body"],
            iframes=data["iframes"],
            widgets=data["widgets"],
            price=price,
            stock_text=data["stockText"],
            stock_count=data["stockCount"],
            has_password=data["hasPassword"],
        )

    def _screenshot(self, page: Page, path: Path, sku_id: str) -> Path | None:
        t0 = self.monotonic()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(path), full_page=True, timeout=self.params.screenshot_timeout_s * 1000)
        except (PlaywrightError, OSError) as exc:
            self.log.warn(f"{sku_id} screenshot failed: {_short_error(exc)}")
            return None
        self.log.info(f"{sku_id} screenshot {path.name} in {int((self.monotonic() - t0) * 1000)}ms")
        return path


def _safe_headers(response: Any) -> dict[str, str]:
    try:
        return {k.lower(): v for k, v in response.all_headers().items()}
    except PlaywrightError:
        return {k.lower(): v for k, v in (response.headers or {}).items()}


def _short_error(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()
    return text[0][:300] if text else exc.__class__.__name__
