"""accounts: add, remove, alias/disable/priority/threshold, swap, move (TK-007 / ST-004)."""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import replace

import pytest
from helpers_db import sample_rows
from helpers_login import relogin_rows
from helpers_switch import World, make_world, rows_for, whoami_json

from kiro_swap import accounts, kirodb, paths
from kiro_swap.exceptions import AmbiguousAccount, ConfigError, EmptyLiveLogin, KiroCliError, KswapError, ValidationError
from kiro_swap.locking import FileLock
from kiro_swap.models import AccountRows


def add(w: World, **kwargs):
    return accounts.add_account(w.store, w.cli, w.env, **kwargs)


def set_live(w: World, rows: AccountRows) -> None:
    kirodb.swap_account_rows(w.db, lambda cur: rows)


def slot_files(w: World) -> list[str]:
    folder = w.root / "credentials"
    return sorted(p.name for p in folder.glob("*.json")) if folder.is_dir() else []


def nothing_written(w: World) -> bool:
    return not w.store.sequence_path.exists() and slot_files(w) == []


# --- ST-004/AC-1: add ----------------------------------------------------------------------------


def test_st_004_ac_1_add_stores_the_live_login_in_a_new_slot_with_whoami_identity(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=(), live=sample_rows("a"), active=None, whoami_tag="a")

    acct = add(w)

    assert (acct.number, acct.email) == (1, "a@example.com")
    assert acct.start_url == "https://a.example.invalid/start/#/"
    assert acct.fingerprint == sample_rows("a").fingerprint
    assert acct.token_type == "odic"
    assert acct.kiro_cli_version == "3.13.0"
    assert acct.region == "us-east-2"
    assert acct.profile_arn == "arn:aws:codewhisperer:us-east-1:000000000000:profile/a"
    roster = w.store.load()
    assert roster.accounts[1] == acct and roster.sequence == (1,) and roster.active == 1
    assert w.store.read_slot(acct) == sample_rows("a")
    assert slot_files(w) == [f"{acct.id}.json"]


def test_st_004_ac_1_second_add_takes_the_next_number_and_leaves_the_first_alone(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a",), live=sample_rows("x"), whoami_tag="x")
    first = w.store.load().accounts[1]

    second = add(w, alias="Other")

    roster = w.store.load()
    assert (second.number, second.alias) == (2, "other")
    assert roster.sequence == (1, 2) and roster.active == 2
    assert roster.accounts[1] == first
    assert w.store.read_slot(second) == sample_rows("x")


def test_st_004_ac_1_repeated_add_updates_the_slot_and_keeps_alias_disabled_priority_threshold(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b"))
    roster = w.store.load()
    w.store.save(replace(roster, accounts={**roster.accounts, 1: replace(
        roster.accounts[1], alias="work", disabled=True, priority=7, threshold=80.0)}))
    before = w.store.load().accounts[1]
    refreshed = rows_for("a", expires_at="2032-02-02T00:00:00Z")
    set_live(w, refreshed)

    acct = add(w)

    assert (acct.number, acct.id) == (before.number, before.id)
    assert (acct.alias, acct.disabled, acct.priority, acct.threshold) == ("work", True, 7, 80.0)
    assert w.store.read_slot(acct) == refreshed
    assert len(w.store.load().accounts) == 2 and len(slot_files(w)) == 2


def test_st_004_ac_1_repeated_add_after_a_new_login_matches_by_email_and_start_url(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b"))
    roster = w.store.load()
    w.store.save(replace(roster, accounts={**roster.accounts, 1: replace(roster.accounts[1], alias="work", priority=3)}))
    relogin = replace(sample_rows("a-relogin"), state=dict(sample_rows("a").state))
    set_live(w, relogin)

    acct = add(w)

    assert acct.number == 1 and (acct.alias, acct.priority) == ("work", 3)
    assert acct.fingerprint == relogin.fingerprint
    assert w.store.read_slot(w.store.load().accounts[1]) == relogin
    assert len(w.store.load().accounts) == 2


def test_st_004_ac_1_add_with_an_alias_already_used_by_another_account_writes_nothing(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a",), live=sample_rows("x"), whoami_tag="x")
    w.store.save(w.store.set_alias(w.store.load(), 1, "work"))
    files_before = slot_files(w)

    with pytest.raises(ConfigError):
        add(w, alias="work")

    assert slot_files(w) == files_before and len(w.store.load().accounts) == 1


def test_st_004_ac_1_add_validates_the_alias_before_writing(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=(), live=sample_rows("a"), active=None, whoami_tag="a")

    with pytest.raises(ValidationError):
        add(w, alias="12")

    assert nothing_written(w)


def test_st_004_ac_1_add_runs_whoami_outside_the_lock_and_the_transaction(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=(), live=sample_rows("a"), active=None, whoami_tag="a")
    seen: list[bool] = []
    real = accounts.whoami

    def spy(cli, env, *args, **kwargs):
        try:
            with FileLock(paths.lock_file(), timeout=0.2):
                seen.append(True)
        except KswapError:
            seen.append(False)
        return real(cli, env, *args, **kwargs)

    monkeypatch.setattr(accounts, "whoami", spy)

    account = add(w)

    assert account.number == 1
    assert len(seen) == 1
    assert all(seen)  # the lock was free while whoami (network) ran


# --- ST-004/AC-2: --slot, no live login, no network ------------------------------------------------


def test_st_004_ac_2_slot_taken_by_another_account_asks_and_overwrites_on_yes(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b"), live=sample_rows("x"), whoami_tag="x")
    old_b = w.store.load().accounts[2]
    asked: list[str] = []

    acct = add(w, slot=2, confirm=lambda prompt: asked.append(prompt) or True)

    assert len(asked) == 1 and "2" in asked[0] and "b@example.com" in asked[0] and "[y/N]" in asked[0]
    roster = w.store.load()
    assert roster.accounts[2] == acct and acct.email == "x@example.com"
    assert roster.sequence == (1, 2) and roster.active == 2
    assert f"{old_b.id}.json" not in slot_files(w)
    assert w.store.read_slot(acct) == sample_rows("x")


def test_st_004_ac_2_slot_taken_and_declined_changes_nothing(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b"), live=sample_rows("x"), whoami_tag="x")
    roster_before, files_before = w.store.sequence_path.read_bytes(), slot_files(w)

    with pytest.raises(accounts.Declined):
        add(w, slot=2, confirm=lambda prompt: False)

    assert w.store.sequence_path.read_bytes() == roster_before and slot_files(w) == files_before


def test_st_004_ac_2_slot_taken_without_a_way_to_ask_is_an_error(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b"), live=sample_rows("x"), whoami_tag="x")
    roster_before = w.store.sequence_path.read_bytes()

    with pytest.raises(ValidationError, match="slot 2"):
        add(w, slot=2, confirm=None)
    with pytest.raises(ValidationError, match="slot 2"):
        add(w, slot=2, confirm=lambda prompt: True, no_input=True)

    assert w.store.sequence_path.read_bytes() == roster_before and len(slot_files(w)) == 2


def test_st_004_ac_2_free_slot_number_is_used_without_asking(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a",), live=sample_rows("x"), whoami_tag="x")

    acct = add(w, slot=5, confirm=lambda prompt: pytest.fail("must not ask for a free slot"))

    roster = w.store.load()
    assert acct.number == 5 and roster.sequence == (1, 5) and roster.active == 5


def test_st_004_ac_2_adding_the_same_account_into_another_slot_moves_it_keeping_its_settings(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b"))
    w.store.save(w.store.set_alias(w.store.load(), 1, "work"))
    original_id = w.store.load().accounts[1].id

    acct = add(w, slot=4)

    roster = w.store.load()
    assert acct.number == 4 and acct.alias == "work" and acct.id == original_id
    assert set(roster.accounts) == {2, 4} and roster.sequence == (4, 2)
    assert roster.active == 4


def test_st_004_ac_2_slot_below_one_is_refused(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=(), live=sample_rows("a"), active=None, whoami_tag="a")

    with pytest.raises(ValidationError):
        add(w, slot=0)

    assert nothing_written(w)


def test_st_004_ac_2_no_live_login_is_an_error_and_writes_nothing(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=(), live=None, active=None, whoami_tag=None)

    with pytest.raises(EmptyLiveLogin):
        add(w)

    assert nothing_written(w)


def test_st_004_ac_2_no_email_from_whoami_is_an_error_and_writes_nothing(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=(), live=sample_rows("a"), active=None, whoami_tag="a", whoami_email=None)

    with pytest.raises(KswapError, match="e-mail"):
        add(w)

    assert nothing_written(w)


def test_st_004_ac_2_whoami_failure_is_an_error_and_writes_nothing(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=(), live=sample_rows("a"), active=None, whoami_tag="a")

    def broken(cli, env, *args, **kwargs):
        raise KiroCliError("kiro-cli whoami timed out after 20s")

    monkeypatch.setattr(accounts, "whoami", broken)

    with pytest.raises(KiroCliError):
        add(w)

    assert nothing_written(w)


def test_st_004_ac_2_login_that_changes_while_whoami_runs_is_refused(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=(), live=sample_rows("a"), active=None, whoami_tag="a")
    real = accounts.whoami

    def whoami_then_switch_login(cli, env, *args, **kwargs):
        result = real(cli, env, *args, **kwargs)
        set_live(w, sample_rows("other"))
        return result

    monkeypatch.setattr(accounts, "whoami", whoami_then_switch_login)

    with pytest.raises(KswapError, match="changed"):
        add(w)

    assert nothing_written(w)


def test_st_004_ac_2_the_confirmation_prompt_runs_outside_the_lock_and_the_roster_is_reread(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b"), live=sample_rows("x"), whoami_tag="x")
    state: dict = {}

    def confirm(prompt: str) -> bool:
        with FileLock(paths.lock_file(), timeout=0.2):  # raises LockTimeout if add held it while asking
            state["lock_free"] = True
            w.store.save(w.store.set_alias(w.store.load(), 1, "edited-while-asking"))
        return True

    add(w, slot=2, confirm=confirm)

    roster = w.store.load()
    assert state == {"lock_free": True}
    assert roster.accounts[1].alias == "edited-while-asking"
    assert roster.accounts[2].email == "x@example.com"


def test_st_004_ac_2_slot_given_to_a_different_account_while_asking_is_refused(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b"), live=sample_rows("x"), whoami_tag="x")

    def confirm(prompt: str) -> bool:
        roster = w.store.load()
        w.store.save(replace(roster, accounts={**roster.accounts, 2: replace(roster.accounts[2], id="99999999")}))
        return True

    with pytest.raises(ConfigError, match="changed"):
        add(w, slot=2, confirm=confirm)

    assert w.store.load().accounts[2].id == "99999999" and len(slot_files(w)) == 2


# --- ST-004/AC-3: remove ------------------------------------------------------------------------------


def test_st_004_ac_3_remove_with_yes_deletes_the_slot_and_does_not_renumber(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("x"), whoami_tag="x")
    removed_id = w.store.load().accounts[2].id
    kept = {n: a for n, a in w.store.load().accounts.items() if n != 2}

    gone = accounts.remove_account(w.store, "2", yes=True)

    roster = w.store.load()
    assert gone.number == 2
    assert roster.sequence == (1, 3) and roster.accounts == kept and roster.active == 1
    assert f"{removed_id}.json" not in slot_files(w) and len(slot_files(w)) == 2


def test_st_004_ac_3_remove_asks_y_n_and_deletes_on_yes(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("x"), whoami_tag="x")
    asked: list[str] = []

    accounts.remove_account(w.store, "b@example.com", confirm=lambda p: asked.append(p) or True)

    assert len(asked) == 1 and "[y/N]" in asked[0] and "b@example.com" in asked[0]
    assert set(w.store.load().accounts) == {1, 3}


def test_st_004_ac_3_remove_declined_keeps_everything(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("x"), whoami_tag="x")
    before, files = w.store.sequence_path.read_bytes(), slot_files(w)

    with pytest.raises(accounts.Declined):
        accounts.remove_account(w.store, "2", confirm=lambda p: False)

    assert w.store.sequence_path.read_bytes() == before and slot_files(w) == files


def test_st_004_ac_3_remove_without_tty_or_yes_is_an_error(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("x"), whoami_tag="x")
    before, files = w.store.sequence_path.read_bytes(), slot_files(w)

    with pytest.raises(ValidationError, match="--yes"):
        accounts.remove_account(w.store, "2", confirm=None)

    assert w.store.sequence_path.read_bytes() == before and slot_files(w) == files


def test_st_004_ac_3_remove_unknown_account_is_a_config_error(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)

    with pytest.raises(ConfigError):
        accounts.remove_account(w.store, "9", yes=True)


def test_st_004_ac_3_removing_the_account_whose_login_is_live_needs_the_reinforced_confirmation(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)  # live login is account 1, the active one
    before, files = w.store.sequence_path.read_bytes(), slot_files(w)

    with pytest.raises(ValidationError, match="live login"):
        accounts.remove_account(w.store, "1", yes=True)
    with pytest.raises(accounts.Declined):
        accounts.remove_account(w.store, "1", yes=True, confirm_active=lambda p: False)

    assert w.store.sequence_path.read_bytes() == before and slot_files(w) == files

    accounts.remove_account(w.store, "1", yes=True, confirm_active=lambda p: True)

    roster = w.store.load()
    assert roster.sequence == (2, 3) and roster.active is None
    assert kirodb.read_account_rows(w.db) == sample_rows("a")  # the live login itself is never touched


def test_st_004_ac_3_removing_the_active_account_when_the_live_login_is_another_needs_no_reinforcement(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("x"), whoami_tag="x")  # roster active=1, live is "x"

    accounts.remove_account(w.store, "1", yes=True)

    assert set(w.store.load().accounts) == {2, 3}


def test_st_004_ac_3_remove_rereads_the_roster_inside_the_lock(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("x"), whoami_tag="x")

    def confirm(prompt: str) -> bool:
        w.store.save(w.store.set_alias(w.store.load(), 3, "edited-while-asking"))
        return True

    accounts.remove_account(w.store, "2", confirm=confirm)

    assert w.store.load().accounts[3].alias == "edited-while-asking"


# --- ST-004/AC-4: metadata is idempotent and validated before writing -----------------------------------


class SaveCounter:
    def __init__(self, store) -> None:
        self.count = 0
        self._real = store.save
        store.save = self  # type: ignore[method-assign]

    def __call__(self, roster) -> None:
        self.count += 1
        self._real(roster)


def test_st_004_ac_4_alias_is_set_idempotently(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)

    first = accounts.set_alias(w.store, "2", "Work")
    counter = SaveCounter(w.store)
    again = accounts.set_alias(w.store, "work", "work")

    assert first.alias == again.alias == "work"
    assert counter.count == 0  # nothing changed, nothing written
    assert accounts.set_alias(w.store, "2", None).alias is None
    assert w.store.load().accounts[2].alias is None


def test_st_004_ac_4_invalid_or_duplicate_alias_is_refused_before_writing(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    accounts.set_alias(w.store, "1", "work")
    before = w.store.sequence_path.read_bytes()

    for bad in ("12", "-x", "has space", ""):
        with pytest.raises(ValidationError):
            accounts.set_alias(w.store, "2", bad)
    with pytest.raises(ConfigError):
        accounts.set_alias(w.store, "2", "work")

    assert w.store.sequence_path.read_bytes() == before


def test_st_004_ac_4_disable_and_enable_are_idempotent(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)

    assert accounts.set_disabled(w.store, "2", True).disabled is True
    counter = SaveCounter(w.store)
    assert accounts.set_disabled(w.store, "2", True).disabled is True
    assert counter.count == 0
    assert accounts.set_disabled(w.store, "2", False).disabled is False
    assert w.store.load().accounts[2].disabled is False and counter.count == 1


def test_st_004_ac_4_priority_and_threshold_are_validated_then_idempotent(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    before = w.store.sequence_path.read_bytes()

    with pytest.raises(ValidationError):
        accounts.set_priority(w.store, "1", 1001)
    with pytest.raises(ValidationError):
        accounts.set_priority(w.store, "1", "high")
    with pytest.raises(ValidationError):
        accounts.set_threshold(w.store, "1", 10)
    assert w.store.sequence_path.read_bytes() == before

    assert accounts.set_priority(w.store, "1", "5").priority == 5
    assert accounts.set_threshold(w.store, "1", "85").threshold == 85.0
    counter = SaveCounter(w.store)
    accounts.set_priority(w.store, "1", 5)
    accounts.set_threshold(w.store, "1", 85.0)
    assert counter.count == 0
    assert accounts.set_threshold(w.store, "1", None).threshold is None


def test_st_004_ac_4_unknown_account_is_a_config_error(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)

    with pytest.raises(ConfigError):
        accounts.set_priority(w.store, "9", 1)


def test_st_004_ac_4_concurrent_edits_to_different_accounts_are_all_kept(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b", "c", "d", "e", "f"))
    errors: list[BaseException] = []

    def work(number: int) -> None:
        try:
            accounts.set_priority(w.store, str(number), number * 10)
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(1, 7)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert {n: a.priority for n, a in w.store.load().accounts.items()} == {n: n * 10 for n in range(1, 7)}


def test_st_004_ac_4_swap_is_one_atomic_write_of_sequence_json_and_slots_do_not_move(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    accounts.set_alias(w.store, "1", "first")
    before = w.store.load()
    slots_before = {p.name: p.read_bytes() for p in (w.root / "credentials").glob("*.json")}
    counter = SaveCounter(w.store)

    result = accounts.swap_accounts(w.store, "first", "3")

    after = w.store.load()
    assert counter.count == 1
    assert result == after
    assert after.accounts[3].id == before.accounts[1].id and after.accounts[1].id == before.accounts[3].id
    assert after.accounts[3].alias == "first" and after.accounts[3].email == "a@example.com"
    assert after.accounts[1].email == "c@example.com"
    assert after.active == 3  # the active account travels with its slot
    assert after.sequence == before.sequence
    assert {p.name: p.read_bytes() for p in (w.root / "credentials").glob("*.json")} == slots_before
    assert w.store.read_slot(after.accounts[3]) == sample_rows("a")


def test_st_004_ac_4_swap_with_itself_or_unknown_account_is_refused(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    before = w.store.sequence_path.read_bytes()

    with pytest.raises(ValidationError):
        accounts.swap_accounts(w.store, "1", "a@example.com")
    with pytest.raises(ConfigError):
        accounts.swap_accounts(w.store, "1", "9")

    assert w.store.sequence_path.read_bytes() == before


def test_st_004_ac_4_move_to_a_free_slot_keeps_the_id_and_the_position_in_the_rotation(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    before = w.store.load()
    counter = SaveCounter(w.store)

    after = accounts.move_account(w.store, "2", 7)

    assert counter.count == 1
    assert set(after.accounts) == {1, 3, 7} and after.sequence == (1, 7, 3)
    assert after.accounts[7].id == before.accounts[2].id and after.active == 1
    assert w.store.load() == after


def test_st_004_ac_4_move_of_the_active_account_updates_the_active_number(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)

    after = accounts.move_account(w.store, "1", "9")

    assert after.active == 9 and 1 not in after.accounts


def test_st_004_ac_4_move_onto_an_occupied_slot_swaps(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)

    after = accounts.move_account(w.store, "1", 2)

    assert after.accounts[2].email == "a@example.com" and after.accounts[1].email == "b@example.com"
    assert after.active == 2


def test_st_004_ac_4_move_to_the_same_slot_writes_nothing(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    counter = SaveCounter(w.store)

    after = accounts.move_account(w.store, "2", "2")

    assert counter.count == 0 and after == w.store.load()


def test_st_004_ac_4_move_refuses_bad_destinations_before_writing(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    before = w.store.sequence_path.read_bytes()

    for bad in (0, -1, "x", 100_000):
        with pytest.raises(ValidationError):
            accounts.move_account(w.store, "1", bad)

    assert w.store.sequence_path.read_bytes() == before


def test_st_004_ac_4_swap_and_move_never_touch_the_kiro_database(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    db_before = w.db.read_bytes()

    accounts.swap_accounts(w.store, "1", "2")
    accounts.move_account(w.store, "3", 8)

    assert w.db.read_bytes() == db_before


# --- failures and edge cases ---------------------------------------------------------------------------


def _failing_save(store, monkeypatch) -> None:
    def boom(roster):
        raise OSError("disk full")

    monkeypatch.setattr(store, "save", boom)


def test_st_004_ac_1_a_failed_roster_write_removes_the_new_slot_file(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=(), live=sample_rows("a"), active=None, whoami_tag="a")
    _failing_save(w.store, monkeypatch)

    with pytest.raises(OSError):
        add(w)

    assert slot_files(w) == []


def test_st_004_ac_1_a_failed_roster_write_restores_the_updated_slot_file(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b"))
    set_live(w, rows_for("a", expires_at="2032-02-02T00:00:00Z"))
    _failing_save(w.store, monkeypatch)

    with pytest.raises(OSError):
        add(w)

    assert w.store.read_slot(w.store.load().accounts[1]) == sample_rows("a")


def test_st_004_ac_2_moving_an_account_onto_another_slot_drops_its_old_number(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b", "c"))
    old_b = w.store.load().accounts[2]

    acct = add(w, slot=2, confirm=lambda prompt: True)  # live login is account a, which sits in slot 1

    roster = w.store.load()
    assert acct.number == 2 and acct.email == "a@example.com"
    assert set(roster.accounts) == {2, 3} and roster.sequence == (2, 3)
    assert f"{old_b.id}.json" not in slot_files(w)


def test_st_004_ac_1_a_profile_without_a_readable_arn_is_stored_as_none(tmp_path, monkeypatch):
    live = sample_rows("a")
    live = replace(live, state={**live.state, "api.codewhisperer.profile": "{}"})
    w = make_world(tmp_path, monkeypatch, tags=(), live=live, active=None, whoami_tag="a")

    assert add(w).profile_arn is None


def test_st_004_ac_1_whoami_without_start_url_falls_back_to_the_stored_one(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=(), live=sample_rows("a"), active=None, whoami_tag="a")
    from kiro_swap.kirocli import WhoAmI

    monkeypatch.setattr(accounts, "whoami", lambda cli, env: WhoAmI("IamIdentityCenter", None, None, "a@example.com"))

    acct = add(w)

    assert (acct.start_url, acct.region) == ("https://a.example.invalid/start/#/", "us-east-2")


def test_st_004_ac_3_remove_of_a_roster_entry_that_changed_while_asking_is_refused(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("x"), whoami_tag="x")

    def confirm(prompt: str) -> bool:
        accounts.set_priority(w.store, "2", 9)
        return True

    with pytest.raises(ConfigError, match="changed"):
        accounts.remove_account(w.store, "2", confirm=confirm)

    assert 2 in w.store.load().accounts


def test_st_004_ac_3_without_a_database_the_account_is_not_the_live_login(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    w.db.unlink()

    accounts.remove_account(w.store, "1", yes=True)

    assert set(w.store.load().accounts) == {2, 3}


def test_st_004_ac_3_an_account_without_fingerprint_counts_as_live_when_it_is_the_active_one(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("x"), whoami_tag="x")
    roster = w.store.load()
    w.store.save(replace(roster, accounts={**roster.accounts, 1: replace(roster.accounts[1], fingerprint=None)}))
    w.store.write_slot(roster.accounts[1].id, sample_rows("a"))

    with pytest.raises(ValidationError, match="live login"):
        accounts.remove_account(w.store, "1", yes=True)


# --- ST-004/AC-3: the live-login guard of remove fails closed ----------------------------------------------


def test_st_004_ac_3_an_unreadable_live_database_still_asks_the_reinforced_question(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)  # account 1 is the live, active login
    conn = sqlite3.connect(w.db)  # a newer kiro-cli stored a key kswap does not know: the database cannot be read
    conn.execute("INSERT INTO auth_kv VALUES ('kirocli:future:token', '{}')")
    conn.commit()
    conn.close()

    with pytest.raises(ValidationError, match="live login"):
        accounts.remove_account(w.store, "1", yes=True)

    assert 1 in w.store.load().accounts and len(slot_files(w)) == 3
    accounts.remove_account(w.store, "1", yes=True, confirm_active=lambda prompt: True)
    assert set(w.store.load().accounts) == {2, 3}


def test_st_004_ac_3_a_missing_live_database_means_there_is_no_live_login_to_protect(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    w.db.unlink()

    accounts.remove_account(w.store, "1", yes=True)

    assert set(w.store.load().accounts) == {2, 3}


# --- ST-004/AC-2 and AC-4: slot numbers are plain, bounded digits -------------------------------------------


def test_st_004_ac_2_add_slot_has_the_same_ceiling_as_move(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a",), whoami_tag="a")

    with pytest.raises(ValidationError, match="9999"):
        add(w, slot=accounts.MAX_SLOT + 1)
    with pytest.raises(ValidationError):
        add(w, slot=10**9)
    assert w.store.load().sequence == (1,)

    set_live(w, sample_rows("z"))
    (w.cli_dir / "config.json").write_text(json.dumps({"whoami": {"stdout": whoami_json("z")}, "version": {"stdout": "kiro-cli 3.13.0\n"}}))
    assert add(w, slot=accounts.MAX_SLOT).number == accounts.MAX_SLOT


@pytest.mark.parametrize("bad", ["1_0", "+5", "-5", "\u0665", " 5 5", "5.0", "", "99999999999999999999"])
def test_st_004_ac_4_move_accepts_only_ascii_digits_within_the_ceiling(tmp_path, monkeypatch, bad):
    w = make_world(tmp_path, monkeypatch)
    before = w.store.sequence_path.read_bytes()

    with pytest.raises(ValidationError):
        accounts.move_account(w.store, "1", bad)

    assert w.store.sequence_path.read_bytes() == before


def test_st_004_ac_4_move_still_takes_plain_digits_with_spaces_around_them(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)

    accounts.move_account(w.store, "1", " 7 ")

    assert set(w.store.load().accounts) == {2, 3, 7}


# --- ST-004/AC-1: the shared helpers are public API and add uses the shared owner rule -----------------------


def test_st_004_ac_1_add_of_a_login_that_two_accounts_could_own_by_email_refuses_to_pick_one(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("a"), whoami_tag="a")
    roster = w.store.load()
    twin = replace(roster.accounts[2], email="a@example.com", start_url=roster.accounts[1].start_url, fingerprint="other-1")
    other = replace(roster.accounts[1], fingerprint="other-2")
    w.store.save(replace(roster, accounts={**roster.accounts, 1: other, 2: twin}))
    set_live(w, relogin_rows("a"))  # a new client_id: only e-mail + start URL can say whose it is

    before, files = w.store.sequence_path.read_bytes(), slot_files(w)

    with pytest.raises(AmbiguousAccount, match="accounts 1 and 2"):
        add(w)  # two matches prove nothing: neither slot is overwritten by guess

    assert w.store.sequence_path.read_bytes() == before and slot_files(w) == files


def test_st_004_ac_1_login_and_accounts_share_public_helpers():
    for name in ("Identity", "Plan", "find_existing", "new_account", "previous_rows", "undo_slot", "commit_login"):
        assert hasattr(accounts, name), name
