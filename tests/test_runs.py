"""runs: `kswap run`, kiro-cli as one account in one process (FR-14, UC-15). Fake kiro-cli, temporary directories."""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import threading
from dataclasses import replace

import pytest
from helpers_db import sample_rows
from helpers_run import child_calls, configure, make_run_kiro
from helpers_switch import make_world

from kiro_swap import accounts, kirodb, paths, runs, switcher
from kiro_swap.exceptions import AccountBusy, KiroCliError, KswapError, StoreError

LATER = "2031-06-01T00:00:00.000000000Z"
EARLIER = "2029-01-01T00:00:00.000000000Z"


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    w.cli = make_run_kiro(w.cli_dir)
    monkeypatch.chdir(tmp_path)
    return w


def go(world, number: int, *args: str, runner=None):
    account = world.store.load().accounts[number]
    return runs.run_account(world.store, account, args, cli=world.cli, base_env=os.environ, runner=runner)


def profile_db(world, number: int):
    return runs.profile_dir(world.store.load().accounts[number]) / "xdg" / "kiro-cli" / "data.sqlite3"


def live_fp(world):
    return kirodb.read_account_rows(world.db).fingerprint


# ---- which login the child gets ----


def test_the_live_account_runs_on_the_live_login_with_no_profile(world, tmp_path):
    result = go(world, 1, "chat", "--no-interactive", "hi")

    call = child_calls(world.cli_dir)[0]
    assert (result.exit_code, result.mode) == (0, "live")
    assert call["argv"] == ["chat", "--no-interactive", "hi"] and call["xdg"] == str(tmp_path / "xdg")
    assert call["access_token"] == "FAKE-ACCESS-a"
    assert not paths.profiles_dir().joinpath(world.store.load().accounts[1].id).exists()


def test_another_account_runs_in_its_own_profile_and_the_live_login_stays(world, tmp_path):
    result = go(world, 2, "chat")

    call = child_calls(world.cli_dir)[-1]
    profile = runs.profile_dir(world.store.load().accounts[2])
    assert (result.exit_code, result.mode) == (0, "profile")
    assert call["xdg"] == str(profile / "xdg") and call["access_token"] == "FAKE-ACCESS-b"
    assert live_fp(world) == sample_rows("a").fingerprint
    assert stat.S_IMODE(profile.stat().st_mode) == 0o700 and stat.S_IMODE(profile.parent.stat().st_mode) == 0o700


def test_the_child_runs_in_the_users_directory_and_the_exit_code_is_its_own(world, tmp_path):
    configure(world.cli_dir, rc=7)
    work = tmp_path / "work"
    work.mkdir()
    os.chdir(work)

    result = go(world, 2, "chat")

    assert result.exit_code == 7 and child_calls(world.cli_dir)[-1]["cwd"] == str(work)


def test_the_environment_is_clean_but_keeps_the_users_colors(world, monkeypatch):
    monkeypatch.setenv("KIRO_API_KEY", "FAKE-KEY")
    monkeypatch.delenv("NO_COLOR", raising=False)
    go(world, 2, "chat")
    monkeypatch.setenv("NO_COLOR", "yes")
    go(world, 2, "chat")

    first, second = child_calls(world.cli_dir)[-2:]
    assert (first["api_key"], first["no_color"], second["no_color"]) == (False, None, "yes")


def test_the_profile_is_reused_and_a_second_run_does_not_ask_kiro_cli_for_a_database_again(world):
    go(world, 2, "a")
    go(world, 2, "b")

    assert [c["argv"] for c in child_calls(world.cli_dir)] == [["a"], ["b"]]  # whoami (database creation) is not logged


# ---- the refreshed token comes back to the slot ----


def test_a_refreshed_token_is_written_back_to_the_slot(world):
    configure(world.cli_dir, refresh={"expires_at": LATER, "access_token": "FAKE-NEW-ACCESS"})

    result = go(world, 2, "chat")

    slot = world.store.read_slot(world.store.load().accounts[2])
    assert json.loads(slot.auth_kv["kirocli:odic:token"])["access_token"] == "FAKE-NEW-ACCESS"
    assert result.warnings == () and live_fp(world) == sample_rows("a").fingerprint


def test_an_unchanged_login_leaves_the_slot_alone(world):
    account = world.store.load().accounts[2]
    before = world.store.read_slot(account)
    go(world, 2, "chat")

    assert world.store.read_slot(account) == before


def test_a_token_that_expires_earlier_than_the_slots_is_not_written_back(world):
    account = world.store.load().accounts[2]
    before = world.store.read_slot(account)
    configure(world.cli_dir, refresh={"expires_at": EARLIER})

    result = go(world, 2, "chat")

    assert world.store.read_slot(account) == before
    assert len(result.warnings) == 1 and "not saved to account 2" in result.warnings[0]


def test_a_login_of_another_account_inside_the_profile_goes_to_unclaimed(world):
    account = world.store.load().accounts[2]
    before = world.store.read_slot(account)
    configure(world.cli_dir, login_as="stranger")

    result = go(world, 2, "chat")

    assert world.store.read_slot(account) == before
    assert "kept in unclaimed" in result.warnings[0] and len(world.store.list_unclaimed()) == 1


def test_the_write_back_runs_even_when_the_child_cannot_be_started(world):
    def boom(argv, env):
        raise KiroCliError("cannot run kiro-cli: nope")

    with pytest.raises(KiroCliError):
        go(world, 2, "chat", runner=boom)

    assert profile_db(world, 2).is_file()


def test_a_later_token_left_in_the_profile_by_a_killed_run_is_saved_to_the_slot_first(world):
    go(world, 2, "chat")  # creates the profile
    token = json.loads(kirodb.read_account_rows(profile_db(world, 2)).auth_kv["kirocli:odic:token"])
    token.update(expires_at=LATER, access_token="FAKE-LEFTOVER")
    kirodb.swap_account_rows(profile_db(world, 2), lambda rows: replace(rows, auth_kv={**rows.auth_kv, "kirocli:odic:token": json.dumps(token)}))

    go(world, 2, "chat")

    slot = world.store.read_slot(world.store.load().accounts[2])
    assert json.loads(slot.auth_kv["kirocli:odic:token"])["access_token"] == "FAKE-LEFTOVER"
    assert child_calls(world.cli_dir)[-1]["access_token"] == "FAKE-LEFTOVER"


def test_an_older_token_in_the_profile_is_replaced_by_the_slots(world):
    go(world, 2, "chat")
    token = json.loads(kirodb.read_account_rows(profile_db(world, 2)).auth_kv["kirocli:odic:token"])
    token.update(expires_at=EARLIER, access_token="FAKE-STALE")
    kirodb.swap_account_rows(profile_db(world, 2), lambda rows: replace(rows, auth_kv={**rows.auth_kv, "kirocli:odic:token": json.dumps(token)}))

    go(world, 2, "chat")

    assert child_calls(world.cli_dir)[-1]["access_token"] == "FAKE-ACCESS-b"


def test_another_accounts_login_found_in_the_profile_is_kept_in_unclaimed_before_the_slot_goes_in(world):
    go(world, 2, "chat")
    kirodb.swap_account_rows(profile_db(world, 2), lambda rows: sample_rows("stranger"))

    go(world, 2, "chat")

    assert len(world.store.list_unclaimed()) == 1
    assert child_calls(world.cli_dir)[-1]["access_token"] == "FAKE-ACCESS-b"


def test_a_profile_without_a_login_gets_the_slots(world):
    go(world, 2, "chat")
    kirodb.swap_account_rows(profile_db(world, 2), lambda rows: replace(rows, auth_kv={}, state={}))

    go(world, 2, "chat")

    assert child_calls(world.cli_dir)[-1]["access_token"] == "FAKE-ACCESS-b"


def test_no_database_after_whoami_is_an_error_and_nothing_runs(world):
    configure(world.cli_dir, no_database=True)

    with pytest.raises(KiroCliError, match="did not create its database"):
        go(world, 2, "chat")

    assert child_calls(world.cli_dir) == []
    assert not paths.profiles_dir().joinpath(world.store.load().accounts[2].id + ".lock").exists() or not runs.holder(world.store.load().accounts[2])[0]


def test_a_failing_whoami_is_judged_by_the_database_it_leaves(world, monkeypatch):
    def failing(cli, env):
        raise KiroCliError("whoami exploded")

    monkeypatch.setattr(runs, "whoami", failing)

    with pytest.raises(KiroCliError, match="did not create its database"):
        go(world, 2, "chat")


# ---- the run lock ----


def test_while_a_run_is_in_progress_switch_remove_auto_and_a_second_run_refuse_the_account(world):
    seen: dict[str, object] = {}

    def inside(argv, env):
        account = world.store.load().accounts[2]
        seen["held"] = runs.holder(account)[0]
        seen["busy_set"] = runs.busy_accounts(world.store.load())
        with pytest.raises(AccountBusy):
            switcher.switch_to(world.store, target="2", cli=world.cli, env=world.env)
        with pytest.raises(AccountBusy):
            accounts.remove_account(world.store, "2", yes=True)
        with pytest.raises(AccountBusy, match="PID"):
            go(world, 2, "chat")
        seen["slot_still_there"] = world.store.read_slot(account) is not None
        return 0

    go(world, 2, "chat", runner=inside)

    assert seen == {"held": True, "busy_set": {2}, "slot_still_there": True}
    assert live_fp(world) == sample_rows("a").fingerprint
    account = world.store.load().accounts[2]
    assert runs.holder(account) == (False, None)
    runs.ensure_free(account)
    assert switcher.switch_to(world.store, target="2", cli=world.cli, env=world.env).switched


def test_switching_to_the_account_that_is_already_live_is_fine_during_its_live_run(world):
    seen = {}

    def inside(argv, env):
        seen["result"] = switcher.switch_to(world.store, target="1", cli=world.cli, env=world.env)
        return 0

    go(world, 1, "chat", runner=inside)

    assert seen["result"].reason == "already-active"


def test_other_accounts_are_not_blocked_by_a_run(world):
    seen = {}

    def inside(argv, env):
        seen["result"] = switcher.switch_to(world.store, target="3", cli=world.cli, env=world.env)
        return 0

    go(world, 2, "chat", runner=inside)

    assert seen["result"].switched


def test_the_lock_dies_with_the_process_that_held_it(world):
    account = world.store.load().accounts[2]
    code = (
        "import sys, time; sys.path.insert(0, %r)\n"
        "from kiro_swap import runs, models\n"
        "from kiro_swap.store import Store\n"
        "account = Store(%r).load().accounts[2]\n"
        "with runs.RunLock(account):\n    print('held', flush=True); time.sleep(60)\n"
    ) % (str(__import__("pathlib").Path(runs.__file__).parent.parent), str(world.root))
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, env=os.environ)
    try:
        assert child.stdout.readline().strip() == "held"
        busy, pid = runs.holder(account)
        assert (busy, pid) == (True, child.pid)
        with pytest.raises(AccountBusy, match=str(child.pid)):
            runs.ensure_free(account)
    finally:
        child.kill()
        child.wait()
    assert runs.holder(account) == (False, None)


def test_holder_without_a_lock_file_is_false_and_creates_nothing(world):
    assert runs.holder(world.store.load().accounts[3]) == (False, None)
    assert not paths.profiles_dir().exists()


def test_an_account_that_changed_while_starting_is_not_run(world):
    stale = replace(world.store.load().accounts[2], id="deadbeef")

    with pytest.raises(KswapError, match="changed while starting"):
        runs.run_account(world.store, stale, [], cli=world.cli, base_env=os.environ)

    assert child_calls(world.cli_dir) == []


# ---- sharing the runtime ----


def make_real_kiro_dir():
    real = paths.kiro_data_dir()
    (real / "runtime" / "3.13.0-abc").mkdir(parents=True)
    (real / "runtime" / "3.13.0-abc" / "tui.js").write_text("shared")
    (real / "run" / "turn-markers").mkdir(parents=True)
    (real / "run" / "chat-cli-3.13.0").write_text("binary")
    (real / "run" / ".chat-cli-3.13.0.heartbeat").write_text("")
    return real


def test_the_runtime_is_a_symlink_and_the_binary_a_hard_link_but_mutable_state_is_not_shared(world):
    real = make_real_kiro_dir()

    go(world, 2, "chat")

    mine = profile_db(world, 2).parent
    assert (mine / "runtime").is_symlink() and os.readlink(mine / "runtime") == str(real / "runtime")
    assert (mine / "run" / "chat-cli-3.13.0").stat().st_ino == (real / "run" / "chat-cli-3.13.0").stat().st_ino
    assert not (mine / "run" / ".chat-cli-3.13.0.heartbeat").exists() and not (mine / "run" / "turn-markers").exists()


def test_sharing_is_idempotent_and_relinks_a_dangling_runtime(world, tmp_path):
    real = make_real_kiro_dir()
    go(world, 2, "chat")
    mine = profile_db(world, 2).parent
    (mine / "runtime").unlink()
    os.symlink(tmp_path / "gone", mine / "runtime")

    go(world, 2, "chat")
    go(world, 2, "chat")

    assert os.readlink(mine / "runtime") == str(real / "runtime")


def test_a_runtime_the_profile_already_has_is_left_alone(world):
    make_real_kiro_dir()
    go(world, 2, "chat")
    mine = profile_db(world, 2).parent
    (mine / "runtime").unlink()
    (mine / "runtime").mkdir()
    (mine / "runtime" / "own").write_text("x")

    go(world, 2, "chat")

    assert not (mine / "runtime").is_symlink() and (mine / "runtime" / "own").exists()


def test_without_a_real_runtime_nothing_is_linked(world):
    go(world, 2, "chat")

    mine = profile_db(world, 2).parent
    assert not (mine / "runtime").exists() and not (mine / "run").exists()


def test_links_that_cannot_be_made_are_skipped_without_failing(world, monkeypatch):
    make_real_kiro_dir()

    def refuse(*a, **k):
        raise OSError("cross-device")

    monkeypatch.setattr(os, "link", refuse)
    monkeypatch.setattr(os, "symlink", refuse)

    assert go(world, 2, "chat").exit_code == 0
    assert not (profile_db(world, 2).parent / "runtime").exists()


def test_a_symlinked_real_runtime_is_not_followed(world, tmp_path):
    real = paths.kiro_data_dir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.symlink(elsewhere, real / "runtime")
    (real / "run").mkdir()
    os.symlink(elsewhere, real / "run" / "chat-cli-9")

    go(world, 2, "chat")

    mine = profile_db(world, 2).parent
    assert not (mine / "runtime").exists() and not (mine / "run" / "chat-cli-9").exists()


# ---- removing the profile ----


def test_remove_profile_deletes_the_profile_and_its_lock_but_never_the_shared_runtime(world):
    real = make_real_kiro_dir()
    go(world, 2, "chat")
    account = world.store.load().accounts[2]

    runs.remove_profile(account)

    assert not runs.profile_dir(account).exists() and not (paths.profiles_dir() / f"{account.id}.lock").exists()
    assert (real / "runtime" / "3.13.0-abc" / "tui.js").read_text() == "shared"
    assert (real / "run" / "chat-cli-3.13.0").read_text() == "binary"


def test_remove_profile_does_not_follow_a_symlinked_profile(world, tmp_path):
    account = world.store.load().accounts[2]
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep").write_text("x")
    paths.profiles_dir().mkdir(parents=True)
    os.symlink(victim, runs.profile_dir(account))

    runs.remove_profile(account)

    assert (victim / "keep").exists()


def test_removing_an_account_removes_its_profile_and_mappings(world, tmp_path):
    from kiro_swap import pathmap

    go(world, 2, "chat")
    account = world.store.load().accounts[2]
    pathmap.add(str(tmp_path), account)

    accounts.remove_account(world.store, "2", yes=True)

    assert not runs.profile_dir(account).exists() and pathmap.load() == {}


# ---- the real process runner ----


def test_inherit_terminal_returns_the_exit_code_and_128_plus_the_signal(tmp_path):
    assert runs.inherit_terminal([sys.executable, "-c", "raise SystemExit(5)"], os.environ) == 5
    assert runs.inherit_terminal([sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"], os.environ) == 137


def test_inherit_terminal_forwards_sigterm_to_the_child_and_restores_the_handlers():
    before = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP)
    threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGTERM)).start()

    code = runs.inherit_terminal([sys.executable, "-c", "import time; time.sleep(60)"], os.environ)

    assert code == 143 and (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP)) == before


def test_inherit_terminal_keeps_waiting_through_ctrl_c():
    threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGINT)).start()

    code = runs.inherit_terminal([sys.executable, "-c", "import time; time.sleep(1.2)"], os.environ)

    assert code == 0


def test_inherit_terminal_in_a_worker_thread_leaves_the_signals_alone():
    box = []
    worker = threading.Thread(target=lambda: box.append(runs.inherit_terminal([sys.executable, "-c", "pass"], os.environ)))
    worker.start()
    worker.join(20)

    assert box == [0]


def test_a_program_that_cannot_be_started_is_a_kiro_cli_error(tmp_path):
    with pytest.raises(KiroCliError, match="cannot run kiro-cli"):
        runs.inherit_terminal([str(tmp_path / "missing")], os.environ)


def _before_python_3_12(monkeypatch, failure=None):
    """`shutil.rmtree` as 3.10 and 3.11 have it: `onerror=` only (it then reports `failure`, if any)."""
    real = runs.shutil.rmtree

    def old_rmtree(path, ignore_errors=False, onerror=None):
        if failure is not None:
            onerror(os.unlink, str(path), (type(failure), failure, None))
            return None
        return real(path, ignore_errors, onerror)

    monkeypatch.setattr(runs.shutil, "rmtree", old_rmtree)


def test_remove_profile_works_without_the_onexc_argument_of_python_3_12(world, monkeypatch):
    go(world, 2, "chat")
    account = world.store.load().accounts[2]
    _before_python_3_12(monkeypatch)
    runs.remove_profile(account)
    assert not runs.profile_dir(account).exists()


def test_remove_profile_reports_a_failure_the_python_3_10_way_too(world, monkeypatch):
    go(world, 2, "chat")
    account = world.store.load().accounts[2]
    _before_python_3_12(monkeypatch, PermissionError(13, "Permission denied"))
    with pytest.raises(StoreError, match="Permission denied"):
        runs.remove_profile(account)
