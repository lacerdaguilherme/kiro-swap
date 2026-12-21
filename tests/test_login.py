"""login: a new account from a temporary kiro-cli profile (TK-012 / ST-008)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace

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

from kiro_swap import login, paths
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
    assert call["pid_text"] == str(os.getpid())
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
    (folder / ".pid").write_text(str(pid))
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
