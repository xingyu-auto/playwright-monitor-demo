"""Run reliability (spec 3.2 lock, 3.6 commit order, 3.7 exit codes, 6 item 4 run reliability)."""

from __future__ import annotations

import json
import os
import subprocess
import time
from decimal import Decimal
from pathlib import Path

import pytest

from monitor import cli, diff as diff_mod, runner as runner_mod
from monitor.models import CheckStatus, RunParams, StockState
from monitor.runlock import LockBusy, RunLock, lock_path
from monitor.runner import execute_run
from monitor.scraper import ScrapeOutcome

from conftest import PYTHON, make_target, write_targets_csv

HOLDER = "import sys,time\nfrom monitor.runlock import RunLock\nlock = RunLock(sys.argv[1]).acquire()\nprint('LOCKED',flush=True)\ntime.sleep(120)\n"


class FakeScraper:
    """No browser: every target returns OK with a fixed price."""

    def __init__(self, params, log, price="10.00"):
        self.price = Decimal(price)

    def start(self):
        pass

    def close(self):
        pass

    def check(self, target, shot):
        return ScrapeOutcome(CheckStatus.OK, "", 200, 1, target.url, self.price, target.expected_currency, StockState.IN_STOCK)


def fake_factory(price="10.00"):
    return lambda p, lg: FakeScraper(p, lg, price)


TARGETS = [make_target("http://127.0.0.1:9/a", sku="A-1"), make_target("http://127.0.0.1:9/b", sku="B-1", row=3)]


def seed_baseline(out_root: Path, state_dir: Path) -> bytes:
    s = execute_run(TARGETS, "demo", RunParams.demo(), out_root, state_dir, fake_factory("10.00"))
    assert s.exit_code == 0 and s.baseline_committed
    return (state_dir / "baseline_demo.json").read_bytes()


def summary_json(s) -> dict:
    return json.loads((Path(s.run_dir) / "summary.json").read_text(encoding="utf-8"))


def start_holder(lock_file: Path) -> subprocess.Popen:
    proc = subprocess.Popen([PYTHON, "-c", HOLDER, str(lock_file)], stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "LOCKED"
    return proc


# ------------------------------------------------------------------ lock

@pytest.mark.parametrize("command", ["run", "demo"])
def test_second_run_same_mode_exits_2(tmp_path, command):
    out_root, state_dir = tmp_path / "runs", tmp_path / "state"
    cfg = write_targets_csv(tmp_path / "t.csv", [dict(sku_id="A", name="n", site_group="g", url="http://127.0.0.1:9/a",
                                                     expected_currency="USD", price_selector=".p", stock_selector="")])
    holder = start_holder(lock_path(state_dir, "demo"))
    try:
        args = [PYTHON, "-m", "monitor.cli", command, "--out-root", str(out_root), "--state-dir", str(state_dir)]
        args += ["--config", str(cfg), "--mode", "demo"] if command == "run" else ["--port", "0"]
        proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert proc.returncode == 2, proc.stderr
        assert "another" in proc.stderr
        assert not out_root.exists()  # nothing was run
    finally:
        holder.kill()
        holder.wait()


def test_other_mode_lock_does_not_block(tmp_path):
    state_dir = tmp_path / "state"
    holder = start_holder(lock_path(state_dir, "live"))
    try:
        with RunLock(lock_path(state_dir, "demo")):
            pass
    finally:
        holder.kill()
        holder.wait()


def test_rerun_immediately_after_killed_run(tmp_path, demo_server):
    """A real `monitor run` is killed mid-run; the lock is released by the OS and a new run works at once."""
    out_root, state_dir = tmp_path / "runs", tmp_path / "state"
    slow = write_targets_csv(tmp_path / "slow.csv", [dict(sku_id="S", name="n", site_group="g", url=demo_server.url("/test/slow?delay=30"),
                                                         expected_currency="USD", price_selector=".product-price", stock_selector="")])
    victim = subprocess.Popen([PYTHON, "-m", "monitor.cli", "run", "--config", str(slow), "--mode", "demo",
                               "--out-root", str(out_root), "--state-dir", str(state_dir)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 30
        while not list(out_root.glob("*/run.log")):
            assert victim.poll() is None, "victim run ended before it could be killed"
            assert time.monotonic() < deadline, "victim run never started"
            time.sleep(0.1)
        with pytest.raises(LockBusy):  # the victim really holds the lock
            RunLock(lock_path(state_dir, "demo")).acquire()
    finally:
        victim.kill()
        victim.wait()
    # a leftover lock file is allowed and harmless (spec 3.2): no cleanup before the rerun

    ok = write_targets_csv(tmp_path / "ok.csv", [dict(sku_id="P", name="n", site_group="g", url=demo_server.url("/test/product"),
                                                     expected_currency="USD", price_selector=".product-price", stock_selector=".stock-status")])
    t0 = time.monotonic()
    rc = cli.main(["run", "--config", str(ok), "--mode", "demo", "--out-root", str(out_root), "--state-dir", str(state_dir)])
    assert rc == 0
    assert time.monotonic() - t0 < 30
    done = [json.loads(p.read_text(encoding="utf-8")) for p in out_root.glob("*/summary.json")]
    assert len(done) == 1 and done[0]["status_counts"]["OK"] == 1  # killed run left no summary.json


# ------------------------------------------------------------------ commit order (3.6)

@pytest.mark.parametrize("broken", ["write_report_xlsx", "write_results_csv"])
def test_report_failure_keeps_baseline(tmp_path, monkeypatch, broken):
    out_root, state_dir = tmp_path / "runs", tmp_path / "state"
    before = seed_baseline(out_root, state_dir)

    def boom(*a, **k):
        raise OSError("disk full (simulated)")

    monkeypatch.setattr(runner_mod, broken, boom)
    s = execute_run(TARGETS, "demo", RunParams.demo(), out_root, state_dir, fake_factory("99.00"))
    assert s.exit_code == 3
    assert s.baseline_committed is False
    assert (state_dir / "baseline_demo.json").read_bytes() == before
    sj = summary_json(s)
    assert sj["exit_code"] == 3 and sj["baseline_committed"] is False and "report write failed" in sj["error"]


def test_baseline_replace_failure_keeps_old_baseline(tmp_path, monkeypatch):
    out_root, state_dir = tmp_path / "runs", tmp_path / "state"
    before = seed_baseline(out_root, state_dir)
    real_replace = os.replace

    def flaky_replace(src, dst, *a, **k):
        if Path(dst).name.startswith("baseline_"):
            raise PermissionError("file in use (simulated)")
        return real_replace(src, dst, *a, **k)

    monkeypatch.setattr(diff_mod.os, "replace", flaky_replace)
    s = execute_run(TARGETS, "demo", RunParams.demo(), out_root, state_dir, fake_factory("99.00"))
    monkeypatch.undo()
    assert s.exit_code == 3
    assert s.baseline_committed is False
    assert (state_dir / "baseline_demo.json").read_bytes() == before
    assert not list(state_dir.glob("*.tmp")), "temp baseline file left behind"
    run_dir = Path(s.run_dir)
    assert (run_dir / "results.csv").is_file() and (run_dir / "report.xlsx").is_file()  # reports came first
    sj = summary_json(s)
    assert sj["exit_code"] == 3 and sj["baseline_committed"] is False and "baseline commit failed" in sj["error"]


def test_browser_launch_failure_writes_fatal_summary(tmp_path):
    class NoBrowser(FakeScraper):
        def start(self):
            raise RuntimeError("chromium missing (simulated)")

    s = execute_run(TARGETS, "demo", RunParams.demo(), tmp_path / "runs", tmp_path / "state", lambda p, lg: NoBrowser(p, lg))
    sj = summary_json(s)
    assert sj["exit_code"] == 3 and "browser launch failed" in sj["error"] and sj["baseline_committed"] is False


def test_run_dirs_unique_and_not_overwritten(tmp_path):
    out_root, state_dir = tmp_path / "runs", tmp_path / "state"
    a = execute_run(TARGETS, "demo", RunParams.demo(), out_root, state_dir, fake_factory())
    b = execute_run(TARGETS, "demo", RunParams.demo(), out_root, state_dir, fake_factory())
    assert a.run_dir != b.run_dir  # same second is fine: run_id short code differs
    assert Path(a.run_dir).name.split("_")[-1] == a.run_id[:6]
    assert (Path(a.run_dir) / "summary.json").is_file() and (Path(b.run_dir) / "summary.json").is_file()


# ------------------------------------------------------------------ review 2026-12-11: completion marker (spec 3.6)
def _is_summary_name(path) -> bool:
    try:
        return Path(os.fsdecode(path)).name.startswith("summary.json")
    except TypeError:  # file descriptors etc.
        return False


def _deny_summary_writes(monkeypatch):
    """Make every write-open of summary.json* fail, whatever API the exporter uses."""
    import builtins
    import io

    real_open, real_os_open = builtins.open, os.open

    def guarded_open(file, mode="r", *a, **k):
        if any(c in mode for c in "wax+") and _is_summary_name(file):
            raise PermissionError(f"write denied (simulated): {file}")
        return real_open(file, mode, *a, **k)

    def guarded_os_open(path, flags, *a, **k):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT) and _is_summary_name(path):
            raise PermissionError(f"write denied (simulated): {path}")
        return real_os_open(path, flags, *a, **k)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(io, "open", guarded_open)
    monkeypatch.setattr(os, "open", guarded_os_open)


def test_summary_tmp_write_failure_keeps_baseline(tmp_path, monkeypatch):
    out_root, state_dir = tmp_path / "runs", tmp_path / "state"
    before = seed_baseline(out_root, state_dir)
    _deny_summary_writes(monkeypatch)
    s = execute_run(TARGETS, "demo", RunParams.demo(), out_root, state_dir, fake_factory("99.00"))
    monkeypatch.undo()
    assert s.exit_code == 3
    assert s.baseline_committed is False
    assert (state_dir / "baseline_demo.json").read_bytes() == before  # step 3 failed -> step 4 never ran


def test_summary_publish_failure_then_republished_next_run(tmp_path, monkeypatch):
    out_root, state_dir = tmp_path / "runs", tmp_path / "state"
    seed_baseline(out_root, state_dir)
    real_replace = os.replace

    def deny_publish(src, dst, *a, **k):
        if Path(os.fsdecode(dst)).name == "summary.json":
            raise PermissionError("publish denied (simulated)")
        return real_replace(src, dst, *a, **k)

    monkeypatch.setattr(os, "replace", deny_publish)
    s = execute_run(TARGETS, "demo", RunParams.demo(), out_root, state_dir, fake_factory("99.00"))
    monkeypatch.undo()
    run_dir = Path(s.run_dir)
    assert s.exit_code == 3
    assert not (run_dir / "summary.json").exists()
    tmp = run_dir / "summary.json.tmp"
    assert tmp.is_file(), sorted(p.name for p in run_dir.iterdir())
    kept = json.loads(tmp.read_text(encoding="utf-8"))  # complete content, written as if committed
    assert kept["run_id"] == s.run_id and kept["baseline_committed"] is True
    baseline_text = (state_dir / "baseline_demo.json").read_text(encoding="utf-8")
    entries = json.loads(baseline_text)["entries"]
    assert Decimal(entries["A-1"]["last_valid_price"]) == Decimal("99.00")  # step 4 done: baseline moved on
    assert s.run_id in baseline_text and run_dir.name in baseline_text  # baseline records last run id + dir

    nxt = execute_run(TARGETS, "demo", RunParams.demo(), out_root, state_dir, fake_factory("99.00"))
    assert nxt.exit_code == 0
    assert not tmp.exists()
    published = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    assert published["run_id"] == s.run_id and published["baseline_committed"] is True


# ------------------------------------------------------------------ review 2026-12-11: CLI fatal paths (spec 3.7)
def test_demo_baseline_cannot_be_removed_exits_3(tmp_path):
    """A directory squatting on baseline_demo.json makes unlink() raise OSError on every platform."""
    out_root, state_dir = tmp_path / "runs", tmp_path / "state"
    (state_dir / "baseline_demo.json").mkdir(parents=True)
    proc = subprocess.run([PYTHON, "-m", "monitor.cli", "demo", "--port", "0", "--out-root", str(out_root),
                           "--state-dir", str(state_dir)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "[ERROR]" in proc.stderr
    assert "Traceback" not in proc.stderr + proc.stdout
    with RunLock(lock_path(state_dir, "demo")):  # lock released on the error path
        pass


def test_demo_server_cannot_start_exits_3(tmp_path, monkeypatch, capsys):
    """Port busy and no fallback possible is simulated: start_demo_server raises OSError."""
    def no_bind(*a, **k):
        raise OSError(10048, "address already in use (simulated, no fallback)")

    monkeypatch.setattr(cli, "start_demo_server", no_bind)
    rc = cli.main(["demo", "--port", "0", "--out-root", str(tmp_path / "runs"), "--state-dir", str(tmp_path / "state")])
    err = capsys.readouterr().err
    assert rc == 3
    assert "[ERROR]" in err and "Traceback" not in err
    with RunLock(lock_path(tmp_path / "state", "demo")):
        pass
