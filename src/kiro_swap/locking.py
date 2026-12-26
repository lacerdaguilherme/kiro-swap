"""Exclusive file lock (flock) with a timeout: only one kswap mutates state at a time."""

from __future__ import annotations

import fcntl
import os
import time
from pathlib import Path

from .exceptions import LockTimeout
from .fsutil import FILE_MODE, ensure_dir
from .i18n import _

DEFAULT_TIMEOUT = 10.0
_POLL_SECONDS = 0.05


class FileLock:
    """`with FileLock(path):` takes an exclusive flock, polling without blocking until
    `timeout` seconds pass, then raises LockTimeout. The lock file is created 0600."""

    def __init__(self, path: Path, timeout: float = DEFAULT_TIMEOUT) -> None:
        self.path = Path(path)
        self.timeout = timeout
        self._fd: int | None = None

    def __enter__(self) -> "FileLock":
        ensure_dir(self.path.parent)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, FILE_MODE)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._fd = fd
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise LockTimeout(
                        _("another kswap holds the lock ({path}); gave up after {timeout:g}s", path=self.path, timeout=self.timeout)
                    ) from None
                time.sleep(_POLL_SECONDS)

    def __exit__(self, *exc_info: object) -> None:
        if self._fd is not None:
            os.close(self._fd)  # closing the descriptor releases the flock
            self._fd = None
