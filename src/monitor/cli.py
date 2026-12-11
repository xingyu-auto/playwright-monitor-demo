"""Command line entry point: `monitor run | demo | demo-server`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .demo_site import TEST_ROUTES, DEMO_ROUTES, DemoServer, demo_targets_file, start_demo_server
from .demo_site.server import DEFAULT_PORT
from .loader import ConfigError, load_targets, rewrite_origin
from .models import RunParams, RunSummary
from .runlock import LockBusy, RunLock, lock_path
from .runner import EXIT_CONFIG, EXIT_FATAL, EXIT_LOCKED, baseline_path_for, execute_run

DEFAULT_OUT_ROOT = Path("output") / "runs"
DEFAULT_STATE_DIR = Path("output") / "state"


def _configure_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def _err(msg: str) -> None:
    print(f"[ERROR] {msg}", file=sys.stderr, flush=True)


def _print_summary(title: str, s: RunSummary) -> None:
    counts = ", ".join(f"{k}={v}" for k, v in s.status_counts.items() if v)
    changes = ", ".join(f"{k}={v}" for k, v in s.change_counts.items() if v)
    print(f"[SUMMARY] {title}: exit={s.exit_code} duration={s.duration_s}s total={s.total}")
    print(f"          status: {counts or '-'}")
    print(f"          change: {changes or '-'}")
    print(f"          circuit_open_sites={s.circuit_open_sites} baseline_committed={s.baseline_committed}")
    print(f"          output: {s.run_dir}")


def cmd_run(args: argparse.Namespace) -> int:
    try:
        targets = load_targets(args.config)
    except ConfigError as exc:
        _err(f"config rejected, nothing was run ({len(exc.errors)} problem(s)):")
        for line in exc.errors:
            print(f"  - {line}", file=sys.stderr)
        return EXIT_CONFIG
    params = RunParams.for_mode(args.mode)
    state_dir = Path(args.state_dir)
    try:
        lock = RunLock(lock_path(state_dir, args.mode)).acquire()
    except LockBusy as exc:
        _err(f"{exc}; another '{args.mode}' run is in progress")
        return EXIT_LOCKED
    except OSError as exc:
        _err(f"cannot create state directory {state_dir}: {exc}")
        return EXIT_FATAL
    try:
        summary = execute_run(targets, args.mode, params, args.out_root, state_dir)
    finally:
        lock.release()
    _print_summary(f"{args.mode} run", summary)
    return summary.exit_code


def cmd_demo(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir)
    # Spec 3.1: validate the (packaged) target list before taking the lock or creating anything.
    try:
        with demo_targets_file() as csv_path:
            targets = load_targets(csv_path)
    except ConfigError as exc:
        _err("packaged demo list is invalid: " + "; ".join(exc.errors))
        return EXIT_CONFIG
    try:
        lock = RunLock(lock_path(state_dir, "demo")).acquire()
    except LockBusy as exc:
        _err(f"{exc}; another demo run is in progress")
        return EXIT_LOCKED
    except OSError as exc:
        _err(f"cannot create state directory {state_dir}: {exc}")
        return EXIT_FATAL
    server: DemoServer | None = None
    try:
        baseline = baseline_path_for(state_dir, "demo")
        try:
            if baseline.exists():
                baseline.unlink()
        except OSError as exc:
            _err(f"cannot clear demo baseline {baseline}: {exc}")
            return EXIT_FATAL
        print(f"[STEP] demo baseline cleared: {baseline}")
        try:
            server, fell_back = start_demo_server(args.port, round_no=1)
        except OSError as exc:
            _err(f"cannot start the demo range on 127.0.0.1 (port {args.port} or an OS-assigned port): {exc}")
            return EXIT_FATAL
        if fell_back:
            print(f"[WARN] port {args.port} is busy; demo range uses {server.origin} and demo URLs were rewritten")
        print(f"[STEP] demo range listening on {server.origin}")
        if fell_back or server.port != DEFAULT_PORT:
            targets = rewrite_origin(targets, server.origin)
        params = RunParams.demo()

        summaries: list[RunSummary] = []
        for round_no in (1, 2):
            server.set_round(round_no)
            print(f"[STEP] ===== Round {round_no} =====")
            summary = execute_run(targets, "demo", params, args.out_root, state_dir, label=f"round{round_no}")
            summaries.append(summary)
            if summary.exit_code != 0:
                _err(f"round {round_no} failed with exit code {summary.exit_code}; stopping demo")
                break
        print()
        for i, s in enumerate(summaries, start=1):
            _print_summary(f"Round {i}", s)
        return max(s.exit_code for s in summaries)
    except OSError as exc:
        _err(f"demo aborted by an I/O error: {exc}")
        return EXIT_FATAL
    finally:
        if server is not None:
            server.stop()
        lock.release()


def cmd_demo_server(args: argparse.Namespace) -> int:
    try:
        server = DemoServer(args.port, round_no=args.round)
    except OSError as exc:
        _err(f"cannot bind 127.0.0.1:{args.port}: {exc}")
        return EXIT_FATAL
    print(f"[STEP] demo range round {args.round} on {server.origin} (Ctrl+C to stop)")
    print("  demo routes: " + ", ".join(DEMO_ROUTES))
    print(f"  test routes: {len(TEST_ROUTES)} under /test/ (see monitor.demo_site.TEST_ROUTES)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("[STEP] stopped")
    finally:
        try:
            server.stop()
        except Exception:  # noqa: BLE001
            pass
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="monitor",
        description="Unattended price/stock monitor: CSV-driven Playwright checks, block detection, "
        "site circuit breaker, history diff, Excel/CSV reports.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="run one monitoring pass over a target CSV")
    p_run.add_argument("--config", required=True, help="target CSV (UTF-8 or UTF-8 BOM)")
    p_run.add_argument("--mode", required=True, choices=["demo", "live"], help="parameter set and baseline to use")
    p_run.add_argument("--out-root", default=str(DEFAULT_OUT_ROOT), help="root for run directories (default: %(default)s)")
    p_run.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR), help="baseline and lock directory (default: %(default)s)")
    p_run.set_defaults(func=cmd_run)

    p_demo = sub.add_parser("demo", help="two-round demo against the built-in local target range")
    p_demo.add_argument("--out-root", default=str(DEFAULT_OUT_ROOT), help="root for run directories (default: %(default)s)")
    p_demo.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR), help="baseline and lock directory (default: %(default)s)")
    p_demo.add_argument("--port", type=int, default=DEFAULT_PORT, help="preferred port (default: %(default)s)")
    p_demo.set_defaults(func=cmd_demo)

    p_srv = sub.add_parser("demo-server", help="serve the local target range for manual debugging")
    p_srv.add_argument("--round", type=int, choices=[1, 2], default=1)
    p_srv.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_srv.set_defaults(func=cmd_demo_server)
    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_console()
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except OSError as exc:
        # Spec 3.7: run-level OS errors end with [ERROR] and exit 3, never a traceback.
        _err(f"{args.command} failed: {exc}")
        return EXIT_FATAL


if __name__ == "__main__":
    sys.exit(main())
