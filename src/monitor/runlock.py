"""OS-level single-instance lock (spec 3.2), backed by filelock.

The OS releases the lock when the process exits (including crashes); a leftover lock
file does NOT mean someone holds it and never needs manual cleanup.
"""

from __future__ import annotations

from pathlib import Path

from filelock import FileLock, Timeout


class LockBusy(Exception):
    pass


class RunLock:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = FileLock(str(self.path), timeout=0)

    def acquire(self) -> "RunLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._lock.acquire(timeout=0)
        except Timeout as exc:
            raise LockBusy(f"another run holds {self.path}") from exc
        return self

    def release(self) -> None:
        if self._lock.is_locked:
            self._lock.release()

    def __enter__(self) -> "RunLock":
        return self.acquire()

    def __exit__(self, *exc: object) -> None:
        self.release()


def lock_path(state_dir: str | Path, mode: str) -> Path:
    return Path(state_dir) / f"run_{mode}.lock"
