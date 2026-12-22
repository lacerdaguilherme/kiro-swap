"""The run lock (FIX-S2, S6, S8): it outlives a killed kswap, never writes through a symlink, and a probe
does not make a real run fail."""

from __future__ import annotations

import fcntl
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from helpers_run import child_calls, configure, make_run_kiro
from helpers_switch import make_world

from kiro_swap import paths, runs
from kiro_swap.exceptions import AccountBusy, StoreError

SRC = str(Path(runs.__file__).parent.parent)


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    w.cli = make_run_kiro(w.cli_dir)
    monkeypatch.chdir(tmp_path)
    return w


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_the_child_keeps_the_lock_when_kswap_is_killed(world):
    configure(world.cli_dir, sleep=30)
    account = world.store.load().accounts[2]
    env = dict(os.environ, KSWAP_KIRO_CLI=str(world.cli), PYTHONPATH=SRC)
    parent = subprocess.Popen([sys.executable, "-m", "kiro_swap", "run", "2", "--", "chat"], env=env,
                              stdin=subprocess.DEVNULL, start_new_session=True)
    child_pid = None
    try:
        for _ in range(200):
            calls = child_calls(world.cli_dir)
            if calls:
                child_pid = calls[-1]["pid"]
                break
            time.sleep(0.05)
        assert child_pid is not None
        os.kill(parent.pid, signal.SIGKILL)
        parent.wait()
        assert _alive(child_pid)
        assert runs.holder(account)[0]  # still locked: the child holds it
        with pytest.raises(AccountBusy):
            runs.ensure_free(account)
    finally:
        if child_pid:
            os.kill(child_pid, signal.SIGKILL)
        parent.kill()
    for _ in range(100):
        if not runs.holder(account)[0]:
            break
        time.sleep(0.05)
    assert runs.holder(account) == (False, None)


def test_the_default_runner_hands_the_lock_descriptor_to_the_child(world, monkeypatch):
    seen = {}
    real_popen = subprocess.Popen

    def fake_popen(argv, **kwargs):
        if kwargs.get("pass_fds"):
            seen["pass_fds"] = kwargs["pass_fds"]
        return real_popen(argv, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    account = world.store.load().accounts[3]
    runs.run_account(world.store, account, [], cli=world.cli, base_env=os.environ)

    assert seen["pass_fds"] and all(isinstance(fd, int) for fd in seen["pass_fds"])


def test_a_lock_file_that_is_a_symlink_is_refused_and_its_target_untouched(world, tmp_path):
    account = world.store.load().accounts[2]
    victim = tmp_path / "victim.txt"
    victim.write_text("precious")
    paths.profiles_dir().mkdir(parents=True, exist_ok=True)
    (paths.profiles_dir() / f"{account.id}.lock").symlink_to(victim)

    with pytest.raises(StoreError, match="symlink"):
        runs.RunLock(account).__enter__()

    assert victim.read_text() == "precious"
    assert runs.holder(account) == (False, None)


def test_probes_do_not_see_each_other_as_a_run(world):
    account = world.store.load().accounts[2]
    with runs.RunLock(account):
        pass  # creates the lock file
    fd = os.open(paths.profiles_dir() / f"{account.id}.lock", os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)  # another kswap probing at this moment
        assert runs.holder(account) == (False, None)
    finally:
        os.close(fd)


def test_a_run_starts_even_while_a_probe_holds_the_lock_for_a_moment(world):
    account = world.store.load().accounts[2]
    with runs.RunLock(account):
        pass
    fd = os.open(paths.profiles_dir() / f"{account.id}.lock", os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_SH)
    threading.Timer(0.03, os.close, args=(fd,)).start()

    with runs.RunLock(account):
        assert runs.holder(account)[0]


def test_the_descriptor_of_a_lock_that_is_not_held_is_not_offered(world):
    from kiro_swap.exceptions import KswapError

    with pytest.raises(KswapError, match="not held"):
        runs.RunLock(world.store.load().accounts[2]).fd
