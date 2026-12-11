"""Structured run log: '<ISO time> [TAG] message' lines in run.log, echoed to console."""

from __future__ import annotations

import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import TextIO


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class RunLog:
    """Tags: STEP / INFO / WARN / ERROR / SUMMARY. INFO goes to the file only."""

    CONSOLE_TAGS = frozenset({"STEP", "WARN", "ERROR", "SUMMARY"})

    def __init__(self, path: str | Path | None = None, console: TextIO | None = sys.stdout, echo: bool = True):
        self._fh = Path(path).open("a", encoding="utf-8") if path else None
        self._console = console
        self._echo = echo
        self._mutex = threading.Lock()
        self.warn_count = 0
        self.error_count = 0

    def _write(self, tag: str, msg: str) -> None:
        line = f"{now_iso()} [{tag}] {msg}"
        with self._mutex:
            if tag == "WARN":
                self.warn_count += 1
            elif tag == "ERROR":
                self.error_count += 1
            if self._fh:
                self._fh.write(line + "\n")
                self._fh.flush()
            if self._echo and self._console and tag in self.CONSOLE_TAGS:
                try:
                    print(line, file=self._console, flush=True)
                except (OSError, ValueError):
                    pass

    def step(self, msg: str) -> None:
        self._write("STEP", msg)

    def info(self, msg: str) -> None:
        self._write("INFO", msg)

    def warn(self, msg: str) -> None:
        self._write("WARN", msg)

    def error(self, msg: str) -> None:
        self._write("ERROR", msg)

    def summary(self, msg: str) -> None:
        self._write("SUMMARY", msg)

    def close(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None
