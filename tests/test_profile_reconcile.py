"""A login that a killed `kswap run` left only in the profile (FIX-S3) and one that a run could not save
(FIX-S7): every path that reads the slot sees the newer token, and a refused login is kept in unclaimed."""

from __future__ import annotations

import json
import os

import pytest
from helpers_auto import fingerprint_of, make_context, reading, seed, set_live_usage
from helpers_db import sample_rows
from helpers_run import configure, make_run_kiro
from helpers_switch import make_world

from kiro_swap import kirodb, runs, switcher, transfer
from kiro_swap.autoswitch import Options, run_tick

LATER = "2031-06-01T00:00:00.000000000Z"
ROTATED = {"expires_at": LATER, "access_token": "FAKE-NEW-ACCESS", "refresh_token": "FAKE-ROTATED-b"}
KEY = "kirocli:odic:token"


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    w.cli = make_run_kiro(w.cli_dir)
    monkeypatch.chdir(tmp_path)
    return w


def account(world, number):
    return world.store.load().accounts[number]


def go(world, number, runner=None):
    return runs.run_account(world.store, account(world, number), ["chat"], cli=world.cli, base_env=os.environ, runner=runner)


def profile_db(world, number):
    return runs.profile_dir(account(world, number)) / "xdg" / "kiro-cli" / "data.sqlite3"


def refresh_token(rows) -> str:
    return json.loads(rows.auth_kv[KEY])["refresh_token"]


def killed_run(world, number=2):
    """The profile holds a rotated token and the slot the old one, as after a run whose kswap was killed."""
    configure(world.cli_dir, refresh=ROTATED)
    go(world, number)
    configure(world.cli_dir)
    world.store.write_slot(account(world, number).id, sample_rows("b"))
    assert refresh_token(world.store.read_slot(account(world, number))) == "FAKE-REFRESH-b"


def test_switch_uses_the_token_a_killed_run_left_in_the_profile(world):
    killed_run(world)

    result = switcher.switch_to(world.store, target="2", cli=world.cli, env=world.env)

    assert result.switched
    assert refresh_token(kirodb.read_account_rows(world.db)) == "FAKE-ROTATED-b"
    assert refresh_token(world.store.read_slot(account(world, 2))) == "FAKE-ROTATED-b"
    assert any("profile" in warning for warning in result.warnings)


def test_auto_switches_to_the_token_a_killed_run_left_in_the_profile(world, tmp_path):
    killed_run(world)
    set_live_usage(world, 9950)
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {2: reading(100), 3: reading(5000)})

    out = run_tick(ctx, Options())

    assert (out.action, out.to.number) == ("switched", 2)
    assert refresh_token(kirodb.read_account_rows(world.db)) == "FAKE-ROTATED-b"


def test_export_carries_the_newer_profile_token_and_changes_no_slot(world, tmp_path):
    killed_run(world)
    out = tmp_path / "export.json"

    transfer.export_accounts(world.store, out, account="2")

    exported = json.loads(out.read_text())["accounts"][0]["rows"]["auth_kv"][KEY]
    assert json.loads(exported)["refresh_token"] == "FAKE-ROTATED-b"
    assert refresh_token(world.store.read_slot(account(world, 2))) == "FAKE-REFRESH-b"


def test_export_during_a_run_uses_the_slot(world, tmp_path):
    killed_run(world)
    out = tmp_path / "export.json"

    with runs.RunLock(account(world, 2)):
        transfer.export_accounts(world.store, out, account="2")

    exported = json.loads(out.read_text())["accounts"][0]["rows"]["auth_kv"][KEY]
    assert json.loads(exported)["refresh_token"] == "FAKE-REFRESH-b"


def test_an_older_profile_never_replaces_the_slot_and_says_nothing(world):
    configure(world.cli_dir, refresh={"expires_at": "2029-01-01T00:00:00.000000000Z"})
    go(world, 2)
    configure(world.cli_dir)

    result = switcher.switch_to(world.store, target="2", cli=world.cli, env=world.env)

    assert result.switched and not any("profile" in warning for warning in result.warnings)
    assert refresh_token(kirodb.read_account_rows(world.db)) == "FAKE-REFRESH-b"
    assert world.store.list_unclaimed() == []


def test_another_accounts_login_in_the_profile_is_left_alone_by_a_switch(world):
    configure(world.cli_dir, login_as="c")
    go(world, 2)  # the run itself already kept that login in unclaimed
    configure(world.cli_dir)
    kept = world.store.list_unclaimed()

    result = switcher.switch_to(world.store, target="2", cli=world.cli, env=world.env)

    assert result.switched and world.store.list_unclaimed() == kept
    assert kirodb.read_account_rows(world.db).fingerprint == fingerprint_of("b")


def test_an_unreadable_profile_database_does_not_stop_a_switch(world):
    killed_run(world)
    profile_db(world, 2).write_bytes(b"not a database")

    result = switcher.switch_to(world.store, target="2", cli=world.cli, env=world.env)

    assert result.switched and refresh_token(kirodb.read_account_rows(world.db)) == "FAKE-REFRESH-b"


def test_an_account_that_never_ran_has_no_profile_to_reconcile(world):
    assert runs.reconcile(world.store, account(world, 3)) == []


# ---- a login that the slot refuses is kept (S7) ----


def test_a_login_the_slot_refuses_after_a_run_is_kept_in_unclaimed(world):
    configure(world.cli_dir, refresh={"expires_at": "not a date", "refresh_token": "FAKE-UNSAVED-b"})

    result = go(world, 2)

    kept = world.store.list_unclaimed()
    assert any("not saved" in warning and kept[0]["id"] in warning for warning in result.warnings)
    assert len(kept) == 1 and refresh_token(world.store.read_slot(account(world, 2))) == "FAKE-REFRESH-b"


def test_a_login_the_next_run_would_overwrite_is_kept_in_unclaimed(world):
    configure(world.cli_dir, refresh={"expires_at": "not a date", "refresh_token": "FAKE-UNSAVED-b"})
    go(world, 2)
    for entry in world.store.list_unclaimed():
        world.store.purge_unclaimed(entry["id"])
    configure(world.cli_dir)

    result = go(world, 2)

    kept = world.store.list_unclaimed()
    assert result.exit_code == 0 and len(kept) == 1
    assert "FAKE-UNSAVED-b" in (world.root / "unclaimed" / f"{kept[0]['id']}.json").read_text()


def test_an_older_profile_is_not_stashed_by_the_next_run(world):
    configure(world.cli_dir, refresh={"expires_at": "2029-01-01T00:00:00.000000000Z"})
    go(world, 2)
    configure(world.cli_dir)

    go(world, 2)

    assert world.store.list_unclaimed() == []
