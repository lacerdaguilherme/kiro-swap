"""A kswap killed between writing a slot (new fingerprint) and saving sequence.json repairs itself next time."""

from __future__ import annotations

from dataclasses import replace

import pytest
from helpers_data import bundle, entry, make_store, write_bundle
from helpers_foundation import make_rows

from kiro_swap import accounts, cli, transfer
from kiro_swap.exceptions import StoreError
from kiro_swap.locking import FileLock
from kiro_swap.store import Store


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "root"))


def _fingerprint_of(store: Store, number: int) -> str | None:
    return store.load().accounts[number].fingerprint


def _ahead(store: Store, number: int = 1, client: str = "client-new"):
    """The state a hard kill leaves: the slot holds `client`'s login, the roster the old fingerprint, a note is pending."""
    account = store.load().accounts[number]
    rows = make_rows(client)
    store.mark_pending(account.id, rows.fingerprint)
    store.write_slot(account.id, rows)
    return account, rows


def test_a_slot_ahead_of_the_roster_is_repaired_and_the_note_dropped(tmp_path):
    store = make_store(tmp_path / "root", 2)
    account, rows = _ahead(store)
    with pytest.raises(StoreError):
        store.read_slot(store.load().accounts[1])

    assert store.repair_pending() == [1]

    assert _fingerprint_of(store, 1) == rows.fingerprint
    assert store.read_slot(store.load().accounts[1]) == rows
    assert not list((store.root / "pending").glob("*.json"))
    assert store.repair_pending() == []


def test_nothing_pending_takes_no_lock(tmp_path):
    store = make_store(tmp_path / "root", 1)
    with FileLock(store.root / ".lock"):
        assert store.repair_pending() == []  # would time out if it asked for the lock


def test_a_note_whose_slot_never_moved_is_just_dropped(tmp_path):
    store = make_store(tmp_path / "root", 1)
    account = store.load().accounts[1]
    store.mark_pending(account.id, make_rows("client-new").fingerprint)  # killed before the slot was written

    assert store.repair_pending() == []

    assert _fingerprint_of(store, 1) == account.fingerprint
    assert not list((store.root / "pending").glob("*.json"))


def test_a_note_for_an_account_that_is_gone_or_already_current_is_dropped(tmp_path):
    store = make_store(tmp_path / "root", 1)
    store.mark_pending("deadbeef", "x")
    account = store.load().accounts[1]
    store.mark_pending(account.id, account.fingerprint)

    assert store.repair_pending() == []
    assert not list((store.root / "pending").glob("*.json"))


def test_an_unreadable_note_or_slot_is_dropped_without_failing(tmp_path):
    store = make_store(tmp_path / "root", 1)
    account = store.load().accounts[1]
    (store.root / "pending").mkdir()
    (store.root / "pending" / f"{account.id}.json").write_text("not json")
    assert store.repair_pending() == []

    store.mark_pending(account.id, "x")
    (store.root / "credentials" / f"{account.id}.json").unlink()
    assert store.repair_pending() == []
    assert not list((store.root / "pending").glob("*.json"))


def test_a_note_stays_while_the_slot_cannot_be_read_and_is_used_once_it_can(tmp_path, monkeypatch):
    from kiro_swap.exceptions import EncryptionKeyMissing

    store = make_store(tmp_path / "root", 2)
    _, rows = _ahead(store)
    real = Store._slot_rows
    monkeypatch.setattr(Store, "_slot_rows", lambda self, account: (_ for _ in ()).throw(EncryptionKeyMissing("no passphrase")))
    assert store.repair_pending() == []  # no passphrase: nothing could be checked
    assert len(list((store.root / "pending").glob("*.json"))) == 1
    monkeypatch.setattr(Store, "_slot_rows", lambda self, account: (_ for _ in ()).throw(OSError("transient")))
    assert store.repair_pending() == []
    assert len(list((store.root / "pending").glob("*.json"))) == 1
    monkeypatch.setattr(Store, "_slot_rows", real)
    assert store.repair_pending() == [1]
    assert _fingerprint_of(store, 1) == rows.fingerprint and not list((store.root / "pending").glob("*.json"))


def test_a_note_stays_when_the_repair_cannot_be_saved(tmp_path, monkeypatch):
    store = make_store(tmp_path / "root", 1)
    _, rows = _ahead(store)
    monkeypatch.setattr(Store, "save", lambda self, roster: (_ for _ in ()).throw(OSError("disk full")))
    assert store.repair_pending() == []
    assert len(list((store.root / "pending").glob("*.json"))) == 1
    monkeypatch.undo()
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "root"))
    assert store.repair_pending() == [1] and _fingerprint_of(store, 1) == rows.fingerprint


def test_a_note_stays_while_the_roster_cannot_be_read(tmp_path):
    store = make_store(tmp_path / "root", 1)
    _ahead(store)
    good = (store.root / "sequence.json").read_text()
    (store.root / "sequence.json").write_text("{broken")
    assert store.repair_pending() == []
    assert len(list((store.root / "pending").glob("*.json"))) == 1
    (store.root / "sequence.json").write_text(good)
    assert store.repair_pending() == [1]


def test_a_slot_with_another_fingerprint_than_the_note_is_not_taken_for_the_account(tmp_path):
    store = make_store(tmp_path / "root", 1)
    account = store.load().accounts[1]
    store.mark_pending(account.id, make_rows("client-expected").fingerprint)
    store.write_slot(account.id, make_rows("client-other"))

    assert store.repair_pending() == []
    assert _fingerprint_of(store, 1) == account.fingerprint


def test_main_repairs_before_the_command_and_says_so(tmp_path, capsys, monkeypatch):
    store = make_store(tmp_path / "root", 2)
    _, rows = _ahead(store)
    monkeypatch.setenv("KSWAP_ALLOW_ROOT", "1")

    assert cli.main(["alias"]) == 0

    assert _fingerprint_of(store, 1) == rows.fingerprint
    assert "repaired account 1" in capsys.readouterr().err


# --- the three places that write a slot ahead of the roster leave a note ---------------------------------


def test_import_force_with_a_new_fingerprint_is_repaired_after_a_kill(tmp_path, monkeypatch):
    store = make_store(tmp_path / "root", 1)
    incoming = entry(1, client="client-new")
    src = write_bundle(tmp_path / "in.json", bundle(incoming))
    monkeypatch.setattr(Store, "save", lambda self, roster: (_ for _ in ()).throw(SystemExit("killed")))

    with pytest.raises(SystemExit):
        transfer.import_accounts(store, src, force=True)
    monkeypatch.undo()
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "root"))

    assert store.repair_pending() == [1]
    assert store.read_slot(store.load().accounts[1]).fingerprint == incoming["fingerprint"]


def test_a_finished_import_leaves_no_note(tmp_path):
    store = make_store(tmp_path / "root", 1)
    src = write_bundle(tmp_path / "in.json", bundle(entry(1, client="client-new")))

    transfer.import_accounts(store, src, force=True)

    assert not list((store.root / "pending").glob("*.json"))


def test_add_of_a_known_account_with_a_new_registration_leaves_no_note_and_a_failed_save_clears_it(tmp_path, monkeypatch):
    store = make_store(tmp_path / "root", 1)
    old = store.load().accounts[1]
    rows = make_rows("client-new")
    new_account = replace(old, fingerprint=rows.fingerprint)
    roster = replace(store.load(), accounts={1: new_account})

    accounts.commit_login(store, new_account, roster, rows, old)
    assert not list((store.root / "pending").glob("*.json"))
    assert store.read_slot(store.load().accounts[1]) == rows

    store2 = make_store(tmp_path / "root2", 1)
    old2 = store2.load().accounts[1]
    monkeypatch.setattr(Store, "save", lambda self, r: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        accounts.commit_login(store2, replace(old2, fingerprint=rows.fingerprint), roster, rows, old2)
    assert not list((store2.root / "pending").glob("*.json"))  # the slot was put back: nothing to repair


def test_a_hard_kill_inside_commit_login_is_repaired(tmp_path, monkeypatch):
    store = make_store(tmp_path / "root", 1)
    old = store.load().accounts[1]
    rows = make_rows("client-new")
    roster = replace(store.load(), accounts={1: replace(old, fingerprint=rows.fingerprint)})
    monkeypatch.setattr(Store, "save", lambda self, r: (_ for _ in ()).throw(SystemExit("killed")))
    monkeypatch.setattr(accounts, "undo_slot", lambda *a: None)  # a real kill runs no undo...
    monkeypatch.setattr(Store, "clear_pending", lambda self, slot_id: None)  # ...and no cleanup
    with pytest.raises(SystemExit):
        accounts.commit_login(store, replace(old, fingerprint=rows.fingerprint), roster, rows, old)
    monkeypatch.undo()
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "root"))

    assert store.repair_pending() == [1]
    assert store.read_slot(store.load().accounts[1]) == rows
