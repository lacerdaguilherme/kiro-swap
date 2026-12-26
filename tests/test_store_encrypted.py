"""The store seals credentials/ and unclaimed/ once `encryption.json` exists, and reads both kinds meanwhile."""

import json

import pytest
from helpers_data import make_store
from helpers_foundation import make_rows

from kiro_swap import vault
from kiro_swap.exceptions import EncryptionKeyMissing, WrongPassphrase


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
