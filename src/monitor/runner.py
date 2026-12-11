"""One monitoring run: collect -> export -> commit baseline -> summary.json (spec 3.6).

The caller must already hold the mode's RunLock.
"""

from __future__ import annotations

import os
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable

from .circuit import CircuitBreaker
from .diff import (
    BaselineError,
    compute_change,
    load_baseline,
    load_baseline_meta,
    save_baseline,
    update_baseline,
)
from .exporter import count_alerts, safe_screenshot_name, write_report_xlsx, write_results_csv, write_summary_json
from .models import (
    BASELINE_STATUSES,
    ChangeType,
    CheckStatus,
    MonitorResult,
    RunParams,
    RunSummary,
    TargetConfig,
)
from .runlog import RunLog, now_iso
from .scraper import ScrapeOutcome, Scraper

EXIT_OK = 0
EXIT_CONFIG = 1
EXIT_LOCKED = 2
EXIT_FATAL = 3

SUMMARY_NAME = "summary.json"
SUMMARY_TMP_NAME = "summary.json.tmp"


def baseline_path_for(state_dir: str | Path, mode: str) -> Path:
    return Path(state_dir) / f"baseline_{mode}.json"


def _fmt(value: object) -> str:
    return "-" if value is None else str(value)


def execute_run(
    targets: list[TargetConfig],
    mode: str,
    params: RunParams,
    out_root: str | Path,
    state_dir: str | Path,
    scraper_factory: Callable[[RunParams, RunLog], Scraper] | None = None,
    label: str = "",
) -> RunSummary:
    run_id = uuid.uuid4().hex
    started_dt = datetime.now().astimezone()
    started_at = started_dt.isoformat(timespec="seconds")
    t0 = time.monotonic()
    run_dir = Path(out_root) / f"{started_dt:%Y%m%d_%H%M%S}_{mode}_{run_id[:6]}"
    baseline_path = baseline_path_for(state_dir, mode)
    status_counts = {s.value: 0 for s in CheckStatus}
    change_counts = {c.value: 0 for c in ChangeType}

    def make_summary(exit_code: int, committed: bool, results: list[MonitorResult], circuits: list, alerts: int, error: str | None = None) -> RunSummary:
        return RunSummary(
            run_id=run_id,
            mode=mode,
            started_at=started_at,
            finished_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            duration_s=round(time.monotonic() - t0, 2),
            total=len(results),
            status_counts=status_counts,
            change_counts=change_counts,
            circuit_open_sites=[c.site_group for c in circuits],
            alerts_count=alerts,
            baseline_path=str(baseline_path),
            baseline_committed=committed,
            exit_code=exit_code,
            run_dir=str(run_dir),
            error=error,
        )

    try:
        run_dir.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        print(f"[ERROR] cannot create run directory {run_dir}: {exc}", flush=True)
        return make_summary(EXIT_FATAL, False, [], [], 0, f"output directory not writable: {exc}")

    log = RunLog(run_dir / "run.log")
    prefix = f"{label} " if label else ""
    log.step(f"{prefix}run {run_id[:6]} mode={mode} targets={len(targets)} dir={run_dir}")

    def finish(summary: RunSummary, write: bool = True) -> RunSummary:
        if write:
            try:
                write_summary_json(run_dir / SUMMARY_NAME, summary)
            except OSError as exc:
                log.error(f"summary.json write failed: {exc}")
                summary = summary.model_copy(
                    update={"exit_code": EXIT_FATAL, "error": f"summary.json write failed: {exc}"}
                )
        counts = ", ".join(f"{k}={v}" for k, v in summary.status_counts.items() if v)
        log.summary(
            f"{prefix}exit={summary.exit_code} total={summary.total} [{counts}] circuits={summary.circuit_open_sites} "
            f"baseline_committed={summary.baseline_committed} duration={summary.duration_s}s"
        )
        log.close()
        return summary

    try:
        baseline = load_baseline(baseline_path)
    except BaselineError as exc:
        log.error(str(exc))
        return finish(make_summary(EXIT_FATAL, False, [], [], 0, str(exc)))
    log.info(f"baseline {baseline_path} entries={len(baseline)}")
    recover_unpublished_summary(baseline_path, log)

    factory = scraper_factory or (lambda p, lg: Scraper(p, lg))
    scraper = factory(params, log)
    browser_t0 = time.monotonic()
    try:
        scraper.start()
    except Exception as exc:  # noqa: BLE001 - any launch failure is fatal
        log.error(f"browser launch failed: {exc}")
        return finish(make_summary(EXIT_FATAL, False, [], [], 0, f"browser launch failed: {exc}"))
    log.info(f"browser started in {int((time.monotonic() - browser_t0) * 1000)}ms")

    circuit = CircuitBreaker(params.network_circuit_threshold)
    results: list[MonitorResult] = []
    new_baseline = dict(baseline)
    try:
        for seq, target in enumerate(targets, start=1):
            checked_at = now_iso()
            opened = circuit.get(target.site_group)
            if opened is not None:
                outcome = ScrapeOutcome(CheckStatus.SKIPPED_CIRCUIT_OPEN, opened.describe())
            else:
                shot = run_dir / "screenshots" / safe_screenshot_name(seq, target.sku_id)
                try:
                    outcome = scraper.check(target, shot)
                except Exception as exc:  # noqa: BLE001 - never lose the rest of the batch
                    log.error(f"{target.sku_id} unexpected error: {exc!r}")
                    outcome = ScrapeOutcome(CheckStatus.NETWORK_ERROR, f"unexpected error: {exc}")
                tripped = circuit.record(target.site_group, target.sku_id, outcome.status, outcome.detail)
                if tripped is not None:
                    log.warn(tripped.describe())

            base = baseline.get(target.sku_id)
            change = compute_change(base, outcome.status, outcome.price, outcome.currency, outcome.stock_state)
            for w in [*outcome.warnings, *change.warnings]:
                log.warn(f"{target.sku_id} {w}")
            shot_rel = None
            if outcome.screenshot_file is not None:
                shot_rel = outcome.screenshot_file.relative_to(run_dir).as_posix()
            result = MonitorResult(
                seq=seq,
                sku_id=target.sku_id,
                name=target.name,
                site_group=target.site_group,
                status=outcome.status,
                stock_state=outcome.stock_state,
                current_price=outcome.price,
                currency=outcome.currency or (target.expected_currency if outcome.status in BASELINE_STATUSES else None),
                prev_price=change.prev_price,
                price_delta=change.price_delta,
                price_delta_pct=change.price_delta_pct,
                change_type=change.change_type,
                http_status=outcome.http_status,
                attempts=outcome.attempts,
                elapsed_ms=outcome.elapsed_ms,
                final_url=outcome.final_url,
                checked_at=checked_at,
                screenshot_path=shot_rel,
                error_detail=outcome.detail or None,
            )
            results.append(result)
            status_counts[result.status.value] += 1
            if result.change_type is not None:
                change_counts[result.change_type.value] += 1
            if result.status in BASELINE_STATUSES:
                new_baseline = update_baseline(
                    new_baseline,
                    target.sku_id,
                    result.status,
                    result.current_price,
                    result.currency or target.expected_currency,
                    result.stock_state,
                    checked_at,
                    run_id,
                )
            pct = f" {result.price_delta_pct:+}%" if result.price_delta_pct is not None else ""
            line = (
                f"[{seq}/{len(targets)}] {target.sku_id} {result.status} {_fmt(result.change_type)}{pct} "
                f"price={_fmt(result.current_price)} http={_fmt(result.http_status)} attempts={result.attempts} "
                f"{result.elapsed_ms}ms"
            )
            if result.error_detail:
                line += f" | {result.error_detail}"
            if shot_rel:
                line += f" | screenshot={shot_rel}"
            if result.status in BASELINE_STATUSES:
                log.step(line)
            else:
                log.warn(line)
    finally:
        try:
            scraper.close()
        except Exception as exc:  # noqa: BLE001
            log.warn(f"browser close failed: {exc}")

    circuits = circuit.open_circuits
    alerts = count_alerts(results, circuits)

    # Step 2: reports. Any failure leaves the baseline untouched.
    pre = make_summary(EXIT_OK, False, results, circuits, alerts)
    try:
        write_results_csv(run_dir / "results.csv", results)
        write_report_xlsx(run_dir / "report.xlsx", pre, results, circuits)
    except Exception as exc:  # noqa: BLE001
        log.error(f"report write failed, baseline not updated: {exc!r}")
        return finish(make_summary(EXIT_FATAL, False, results, circuits, alerts, f"report write failed: {exc}"))
    log.step(f"reports written: results.csv, report.xlsx ({len(results)} rows, {alerts} alerts)")

    # Step 3: completion marker staged as summary.json.tmp (surfaces disk/permission problems
    # before the baseline moves). Content is the final, committed summary.
    final = make_summary(EXIT_OK, True, results, circuits, alerts)
    tmp_summary = run_dir / SUMMARY_TMP_NAME
    try:
        write_summary_json(tmp_summary, final)
    except Exception as exc:  # noqa: BLE001
        log.error(f"summary.json.tmp write failed, baseline not updated: {exc!r}")
        return finish(make_summary(EXIT_FATAL, False, results, circuits, alerts, f"summary.json.tmp write failed: {exc}"))

    # Step 4: baseline (temp file in the same directory + os.replace), recording this run.
    try:
        save_baseline(
            baseline_path,
            new_baseline,
            mode,
            now_iso(),
            last_run={"run_id": run_id, "run_dir": str(run_dir.resolve())},
        )
    except Exception as exc:  # noqa: BLE001
        log.error(f"baseline commit failed, previous baseline kept: {exc!r}")
        _unlink_quietly(tmp_summary)
        return finish(make_summary(EXIT_FATAL, False, results, circuits, alerts, f"baseline commit failed: {exc}"))
    log.step(f"baseline committed: {baseline_path} ({len(new_baseline)} entries)")

    # Step 5: publish the completion marker.
    try:
        os.replace(tmp_summary, run_dir / SUMMARY_NAME)
    except OSError as exc:
        log.error(
            f"partial publish: baseline committed but summary.json not published ({exc}); "
            f"{SUMMARY_TMP_NAME} kept and will be published by the next run"
        )
        partial = final.model_copy(
            update={"exit_code": EXIT_FATAL, "error": f"summary.json publish failed: {exc}"}
        )
        return finish(partial, write=False)
    return finish(final, write=False)


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def recover_unpublished_summary(baseline_path: Path, log: RunLog) -> None:
    """Spec 3.6 partial publish: if the run that last committed the baseline has no
    summary.json, publish its summary.json.tmp now. Failure is only a warning."""
    last = load_baseline_meta(baseline_path)
    run_dir_text = last.get("run_dir")
    if not run_dir_text:
        return
    run_dir = Path(run_dir_text)
    if (run_dir / SUMMARY_NAME).exists():
        return
    tmp = run_dir / SUMMARY_TMP_NAME
    try:
        os.replace(tmp, run_dir / SUMMARY_NAME)
    except OSError as exc:
        log.warn(f"previous run {last.get('run_id', '?')[:6]} has no summary.json and recovery failed: {exc}")
        return
    log.warn(f"previous run {last.get('run_id', '?')[:6]}: published its pending summary.json ({run_dir})")
