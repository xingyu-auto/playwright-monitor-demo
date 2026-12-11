"""Browser integration regressions for empty-body 4xx/5xx responses (P1).

Chromium/Chrome raises net::ERR_HTTP_RESPONSE_CODE_FAILURE on 4xx/5xx main-document
responses with Content-Length: 0. The scraper must recover the captured navigation
Response so status codes, headers (Retry-After) and site circuit breakers work normally.
"""

from __future__ import annotations

import csv
from dataclasses import replace
from pathlib import Path

from monitor.models import CheckStatus as S
from monitor.runner import execute_run

from conftest import TEST_PARAMS, make_target


def _read_results(run_dir: Path) -> dict[str, dict[str, str]]:
    with (run_dir / "results.csv").open(encoding="utf-8-sig", newline="") as fh:
        return {row["sku_id"]: row for row in csv.DictReader(fh)}


def test_empty_body_429_classifies_rate_limited_and_trips_circuit(tmp_path, demo_server):
    params = replace(TEST_PARAMS, max_attempts=2, backoff_base_s=0.1, retry_after_cap_s=5.0)
    targets = [
        make_target(demo_server.url("/test/empty-body/429"), sku="EB-429-1", site="eb_rl", row=2),
        make_target(demo_server.url("/test/product"), sku="EB-429-2", site="eb_rl", row=3),
    ]
    summary = execute_run(targets, "demo", params, tmp_path / "runs", tmp_path / "state")
    assert summary.exit_code == 0
    assert summary.status_counts[S.RATE_LIMITED.value] == 1
    assert summary.status_counts[S.SKIPPED_CIRCUIT_OPEN.value] == 1
    assert "eb_rl" in summary.circuit_open_sites

    rows = _read_results(Path(summary.run_dir))
    assert rows["EB-429-1"]["status"] == S.RATE_LIMITED.value
    assert rows["EB-429-1"]["http_status"] == "429"
    assert rows["EB-429-1"]["attempts"] == "2"
    assert rows["EB-429-1"]["final_url"] == targets[0].url
    assert "retry-after=1s" in rows["EB-429-1"]["error_detail"]
    assert rows["EB-429-2"]["status"] == S.SKIPPED_CIRCUIT_OPEN.value


def test_empty_body_403_classifies_access_denied_and_trips_circuit(tmp_path, demo_server):
    targets = [
        make_target(demo_server.url("/test/empty-body/403"), sku="EB-403-1", site="eb_deny", row=2),
        make_target(demo_server.url("/test/product"), sku="EB-403-2", site="eb_deny", row=3),
    ]
    summary = execute_run(targets, "demo", TEST_PARAMS, tmp_path / "runs", tmp_path / "state")
    assert summary.exit_code == 0
    assert summary.status_counts[S.ACCESS_DENIED.value] == 1
    assert summary.status_counts[S.SKIPPED_CIRCUIT_OPEN.value] == 1
    assert "eb_deny" in summary.circuit_open_sites

    rows = _read_results(Path(summary.run_dir))
    assert rows["EB-403-1"]["status"] == S.ACCESS_DENIED.value
    assert rows["EB-403-1"]["http_status"] == "403"
    assert rows["EB-403-1"]["attempts"] == "1"
    assert rows["EB-403-1"]["final_url"] == targets[0].url
    assert rows["EB-403-1"]["screenshot_path"].startswith("screenshots/")
    assert rows["EB-403-2"]["status"] == S.SKIPPED_CIRCUIT_OPEN.value


def test_empty_body_404_classifies_not_found_without_circuit(tmp_path, demo_server):
    targets = [
        make_target(demo_server.url("/test/empty-body/404"), sku="EB-404-1", site="eb_gone", row=2),
        make_target(demo_server.url("/test/product"), sku="EB-404-2", site="eb_gone", row=3),
    ]
    summary = execute_run(targets, "demo", TEST_PARAMS, tmp_path / "runs", tmp_path / "state")
    assert summary.exit_code == 0
    assert summary.status_counts[S.NOT_FOUND.value] == 1
    assert summary.status_counts[S.OK.value] == 1
    assert "eb_gone" not in summary.circuit_open_sites

    rows = _read_results(Path(summary.run_dir))
    assert rows["EB-404-1"]["status"] == S.NOT_FOUND.value
    assert rows["EB-404-1"]["http_status"] == "404"
    assert rows["EB-404-1"]["attempts"] == "1"
    assert rows["EB-404-1"]["final_url"] == targets[0].url
    assert rows["EB-404-2"]["status"] == S.OK.value
