"""login: a new account from a temporary kiro-cli profile (TK-012 / ST-008)."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from dataclasses import replace
from pathlib import Path

import pytest
from helpers_db import sample_rows
from helpers_login import (
    login_calls,
    login_world,
    mixed_rows,
    relogin_rows,
    scratch_files,
    slot_bytes,
    state_bytes,
)
from helpers_switch import World

from kiro_swap import locking, login, paths
from kiro_swap.exceptions import ConfigError, KiroCliError, MixedTokenTypes, ValidationError
from kiro_swap.models import AccountRows

IDC_URL = "https://d-1234567890.awsapps.com/start"


def do_login(w: World, target: str | None = None, **kwargs):
    return login.run_login(w.store, target, cli=w.cli, env=w.env, **kwargs)


def new_world(tmp_path, monkeypatch, tag: str = "n", **kwargs) -> World:
    """Accounts a and b (active 1); the login yields a brand-new account `tag`."""
    return login_world(tmp_path, monkeypatch, sample_rows(tag), who_tag=tag, **kwargs)


# --- ST-008/AC-1: temporary profile, capture, the active account does not change -------------------


def test_st_008_ac_1_login_saves_a_new_account_and_leaves_the_active_one_and_the_real_database_alone(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)
    live_before = w.db.read_bytes()
    before = w.store.load()

    result = do_login(w)

    assert result.created is True and result.warnings == ()
    acct = result.account
    assert (acct.number, acct.email, acct.token_type) == (3, "n@example.com", "odic")
    assert acct.start_url == "https://n.example.invalid/start/#/" and acct.region == "us-east-2"
    assert acct.fingerprint == sample_rows("n").fingerprint and acct.kiro_cli_version == "3.13.0"
    assert acct.profile_arn == "arn:aws:codewhisperer:us-east-1:000000000000:profile/n"
    after = w.store.load()
    assert after.active == before.active == 1
    assert after.sequence == (1, 2, 3) and after.accounts[3] == acct
    assert {n: after.accounts[n] for n in (1, 2)} == {n: before.accounts[n] for n in (1, 2)}
    assert w.store.read_slot(acct) == sample_rows("n")
    assert w.db.read_bytes() == live_before


def test_st_008_ac_1_kiro_cli_login_runs_in_a_fresh_private_profile_with_a_pid_file(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)
    monkeypatch.setenv("KIRO_API_KEY", "fake-key")
    env = {**w.env, "KIRO_API_KEY": "fake-key", "XDG_DATA_HOME": str(tmp_path / "xdg")}

    login.run_login(w.store, None, cli=w.cli, env=env)

    (call,) = login_calls(w)
    assert call["argv"] == ["login"]
    assert call["xdg"].startswith(str(paths.scratch_dir() / "kswap-login-"))
    assert call["xdg_mode"] == 0o700
    assert call["pid_text"].split()[0] == str(os.getpid())
    assert call["pid_text"].split()[1:] == [login._start_time(os.getpid())]
    assert call["has_api_key"] is False
    (whoami_call,) = login_calls(w, "whoami")
    assert whoami_call["xdg"] == call["xdg"]  # the identity is read from the temporary profile


def test_st_008_ac_1_login_output_goes_to_the_terminal_and_never_into_the_result(tmp_path, monkeypatch, capfd):
    w = new_world(tmp_path, monkeypatch, login={"stdout": "OPEN-BROWSER-CODE-ABCD\n"})

    result = do_login(w)

    assert "OPEN-BROWSER-CODE-ABCD" in capfd.readouterr().out
    assert "OPEN-BROWSER-CODE-ABCD" not in json.dumps(result.to_dict())


def test_st_008_ac_1_interactive_runner_gets_the_argv_and_the_profile_environment(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)
    seen = []

    def runner(argv, env):
        seen.append((argv, env))
        return subprocess.run(argv, env=env, check=False).returncode

    do_login(w, interactive_runner=runner)

    ((argv, env),) = seen
    assert argv == [str(w.cli), "login"]
    assert env["XDG_DATA_HOME"].startswith(str(paths.scratch_dir())) and "KIRO_API_KEY" not in env


def test_st_008_ac_1_login_without_a_finished_login_saves_nothing(tmp_path, monkeypatch):
    w = login_world(tmp_path, monkeypatch, None, who_tag="n")
    before = state_bytes(w)

    with pytest.raises(KiroCliError, match="did not finish"):
        do_login(w)

    assert state_bytes(w) == before and scratch_files() == []


def test_st_008_ac_1_a_login_with_no_token_rows_is_not_a_finished_login(tmp_path, monkeypatch):
    w = login_world(tmp_path, monkeypatch, AccountRows(), who_tag="n")
    before = state_bytes(w)

    with pytest.raises(KiroCliError, match="did not finish"):
        do_login(w)

    assert state_bytes(w) == before and scratch_files() == []


def test_st_008_ac_1_a_login_with_two_token_types_is_refused_and_saves_nothing(tmp_path, monkeypatch):
    w = login_world(tmp_path, monkeypatch, mixed_rows("m"), who_tag="m")
    before = state_bytes(w)

    with pytest.raises(MixedTokenTypes):
        do_login(w)

    assert state_bytes(w) == before and scratch_files() == []


def test_st_008_ac_1_no_email_from_whoami_means_nothing_is_saved(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch, who_email=None)
    before = state_bytes(w)

    with pytest.raises(ValidationError, match="e-mail"):
        do_login(w)

    assert state_bytes(w) == before and scratch_files() == []


def test_st_008_ac_1_login_of_a_known_account_updates_its_slot_and_keeps_its_settings(tmp_path, monkeypatch):
    w = login_world(tmp_path, monkeypatch, relogin_rows("b"), who_tag="b")
    roster = w.store.load()
    kept = replace(roster.accounts[2], alias="second", disabled=True, priority=3, threshold=80.0)
    w.store.save(replace(roster, accounts={**roster.accounts, 2: kept}))
    slots_before = set(slot_bytes(w))

    result = do_login(w)

    assert result.created is False
    expected = replace(
        kept,
        fingerprint=relogin_rows("b").fingerprint,
        kiro_cli_version="3.13.0",
        profile_arn="arn:aws:codewhisperer:us-east-1:000000000000:profile/b",
    )
    assert result.account == expected and w.store.load().accounts[2] == expected
    assert w.store.read_slot(expected) == relogin_rows("b")
    assert set(slot_bytes(w)) == slots_before and w.store.load().active == 1


def test_st_008_ac_1_the_roster_stays_valid_when_the_account_was_alone_and_inactive(tmp_path, monkeypatch):
    w = login_world(tmp_path, monkeypatch, sample_rows("n"), who_tag="n", tags=())

    result = do_login(w)

    roster = w.store.load()
    assert (result.account.number, roster.sequence, roster.active) == (1, (1,), None)


# --- ST-008/AC-2: login ALVO must come back as the slot's account ---------------------------------


def test_st_008_ac_2_login_target_updates_the_slot_when_the_same_account_comes_back(tmp_path, monkeypatch):
    w = login_world(tmp_path, monkeypatch, relogin_rows("a"), who_tag="a", who_email="A@Example.COM")
    old = w.store.load().accounts[1]

    result = do_login(w, "1")

    new = w.store.load().accounts[1]
    assert result.created is False and result.account == new
    assert (new.number, new.id, new.email) == (1, old.id, "a@example.com")  # e-mail case is not a difference
    assert new.fingerprint == relogin_rows("a").fingerprint != old.fingerprint
    assert w.store.read_slot(new) == relogin_rows("a")


def test_st_008_ac_2_login_target_accepts_the_same_fingerprint_even_when_the_email_differs(tmp_path, monkeypatch):
    w = login_world(tmp_path, monkeypatch, sample_rows("a"), who_tag="a", who_email="renamed@example.com")

    result = do_login(w, "a@example.com")

    assert result.account.number == 1 and result.account.fingerprint == sample_rows("a").fingerprint


def test_st_008_ac_2_login_target_that_returns_another_account_changes_nothing(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)
    before = state_bytes(w)
    live_before = w.db.read_bytes()

    with pytest.raises(ConfigError, match="different account"):
        do_login(w, "1")

    assert state_bytes(w) == before and w.db.read_bytes() == live_before and scratch_files() == []


def test_st_008_ac_2_same_email_with_another_start_url_is_not_the_slot_account(tmp_path, monkeypatch):
    w = login_world(tmp_path, monkeypatch, sample_rows("z"), who_tag="z", who_email="a@example.com")
    before = state_bytes(w)

    with pytest.raises(ConfigError, match="different account"):
        do_login(w, "1")

    assert state_bytes(w) == before


def test_st_008_ac_2_an_unknown_target_fails_before_kiro_cli_runs(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)

    with pytest.raises(ConfigError):
        do_login(w, "nobody@example.com")

    assert login_calls(w) == [] and scratch_files() == []


def test_st_008_ac_2_the_target_slot_removed_while_logging_in_is_an_error(tmp_path, monkeypatch):
    w = login_world(tmp_path, monkeypatch, relogin_rows("a"), who_tag="a")

    def runner(argv, env):
        rc = subprocess.run(argv, env=env, check=False).returncode
        w.store.save(replace(w.store.load(), active=None, sequence=(2,), accounts={2: w.store.load().accounts[2]}))
        return rc

    with pytest.raises(ConfigError, match="changed"):
        do_login(w, "1", interactive_runner=runner)

    assert sorted(w.store.load().accounts) == [2] and scratch_files() == []


# --- ST-008/AC-3: flags ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({}, ["login"]),
        ({"license": "pro"}, ["login", "--license", "pro"]),
        ({"social": "google"}, ["login", "--social", "google"]),
        ({"social": "github", "use_device_flow": True}, ["login", "--social", "github", "--use-device-flow"]),
        (
            {"identity_provider": IDC_URL, "region": "us-east-2", "license": "free", "use_device_flow": True},
            ["login", "--license", "free", "--identity-provider", IDC_URL, "--region", "us-east-2", "--use-device-flow"],
        ),
        ({"identity_provider": IDC_URL + "/#/?region=eu-west-1"}, ["login", "--identity-provider", IDC_URL + "/#/?region=eu-west-1"]),
    ],
)
def test_st_008_ac_3_flags_are_passed_to_kiro_cli_login(tmp_path, monkeypatch, kwargs, expected):
    w = new_world(tmp_path, monkeypatch)

    do_login(w, **kwargs)

    (call,) = login_calls(w)
    assert call["argv"] == expected


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"identity_provider": IDC_URL}, "--region"),
        ({"identity_provider": "http://d-1.awsapps.com/start", "region": "us-east-1"}, "https"),
        ({"social": "facebook"}, "google"),
        ({"social": "google", "identity_provider": IDC_URL, "region": "us-east-1"}, "together"),
        ({"license": "--evil"}, "license"),
        ({"region": " "}, "region"),
        ({"alias": "9"}, "numeric"),
    ],
)
def test_st_008_ac_3_a_bad_flag_is_refused_before_a_profile_is_created_or_kiro_cli_runs(tmp_path, monkeypatch, kwargs, message):
    w = new_world(tmp_path, monkeypatch)

    with pytest.raises(ValidationError, match=message):
        do_login(w, **kwargs)

    assert login_calls(w) == [] and not paths.scratch_dir().exists()


def test_st_008_ac_3_region_may_come_from_the_start_url_or_the_flag(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)

    do_login(w, identity_provider="https://d-1234567890.us-east-2.awsapps.com/start")

    assert login_calls(w)[0]["argv"][-2:] == ["--identity-provider", "https://d-1234567890.us-east-2.awsapps.com/start"]


def test_st_008_ac_3_alias_is_normalised_and_saved_with_the_account_not_sent_to_kiro_cli(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)

    result = do_login(w, alias="Work")

    assert result.account.alias == "work" and w.store.load().accounts[3].alias == "work"
    assert "work" not in " ".join(login_calls(w)[0]["argv"]).lower()


def test_st_008_ac_3_an_alias_in_use_by_another_account_saves_nothing(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)
    roster = w.store.set_alias(w.store.load(), 2, "taken")
    w.store.save(roster)
    before = state_bytes(w)

    with pytest.raises(ConfigError, match="taken"):
        do_login(w, alias="Taken")

    assert state_bytes(w) == before and scratch_files() == []


def test_st_008_ac_3_an_alias_held_by_another_account_stops_a_targeted_login_before_it_starts(tmp_path, monkeypatch):
    w = login_world(tmp_path, monkeypatch, relogin_rows("a"), who_tag="a")
    w.store.save(w.store.set_alias(w.store.load(), 2, "taken"))

    with pytest.raises(ConfigError, match="taken"):
        do_login(w, "1", alias="taken")

    assert login_calls(w) == []


def test_st_008_ac_3_login_of_an_account_that_already_holds_the_alias_may_keep_it(tmp_path, monkeypatch):
    w = login_world(tmp_path, monkeypatch, relogin_rows("a"), who_tag="a")
    w.store.save(w.store.set_alias(w.store.load(), 1, "mine"))

    result = do_login(w, "1", alias="Mine")

    assert result.account.alias == "mine"


# --- ST-008/AC-4: the profile is removed; failure and cancellation leave no token ---------------------


def test_st_008_ac_4_the_temporary_profile_is_removed_after_a_successful_login(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)

    do_login(w)

    (call,) = login_calls(w)
    assert call["xdg"] and not os.path.exists(call["xdg"]) and scratch_files() == []


def test_st_008_ac_4_a_failed_kiro_cli_login_leaves_no_token_on_disk_and_prints_no_output(tmp_path, monkeypatch, capfd):
    w = new_world(tmp_path, monkeypatch, login={"rc": 3, "stderr": "SECRET-LOGIN-OUTPUT\n"})
    before = state_bytes(w)
    live_before = w.db.read_bytes()

    with pytest.raises(KiroCliError) as excinfo:
        do_login(w)

    assert "3" in str(excinfo.value) and "SECRET-LOGIN-OUTPUT" not in str(excinfo.value)
    assert scratch_files() == [] and state_bytes(w) == before and w.db.read_bytes() == live_before
    assert "SECRET-LOGIN-OUTPUT" in capfd.readouterr().err  # it went straight to the terminal


def test_st_008_ac_4_ctrl_c_during_login_removes_the_profile_and_saves_nothing(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)
    before = state_bytes(w)
    profiles = []

    def runner(argv, env):
        subprocess.run(argv, env=env, check=False)  # the login wrote its token into the profile
        profiles.append(env["XDG_DATA_HOME"])
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        do_login(w, interactive_runner=runner)

    assert profiles and not os.path.exists(profiles[0]) and scratch_files() == []
    assert state_bytes(w) == before


def test_st_008_ac_4_a_login_that_runs_too_long_is_killed_and_its_profile_removed(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch, login={"sleep": 30})

    with pytest.raises(KiroCliError, match="timed out"):
        do_login(w, timeout=0.5)

    assert scratch_files() == []


def test_st_008_ac_4_a_missing_kiro_cli_removes_the_profile(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)

    with pytest.raises(KiroCliError, match="cannot run"):
        login.run_login(w.store, None, cli=tmp_path / "no-such-kiro-cli", env=w.env)

    assert scratch_files() == []


def test_st_008_ac_4_the_profile_lives_under_scratch_parent_when_given(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)
    parent = tmp_path / "elsewhere"

    do_login(w, scratch_parent=parent)

    (call,) = login_calls(w)
    assert call["xdg"].startswith(str(parent / "kswap-login-")) and list(parent.iterdir()) == []
    assert not paths.scratch_dir().exists()


def test_st_008_ac_4_a_profile_that_cannot_be_removed_is_reported_as_a_warning(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)
    monkeypatch.setattr(login, "_remove_profile", lambda path: False)

    result = do_login(w)

    assert len(result.warnings) == 1 and "temporary profile" in result.warnings[0]
    assert sample_rows("n").fingerprint not in result.warnings[0]


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _profile(parent, name: str, pid: int) -> str:
    folder = parent / name
    folder.mkdir(parents=True, mode=0o700)
    (folder / ".pid").write_text(" ".join(filter(None, (str(pid), login._start_time(pid)))))
    (folder / "kiro-cli").mkdir()
    (folder / "kiro-cli" / "data.sqlite3").write_text("FAKE-LEFTOVER-TOKEN")
    return str(folder)


def test_st_008_ac_4_sweep_removes_profiles_of_dead_processes_and_keeps_the_rest(tmp_path):
    parent = tmp_path / "scratch"
    parent.mkdir()
    dead = _profile(parent, "kswap-login-dead", _dead_pid())
    alive = _profile(parent, "kswap-login-alive", os.getpid())
    foreign_name = _profile(parent, "other-dead", _dead_pid())
    (parent / "kswap-login-nopid").mkdir()
    (parent / "kswap-login-garbage").mkdir()
    (parent / "kswap-login-garbage" / ".pid").write_text("not-a-pid")

    removed = login.sweep_orphans(parent)

    assert removed == 1
    assert not os.path.exists(dead)
    assert os.path.exists(alive) and os.path.exists(foreign_name)
    assert (parent / "kswap-login-nopid").exists() and (parent / "kswap-login-garbage").exists()


def test_st_008_ac_4_sweep_never_follows_a_symlink(tmp_path, monkeypatch):
    parent = tmp_path / "scratch"
    parent.mkdir()
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / ".pid").write_text(str(_dead_pid()))
    (victim / "keep.txt").write_text("precious")
    (parent / "kswap-login-link").symlink_to(victim, target_is_directory=True)
    attempted = []
    monkeypatch.setattr(login, "_remove_profile", lambda path: attempted.append(path) or True)

    removed = login.sweep_orphans(parent)

    assert removed == 0 and attempted == [] and (victim / "keep.txt").read_text() == "precious" and (victim / ".pid").exists()


def test_st_008_ac_4_sweep_never_removes_a_profile_that_belongs_to_another_owner(tmp_path, monkeypatch):
    parent = tmp_path / "scratch"
    parent.mkdir()
    other = _profile(parent, "kswap-login-theirs", _dead_pid())
    monkeypatch.setattr(login.os, "getuid", lambda: os.stat(other).st_uid + 1)

    assert login.sweep_orphans(parent) == 0 and os.path.exists(other)


def test_st_008_ac_4_sweep_keeps_a_profile_whose_process_exists_but_is_not_ours(tmp_path, monkeypatch):
    parent = tmp_path / "scratch"
    parent.mkdir()
    other = _profile(parent, "kswap-login-busy", 1)  # pid 1 is alive; signalling it is not allowed
    assert login.sweep_orphans(parent) == 0 and os.path.exists(other)


def test_st_008_ac_4_sweep_with_no_scratch_directory_is_zero(tmp_path):
    assert login.sweep_orphans(tmp_path / "nothing-here") == 0


def test_st_008_ac_4_a_new_login_sweeps_orphans_first(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)
    paths.scratch_dir().mkdir(parents=True)
    orphan = _profile(paths.scratch_dir(), "kswap-login-old", _dead_pid())

    do_login(w)

    assert not os.path.exists(orphan) and scratch_files() == []


def test_st_008_ac_4_the_result_json_has_the_schema_version_and_no_secret(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch, tag="n", login={"stdout": "browser code\n"})

    doc = do_login(w, alias="work").to_dict()

    text = json.dumps(doc)
    assert doc["schemaVersion"] == 1 and doc["created"] is True and doc["warnings"] == []
    assert doc["account"]["number"] == 3 and doc["account"]["email"] == "n@example.com"
    assert doc["account"]["alias"] == "work"
    for secret in ("FAKE-ACCESS", "FAKE-REFRESH", "client_secret", "fake-client", "access_token"):
        assert secret not in text



@pytest.mark.parametrize("target, tag, rows", [(None, "n", sample_rows("n")), ("1", "a", relogin_rows("a"))])
def test_st_008_ac_4_a_roster_that_cannot_be_written_leaves_no_new_slot_and_restores_the_old_one(
    tmp_path, monkeypatch, target, tag, rows
):
    w = login_world(tmp_path, monkeypatch, rows, who_tag=tag)
    roster_before = w.store.sequence_path.read_bytes()
    slots_before = {a.id: w.store.read_slot(a) for a in w.store.load().accounts.values()}

    def broken_save(roster):
        raise OSError("disk full")

    monkeypatch.setattr(w.store, "save", broken_save)
    with pytest.raises(OSError):
        do_login(w, target)

    assert w.store.sequence_path.read_bytes() == roster_before and scratch_files() == []
    assert set(slot_bytes(w)) == {f"{slot_id}.json" for slot_id in slots_before}
    assert {a.id: w.store.read_slot(a) for a in w.store.load().accounts.values()} == slots_before


def test_st_008_ac_4_sweep_keeps_a_profile_with_a_nonsense_pid(tmp_path):
    parent = tmp_path / "scratch"
    parent.mkdir()
    zero = _profile(parent, "kswap-login-zero", 0)
    negative = _profile(parent, "kswap-login-negative", -5)

    assert login.sweep_orphans(parent) == 0 and os.path.exists(zero) and os.path.exists(negative)


def test_st_008_ac_4_a_profile_whose_pid_file_cannot_be_written_is_removed_at_once(tmp_path, monkeypatch):
    parent = tmp_path / "scratch"

    def refuse(*args, **kwargs):
        raise OSError("no space left")

    monkeypatch.setattr(login.os, "fdopen", refuse)
    with pytest.raises(OSError):
        login._new_profile(parent)

    assert list(parent.iterdir()) == []


# --- ST-008/AC-4: SIGTERM and SIGHUP end the login like Ctrl-C, so the profile with the token is deleted --------

_CHILD = textwrap.dedent(
    """
    import sys, time
    sys.path[:0] = [{src!r}, {tests!r}]
    from pathlib import Path
    from helpers_db import make_db, sample_rows
    from kiro_swap import login
    from kiro_swap.store import Store
    def runner(argv, env):
        folder = Path(env["XDG_DATA_HOME"]) / "kiro-cli"; folder.mkdir(parents=True)
        make_db(folder / "data.sqlite3", sample_rows("n"), machine=False)   # a token is on disk now
        Path(sys.argv[2]).write_text("ready"); time.sleep(60); return 0
    login.run_login(Store(Path(sys.argv[1])), cli=Path("/bin/true"), env={{"PATH": "/usr/bin"}}, interactive_runner=runner)
    """
).format(src=str(Path(login.__file__).parents[1]), tests=str(Path(__file__).parent))


def _signal_a_login_in_progress(tmp_path, sig) -> tuple[int, list[Path]]:
    root, ready = tmp_path / "kswap", tmp_path / "ready"
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", _CHILD, str(root), str(ready)],
        env={"KSWAP_HOME": str(root), "PATH": "/usr/bin"},
        stderr=subprocess.DEVNULL,
    )
    for _ in range(100):
        if ready.exists():
            break
        time.sleep(0.1)
    assert ready.exists()
    child.send_signal(sig)
    code = child.wait(10)
    return code, list((root / "scratch").glob("kswap-login-*"))


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_st_008_ac_4_a_signal_during_login_deletes_the_profile_that_holds_the_new_token(tmp_path, sig):
    code, left = _signal_a_login_in_progress(tmp_path, sig)

    assert left == [], f"token left on disk: {[str(p / 'kiro-cli' / 'data.sqlite3') for p in left]}"
    assert code != 0


def test_st_008_ac_4_the_signal_handlers_exist_only_during_the_login_and_the_old_ones_come_back(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)
    sentinel = lambda signum, frame: None  # noqa: E731
    before = {sig: signal.signal(sig, sentinel) for sig in (signal.SIGTERM, signal.SIGHUP)}
    inside = {}

    def runner(argv, env):
        inside.update({sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGHUP)})
        return 0  # no login happened: run_login fails, and that is fine here

    try:
        with pytest.raises(KiroCliError):
            do_login(w, interactive_runner=runner)
        after = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGHUP)}
    finally:
        for sig, handler in before.items():
            signal.signal(sig, handler or signal.SIG_DFL)

    assert all(handler is not sentinel and callable(handler) for handler in inside.values())
    assert after == {signal.SIGTERM: sentinel, signal.SIGHUP: sentinel}


def test_st_008_ac_4_sigterm_in_the_main_thread_ends_the_login_as_system_exit_and_removes_the_profile(tmp_path, monkeypatch):
    w = new_world(tmp_path, monkeypatch)
    seen = {}

    def runner(argv, env):
        seen["xdg"] = env["XDG_DATA_HOME"]
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(0.5)
        return 0

    outside = signal.signal(signal.SIGTERM, lambda signum, frame: None)  # a test must never be killed by its own signal
    try:
        with pytest.raises(SystemExit) as exc:
            do_login(w, interactive_runner=runner)
    finally:
        signal.signal(signal.SIGTERM, outside)

    assert exc.value.code == 128 + signal.SIGTERM
    assert not os.path.exists(seen["xdg"]) and scratch_files() == []


def test_st_008_ac_4_a_login_outside_the_main_thread_leaves_the_handlers_alone(tmp_path, monkeypatch):
    import threading

    w = new_world(tmp_path, monkeypatch)
    before = signal.getsignal(signal.SIGTERM)
    result: list = []
    thread = threading.Thread(target=lambda: result.append(do_login(w)))

    thread.start()
    thread.join(20)

    assert result and signal.getsignal(signal.SIGTERM) == before


def test_st_008_ac_4_a_profile_that_cannot_be_removed_after_an_error_is_announced_on_stderr(tmp_path, monkeypatch, capsys):
    w = new_world(tmp_path, monkeypatch)
    monkeypatch.setattr(login, "_remove_profile", lambda path: False)

    with pytest.raises(KiroCliError):
        do_login(w, interactive_runner=lambda argv, env: 3)

    err = capsys.readouterr().err
    assert "could not remove the temporary login profile" in err and "delete it by hand" in err


# --- ST-008/AC-4: the pid-file holds the process start time, so a reused pid is an orphan ----------------------------


def test_st_008_ac_4_a_profile_whose_pid_was_reused_by_another_process_is_swept(tmp_path):
    parent = tmp_path / "scratch"
    parent.mkdir()
    reused = parent / "kswap-login-reused"
    reused.mkdir(mode=0o700)
    (reused / ".pid").write_text("1 0")  # pid 1 is alive, but it did not start at tick 0: not the kswap that wrote this
    (reused / "token").write_text("FAKE")

    assert login.sweep_orphans(parent) == 1 and not reused.exists()


def test_st_008_ac_4_a_pid_file_without_a_start_time_does_not_keep_a_profile_alive(tmp_path):
    parent = tmp_path / "scratch"
    parent.mkdir()
    old = parent / "kswap-login-old"
    old.mkdir(mode=0o700)
    (old / ".pid").write_text("1")

    assert login.sweep_orphans(parent) == 1


def test_st_008_ac_4_the_process_that_wrote_the_pid_file_keeps_its_profile(tmp_path):
    parent = tmp_path / "scratch"
    profile = login._new_profile(parent)

    assert login.sweep_orphans(parent) == 0 and profile.is_dir()
    pid_text = (profile / ".pid").read_text().split()
    assert pid_text == [str(os.getpid()), login._start_time(os.getpid())]


def test_st_008_ac_4_the_start_time_is_field_22_even_when_the_process_name_has_spaces_and_parens(monkeypatch):
    fake = "4242 (my (odd) name) S " + " ".join(str(n) for n in range(4, 22)) + " 987654 23 24"
    fields = fake.rpartition(")")[2].split()
    assert fields[19] == "987654"
    monkeypatch.setattr(login.Path, "read_text", lambda self, *a, **k: fake)
    assert login._start_time(4242) == "987654"


def test_st_008_ac_4_the_start_time_is_none_for_a_process_that_does_not_exist():
    assert login._start_time(2**22 + 12345) is None


# --- ST-008/AC-3: --region is demanded unless the start URL really carries a region ------------------------------


@pytest.mark.parametrize(
    "url",
    ["https://my-org-prod-1.awsapps.com/start", "https://d-1.awsapps.com/start", "https://us-1.awsapps.com/start",
     "https://my-org-1.awsapps.com/start", "https://d-1.awsapps.com/start?region=my-org-prod-1"],
)
def test_st_008_ac_3_a_host_that_only_looks_like_a_region_does_not_replace_the_region_flag(url):
    with pytest.raises(ValidationError, match="--region"):
        login.login_args(identity_provider=url, region=None, license=None, social=None, use_device_flow=False)


@pytest.mark.parametrize(
    "url",
    ["https://d-1.us-east-2.awsapps.com/start", "https://d-1.awsapps.com/start?region=eu-west-1",
     "https://d-1.awsapps.com/start/#/?region=ap-southeast-1", "https://d-1.us-gov-west-1.awsapps.com/start"],
)
def test_st_008_ac_3_a_real_region_in_the_host_or_the_query_makes_the_flag_optional(url):
    assert login.login_args(identity_provider=url, region=None, license=None, social=None, use_device_flow=False) == [
        "login", "--identity-provider", url
    ]


# --- ST-008/AC-1: slot and roster are written while the kswap file lock is held -----------------------------------------


def test_st_008_ac_1_login_writes_slot_and_roster_while_the_file_lock_is_held(tmp_path, monkeypatch):
    w = login_world(tmp_path, monkeypatch, relogin_rows("a"), who_tag="a")
    held = {"now": False, "at_write": None, "at_save": None}

    class Spy(locking.FileLock):
        def __enter__(self):
            held["now"] = True
            return super().__enter__()

        def __exit__(self, *exc_info):
            held["now"] = False
            return super().__exit__(*exc_info)

    real_write, real_save = type(w.store).write_slot, type(w.store).save
    monkeypatch.setattr(login, "FileLock", Spy)
    monkeypatch.setattr(type(w.store), "write_slot", lambda self, *a, **k: (held.__setitem__("at_write", held["now"]), real_write(self, *a, **k))[1])
    monkeypatch.setattr(type(w.store), "save", lambda self, r: (held.__setitem__("at_save", held["now"]), real_save(self, r))[1])

    do_login(w)

    assert held["at_write"] is True and held["at_save"] is True


# --- ST-008/AC-2: a kill between the slot and the roster of a login leaves a state `login` repairs ---------------------


def test_st_008_ac_2_a_kill_between_slot_and_roster_names_the_repair_and_login_repairs_it(tmp_path, monkeypatch):
    w = login_world(tmp_path, monkeypatch, relogin_rows("a"), who_tag="a")
    real_save = type(w.store).save
    pid = os.fork()
    if pid == 0:
        try:
            monkeypatch.setattr(type(w.store), "save", lambda self, r: os._exit(9))
            do_login(w, "1")
        finally:
            os._exit(0)
    _, status = os.waitpid(pid, 0)
    assert os.WEXITSTATUS(status) == 9
    monkeypatch.setattr(type(w.store), "save", real_save)

    roster = w.store.load()
    slot_file = w.root / "credentials" / f"{roster.accounts[1].id}.json"
    assert json.loads(slot_file.read_text())["rows"] == relogin_rows("a").to_dict()  # the new token is in the slot
    assert roster.accounts[1].fingerprint != relogin_rows("a").fingerprint  # the roster did not follow
    with pytest.raises(Exception, match=r"kswap login 1"):
        w.store.read_slot(roster.accounts[1])

    do_login(w, "1")  # the repair the message names

    assert w.store.load().accounts[1].fingerprint == relogin_rows("a").fingerprint
    assert w.store.read_slot(w.store.load().accounts[1]) == relogin_rows("a")
