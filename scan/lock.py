"""Cross-platform update lock with queued re-run, preventing overlapping hook executions."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Callable, Optional, TypeVar

T = TypeVar("T")


class UpdateLock:
    def __init__(self, path: Path, stale_after: float = 900.0):
        self.path = Path(path)
        self.flag = self.path.with_name(self.path.name + ".rerun")
        self.stale_after = stale_after
        self._held = False

    def _is_stale(self) -> bool:
        try:
            return time.time() - self.path.stat().st_mtime > self.stale_after
        except OSError:
            return True

    def acquire(self, wait: float = 0.0) -> bool:
        deadline = time.monotonic() + wait
        self.path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if self._is_stale():
                    self.path.unlink(missing_ok=True)
                    continue
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.2)
                continue
            with os.fdopen(fd, "w") as fh:
                fh.write(str(os.getpid()))
            self._held = True
            return True

    def release(self) -> None:
        if self._held:
            self.path.unlink(missing_ok=True)
            self._held = False

    def request_rerun(self) -> None:
        self.flag.parent.mkdir(parents=True, exist_ok=True)
        self.flag.touch()

    def rerun_requested(self) -> bool:
        return self.flag.exists()

    def clear_rerun(self) -> None:
        self.flag.unlink(missing_ok=True)


def run_locked(lock: UpdateLock, fn: Callable[[], T], *, wait: float = 0.0) -> Optional[T]:
    """Run fn under the lock. If held, queue a re-run for the holder and return None."""
    if not lock.acquire(wait):
        lock.request_rerun()
        if not lock.acquire():
            return None
    result = None
    try:
        while True:
            lock.clear_rerun()
            result = fn()
            if lock.rerun_requested():
                continue
            lock.release()
            if lock.rerun_requested() and lock.acquire():
                continue
            break
    finally:
        lock.release()
    return result
