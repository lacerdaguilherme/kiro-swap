"""The dashboard's actions against a fake world: they use the code of the commands, with its locks and refusals."""

from __future__ import annotations

from dataclasses import replace

import pytest
from helpers_auto import Clock, set_live_usage
from helpers_cli import cli_world
from helpers_db import sample_rows

from kiro_swap import autoswitch, kirodb, runs, settings, switcher, tuiapp
from kiro_swap.exceptions import AccountBusy
from kiro_swap.usage import UsageCache


@pytest.fixture
def world(tmp_path, monkeypatch):
    return cli_world(tmp_path, monkeypatch)


def services(world, tmp_path, **changes) -> tuiapp.Services:
    base = tuiapp.Services(world.store, world.cli, {"PATH": "/usr/bin", "HOME": str(tmp_path)}, UsageCache(tmp_path / "usage.json"),
                           300.0, 99.0, settings.backup_options(), autoswitch.Options(), Clock())
    return replace(base, **changes)


def test_the_snapshot_lists_every_account_with_the_active_one_read_from_kiro_cli(world, tmp_path):
    shot = tuiapp.Dashboard(services(world, tmp_path)).snapshot(refresh=True)

    assert [r.number for r in shot.rows] == [1, 2, 3] and shot.rows[0].active
    assert shot.rows[0].credits == "2310 / 10000" and shot.problems == ()
    assert shot.at.count(":") == 2


def test_an_empty_roster_is_a_problem_not_an_error(tmp_path, monkeypatch):
    world = cli_world(tmp_path, monkeypatch, tags=("a",))
    world.store.save(replace(world.store.load(), sequence=(), accounts={}, active=None))

    shot = tuiapp.Dashboard(services(world, tmp_path)).snapshot(refresh=False)

    assert shot.rows == () and shot.problems == (tuiapp.NO_ACCOUNTS,)


def test_a_broken_slot_is_a_problem(world, tmp_path):
    world.store.delete_slot(world.store.load().accounts[2].id)

    shot = tuiapp.Dashboard(services(world, tmp_path)).snapshot(refresh=False)

    assert shot.problems == ("account 2: slot-mismatch: its saved login is missing or is not this account's",)
    assert "slot-mismatch" in shot.rows[1].notes


def test_a_live_login_nobody_owns_is_a_problem(tmp_path, monkeypatch):
    world = cli_world(tmp_path, monkeypatch, live=sample_rows("zzz"))

    shot = tuiapp.Dashboard(services(world, tmp_path)).snapshot(refresh=False)

    assert shot.problems == (tuiapp.UNMANAGED,) and not any(r.active for r in shot.rows)


def test_a_database_that_cannot_be_read_is_a_problem(world, tmp_path):
    world.db.write_bytes(b"not a database at all, just text")

    shot = tuiapp.Dashboard(services(world, tmp_path)).snapshot(refresh=False)

    assert shot.problems and shot.problems[0].startswith("kiro-cli database:")


def test_enter_is_a_real_switch_with_its_backup_and_the_roster_follows(world, tmp_path):
    notice = tuiapp.Dashboard(services(world, tmp_path)).switch(2)

    assert not notice.error and "account 2" in notice.text
    assert world.store.load().active == 2
    assert kirodb.read_account_rows(world.db).fingerprint == world.store.load().accounts[2].fingerprint
    assert list((world.root / "backups").iterdir())


def test_the_switch_of_the_dashboard_is_the_one_of_the_command(world, tmp_path, monkeypatch):
    seen = []
    real = switcher.switch_to
    monkeypatch.setattr(switcher, "switch_to", lambda *a, **k: seen.append((a, k)) or real(*a, **k))

    tuiapp.Dashboard(services(world, tmp_path)).switch(3)

    (args, kwargs), = seen
    assert kwargs["target"] == "3" and kwargs["backups_keep"] == 5 and kwargs.get("force", False) is False


def test_switching_to_the_active_account_is_a_note_not_an_error(world, tmp_path):
    notice = tuiapp.Dashboard(services(world, tmp_path)).switch(1)

    assert not notice.error and world.store.load().active == 1


def test_a_switch_to_an_account_a_run_holds_raises_and_changes_nothing(world, tmp_path):
    account = world.store.load().accounts[2]
    with runs.RunLock(account):
        with pytest.raises(AccountBusy):
            tuiapp.Dashboard(services(world, tmp_path)).switch(2)

    assert world.store.load().active == 1


def test_a_warning_of_the_switch_is_added_to_the_notice(world, tmp_path, monkeypatch):
    result = switcher.SwitchResult(True, None, None, "direct", "switched", "Switched to account 2", ("kiro-cli is running (PID 7)",))
    monkeypatch.setattr(switcher, "switch_to", lambda *a, **k: result)

    notice = tuiapp.Dashboard(services(world, tmp_path)).switch(2)

    assert notice.text == "Switched to account 2 (warning: kiro-cli is running (PID 7))"


def test_d_disables_and_enables_through_the_account_code(world, tmp_path):
    app = tuiapp.Dashboard(services(world, tmp_path))

    first = app.toggle_disabled(2, True)
    assert first.text == "Disabled account 2 (b@example.com)" and world.store.load().accounts[2].disabled
    second = app.toggle_disabled(2, False)
    assert second.text.startswith("Enabled account 2") and not world.store.load().accounts[2].disabled


def test_an_auto_check_below_the_limit_changes_nothing(world, tmp_path):
    set_live_usage(world, 100.0)

    notice = tuiapp.Dashboard(services(world, tmp_path)).auto_tick()

    assert notice.text.startswith("auto: none:") and not notice.error and world.store.load().active == 1


def test_an_auto_check_over_the_limit_switches_like_auto_does(world, tmp_path):
    set_live_usage(world, 9950.0)

    notice = tuiapp.Dashboard(services(world, tmp_path)).auto_tick()

    assert notice.text.startswith("auto: switched:") and world.store.load().active != 1


def test_an_auto_check_that_cannot_read_the_credit_is_an_error_notice(world, tmp_path):
    set_live_usage(world, None, rc=1)

    notice = tuiapp.Dashboard(services(world, tmp_path)).auto_tick()

    assert notice.error and notice.text.startswith("auto: error:")


def test_text_of_a_notice_is_printable(world, tmp_path, monkeypatch):
    result = switcher.SwitchResult(False, None, None, "direct", "no-target", "bad\x1b[2Jnews")
    monkeypatch.setattr(switcher, "switch_to", lambda *a, **k: result)

    notice = tuiapp.Dashboard(services(world, tmp_path)).switch(2)

    assert "\x1b" not in notice.text and notice.error
