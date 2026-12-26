import json

import pytest

from kiro_swap import keysource, vault
from kiro_swap.exceptions import EncryptionError, EncryptionKeyMissing, StoreError, ValidationError, WrongPassphrase


def _enable(root, passphrase="pw"):
    state, cipher = vault.new_state(passphrase)
    vault.write_state(root, state)
    return state, cipher


def test_without_a_state_encryption_is_off(tmp_path):
    assert vault.read_state(tmp_path) is None
    assert vault.cipher_for(tmp_path) is None
    assert not vault.enabled(tmp_path)


def test_a_state_unlocks_with_its_passphrase_only(crypto, tmp_path):
    state, cipher = _enable(tmp_path, crypto)
    assert vault.enabled(tmp_path)
    again = vault.cipher_for(tmp_path)
    assert again.open(cipher.seal(b"abc")) == b"abc"
    assert "wrapped" in state and crypto not in json.dumps(state)
    with pytest.raises(WrongPassphrase, match="env"):
        vault.unlock(state, keysource.Passphrase("wrong", "env"))


def test_the_key_is_missing_without_a_passphrase(crypto, tmp_path, monkeypatch):
    _enable(tmp_path, crypto)
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    with pytest.raises(EncryptionKeyMissing, match="KSWAP_PASSPHRASE"):
        vault.cipher_for(tmp_path)


def test_the_wrong_passphrase_is_named(crypto, tmp_path, monkeypatch):
    _enable(tmp_path, crypto)
    monkeypatch.setenv("KSWAP_PASSPHRASE", "not it")
    with pytest.raises(WrongPassphrase):
        vault.cipher_for(tmp_path)


@pytest.mark.parametrize("text", ["{", "[]", '{"schemaVersion": 1}', '{"schemaVersion": 2, "kdf": {}, "wrapped": {}}'])
def test_a_damaged_state_is_a_store_error(tmp_path, text):
    (tmp_path / "encryption.json").write_text(text)
    with pytest.raises(StoreError):
        vault.read_state(tmp_path)


def test_an_unreadable_state_is_a_store_error(tmp_path):
    (tmp_path / "encryption.json").write_bytes(b"\xff\xfe")
    with pytest.raises(StoreError):
        vault.read_state(tmp_path)
    (tmp_path / "encryption.json").unlink()
    (tmp_path / "encryption.json").mkdir()
    with pytest.raises(StoreError):
        vault.read_state(tmp_path)


def test_json_is_written_sealed_and_read_back(crypto, tmp_path):
    _enable(tmp_path, crypto)
    path = tmp_path / "x.json"
    vault.write_json(path, {"token": "FAKE-TOKEN"}, tmp_path)
    assert "FAKE-TOKEN" not in path.read_text()
    assert vault.read_json(path, tmp_path) == {"token": "FAKE-TOKEN"}
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_json_is_plain_while_encryption_is_off_and_a_plain_file_is_read_while_on(crypto, tmp_path):
    path = tmp_path / "x.json"
    vault.write_json(path, {"a": 1}, tmp_path)
    assert json.loads(path.read_text()) == {"a": 1}
    _enable(tmp_path, crypto)
    assert vault.read_json(path, tmp_path) == {"a": 1}


def test_a_sealed_file_without_a_state_says_the_state_is_gone(crypto, tmp_path):
    _enable(tmp_path, crypto)
    path = tmp_path / "x.json"
    vault.write_json(path, {"a": 1}, tmp_path)
    (tmp_path / "encryption.json").unlink()
    with pytest.raises(EncryptionError, match="encryption.json"):
        vault.read_json(path, tmp_path)


def test_a_sealed_file_that_is_not_text_is_a_validation_error(crypto, tmp_path):
    _, cipher = _enable(tmp_path, crypto)
    path = tmp_path / "x.json"
    path.write_text(cipher.seal(b"\xff\xfe"))
    with pytest.raises(ValidationError, match="UTF-8"):
        vault.read_json(path, tmp_path)
    path.write_bytes(b"\xff")
    with pytest.raises(ValidationError, match="UTF-8"):
        vault.read_text(path, tmp_path)


def test_writing_while_the_key_is_missing_never_falls_back_to_plain(crypto, tmp_path, monkeypatch):
    _enable(tmp_path, crypto)
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    path = tmp_path / "x.json"
    with pytest.raises(EncryptionKeyMissing):
        vault.write_json(path, {"a": 1}, tmp_path)
    assert not path.exists()
