"""`kswap run` profiles under encryption at rest: kiro-cli keeps their database as plain SQLite, so the login leaves it."""

import os

import pytest
from helpers_run import child_calls, configure, make_run_kiro
from helpers_switch import make_world

from kiro_swap import encryption, kirodb, runs
from kiro_swap.exceptions import DbError

LATER = "2031-06-01T00:00:00.000000000Z"


@pytest.fixture
def world(tmp_path, monkeypatch, crypto):
    w = make_world(tmp_path, monkeypatch)
    w.cli = make_run_kiro(w.cli_dir)
    monkeypatch.chdir(tmp_path)
    return w


def go(w, number, *args):
    account = w.store.load().accounts[number]
    return runs.run_account(w.store, account, args, cli=w.cli, base_env=os.environ)


def profile_rows(w, number):
    account = w.store.load().accounts[number]
    return kirodb.read_account_rows(runs.profile_dir(account) / "xdg" / "kiro-cli" / "data.sqlite3")


def test_a_run_with_encryption_on_leaves_no_login_in_the_profile(world):
    encryption.enable(world.root)
    result = go(world, 2, "chat")
    assert result.mode == "profile" and result.warnings == ()
    assert child_calls(world.cli_dir)[0]["access_token"] == "FAKE-ACCESS-b"
    assert profile_rows(world, 2).auth_kv == {}
    assert go(world, 2, "chat").warnings == ()  # the next run puts the slot's login back
    assert child_calls(world.cli_dir)[1]["access_token"] == "FAKE-ACCESS-b"


def test_the_refreshed_token_reaches_the_sealed_slot_before_the_profile_is_emptied(world):
    encryption.enable(world.root)
    configure(world.cli_dir, refresh={"expires_at": LATER, "access_token": "FAKE-REFRESHED-b"})
    go(world, 2, "chat")
    assert "FAKE-REFRESHED-b" in world.store.read_slot(world.store.load().accounts[2]).auth_kv["kirocli:odic:token"]
    assert profile_rows(world, 2).auth_kv == {}


def test_the_scrub_leaves_no_token_bytes_in_the_profile_database_file(world):
    encryption.enable(world.root)
    go(world, 2, "chat")
    account = world.store.load().accounts[2]
    base = runs.profile_dir(account) / "xdg" / "kiro-cli"
    leftovers = b"".join(f.read_bytes() for f in base.glob("data.sqlite3*"))
    assert profile_rows(world, 2).auth_kv == {}
    assert b"FAKE-ACCESS-b" not in leftovers and b"FAKE-REFRESH-b" not in leftovers


def test_a_run_with_encryption_off_keeps_the_profile_as_before(world):
    go(world, 2, "chat")
    assert profile_rows(world, 2).auth_kv != {}
    assert runs.profile_has_login(world.store.load().accounts[2])


def test_enable_empties_the_profiles_a_killed_run_left_after_saving_their_token(world):
    configure(world.cli_dir, refresh={"expires_at": LATER, "access_token": "FAKE-NEWER-b"})
    go(world, 2, "chat")  # encryption off: the profile keeps the refreshed login
    assert encryption.status(world.root).profiles_with_login == 1
    change = encryption.enable(world.root)
    assert change.profiles == 1 and change.notes == ()
    assert profile_rows(world, 2).auth_kv == {}
    assert "FAKE-NEWER-b" in world.store.read_slot(world.store.load().accounts[2]).auth_kv["kirocli:odic:token"]
    assert encryption.status(world.root).profiles_with_login == 0
    assert "profile" in encryption.format_change(change)


def test_a_profile_whose_run_is_still_going_is_left_and_said(world):
    go(world, 2, "chat")
    account = world.store.load().accounts[2]
    with runs.RunLock(account):
        change = encryption.enable(world.root)
    assert change.profiles == 0 and "in progress" in change.notes[0]
    assert profile_rows(world, 2).auth_kv != {}
    assert encryption.enable(world.root).profiles == 1  # run again once it ended


def test_a_profile_that_cannot_be_saved_keeps_its_login_and_says_why(world, monkeypatch):
    go(world, 2, "chat")
    monkeypatch.setattr(runs, "write_back", lambda store, account: (_ for _ in ()).throw(DbError("boom")))
    change = encryption.enable(world.root)
    assert change.profiles == 0 and "boom" in change.notes[0]
    assert profile_rows(world, 2).auth_kv != {}


def test_a_scrub_that_fails_warns_and_the_login_stays(world, monkeypatch):
    encryption.enable(world.root)
    real, calls = kirodb.swap_account_rows, []

    def failing(db, decide, **kwargs):
        calls.append(db)
        if len(calls) == 2:  # the first call puts the slot's login in the profile, the second is the scrub
            raise DbError("locked")
        return real(db, decide, **kwargs)

    monkeypatch.setattr(runs.kirodb, "swap_account_rows", failing)
    result = go(world, 2, "chat")
    assert any("stays in plain text" in w and "locked" in w for w in result.warnings)


def test_a_profile_database_that_cannot_be_read_counts_as_no_login(world):
    go(world, 2, "chat")
    account = world.store.load().accounts[2]
    (runs.profile_dir(account) / "xdg" / "kiro-cli" / "data.sqlite3").write_bytes(b"not a database")
    assert not runs.profile_has_login(account)


def test_an_unreadable_roster_means_no_profiles_to_clean(world):
    (world.root / "sequence.json").write_text("{")
    assert encryption._profiles_with_login(world.root) == []
