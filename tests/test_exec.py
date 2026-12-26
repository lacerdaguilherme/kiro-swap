"""`kswap exec -- ARGS`: the command runs again as another account when kiro-cli refuses for lack of credit."""

from __future__ import annotations

import os
import sys
import threading
import time

import pytest
from helpers_exec import exhausted, healthy, make_exec_kiro, user_calls
from helpers_switch import make_world

from kiro_swap import autoswitch, cli, kirodb, paths, retry, runs
from kiro_swap.exceptions import ConfigError
from kiro_swap.kirodb import read_account_rows
from kiro_swap.usage import UsageCache

ARGS = ["chat", "--no-interactive", "hello"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.delenv("KSWAP_ALLOW_ROOT", raising=False)
    monkeypatch.setenv("KSWAP_ALLOW_ROOT", "1")
    w = make_world(tmp_path, monkeypatch, tags=("a", "b", "c"))
    monkeypatch.setenv("KSWAP_KIRO_CLI", str(w.cli))
    return w


def _kiro(world, *tokens: dict):
    merged: dict = {}
    for t in tokens:
        merged.update(t)
    make_exec_kiro(world.cli_dir, merged)


def _live_tag(world) -> str:
    return read_account_rows(world.db).auth_kv["kirocli:odic:token"].split("FAKE-ACCESS-")[1].split('"')[0]


def _ctx(world, **over):
    base = dict(store=world.store, cli=world.cli, base_env={**world.env, "XDG_DATA_HOME": str(paths.kiro_data_dir().parent)},
                cache=UsageCache(paths.cache_dir() / "usage.json"), ttl=300.0, notify=lambda m: notes.append(m))
    base.update(over)
    return retry.ExecContext(**base)


notes: list[str] = []


@pytest.fixture(autouse=True)
def _clear_notes():
    notes.clear()


def test_a_command_that_succeeds_runs_once_and_nothing_switches(world):
    _kiro(world, healthy("a"), healthy("b"), healthy("c"))

    assert retry.exec_with_retry(_ctx(world), ARGS) == 0

    assert [c["argv"] for c in user_calls(world.cli_dir)] == [ARGS] and _live_tag(world) == "a"
    assert notes == []


def test_a_credit_refusal_switches_with_best_and_runs_the_same_arguments_again(world):
    _kiro(world, exhausted("a"), healthy("b"), healthy("c"))

    code = retry.exec_with_retry(_ctx(world), ARGS)

    assert code == 0 and _live_tag(world) == "b"
    calls = user_calls(world.cli_dir)
    assert [c["argv"] for c in calls] == [ARGS, ARGS]  # as they came: no --resume
    assert [c["token"] for c in calls] == ["FAKE-ACCESS-a", "FAKE-ACCESS-b"]
    assert any("account 1" in n and "usage limit" in n for n in notes) and any("switched to account 2" in n for n in notes)
    assert world.store.load().active == 2


def test_each_account_is_tried_once_and_the_last_exit_code_is_returned(world):
    _kiro(world, exhausted("a"), exhausted("b"), exhausted("c"))

    code = retry.exec_with_retry(_ctx(world), ARGS)

    assert code == 1
    tokens = [c["token"] for c in user_calls(world.cli_dir)]
    assert sorted(tokens) == ["FAKE-ACCESS-a", "FAKE-ACCESS-b", "FAKE-ACCESS-c"]  # each exactly once
    assert any("no other account to try" in n for n in notes)


def test_it_goes_on_to_a_third_account(world):
    _kiro(world, exhausted("a"), exhausted("b"), healthy("c"))

    assert retry.exec_with_retry(_ctx(world), ARGS) == 0

    assert _live_tag(world) == "c" and len(user_calls(world.cli_dir)) == 3


@pytest.mark.parametrize("spec", [
    {"rc": 1, "stderr": "some other error\n"},  # exit 1 without the marker
    {"rc": 2, "stderr": "UsageLimitReachedError\n"},  # the marker with another exit code
])
def test_only_exit_one_with_the_marker_retries(world, spec):
    _kiro(world, {"FAKE-ACCESS-a": spec, "FAKE-ACCESS-b": {"rc": 0}})

    assert retry.exec_with_retry(_ctx(world), ARGS) == spec["rc"]

    assert len(user_calls(world.cli_dir)) == 1 and _live_tag(world) == "a"


def test_an_account_a_run_holds_is_not_chosen(world):
    _kiro(world, exhausted("a"), healthy("b"), healthy("c"))
    busy = world.store.load().accounts[2]

    with runs.RunLock(busy):
        assert retry.exec_with_retry(_ctx(world), ARGS) == 0

    assert _live_tag(world) == "c"


def test_when_every_other_account_is_busy_it_stops_with_the_failure(world):
    _kiro(world, exhausted("a"), healthy("b"), healthy("c"))
    roster = world.store.load()

    with runs.RunLock(roster.accounts[2]), runs.RunLock(roster.accounts[3]):
        assert retry.exec_with_retry(_ctx(world), ARGS) == 1

    assert _live_tag(world) == "a" and any("no other account" in n for n in notes)


def test_a_live_login_no_account_owns_is_not_switched(world):
    from helpers_db import sample_rows

    _kiro(world, exhausted("x"), healthy("b"))
    kirodb.swap_account_rows(world.db, lambda cur: sample_rows("x"))

    assert retry.exec_with_retry(_ctx(world), ARGS) == 1

    assert _live_tag(world) == "x" and any("not a managed account" in n for n in notes)


def test_a_switch_that_fails_reports_it_and_returns_the_exit_code(world, monkeypatch):
    _kiro(world, exhausted("a"), healthy("b"))
    monkeypatch.setattr(retry.switcher, "switch_to", lambda *a, **k: (_ for _ in ()).throw(ConfigError("boom")))

    assert retry.exec_with_retry(_ctx(world), ARGS) == 1

    assert any("could not switch" in n and "boom" in n for n in notes)


def test_switch_warnings_are_passed_on(world, monkeypatch):
    _kiro(world, exhausted("a"), healthy("b"))
    real = retry.switcher.switch_to

    def with_warning(*a, **k):
        from dataclasses import replace
        result = real(*a, **k)
        return replace(result, warnings=("something to know",))

    monkeypatch.setattr(retry.switcher, "switch_to", with_warning)

    assert retry.exec_with_retry(_ctx(world), ARGS) == 0
    assert "warning: something to know" in notes


def test_no_accounts_is_an_error_before_anything_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "empty"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    from kiro_swap.store import Store

    ctx = retry.ExecContext(Store(tmp_path / "empty"), tmp_path / "kiro-cli", {}, UsageCache(tmp_path / "u.json"), 300.0)
    with pytest.raises(ConfigError, match="No accounts"):
        retry.exec_with_retry(ctx, ARGS)


def test_the_switch_is_recorded_for_the_auto_cooldown(world):
    _kiro(world, exhausted("a"), healthy("b"))

    retry.exec_with_retry(_ctx(world), ARGS)

    state = autoswitch.read_json(paths.cache_dir() / autoswitch.STATE_FILE)
    assert state["from"] == 1 and state["to"] == 2 and state["lastSwitchAt"]


def test_the_real_usage_reading_of_the_refused_account_is_cached(world):
    _kiro(world, exhausted("a"), healthy("b"))

    retry.exec_with_retry(_ctx(world), ARGS)

    cached = UsageCache(paths.cache_dir() / "usage.json").get(world.store.load().accounts[1].fingerprint)
    assert cached is not None and cached.exhausted is True


def test_next_available_can_be_the_strategy(world):
    _kiro(world, exhausted("a"), healthy("b"), healthy("c"))

    assert retry.exec_with_retry(_ctx(world, strategy="next-available"), ARGS) == 0

    assert _live_tag(world) == "b"


# --- the pieces ---------------------------------------------------------------------------------------------


def _stdin_of(tmp_path, text: bytes) -> int:
    path = tmp_path / "stdin.txt"
    path.write_bytes(text)
    return os.open(path, os.O_RDONLY)


def test_the_retry_gets_the_same_standard_input_as_the_first_run(world, tmp_path):
    _kiro(world, exhausted("a", reads_stdin=True), healthy("b", reads_stdin=True))
    fd = _stdin_of(tmp_path, b"write a haiku\n")
    try:
        assert retry.exec_with_retry(_ctx(world, stdin_fd=fd), ARGS) == 0
    finally:
        os.close(fd)
    assert [c["stdin"] for c in user_calls(world.cli_dir)] == ["write a haiku\n", "write a haiku\n"]


def test_a_run_that_does_not_read_its_standard_input_still_ends(world, tmp_path):
    _kiro(world, healthy("a"))
    fd = _stdin_of(tmp_path, b"x" * 300_000)  # more than a pipe holds, and nobody reads it
    try:
        assert retry.exec_with_retry(_ctx(world, stdin_fd=fd), ARGS) == 0
    finally:
        os.close(fd)


def _pipe_with(data: bytes, *, keep_open: bool = False):
    """The read end of a pipe that holds `data` (the write end is closed unless `keep_open`)."""
    read_end, write_end = os.pipe()
    os.write(write_end, data)
    if keep_open:
        return read_end, write_end
    os.close(write_end)
    return read_end, None


def test_a_piped_standard_input_over_the_limit_is_cut_and_said(world, monkeypatch):
    monkeypatch.setattr(retry, "MAX_STDIN_BYTES", 10)
    _kiro(world, exhausted("a", reads_stdin=True), healthy("b", reads_stdin=True))
    fd, _ = _pipe_with(b"0123456789ABCDEF")
    try:
        retry.exec_with_retry(_ctx(world, stdin_fd=fd), ARGS)
    finally:
        os.close(fd)
    assert [c["stdin"] for c in user_calls(world.cli_dir)] == ["0123456789"] * 2
    assert any("larger than" in n for n in notes) and sum("larger than" in n for n in notes) == 1


def test_a_piped_standard_input_is_given_again_to_the_retry(world):
    _kiro(world, exhausted("a", reads_stdin=True), healthy("b", reads_stdin=True))
    fd, _ = _pipe_with(b"write a haiku\n")
    try:
        assert retry.exec_with_retry(_ctx(world, stdin_fd=fd), ARGS) == 0
    finally:
        os.close(fd)
    assert [c["stdin"] for c in user_calls(world.cli_dir)] == ["write a haiku\n"] * 2


def test_a_regular_file_as_standard_input_is_not_read_ahead_or_cut(world, tmp_path, monkeypatch):
    """A file is not teed: the child reads it, and the retry starts again from where the first run began."""
    monkeypatch.setattr(retry, "MAX_STDIN_BYTES", 10)
    _kiro(world, exhausted("a", reads_stdin=True), healthy("b", reads_stdin=True))
    fd = _stdin_of(tmp_path, b"0123456789ABCDEF")
    os.lseek(fd, 4, os.SEEK_SET)  # the caller had already read 4 bytes
    try:
        retry.exec_with_retry(_ctx(world, stdin_fd=fd), ARGS)
    finally:
        os.close(fd)
    assert [c["stdin"] for c in user_calls(world.cli_dir)] == ["456789ABCDEF"] * 2
    assert not any("larger than" in n for n in notes)


def test_a_regular_file_the_child_does_not_read_is_left_where_it_was(world, tmp_path):
    """`while read l; do kswap exec ...; done < list.txt` keeps its place when the child takes its prompt from argv."""
    _kiro(world, healthy("a"))
    fd = _stdin_of(tmp_path, b"line 1\nline 2\n")
    os.lseek(fd, 7, os.SEEK_SET)
    try:
        assert retry.exec_with_retry(_ctx(world, stdin_fd=fd), ARGS) == 0
        assert os.lseek(fd, 0, os.SEEK_CUR) == 7
    finally:
        os.close(fd)


def test_run_child_does_not_wait_for_a_descendant_that_holds_the_standard_input_open(tmp_path):
    """The child exits, a descendant keeps the read end of its stdin: the feeder must not block `run_child`."""
    script = tmp_path / "leaves-a-holder"
    script.write_text(f"#!{sys.executable}\nimport subprocess, sys\n"
                      f"subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(4)'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n")
    script.chmod(0o755)
    read_end, write_end = _pipe_with(b"", keep_open=True)
    writer = threading.Thread(target=lambda: (os.write(write_end, b"x" * 300_000), os.close(write_end)), daemon=True)
    writer.start()
    tee = retry.StdinTee(read_end)
    started = time.monotonic()
    try:
        code, _tail = retry.run_child([str(script)], {}, tee)
    finally:
        os.close(read_end)
    assert code == 0 and time.monotonic() - started < 3.0


def test_a_terminal_is_left_to_the_child(world, monkeypatch):
    _kiro(world, healthy("a"))
    monkeypatch.setattr(retry.os, "isatty", lambda fd: True)
    seen = []
    ctx = _ctx(world, child=lambda argv, env, stdin: seen.append(stdin) or (0, ""))
    assert retry.exec_with_retry(ctx, ARGS) == 0 and seen == [None]


def test_hit_limit_needs_exit_one_and_the_name_even_inside_color_codes():
    assert retry.hit_limit(1, "x\x1b[31mUsageLimitReachedError\x1b[0m") is True
    assert retry.hit_limit(0, "UsageLimitReachedError") is False
    assert retry.hit_limit(1, "other") is False


def test_run_child_passes_stderr_through_and_keeps_its_tail(capfd, tmp_path):
    script = tmp_path / "noisy"
    script.write_text(f"#!{sys.executable}\nimport sys\nsys.stderr.write('x' * 100000 + 'END')\nsys.exit(3)\n")
    script.chmod(0o755)

    code, tail = retry.run_child([str(script)], {}, None)

    assert code == 3 and tail.endswith("END") and len(tail) <= retry.TAIL_BYTES
    assert capfd.readouterr().err.endswith("END")  # all of it went through


def test_run_child_does_not_hang_when_the_reader_of_stderr_is_gone(tmp_path, monkeypatch):
    class Closed:
        def write(self, data):
            raise BrokenPipeError

        flush = write

    class Err:
        buffer = Closed()

    script = tmp_path / "noisy"
    script.write_text(f"#!{sys.executable}\nimport sys\nsys.stderr.write('x' * 300000 + 'END')\n")
    script.chmod(0o755)
    monkeypatch.setattr(retry.sys, "stderr", Err())

    code, tail = retry.run_child([str(script)], {}, None)  # would block on a full pipe if nobody drained it

    assert code == 0 and tail.endswith("END")


def test_run_child_reports_a_command_that_cannot_start(tmp_path):
    from kiro_swap.exceptions import KiroCliError

    with pytest.raises(KiroCliError, match="cannot run kiro-cli"):
        retry.run_child([str(tmp_path / "missing")], {}, None)


def test_run_child_waits_through_ctrl_c(tmp_path, monkeypatch):
    script = tmp_path / "quick"
    script.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(0.3)\n")
    script.chmod(0o755)
    real_wait = retry.subprocess.Popen.wait
    state = {"raised": False}

    def wait(self, *a, **k):
        if not state["raised"]:
            state["raised"] = True
            raise KeyboardInterrupt
        return real_wait(self, *a, **k)

    monkeypatch.setattr(retry.subprocess.Popen, "wait", wait)

    assert retry.run_child([str(script)], {}, None)[0] == 0


# --- the command line -----------------------------------------------------------------------------------------


def test_the_command_runs_end_to_end_and_forwards_stdout_stderr_and_the_exit_code(world, capfd):
    _kiro(world, exhausted("a"), healthy("b", rc=7, stderr="from b\n"))

    code = cli.main(["exec", "--", *ARGS])

    out, err = capfd.readouterr()
    assert code == 7 and "answer from b" in out
    assert "UsageLimitReachedError" in err and "from b" in err and "switched to account 2" in err


def test_exec_needs_arguments_after_the_double_dash(world, capsys):
    assert cli.main(["exec"]) == 2
    assert "after `--`" in capsys.readouterr().err


def test_exec_takes_the_strategy_flag_and_no_account(world, capsys):
    assert cli.main(["exec", "--strategy", "best", "x", "--", "chat"]) == 2  # 'x' is not an operand of exec
    assert cli.main(["list", "--strategy", "best"]) == 2
    assert "--strategy only applies" in capsys.readouterr().err


def test_exec_with_the_next_available_strategy_end_to_end(world, capfd):
    _kiro(world, exhausted("a"), healthy("b"))

    assert cli.main(["exec", "--strategy", "next-available", "--", *ARGS]) == 0
    assert _live_tag(world) == "b"


def test_the_backup_settings_reach_the_switch(world):
    import sqlite3

    _kiro(world, exhausted("a"), healthy("b"))

    retry.exec_with_retry(_ctx(world, backups={"backups_mode": "accounts"}), ARGS)

    (backup,) = (world.root / "backups").iterdir()
    conn = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
    try:
        assert {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")} == {"auth_kv", "state"}
    finally:
        conn.close()
