"""cli: parser, dispatch and cross-flag validations (TK-010 / ST-006).

Every test calls main([...]) against a temporary KSWAP_HOME, database and fake kiro-cli.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from helpers_cli import (
    cli_world,
    fake_login_module,
    run,
    tty_stdin,
    tty_stdout,
    usage_with_remaining,
)
from helpers_data import bundle, entry, fake_tool, tool_calls, write_bundle
from helpers_db import make_db, sample_rows
from helpers_switch import rows_for

from kiro_swap import __version__, cli, cliparse, kirodb, listing, paths
from kiro_swap.exceptions import ConfigError, KiroCliError
from kiro_swap.models import Usage


def live_fingerprint(w) -> str | None:
    return kirodb.read_account_rows(w.db).fingerprint


# --- ST-006/AC-1: subcommands and legacy spellings -----------------------------------------------


@pytest.mark.parametrize(
    "legacy, canonical",
    [
        (["--list"], ["list"]),
        (["--status"], ["status"]),
        (["--switch"], ["switch"]),
        (["--switch-to", "2"], ["switch", "2"]),
        (["--switch-to", "2", "--force"], ["switch", "2", "--force"]),
        (["--add-account"], ["add"]),
        (["--add-account", "--slot", "3"], ["add", "--slot", "3"]),
        (["--remove-account", "2", "--yes"], ["remove", "2", "--yes"]),
        (["--disable-account", "2"], ["disable", "2"]),
        (["--enable-account", "2"], ["enable", "2"]),
        (["--login"], ["login"]),
        (["--login", "2"], ["login", "2"]),
        (["--export", "out.json"], ["export", "out.json"]),
        (["--export", "-", "--print-secrets"], ["export", "-", "--print-secrets"]),
        (["--import", "in.json"], ["import", "in.json"]),
        (["--purge"], ["purge"]),
        (["--upgrade"], ["upgrade"]),
        (["--json", "--list"], ["list", "--json"]),
        (["--debug", "--switch-to", "2"], ["switch", "2", "--debug"]),
        (["ls"], ["list"]),
        (["rm", "2"], ["remove", "2"]),
        (["update"], ["upgrade"]),
        (["list"], ["list"]),
        (["unclaimed", "--purge", "abc"], ["unclaimed", "--purge", "abc"]),
    ],
)
def test_st_006_ac_1_legacy_spellings_translate_to_the_subcommand_form(legacy, canonical):
    assert cliparse.translate(legacy) == canonical


@pytest.mark.parametrize("argv", [["--switch-to"], ["--switch-to", "--force"], ["--remove-account"], ["--export"]])
def test_st_006_ac_1_a_legacy_flag_that_needs_a_value_without_one_is_a_usage_error(tmp_path, monkeypatch, capsys, argv):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, *argv)

    assert got.code == 2 and f"{argv[0]} requires a value" in got.err


@pytest.mark.parametrize("legacy, canonical", [
    (["--switch-to=2"], ["switch", "2"]),
    (["--export=/tmp/x.json"], ["export", "/tmp/x.json"]),
    (["--remove-account=2"], ["remove", "2"]),
    (["--login=work", "--alias", "w"], ["login", "work", "--alias", "w"]),
    (["--json", "--switch-to=-x"], ["switch", "-x", "--json"]),
    (["--switch-to="], ["switch", ""]),
])
def test_st_006_ac_1_a_legacy_flag_with_equals_translates_like_the_spaced_form(legacy, canonical):
    assert cliparse.translate(legacy) == canonical


@pytest.mark.parametrize("argv", [["--list=1"], ["--bogus=2"]])
def test_st_006_ac_1_equals_on_a_flag_without_operand_or_unknown_is_left_to_the_parser(argv):
    assert cliparse.translate(argv)[0] == argv[0]


def test_st_006_ac_1_legacy_equals_form_runs_the_command(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, "--switch-to=nobody")

    assert got.code == 1 and "no account matches 'nobody'" in got.err
    assert run(capsys, "--switch-to=").code == 2


def test_st_006_ac_1_a_legacy_optional_value_is_not_taken_from_a_flag():
    assert cliparse.translate(["--login", "--alias", "x"]) == ["login", "--alias", "x"]


def test_st_006_ac_1_legacy_list_and_ls_print_what_list_prints(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    expected = run(capsys, "list")

    assert expected.code == 0 and "a@example.com" in expected.out
    for spelling in (["--list"], ["ls"]):
        got = run(capsys, *spelling)
        assert (got.code, got.out) == (0, expected.out)


@pytest.mark.parametrize("flags, expected", [([], (False, False)), (["--refresh"], (True, False)), (["--usable-first"], (False, True))])
def test_st_006_ac_1_list_passes_refresh_and_usable_first_to_the_listing(tmp_path, monkeypatch, capsys, flags, expected):
    cli_world(tmp_path, monkeypatch)
    real = listing.list_accounts
    seen = {}

    def spy(*args, **kwargs):
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(listing, "list_accounts", spy)

    got = run(capsys, "list", *flags)

    assert got.code == 0 and (seen["refresh"], seen["usable_first"]) == expected


def test_st_006_ac_1_list_json_lists_every_account(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, "list", "--json")

    doc = got.json()
    assert got.code == 0 and doc["schemaVersion"] == 1
    assert [a["email"] for a in doc["accounts"]] == ["a@example.com", "b@example.com", "c@example.com"]
    assert doc["activeAccountNumber"] == 1


def test_st_006_ac_1_status_and_status_json_report_the_live_account(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    text = run(capsys, "status")
    doc = run(capsys, "--status", "--json").json()

    assert text.code == 0 and "a@example.com" in text.out
    assert doc["active"]["number"] == 1 and doc["totalManagedAccounts"] == 3


def test_st_006_ac_1_switch_with_a_target_changes_the_live_login(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)

    got = run(capsys, "switch", "2")

    assert got.code == 0 and "Switched to account 2 (b@example.com)" in got.out
    assert live_fingerprint(w) == sample_rows("b").fingerprint
    assert w.store.load().active == 2


def test_st_006_ac_1_legacy_switch_to_matches_switch_with_a_target(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)

    got = run(capsys, "--switch-to", "3", "--json")

    assert got.code == 0 and got.json()["to"] == {"number": 3, "email": "c@example.com"}
    assert live_fingerprint(w) == sample_rows("c").fingerprint


def test_st_006_ac_1_switch_without_a_target_rotates_to_the_next_account(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    monkeypatch.setattr(listing, "collect_usage", lambda *a, **k: pytest.fail("rotation must not read credits"))

    got = run(capsys, "switch", "--json")

    doc = got.json()
    assert got.code == 0 and (doc["strategy"], doc["to"]["number"]) == ("rotate", 2)
    assert live_fingerprint(w) == sample_rows("b").fingerprint


def test_st_006_ac_1_switch_strategy_best_reads_credits_before_switching(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    calls = []

    def fake_usage(store, roster, cli_path, env, cache, **kwargs):
        calls.append(live_fingerprint(w))
        return {1: usage_with_remaining(10), 2: usage_with_remaining(100), 3: usage_with_remaining(900)}

    monkeypatch.setattr(listing, "collect_usage", fake_usage)

    got = run(capsys, "switch", "--strategy", "best", "--json")

    doc = got.json()
    assert got.code == 0 and (doc["strategy"], doc["to"]["number"]) == ("best", 3)
    assert calls == [sample_rows("a").fingerprint]  # asked once, while the old login was still live


def test_bug_switch_strategy_best_still_switches_when_the_cached_readings_of_the_other_accounts_are_old(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    cache = cli._usage_cache()
    old = "2026-11-01T00:00:00+00:00"  # weeks past the TTL: it never gets refreshed while the account is inactive
    for number, used in ((1, 9000.0), (2, 2000.0), (3, 500.0)):
        cache.put(w.store.load().accounts[number].fingerprint, Usage(status="ok", used=used, limit=10000.0, percent=used / 100,
                                                                    resets_on="2027-01-01", fetched_at=old, semantics="used"))

    got = run(capsys, "switch", "--strategy", "best", "--json")

    assert got.code == 0 and got.json()["to"]["number"] == 3


def test_st_006_ac_1_switch_strategy_next_available_skips_an_exhausted_account(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setattr(listing, "collect_usage", lambda *a, **k: {1: usage_with_remaining(5), 2: usage_with_remaining(0), 3: usage_with_remaining(50)})

    got = run(capsys, "switch", "--strategy", "next-available", "--json")

    assert got.code == 0 and got.json()["to"]["number"] == 3


def test_st_006_ac_1_switch_uses_the_strategy_default_setting_when_no_flag_is_given(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    assert run(capsys, "config", "set", "strategy.default", "best").code == 0
    monkeypatch.setattr(listing, "collect_usage", lambda *a, **k: {1: usage_with_remaining(10), 2: usage_with_remaining(20), 3: usage_with_remaining(30)})

    got = run(capsys, "switch", "--json")

    assert got.json()["strategy"] == "best" and got.json()["to"]["number"] == 3


def test_st_006_ac_1_switch_to_a_named_account_ignores_the_strategy_default_setting(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    assert run(capsys, "config", "set", "strategy.default", "best").code == 0
    monkeypatch.setattr(listing, "collect_usage", lambda *a, **k: pytest.fail("a named account needs no credits"))

    got = run(capsys, "switch", "2", "--json")

    assert got.code == 0 and got.json()["strategy"] == "direct" and got.json()["to"]["number"] == 2


def _capture_switch_kwargs(monkeypatch) -> dict:
    seen: dict = {}

    def fake_switch(store, **kwargs):
        seen.update(kwargs)
        raise ConfigError("stop here")

    monkeypatch.setattr(cli.switcher, "switch_to", fake_switch)
    return seen


def test_st_006_ac_1_switch_passes_the_backups_keep_setting_to_the_switcher(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    assert run(capsys, "config", "set", "backups.keep", "17").code == 0
    seen = _capture_switch_kwargs(monkeypatch)

    run(capsys, "switch", "2")

    assert seen["backups_keep"] == 17


def test_st_006_ac_1_switch_uses_the_default_backups_keep_when_the_setting_is_unset(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    seen = _capture_switch_kwargs(monkeypatch)

    run(capsys, "switch", "2")

    assert seen["backups_keep"] == int(cli.settings.KEYS["backups.keep"].default)


def test_st_006_ac_1_switch_force_and_require_idle_reach_the_switcher(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    seen = {}

    def fake_switch(store, **kwargs):
        seen.update(kwargs)
        raise ConfigError("stop here")

    monkeypatch.setattr(cli.switcher, "switch_to", fake_switch)

    run(capsys, "switch", "2", "--force", "--require-idle")

    assert (seen["target"], seen["force"], seen["require_idle"], seen["strategy"]) == ("2", True, True, "rotate")


def test_st_006_ac_1_switch_to_the_active_account_is_a_noop_with_exit_zero(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, "switch", "1")

    assert got.code == 0 and "already active" in got.out


def test_st_006_ac_1_add_saves_the_live_login_as_a_new_account(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch, tags=("a",), live=sample_rows("x"), whoami_tag="x")

    got = run(capsys, "add", "--alias", "Spare")

    assert got.code == 0 and "x@example.com" in got.out
    roster = w.store.load()
    assert sorted(roster.accounts) == [1, 2] and roster.accounts[2].alias == "spare"


def test_st_006_ac_1_legacy_add_account_accepts_slot(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch, tags=("a",), live=sample_rows("x"), whoami_tag="x")

    got = run(capsys, "--add-account", "--slot", "5")

    assert got.code == 0 and sorted(w.store.load().accounts) == [1, 5]


def test_st_006_ac_1_add_asks_before_overwriting_a_slot_and_yes_skips_the_question(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch, tags=("a", "b"), live=sample_rows("x"), whoami_tag="x")
    tty_stdin(monkeypatch, "n\n")

    declined = run(capsys, "add", "--slot", "1")

    assert declined.code == 0 and "Cancelled" in declined.out and "Overwrite slot 1?" in declined.err
    assert w.store.load().accounts[1].email == "a@example.com"
    confirmed = run(capsys, "add", "--slot", "1", "--yes")
    assert confirmed.code == 0 and w.store.load().accounts[1].email == "x@example.com"


def test_st_006_ac_1_login_calls_run_login_with_the_flags_and_prints_the_account(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    seen = fake_login_module(monkeypatch, warnings=("slow network",))

    got = run(
        capsys, "login", "2", "--identity-provider", "https://idp.example.invalid/start", "--region", "us-east-1",
        "--license", "pro", "--social", "google", "--use-device-flow", "--alias", "work",
    )

    assert got.code == 0 and "new@example.com" in got.out and "slow network" in got.err
    call = seen[0]
    assert call["store"].root == w.root and call["target"] == "2"
    assert call["cli"] == w.cli and isinstance(call["env"], dict)
    assert (call["identity_provider"], call["region"], call["license"], call["social"]) == (
        "https://idp.example.invalid/start", "us-east-1", "pro", "google")
    assert (call["use_device_flow"], call["alias"]) == (True, "work")


def test_st_006_ac_1_login_defaults_pass_none_and_false(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    seen = fake_login_module(monkeypatch)

    got = run(capsys, "--login")

    call = seen[0]
    assert got.code == 0 and call["target"] is None
    assert (call["identity_provider"], call["region"], call["license"], call["social"], call["alias"]) == (None,) * 5
    assert call["use_device_flow"] is False


def test_st_006_ac_1_login_of_an_existing_account_says_updated(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    fake_login_module(monkeypatch, created=False)

    got = run(capsys, "login", "2")

    assert got.code == 0 and got.out == "Updated account 4 (new@example.com)\n"


def test_st_006_ac_1_login_failure_is_a_kswap_error_with_exit_one(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    fake_login_module(monkeypatch)
    sys.modules["kiro_swap.login"].run_login = lambda *a, **k: (_ for _ in ()).throw(KiroCliError("login failed"))

    got = run(capsys, "login")

    assert got.code == 1 and "login failed" in got.err


def test_st_006_ac_1_importing_cli_does_not_import_login():
    code = "import sys, kiro_swap.cli; sys.exit(1 if 'kiro_swap.login' in sys.modules else 0)"
    done = subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": "src"}, capture_output=True)
    assert done.returncode == 0, done.stderr


def test_st_006_ac_1_remove_and_rm_delete_the_account(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)

    first = run(capsys, "remove", "2", "--yes")
    second = run(capsys, "--remove-account", "3", "--yes")
    third = run(capsys, "rm", "1", "--yes", "--force-active")

    assert (first.code, second.code, third.code) == (0, 0, 0)
    assert "b@example.com" in first.out and w.store.load().accounts == {}


def test_st_006_ac_1_remove_yes_does_not_cover_the_live_login(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)

    got = run(capsys, "remove", "1", "--yes")

    assert got.code == 1 and "--force-active" in got.err
    assert 1 in w.store.load().accounts


def test_st_006_ac_1_remove_force_active_removes_the_live_account_only_with_the_flag(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)

    got = run(capsys, "remove", "1", "--yes", "--force-active")

    assert got.code == 0 and 1 not in w.store.load().accounts


def test_st_006_ac_1_remove_asks_in_a_terminal_and_a_no_cancels(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    tty_stdin(monkeypatch, "n\n")

    got = run(capsys, "remove", "2")

    assert got.code == 0 and "Cancelled" in got.out and "[y/N]" in got.err
    assert sorted(w.store.load().accounts) == [1, 2, 3]


def test_st_006_ac_1_remove_asks_again_for_the_live_login_even_after_yes_in_the_terminal(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    tty_stdin(monkeypatch, "n\n")

    got = run(capsys, "remove", "1", "--yes")

    assert got.code == 0 and "Cancelled" in got.out and "login kiro-cli is using" in got.err
    assert 1 in w.store.load().accounts


@pytest.mark.parametrize("answer", ["\n", "", "no\n", "maybe\n"])
def test_st_006_ac_1_only_yes_or_y_answers_a_question_with_yes(tmp_path, monkeypatch, capsys, answer):
    w = cli_world(tmp_path, monkeypatch)
    tty_stdin(monkeypatch, answer)

    got = run(capsys, "remove", "2")

    assert got.code == 0 and "Cancelled" in got.out and 2 in w.store.load().accounts


def test_st_006_ac_1_remove_in_a_terminal_removes_after_a_yes(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    tty_stdin(monkeypatch, "y\n")

    got = run(capsys, "remove", "2")

    assert got.code == 0 and 2 not in w.store.load().accounts


def test_st_006_ac_1_remove_without_a_terminal_and_without_yes_asks_for_yes(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)

    got = run(capsys, "remove", "2")

    assert got.code == 1 and "--yes" in got.err and 2 in w.store.load().accounts


def test_st_006_ac_1_disable_and_enable_flip_the_flag(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)

    off = run(capsys, "disable", "2")
    assert off.code == 0 and w.store.load().accounts[2].disabled is True
    on = run(capsys, "--enable-account", "2")
    assert on.code == 0 and w.store.load().accounts[2].disabled is False
    assert "b@example.com" in off.out and "b@example.com" in on.out


def test_st_006_ac_1_alias_sets_shows_lists_and_unsets(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)

    assert run(capsys, "alias", "2", "Work").code == 0
    assert w.store.load().accounts[2].alias == "work"
    shown = run(capsys, "alias", "2")
    listed = run(capsys, "alias")
    assert shown.out.strip() == "work" and "2  work  b@example.com" in listed.out
    assert run(capsys, "alias", "2", "--unset").code == 0
    assert w.store.load().accounts[2].alias is None


def test_st_006_ac_1_priority_sets_shows_lists_and_unsets(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)

    assert run(capsys, "priority", "2", "7").code == 0
    assert w.store.load().accounts[2].priority == 7
    assert run(capsys, "priority", "2").out.strip() == "7"
    assert "2  7  b@example.com" in run(capsys, "priority").out
    assert run(capsys, "priority", "2", "--unset").code == 0
    assert w.store.load().accounts[2].priority == 0


def test_fr13_threshold_sets_shows_lists_and_unsets_a_percent_of_credit_used(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)

    assert run(capsys, "threshold", "2", "85").out.strip().endswith("threshold 85")
    assert w.store.load().accounts[2].threshold == 85.0
    assert run(capsys, "threshold", "2", "92.5").code == 0
    assert run(capsys, "threshold", "2").out.strip() == "92.5"
    listed = run(capsys, "threshold").out
    assert "2  92.5  b@example.com" in listed and "1  -  a@example.com" in listed
    assert run(capsys, "threshold", "2", "--unset").code == 0
    assert w.store.load().accounts[2].threshold is None
    assert run(capsys, "threshold", "2").out.strip() == "-"


def test_fr13_threshold_refuses_values_outside_the_range_and_a_bare_unset(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)

    for bad in ("39", "100", "abc", "-5"):
        assert run(capsys, "threshold", "2", bad).code in (1, 2), bad
    assert w.store.load().accounts[2].threshold is None
    assert run(capsys, "threshold", "--unset").code == 2
    assert run(capsys, "threshold", "1", "2", "3").code == 2
    assert run(capsys, "list", "--unset").code == 2


def test_fr13_config_autoswitch_threshold_defaults_to_99_and_is_bounded(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    assert run(capsys, "config", "get", "autoswitch.threshold").out.strip() == "99"
    assert run(capsys, "config", "set", "autoswitch.threshold", "90").code == 0
    assert run(capsys, "config", "get", "autoswitch.threshold").out.strip() == "90"
    assert run(capsys, "config", "set", "autoswitch.threshold", "100").code == 1
    assert run(capsys, "config", "set", "autoswitch.threshold", "39").code == 1


def test_st_006_ac_1_alias_and_priority_errors_exit_one(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    assert run(capsys, "alias", "2", "12345").code == 1
    assert run(capsys, "priority", "2", "high").code == 1


def test_st_006_ac_1_swap_exchanges_numbers_and_move_renumbers(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)

    swapped = run(capsys, "swap", "1", "2")
    assert swapped.code == 0 and w.store.load().accounts[1].email == "b@example.com"
    moved = run(capsys, "move", "3", "9")
    assert moved.code == 0 and w.store.load().accounts[9].email == "c@example.com"


def test_st_006_ac_1_config_list_get_set_unset_and_path(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)

    listing_out = run(capsys, "config")
    assert listing_out.code == 0 and "usage.cacheSeconds" in listing_out.out
    assert run(capsys, "config", "set", "usage.cacheSeconds", "120").code == 0
    assert run(capsys, "config", "get", "usage.cacheSeconds").out.strip() == "120"
    assert run(capsys, "config", "unset", "usage.cacheSeconds").code == 0
    assert run(capsys, "config", "get", "usage.cacheSeconds").out.strip() == "300"
    assert run(capsys, "config", "path").out.strip() == str(w.root / "settings.json")


def test_st_006_ac_1_config_json_for_list_and_get(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    everything = run(capsys, "config", "list", "--json").json()
    one = run(capsys, "config", "get", "backups.keep", "--json").json()

    assert everything["schemaVersion"] == 1 and "usage.cacheSeconds" in [s["key"] for s in everything["settings"]]
    assert (one["key"], one["value"], one["isSet"]) == ("backups.keep", 5, False)


def test_st_006_ac_1_config_set_and_unset_run_under_the_kswap_lock(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    held = []

    class RecordingLock:
        def __init__(self, path):
            self.path = path

        def __enter__(self):
            held.append(self.path)
            return self

        def __exit__(self, *exc):
            held.append(None)

    monkeypatch.setattr(cli, "FileLock", RecordingLock)
    real_set, real_unset = cli.settings.set_value, cli.settings.unset

    def checked(real):
        def call(*args):
            assert held and held[-1] == paths.lock_file(), "settings written outside the lock"
            return real(*args)
        return call

    monkeypatch.setattr(cli.settings, "set_value", checked(real_set))
    monkeypatch.setattr(cli.settings, "unset", checked(real_unset))

    assert run(capsys, "config", "set", "backups.keep", "7").code == 0
    assert run(capsys, "config", "unset", "backups.keep").code == 0
    assert held == [paths.lock_file(), None, paths.lock_file(), None]


def test_st_006_ac_1_config_list_warns_about_unrecognized_keys_on_stderr(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    w.root.mkdir(parents=True, exist_ok=True)
    (w.root / "settings.json").write_text(json.dumps({"schemaVersion": 1, "settings": {"usage.cachSeconds": 5}}))

    got = run(capsys, "config", "list")

    assert got.code == 0 and "usage.cachSeconds" in got.err and "usage.cachSeconds" not in got.out


def test_st_006_ac_1_config_unknown_key_is_exit_one(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    assert run(capsys, "config", "get", "no.such.key").code == 1
    assert run(capsys, "config", "set", "backups.keep", "1").code == 1


def test_st_006_ac_1_export_to_a_file_and_import_it_back(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    target = tmp_path / "bundle.json"

    exported = run(capsys, "export", str(target))
    assert exported.code == 0 and "3" in exported.out and str(target) in exported.out
    assert len(json.loads(target.read_text())["accounts"]) == 3
    run(capsys, "remove", "3", "--yes")
    imported = run(capsys, "import", str(target))
    assert imported.code == 0 and sorted(w.store.load().accounts) == [1, 2, 3]
    assert "FAKE-ACCESS" not in exported.out + exported.err + imported.out + imported.err


def test_st_006_ac_1_export_account_limits_the_file_to_one_account(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    target = tmp_path / "one.json"

    got = run(capsys, "--export", str(target), "--account", "2")

    assert got.code == 0
    assert [a["email"] for a in json.loads(target.read_text())["accounts"]] == ["b@example.com"]


def test_st_006_ac_1_export_to_stdout_needs_print_secrets_and_keeps_stdout_pure(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    refused = run(capsys, "export", "-")
    allowed = run(capsys, "export", "-", "--print-secrets")

    assert refused.code == 2 and refused.out == "" and "--print-secrets" in refused.err
    assert allowed.code == 0 and len(allowed.json()["accounts"]) == 3
    assert "plain text" in allowed.err and "plain text" not in allowed.out


def test_st_006_ac_1_import_force_overwrites_the_slot_keeps_a_copy_and_says_so_on_stderr(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    src = tmp_path / "bundle.json"
    assert run(capsys, "export", str(src)).code == 0
    data = json.loads(src.read_text())
    token_key = "kirocli:odic:token"
    data["accounts"][0]["rows"]["auth_kv"][token_key] = json.dumps({"access_token": "FAKE-REPLACED"})
    src.write_text(json.dumps(data))

    plain = run(capsys, "import", str(src))
    assert "FAKE-REPLACED" not in w.store.read_slot(w.store.load().accounts[1]).auth_kv[token_key]
    forced = run(capsys, "import", str(src), "--force")

    assert plain.code == 0 and "skipped [1, 2, 3]" in plain.out and "unclaimed" not in plain.err
    assert forced.code == 0 and "updated [1, 2, 3]" in forced.out
    assert "kswap unclaimed" in forced.err and "kswap unclaimed" not in forced.out
    assert len(w.store.list_unclaimed()) == 1  # the login the forced import replaced
    assert "FAKE-REPLACED" in w.store.read_slot(w.store.load().accounts[1]).auth_kv[token_key]


def test_st_006_ac_1_export_of_the_active_account_carries_the_token_kiro_cli_holds_now(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    fresher = rows_for("a", expires_at="2031-06-06T00:00:00Z")  # kiro-cli renewed the live token after the slot was saved
    w.db.unlink()
    make_db(w.db, fresher)

    got = run(capsys, "export", "-", "--print-secrets")

    exported = {a["number"]: a["rows"]["auth_kv"] for a in json.loads(got.out)["accounts"]}
    assert exported[1] == dict(fresher.auth_kv)
    assert exported[2] == dict(w.store.read_slot(w.store.load().accounts[2]).auth_kv)


def test_help_documents_stdin_import_and_export_full(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    text = run(capsys, "help").out

    assert "import '-' reads stdin" in text and "--full" in text
    assert run(capsys, "export", str(tmp_path / "out.json"), "--full").code == 0


def test_st_006_ac_1_import_a_broken_file_is_exit_one(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    src = write_bundle(tmp_path / "bad.json", "{not json")

    got = run(capsys, "import", str(src))

    assert got.code == 1 and got.err.startswith("kswap: error:")


def test_st_006_ac_1_unclaimed_lists_and_purges(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    empty = run(capsys, "unclaimed")
    assert empty.code == 0 and "No unclaimed" in empty.out
    uid = w.store.stash_unclaimed(sample_rows("zed"))

    listed = run(capsys, "unclaimed")
    purged = run(capsys, "unclaimed", "--purge", uid)

    assert listed.code == 0 and uid in listed.out and "FAKE" not in listed.out
    assert purged.code == 0 and uid in purged.out and w.store.list_unclaimed() == []


def test_st_006_ac_2_unclaimed_purge_with_an_empty_id_is_a_usage_error_and_lists_nothing(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    uid = w.store.stash_unclaimed(sample_rows("zed"))

    got = run(capsys, "unclaimed", "--purge", "")

    assert got.code == 2 and "non-empty" in got.err and got.out == ""
    assert [row["id"] for row in w.store.list_unclaimed()] == [uid]


def test_st_006_ac_1_purge_yes_removes_kswap_data_and_a_no_cancels(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    tty_stdin(monkeypatch, "n\n")

    declined = run(capsys, "purge")
    assert declined.code == 0 and "Cancelled" in declined.out and w.store.sequence_path.exists()
    done = run(capsys, "purge", "--yes")
    assert done.code == 0 and "sequence.json" in done.out and not w.store.sequence_path.exists()
    assert w.db.exists()


def test_st_006_ac_1_purge_without_a_terminal_and_without_yes_asks_for_yes(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)

    got = run(capsys, "purge")

    assert got.code == 1 and "--yes" in got.err and w.store.sequence_path.exists()


def test_st_006_ac_1_upgrade_and_update_run_the_installer_and_return_its_exit_code(tmp_path, monkeypatch, capsys):
    tools = tmp_path / "tools"
    fake_tool(tools, "uv", stdout="kiro-swap v0.1.0\n")
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin")

    first = run(capsys, "upgrade")
    second = run(capsys, "update")

    assert (first.code, second.code) == (0, 0)
    assert ["tool", "upgrade", "kiro-swap"] in tool_calls(tools, "uv")


def test_st_006_ac_1_upgrade_exit_code_comes_from_the_installer(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setattr(cli.maintenance, "run_upgrade", lambda env: 7)

    assert run(capsys, "--upgrade").code == 7


def test_st_006_ac_1_upgrade_without_a_known_installer_is_exit_one(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))

    got = run(capsys, "upgrade")

    assert got.code == 1 and "cannot tell how kiro-swap was installed" in got.err


def test_st_006_ac_1_commands_that_do_not_need_kiro_cli_work_without_it(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setenv("KSWAP_KIRO_CLI", str(tmp_path / "missing-kiro-cli"))

    for argv in (["alias"], ["priority"], ["threshold"], ["disable", "2"], ["config", "path"], ["unclaimed"], ["swap", "1", "2"]):
        assert run(capsys, *argv).code == 0, argv


def test_st_006_ac_1_commands_that_need_kiro_cli_fail_with_a_clear_exit_one(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setenv("KSWAP_KIRO_CLI", str(tmp_path / "missing-kiro-cli"))

    for argv in (["list"], ["status"], ["switch", "2"], ["add"], ["login"]):
        got = run(capsys, *argv)
        assert got.code == 1 and "KSWAP_KIRO_CLI" in got.err, argv


def test_st_006_ac_1_the_kiro_cli_environment_is_clean_and_resolved_by_kirocli(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    monkeypatch.setenv("KIRO_API_KEY", "fake-key-must-not-reach-kiro-cli")
    seen = {}

    def fake_switch(store, *, cli, env, **kwargs):
        seen.update(cli=cli, env=env)
        raise ConfigError("stop")

    monkeypatch.setattr(cli.switcher, "switch_to", fake_switch)

    run(capsys, "switch", "2")

    assert seen["cli"] == w.cli and "KIRO_API_KEY" not in seen["env"] and seen["env"]["NO_COLOR"] == "1"


# --- ST-006/AC-2: cross-flag validations and unsupported commands --------------------------------

NOT_IMPLEMENTED = [
    ["tokens"], ["desktop"], ["menubar"], ["import-usage", "x.json"], ["add-token"],
    ["rc"], ["remote-control"],
    ["--menubar"], ["--add-token", "tok"], ["--import-usage", "x.json"],
    ["list", "--model", "x"], ["switch", "--strategy", "best", "--model", "x"], ["login", "--sso"], ["login", "--browser"],
]


@pytest.mark.parametrize("argv", NOT_IMPLEMENTED, ids=[" ".join(a) for a in NOT_IMPLEMENTED])
def test_st_006_ac_2_phase_two_and_three_commands_say_not_implemented_with_exit_two(tmp_path, monkeypatch, capsys, argv):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, *argv)

    assert got.code == 2 and got.out == ""
    assert "not implemented in this version" in got.err


CROSS_FLAG_ERRORS = [
    (["list", "--strategy", "best"], "--strategy"),
    (["status", "--strategy", "best"], "--strategy"),
    (["switch", "2", "--strategy", "best"], "--strategy"),
    (["add", "--strategy", "best"], "--strategy"),
    (["add", "--json"], "--json"),
    (["remove", "2", "--json"], "--json"),
    (["export", "x.json", "--json"], "--json"),
    (["config", "set", "backups.keep", "7", "--json"], "--json"),
    (["config", "unset", "backups.keep", "--json"], "--json"),
    (["config", "path", "--json"], "--json"),
    (["alias", "--json"], "--json"),
    (["list", "--force"], "--force"),
    (["status", "--force"], "--force"),
    (["switch", "--force"], "--force"),
    (["add", "--force"], "--force"),
    (["export", "x.json", "--force"], "--force"),
    (["list", "--require-idle"], "--require-idle"),
    (["add", "--require-idle"], "--require-idle"),
    (["list", "--yes"], "--yes"),
    (["switch", "2", "--yes"], "--yes"),
    (["status", "--yes"], "--yes"),
    (["import", "x.json", "--yes"], "--yes"),
    (["status", "--refresh"], "--refresh"),
    (["switch", "--refresh"], "--refresh"),
    (["status", "--usable-first"], "--usable-first"),
    (["switch", "--usable-first"], "--usable-first"),
    (["list", "--slot", "2"], "--slot"),
    (["login", "--slot", "2"], "--slot"),
    (["list", "--alias", "x"], "--alias"),
    (["switch", "2", "--alias", "x"], "--alias"),
    (["list", "--force-active"], "--force-active"),
    (["purge", "--force-active"], "--force-active"),
    (["list", "--account", "1"], "--account"),
    (["import", "x.json", "--account", "1"], "--account"),
    (["list", "--print-secrets"], "--print-secrets"),
    (["import", "x.json", "--print-secrets"], "--print-secrets"),
    (["list", "--unset"], "--unset"),
    (["config", "--unset"], "--unset"),
    (["list", "--purge", "x"], "--purge"),
    (["purge", "--purge", "x"], "--purge"),
    (["add", "--identity-provider", "x"], "--identity-provider"),
    (["add", "--region", "us-east-1"], "--region"),
    (["list", "--license", "pro"], "--license"),
    (["add", "--social", "google"], "--social"),
    (["list", "--use-device-flow"], "--use-device-flow"),
    (["switch", "--strategy", "bogus"], "--strategy"),
]


@pytest.mark.parametrize("argv, flag", CROSS_FLAG_ERRORS, ids=[" ".join(a) for a, _ in CROSS_FLAG_ERRORS])
def test_st_006_ac_2_a_flag_without_its_command_is_a_usage_error_naming_the_flag(tmp_path, monkeypatch, capsys, argv, flag):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, *argv)

    assert got.code == 2 and got.out == ""
    assert got.err.startswith("kswap: error:") and flag in got.err


OPERAND_ERRORS = [
    ["remove"], ["remove", "1", "2"], ["rm"], ["disable"], ["enable", "1", "2"], ["swap", "1"], ["swap", "1", "2", "3"],
    ["move", "1"], ["move"], ["export"], ["export", "a", "b"], ["import"], ["list", "extra"], ["status", "extra"],
    ["switch", "1", "2"], ["add", "extra"], ["purge", "extra"], ["upgrade", "extra"], ["unclaimed", "extra"],
    ["login", "1", "2"], ["alias", "1", "a", "b"], ["priority", "1", "2", "3"], ["alias", "--unset"],
    ["config", "frob"], ["config", "get"], ["config", "set", "k"], ["config", "set", "k", "v", "x"],
    ["config", "unset"], ["config", "path", "x"], ["config", "list", "x"],
    ["remove", ""], ["disable", ""], ["enable", ""], ["switch", ""], ["export", ""], ["import", ""],
    ["bogus"], ["lst"],
]


@pytest.mark.parametrize("argv", OPERAND_ERRORS, ids=[" ".join(a) or "empty" for a in OPERAND_ERRORS])
def test_st_006_ac_2_a_wrong_number_or_empty_operand_is_a_usage_error(tmp_path, monkeypatch, capsys, argv):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, *argv)

    assert got.code == 2 and got.out == "" and got.err.startswith("kswap: error:")


def test_st_006_ac_2_an_empty_value_names_the_subcommand_and_the_missing_operand(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, "remove", "")

    assert "'remove' requires a non-empty ACCOUNT" in got.err


@pytest.mark.parametrize("argv", [["--debug", "config", "path"], ["--json", "swap", "1", "2"], ["--debug", "alias"],
                                  ["--debug", "priority"], ["--debug", "move", "1", "2"], ["--debug", "unclaimed"]])
def test_st_006_ac_2_pre_dispatched_commands_must_be_the_first_argument(tmp_path, monkeypatch, capsys, argv):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, *argv)

    assert got.code == 2 and "must be the first argument" in got.err


@pytest.mark.parametrize(
    "argv",
    [
        ["list", "--json"], ["list", "--refresh", "--usable-first"], ["status", "--json"], ["--debug", "list"],
        ["switch", "2", "--force", "--json"], ["switch", "--strategy", "best", "--json", "--require-idle"],
        ["switch", "--require-idle", "2"], ["config", "list", "--json"], ["config", "get", "strategy.default", "--json"],
        ["remove", "--yes", "2"],
    ],
)
def test_st_006_ac_2_valid_combinations_are_not_rejected(tmp_path, monkeypatch, capsys, argv):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setattr(listing, "collect_usage", lambda *a, **k: {1: usage_with_remaining(5), 2: usage_with_remaining(9), 3: usage_with_remaining(1)})

    got = run(capsys, *argv)

    assert got.code in (0, 1), got.err  # never a usage error


def test_st_006_ac_2_import_force_is_accepted(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    src = write_bundle(tmp_path / "in.json", bundle(entry(1)))

    assert run(capsys, "import", str(src), "--force").code == 0


def test_st_006_ac_2_a_usage_error_touches_nothing(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    before = w.store.sequence_path.read_text()

    for argv in (["remove", "2", "--json"], ["switch", "2", "--strategy", "best"], ["add", "--force"]):
        assert run(capsys, *argv).code == 2

    assert w.store.sequence_path.read_text() == before
    assert live_fingerprint(w) == sample_rows("a").fingerprint


# --- ST-006/AC-3: exit codes and the JSON error envelope --------------------------------------------


def test_st_006_ac_3_a_kswap_error_is_exit_one_with_a_short_message_on_stderr(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, "switch", "nobody")

    assert got.code == 1 and got.out == ""
    assert got.err.strip() == "kswap: error: no account matches 'nobody'"


def _raise_os_error(monkeypatch, exc):
    def boom(*args, **kwargs):
        raise exc

    monkeypatch.setattr(cli.accounts, "set_alias", boom)


def test_st_006_ac_3_an_os_error_names_the_problem_and_the_path(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    _raise_os_error(monkeypatch, PermissionError(13, "Permission denied", "/data/sequence.json"))

    got = run(capsys, "alias", "1", "work")

    assert got.code == 1 and got.out == ""
    assert got.err.strip() == "kswap: error: Permission denied: '/data/sequence.json'"


def test_st_006_ac_3_an_os_error_without_a_path_still_says_what_the_system_said(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    _raise_os_error(monkeypatch, OSError(28, "No space left on device"))

    got = run(capsys, "alias", "1", "work")

    assert got.code == 1 and got.err.strip() == "kswap: error: No space left on device"


def test_st_006_ac_3_an_os_error_is_the_same_message_in_the_json_envelope_and_debug_shows_the_traceback(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setattr(cli.switcher, "switch_to", lambda *a, **k: (_ for _ in ()).throw(
        PermissionError(13, "Permission denied", "/data/sequence.json")))

    got = run(capsys, "switch", "2", "--json", "--debug")

    assert got.code == 1
    assert got.json()["error"] == {"type": "PermissionError", "message": "Permission denied: '/data/sequence.json'"}
    assert "Traceback" in got.err and "PermissionError" in got.err


def test_st_006_ac_3_a_bare_os_error_and_other_bugs_keep_the_generic_message(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    _raise_os_error(monkeypatch, OSError("no errno"))
    assert run(capsys, "alias", "1", "work").err.strip() == "kswap: error: unexpected error (OSError)"
    _raise_os_error(monkeypatch, ValueError("secret-looking text"))
    assert run(capsys, "alias", "1", "work").err.strip() == "kswap: error: unexpected error (ValueError)"


def test_st_006_ac_3_with_json_a_kswap_error_is_the_envelope_on_stdout(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, "switch", "nobody", "--json")

    assert got.code == 1 and got.err == ""
    assert got.json() == {"schemaVersion": 1, "error": {"type": "ConfigError", "message": "no account matches 'nobody'"}}


def test_st_006_ac_3_the_envelope_names_the_exception_class(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setenv("KSWAP_KIRO_CLI", str(tmp_path / "missing"))

    for argv in (["list", "--json"], ["status", "--json"], ["switch", "2", "--json"]):
        got = run(capsys, *argv)
        assert got.code == 1 and got.json()["error"]["type"] == "KiroCliError", argv


def test_st_006_ac_3_config_errors_use_the_envelope_with_json(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, "config", "get", "no.such.key", "--json")

    assert got.code == 1 and got.json()["error"]["type"] == "ConfigError"


def test_st_006_ac_3_a_usage_error_is_exit_two_even_with_json_and_has_no_envelope(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, "list", "--strategy", "best", "--json")

    assert got.code == 2 and got.out == "" and got.err.startswith("kswap: error:")


def test_st_006_ac_3_an_empty_roster_is_not_an_error_for_list(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch, tags=(), live=None, active=None, whoami_tag=None)

    text = run(capsys, "list")
    doc = run(capsys, "list", "--json").json()

    assert text.code == 0 and "No accounts" in text.out and doc["accounts"] == []


def test_st_006_ac_3_switch_with_no_accounts_is_exit_one(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch, tags=(), live=None, active=None, whoami_tag=None)

    got = run(capsys, "switch")

    assert got.code == 1 and "kswap add" in got.err


def test_st_006_ac_3_ctrl_c_is_exit_130(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(listing, "list_accounts", interrupted)

    got = run(capsys, "list")

    assert got.code == 130 and got.out == "" and "Interrupted" in got.err


def test_st_006_ac_3_ctrl_c_during_a_prompt_is_exit_130_and_changes_nothing(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    tty_stdin(monkeypatch)
    monkeypatch.setattr("builtins.input", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt))
    monkeypatch.setattr(sys.stdin, "readline", lambda: (_ for _ in ()).throw(KeyboardInterrupt))

    got = run(capsys, "remove", "2")

    assert got.code == 130 and 2 in w.store.load().accounts


def test_st_006_ac_3_an_unexpected_exception_is_exit_one_without_a_traceback(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setattr(listing, "list_accounts", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom FAKE-SECRET")))

    got = run(capsys, "list")

    assert got.code == 1 and "unexpected error (RuntimeError)" in got.err
    assert "Traceback" not in got.err and "FAKE-SECRET" not in got.err + got.out


def test_st_006_ac_3_an_unexpected_exception_with_json_uses_the_envelope(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setattr(listing, "list_accounts", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))

    got = run(capsys, "list", "--json")

    assert got.code == 1 and got.json()["error"]["type"] == "RuntimeError"


def test_st_006_ac_3_success_and_noops_are_exit_zero(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    assert run(capsys, "list").code == 0
    assert run(capsys, "switch", "1").code == 0
    assert run(capsys, "disable", "2").code == 0
    assert run(capsys, "disable", "2").code == 0  # nothing to change


def test_st_006_ac_3_a_switch_with_nothing_to_switch_to_is_exit_zero_with_the_reason(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch, tags=("a",))

    got = run(capsys, "switch", "--json")

    assert got.code == 0 and got.json()["switched"] is False and got.json()["reason"] == "only-one-account"


# --- ST-006/AC-4: no arguments, version, debug, stdout vs stderr ---------------------------------------


def test_st_006_ac_4_no_arguments_without_a_terminal_is_a_usage_error(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys)

    assert got.code == 2 and got.out == "" and "no command given" in got.err


def test_st_006_ac_4_no_arguments_in_a_terminal_prints_the_help(tmp_path, monkeypatch):
    cli_world(tmp_path, monkeypatch)
    stream = tty_stdout(monkeypatch)

    code = cli.main([])

    assert code == 0
    text = stream.getvalue()
    assert text.startswith("usage: kswap") and "switch" in text and "unclaimed" in text


@pytest.mark.parametrize("argv", [["help"], ["--help"], ["-h"], ["help", "extra"]])
def test_st_006_ac_4_help_prints_usage_and_exits_zero(tmp_path, monkeypatch, capsys, argv):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, *argv)

    assert got.code == 0 and got.err == ""
    assert got.out.startswith("usage: kswap") and "export" in got.out and "--strategy" in got.out


def test_st_006_ac_4_help_names_no_phase_two_command(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    text = run(capsys, "help").out

    assert "switch" in text and "--strategy" in text
    for word in ("tokens", "desktop", "menubar", "add-token", "import-usage", "--sso", "--browser", "--model"):
        assert word not in text


def test_st_006_ac_4_version_prints_the_package_version(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, "--version")

    assert got.code == 0 and got.out == f"kswap {__version__}\n"


def test_st_006_ac_4_debug_prints_a_traceback_on_stderr_and_never_the_environment(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setenv("KIRO_API_KEY", "FAKE-ENV-SECRET-VALUE")
    monkeypatch.setattr(listing, "list_accounts", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))

    got = run(capsys, "list", "--debug")

    assert got.code == 1 and "Traceback" in got.err and "RuntimeError: boom" in got.err
    assert "FAKE-ENV-SECRET-VALUE" not in got.err + got.out


def test_st_006_ac_4_debug_before_the_command_also_prints_the_traceback_of_a_kswap_error(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, "--debug", "switch", "nobody")

    assert got.code == 1 and "Traceback" in got.err and "no account matches" in got.err


def test_st_006_ac_4_without_debug_a_kswap_error_has_no_traceback(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    err = run(capsys, "switch", "nobody").err

    assert "no account matches" in err and "Traceback" not in err


def test_st_006_ac_4_warnings_go_to_stderr_and_data_to_stdout(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)  # whoami keeps reporting account 1 after the switch: a warning

    got = run(capsys, "switch", "2", "--json")

    doc = got.json()  # stdout is pure JSON
    assert got.code == 0 and doc["warnings"] and all(w in got.err for w in doc["warnings"])
    assert all(line.startswith("warning: ") for line in got.err.strip().splitlines())


def test_st_006_ac_4_switch_text_prints_the_message_on_stdout_and_warnings_on_stderr(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, "switch", "2")

    assert got.out == "Switched to account 2 (b@example.com)\n"
    assert "whoami reports a@example.com" in got.err and got.err.startswith("warning: ")


def test_st_006_ac_4_a_login_warning_goes_to_stderr(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    fake_login_module(monkeypatch, warnings=("careful",))

    got = run(capsys, "login")

    assert "careful" not in got.out and "warning: careful" in got.err


def test_st_006_ac_4_list_notes_an_unmanaged_live_login_on_stderr(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch, live=sample_rows("stranger"))

    got = run(capsys, "list")

    assert got.code == 0 and "not managed" in got.err and "not managed" not in got.out


# --- ST-006/AC-5: root --------------------------------------------------------------------------------


@pytest.fixture
def as_root(monkeypatch, tmp_path):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(cli, "CONTAINER_MARKERS", (str(tmp_path / "no-dockerenv"), str(tmp_path / "no-containerenv")))


@pytest.mark.parametrize("argv", [["list"], ["status"], ["switch", "2"], ["add"], ["config", "path"], ["purge", "--yes"], ["alias"]])
def test_st_006_ac_5_root_outside_a_container_is_refused_with_exit_one(tmp_path, monkeypatch, capsys, as_root, argv):
    w = cli_world(tmp_path, monkeypatch)
    before = w.store.sequence_path.read_text()

    got = run(capsys, *argv)

    assert got.code == 1 and got.out == "" and "root" in got.err
    assert w.store.sequence_path.read_text() == before and not (w.root / ".lock").exists()
    assert live_fingerprint(w) == sample_rows("a").fingerprint


def test_st_006_ac_5_the_root_refusal_uses_the_envelope_with_json(tmp_path, monkeypatch, capsys, as_root):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, "list", "--json")

    assert got.code == 1 and got.json()["error"]["message"].startswith("Do not run kswap as root")


def test_st_006_ac_5_root_is_refused_before_anything_touches_the_disk(tmp_path, monkeypatch, capsys, as_root):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "never-created"))

    got = run(capsys, "config", "set", "backups.keep", "7")

    assert got.code == 1 and not (tmp_path / "never-created").exists()


@pytest.mark.parametrize("marker", ["dockerenv", "containerenv"])
def test_st_006_ac_5_root_inside_a_container_is_allowed(tmp_path, monkeypatch, capsys, marker):
    cli_world(tmp_path, monkeypatch)
    present = tmp_path / marker
    present.write_text("")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(cli, "CONTAINER_MARKERS", (str(tmp_path / "absent"), str(present)))

    assert run(capsys, "list").code == 0


@pytest.mark.parametrize("marker", ["/.dockerenv", "/run/.containerenv"])
def test_st_006_ac_5_the_docker_and_podman_files_mark_a_container(monkeypatch, marker):
    monkeypatch.setattr(cli.os.path, "exists", lambda path: path == marker)
    assert cli._in_container() is True


def test_st_006_ac_5_without_a_marker_file_it_is_not_a_container(monkeypatch):
    monkeypatch.setattr(cli.os.path, "exists", lambda path: False)
    assert cli._in_container() is False


def test_st_006_ac_5_kswap_allow_root_lets_root_through(tmp_path, monkeypatch, capsys, as_root):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setenv("KSWAP_ALLOW_ROOT", "1")

    assert run(capsys, "list").code == 0


@pytest.mark.parametrize("value", ["0", "", "yes", "true"])
def test_st_006_ac_5_only_the_value_one_allows_root(tmp_path, monkeypatch, capsys, as_root, value):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setenv("KSWAP_ALLOW_ROOT", value)

    assert run(capsys, "list").code == 1


def test_st_006_ac_5_a_normal_user_is_not_refused(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(cli, "CONTAINER_MARKERS", ())

    assert run(capsys, "list").code == 0


@pytest.mark.parametrize("argv", [["--version"], ["help"], ["upgrade"]])
def test_st_006_ac_5_version_help_and_upgrade_do_not_need_the_root_check(tmp_path, monkeypatch, capsys, as_root, argv):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setattr(cli.maintenance, "run_upgrade", lambda env: 0)

    assert run(capsys, *argv).code == 0


def test_st_006_ac_5_main_returns_the_exit_code_and_does_not_exit(tmp_path, monkeypatch):
    cli_world(tmp_path, monkeypatch)

    assert cli.main(["config", "path"]) == 0


def test_st_006_ac_5_module_entry_point_exits_with_the_code_of_main(tmp_path):
    env = {**os.environ, "PYTHONPATH": "src", "KSWAP_HOME": str(tmp_path / "kswap"), "XDG_DATA_HOME": str(tmp_path / "xdg")}

    done = subprocess.run([sys.executable, "-m", "kiro_swap", "--version"], env=env, capture_output=True, text=True)
    bad = subprocess.run([sys.executable, "-m", "kiro_swap", "bogus"], env=env, capture_output=True, text=True)

    assert done.returncode == 0 and done.stdout == f"kswap {__version__}\n"
    assert bad.returncode == 2


def test_the_help_has_no_color_codes_even_when_the_python_would_add_them(monkeypatch):
    """Python 3.14 colors argparse's help on a terminal (FORCE_COLOR); kswap's help is plain text."""
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.delenv("NO_COLOR", raising=False)
    assert "\x1b" not in cliparse.build_parser().format_help()
