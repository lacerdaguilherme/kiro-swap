"""ST-001/AC-5: the kswap lock times out (default 10 s) with a clear error."""

import os
import stat
import time

import pytest

from kiro_swap.exceptions import LockTimeout
from kiro_swap.locking import FileLock


def test_st_001_ac_5_default_timeout_is_ten_seconds(tmp_path):
    assert FileLock(tmp_path / ".lock").timeout == 10.0


def test_st_001_ac_5_lock_file_is_created_0600(tmp_path):
    path = tmp_path / ".lock"
    old = os.umask(0)
    try:
        with FileLock(path):
            pass
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_st_001_ac_5_second_holder_times_out_with_a_clear_message(tmp_path):
    path = tmp_path / ".lock"
    with FileLock(path):
        start = time.monotonic()
        with pytest.raises(LockTimeout) as info:
            with FileLock(path, timeout=0.3):
                pass
        waited = time.monotonic() - start
    assert 0.25 <= waited < 2.0
    msg = str(info.value)
    assert "another kswap" in msg and "0.3" in msg and str(path) in msg


def test_st_001_ac_5_lock_is_released_on_exit_and_after_an_exception(tmp_path):
    path = tmp_path / ".lock"
    with pytest.raises(RuntimeError):
        with FileLock(path):
            raise RuntimeError("boom")
    with FileLock(path, timeout=0.2):
        pass


def test_st_001_ac_5_waiter_gets_the_lock_when_the_holder_lets_go(tmp_path):
    import threading

    path = tmp_path / ".lock"
    release = threading.Event()
    held = threading.Event()

    def holder():
        with FileLock(path):
            held.set()
            release.wait(2)

    t = threading.Thread(target=holder)
    t.start()
    held.wait(2)
    threading.Timer(0.2, release.set).start()
    start = time.monotonic()
    with FileLock(path, timeout=3.0):
        waited = time.monotonic() - start
    t.join()
    assert 0.15 <= waited < 3.0  # it really waited for the holder, and then got the lock


def test_st_001_ac_5_lock_creates_its_missing_parent_dir_0700(tmp_path):
    path = tmp_path / "root" / ".lock"
    with FileLock(path):
        pass
    assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700
