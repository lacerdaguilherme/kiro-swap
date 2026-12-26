"""The store seals credentials/ and unclaimed/ once `encryption.json` exists, and reads both kinds meanwhile."""

import json

import pytest
from helpers_data import make_store
from helpers_foundation import make_rows

from kiro_swap import encryption, vault
from kiro_swap.store import Store
from kiro_swap.exceptions import EncryptionError, EncryptionKeyMissing, WrongPassphrase


def _enable(store, passphrase):
    state, cipher = vault.new_state(passphrase)
    vault.write_state(store.root, state)
    return cipher


def test_a_slot_written_while_encryption_is_on_is_sealed_and_reads_back(crypto, tmp_path):
    store = make_store(tmp_path, 1)
    _enable(store, crypto)
    rows = make_rows("client-9")
    store.write_slot("00000001", rows)
    text = (tmp_path / "credentials" / "00000001.json").read_text()
    assert "FAKE-ACCESS" not in text and "client-9" not in text
    assert vault.read_json(tmp_path / "credentials" / "00000001.json", tmp_path)["rows"] == rows.to_dict()


def test_a_plain_slot_is_still_read_after_encryption_is_enabled(crypto, tmp_path):
    store = make_store(tmp_path, 1)
    account = store.load().accounts[1]
    before = store.read_slot(account)
    _enable(store, crypto)
    assert store.read_slot(account) == before


def test_unclaimed_logins_are_sealed_listed_and_pruned(crypto, tmp_path):
    store = make_store(tmp_path, 1)
    _enable(store, crypto)
    ids = [store.stash_unclaimed(make_rows(f"client-{n}")) for n in range(7)]
    files = sorted((tmp_path / "unclaimed").glob("*.json"))
    assert len(files) == 5 and all("FAKE-ACCESS" not in f.read_text() for f in files)
    listed = store.list_unclaimed()
    assert len(listed) == 5 and all("fingerprint" in item for item in listed)
    assert set(item["id"] for item in listed) <= set(ids)


def test_the_unclaimed_count_needs_no_passphrase(crypto, tmp_path, monkeypatch):
    store = make_store(tmp_path, 1)
    _enable(store, crypto)
    store.stash_unclaimed(make_rows("client-3"))
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    assert store.unclaimed_count() == 1
    with pytest.raises(EncryptionKeyMissing):
        store.list_unclaimed()


def test_the_unclaimed_count_of_a_store_without_the_folder_is_zero(tmp_path):
    assert make_store(tmp_path, 1).unclaimed_count() == 0


def test_reading_a_sealed_slot_without_the_key_is_a_clear_error(crypto, tmp_path, monkeypatch):
    store = make_store(tmp_path, 1)
    _enable(store, crypto)
    store.write_slot("00000001", make_rows("client-1"))
    account = store.load().accounts[1]
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    with pytest.raises(EncryptionKeyMissing, match="KSWAP_PASSPHRASE"):
        store.read_slot(account)
    monkeypatch.setenv("KSWAP_PASSPHRASE", "wrong")
    with pytest.raises(WrongPassphrase):
        store.read_slot(account)


def test_the_store_hands_out_its_cipher_only_while_encryption_is_on(crypto, tmp_path):
    store = make_store(tmp_path, 1)
    assert store.cipher() is None
    _enable(store, crypto)
    assert store.cipher() is not None
    assert json.loads((tmp_path / "sequence.json").read_text())["accounts"]  # the roster stays readable text


def test_a_damaged_sealed_unclaimed_file_is_listed_as_unreadable_and_does_not_stop_a_new_stash(crypto, tmp_path):
    store = Store(tmp_path)
    store.stash_unclaimed(make_rows("client-0"))
    encryption.enable(tmp_path)
    damaged = tmp_path / "unclaimed" / "deadbeef.json"
    damaged.write_text('{"kswapEncrypted": 1, "nonce": "AAAAAAAAAAAAAAAA", "data": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"}\n')
    assert [e.get("error") for e in store.list_unclaimed() if e["id"] == "deadbeef"] == ["unreadable"]
    new = store.stash_unclaimed(make_rows("client-1"))  # the write goes on: the file is only the oldest
    assert (tmp_path / "unclaimed" / f"{new}.json").is_file()


def test_a_sealed_unclaimed_file_the_key_does_not_open_is_never_pruned(crypto, tmp_path):
    store = Store(tmp_path)
    encryption.enable(tmp_path)
    foreign = tmp_path / "unclaimed" / "deadbeef.json"
    foreign.parent.mkdir(exist_ok=True)
    foreign.write_text('{"kswapEncrypted": 1, "nonce": "AAAAAAAAAAAAAAAA", "data": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"}\n')
    reports = [store.stash_unclaimed_report(make_rows(f"client-{n}")) for n in range(7)]
    assert foreign.exists()  # a file that cannot be opened because of encryption is kept, and is not counted in the cap
    assert not any("deadbeef" in report.pruned for report in reports)
    assert len([p for p in (tmp_path / "unclaimed").glob("*.json") if p != foreign]) == 5


def test_a_damaged_plain_unclaimed_file_is_the_first_to_go_when_the_cap_is_reached(crypto, tmp_path):
    store = Store(tmp_path)
    encryption.enable(tmp_path)
    damaged = tmp_path / "unclaimed" / "deadbeef.json"
    damaged.parent.mkdir(exist_ok=True)
    damaged.write_bytes(b"\xff\xfe")
    for n in range(6):
        store.stash_unclaimed(make_rows(f"client-{n}"))
    assert not damaged.exists() and store.unclaimed_count() == 5


def test_with_encryption_json_gone_sealed_unclaimed_files_are_kept_and_the_restore_error_is_raised(crypto, tmp_path):
    store = Store(tmp_path)
    encryption.enable(tmp_path)
    for n in range(5):
        store.stash_unclaimed(make_rows(f"client-{n}"))
    (tmp_path / vault.STATE_NAME).unlink()
    before = sorted(p.name for p in (tmp_path / "unclaimed").glob("*.json"))
    with pytest.raises(EncryptionError, match="restore encryption.json"):
        store.stash_unclaimed(make_rows("client-new"))
    with pytest.raises(EncryptionError, match="restore encryption.json"):
        store.list_unclaimed()
    assert sorted(p.name for p in (tmp_path / "unclaimed").glob("*.json")) == before  # nothing deleted, no plain login added


def test_a_wrong_passphrase_is_still_an_error_for_the_unclaimed_list_not_a_list_of_unreadable_files(crypto, tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.stash_unclaimed(make_rows("client-0"))
    encryption.enable(tmp_path)
    monkeypatch.setenv("KSWAP_PASSPHRASE", "another passphrase entirely")
    with pytest.raises(WrongPassphrase):
        store.list_unclaimed()


def test_a_reader_that_meets_the_end_of_disable_between_its_two_reads_gets_the_plain_file(crypto, tmp_path, monkeypatch):
    store = make_store(tmp_path, 1)
    account = store.load().accounts[1]
    encryption.enable(tmp_path)
    sealed_text = (tmp_path / "credentials" / f"{account.id}.json").read_text()
    plain = encryption.disable(tmp_path) and (tmp_path / "credentials" / f"{account.id}.json")
    reads = iter([sealed_text])  # the first read still saw the sealed file; the state is gone by the time of the second
    real = type(plain).read_text
    monkeypatch.setattr(type(plain), "read_text", lambda self, *a, **k: next(reads, None) or real(self, *a, **k))
    assert store.read_slot(account) == make_rows("client-1")


def test_a_sealed_file_without_a_state_is_still_an_error(crypto, tmp_path):
    store = make_store(tmp_path, 1)
    account = store.load().accounts[1]
    encryption.enable(tmp_path)
    (tmp_path / "encryption.json").unlink()
    with pytest.raises(Exception, match="encryption.json is gone"):
        store.read_slot(account)
