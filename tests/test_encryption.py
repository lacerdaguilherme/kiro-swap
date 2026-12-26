"""`kswap encryption`: the migration in both directions, its safety net and the status."""

import json
import os

import pytest
from helpers_data import make_store
from helpers_foundation import make_rows

from kiro_swap import crypt, encryption, keysource, vault
from kiro_swap.exceptions import EncryptionError, EncryptionKeyMissing, EncryptionUnavailable, StoreError, WrongPassphrase


def _files(root):
    return sorted(p for group in ("credentials", "unclaimed") for p in (root / group).glob("*.json"))


def _sealed(path):
    return crypt.is_sealed(path.read_text())


def _world(tmp_path, accounts=2, unclaimed=1):
    store = make_store(tmp_path, accounts)
    for n in range(unclaimed):
        store.stash_unclaimed(make_rows(f"client-u{n}"))
    return store


def test_status_before_enabling(crypto, tmp_path):
    _world(tmp_path)
    result = encryption.status(tmp_path)
    assert not result.enabled and result.healthy and result.key_ok is None and result.key_source == "env"
    assert result.files["credentials"] == encryption.Counts(0, 2) and result.files["unclaimed"] == encryption.Counts(0, 1)
    assert "off" in encryption.format_status(result)


def test_enable_seals_every_login_and_reading_goes_on_working(crypto, tmp_path):
    store = _world(tmp_path)
    before = [store.read_slot(a) for a in store.load().accounts.values()]
    change = encryption.enable(tmp_path)
    assert (change.enabled, change.changed, change.already, change.new_key, change.key_source) == (True, 3, 0, False, "env")
    assert all(_sealed(p) for p in _files(tmp_path))
    assert "FAKE-ACCESS" not in "".join(p.read_text() for p in _files(tmp_path))
    assert [store.read_slot(a) for a in store.load().accounts.values()] == before
    assert [oct(p.stat().st_mode & 0o777) for p in _files(tmp_path)] == ["0o600"] * 3
    assert not list(tmp_path.glob("*/.*.new"))


def test_enable_twice_changes_nothing_the_second_time(crypto, tmp_path):
    _world(tmp_path)
    encryption.enable(tmp_path)
    again = encryption.enable(tmp_path)
    assert (again.changed, again.already) == (0, 3)


def test_enable_finishes_an_interrupted_migration(crypto, tmp_path):
    store = _world(tmp_path)
    encryption.enable(tmp_path)
    plain = tmp_path / "credentials" / "00000001.json"
    plain.write_text(json.dumps({"schemaVersion": 1, "rows": {}}))  # a file that came back plain (a copy, a restore)
    assert encryption.enable(tmp_path).changed == 1
    assert all(_sealed(p) for p in _files(tmp_path)) and store.unclaimed_count() == 1


def test_disable_gives_back_the_plain_files_and_removes_the_state(crypto, tmp_path):
    store = _world(tmp_path)
    original = {p: p.read_text() for p in _files(tmp_path)}
    encryption.enable(tmp_path)
    change = encryption.disable(tmp_path)
    assert (change.enabled, change.changed) == (False, 3)
    assert not (tmp_path / "encryption.json").exists()
    assert {p: p.read_text() for p in _files(tmp_path)} == original
    assert store.cipher() is None


def test_disable_when_off_is_a_no_op(crypto, tmp_path):
    _world(tmp_path)
    change = encryption.disable(tmp_path)
    assert (change.enabled, change.changed, change.already) == (False, 0, 0)


def test_disable_without_the_key_changes_nothing(crypto, tmp_path, monkeypatch):
    _world(tmp_path)
    encryption.enable(tmp_path)
    sealed = {p: p.read_text() for p in _files(tmp_path)}
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    with pytest.raises(EncryptionKeyMissing):
        encryption.disable(tmp_path)
    monkeypatch.setenv("KSWAP_PASSPHRASE", "wrong")
    with pytest.raises(WrongPassphrase):
        encryption.disable(tmp_path)
    assert {p: p.read_text() for p in _files(tmp_path)} == sealed and (tmp_path / "encryption.json").exists()


def test_enable_again_needs_the_key(crypto, tmp_path, monkeypatch):
    _world(tmp_path)
    encryption.enable(tmp_path)
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    with pytest.raises(EncryptionKeyMissing, match="already on"):
        encryption.enable(tmp_path)


def test_enable_without_a_passphrase_or_keyring_says_what_to_do(crypto, tmp_path, monkeypatch):
    _world(tmp_path)
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    with pytest.raises(EncryptionKeyMissing, match="KSWAP_PASSPHRASE"):
        encryption.enable(tmp_path)
    assert not (tmp_path / "encryption.json").exists() and not any(_sealed(p) for p in _files(tmp_path))


def test_enable_makes_a_keyring_passphrase_when_there_is_a_keyring_and_no_env(crypto, tmp_path, monkeypatch):
    _world(tmp_path)
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    kept = {}
    monkeypatch.setattr(keysource, "keyring_tool", lambda: "/fake/secret-tool")
    monkeypatch.setattr(keysource, "keyring_store", lambda secret: kept.update(v=secret))
    monkeypatch.setattr(keysource, "keyring_lookup", lambda: kept.get("v"))
    change = encryption.enable(tmp_path)
    assert change.new_key and change.key_source == "keyring"
    assert "keyring" in encryption.format_change(change) and kept["v"] not in encryption.format_change(change)
    assert encryption.status(tmp_path).key_ok is True


def test_enable_uses_the_passphrase_the_keyring_already_has(crypto, tmp_path, monkeypatch):
    _world(tmp_path)
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    monkeypatch.setattr(keysource, "keyring_lookup", lambda: "already-there")
    change = encryption.enable(tmp_path)
    assert change.key_source == "keyring" and not change.new_key


def test_a_state_that_does_not_read_back_is_removed_and_nothing_is_sealed(crypto, tmp_path, monkeypatch):
    _world(tmp_path)

    def broken(state, passphrase):
        raise WrongPassphrase("x")

    monkeypatch.setattr(vault, "unlock", broken)
    with pytest.raises(EncryptionError, match="did not read back"):
        encryption.enable(tmp_path)
    assert not (tmp_path / "encryption.json").exists()


def test_without_the_extra_enable_and_disable_say_how_to_install_it(tmp_path, monkeypatch):
    from helpers_crypto import remove_cryptography

    _world(tmp_path)
    monkeypatch.setenv("KSWAP_PASSPHRASE", "pw")
    remove_cryptography(monkeypatch)
    with pytest.raises(EncryptionUnavailable, match=r"kiro-swap\[encryption\]"):
        encryption.enable(tmp_path)
    assert not (tmp_path / "encryption.json").exists()
    assert encryption.status(tmp_path).backend is False


def test_a_failure_midway_keeps_every_login_readable_and_says_how_to_go_on(crypto, tmp_path, monkeypatch):
    store = _world(tmp_path)
    before = [store.read_slot(a) for a in store.load().accounts.values()]
    real = encryption._seal
    calls = []

    def flaky(path, cipher):
        calls.append(path)
        if len(calls) == 2:
            raise OSError(28, "No space left on device")
        return real(path, cipher)

    monkeypatch.setattr(encryption, "_seal", flaky)
    with pytest.raises(EncryptionError, match="No login was lost") as info:
        encryption.enable(tmp_path)
    assert "after 1 file(s)" in str(info.value) and "No space left" in str(info.value)
    assert [store.read_slot(a) for a in store.load().accounts.values()] == before
    assert sum(_sealed(p) for p in _files(tmp_path)) == 1
    monkeypatch.setattr(encryption, "_seal", real)
    assert encryption.enable(tmp_path).changed == 2  # run again: it finishes
    assert [store.read_slot(a) for a in store.load().accounts.values()] == before


def test_a_converted_copy_that_fails_verification_never_replaces_the_original(crypto, tmp_path, monkeypatch):
    _world(tmp_path, accounts=1, unclaimed=0)
    path = tmp_path / "credentials" / "00000001.json"
    original = path.read_text()
    monkeypatch.setattr(crypt.Cipher, "open", lambda self, text: b"not the same")
    with pytest.raises(EncryptionError, match="original was kept"):
        encryption._seal(path, crypt.Cipher(crypt.new_key()))
    assert path.read_text() == original and not list(tmp_path.glob("*/.*.new"))


def test_a_symlinked_file_is_refused_and_left_alone(crypto, tmp_path):
    _world(tmp_path, accounts=1, unclaimed=0)
    target = tmp_path / "elsewhere.json"
    target.write_text("{}")
    (tmp_path / "credentials" / "0000000a.json").symlink_to(target)
    encryption.enable(tmp_path)  # symlinks are not targets at all
    assert target.read_text() == "{}"


def test_non_text_files_count_as_plain_and_are_sealed_as_bytes(crypto, tmp_path):
    _world(tmp_path, accounts=1, unclaimed=0)
    odd = tmp_path / "credentials" / "0000000b.json"
    odd.write_bytes(b"\xff\x00binary")
    assert encryption.status(tmp_path).files["credentials"].plain == 2
    encryption.enable(tmp_path)
    assert _sealed(odd)
    encryption.disable(tmp_path)
    assert odd.read_bytes() == b"\xff\x00binary"


def test_the_status_checks_the_passphrase(crypto, tmp_path, monkeypatch):
    _world(tmp_path)
    encryption.enable(tmp_path)
    ok = encryption.status(tmp_path)
    assert ok.enabled and ok.key_ok and ok.healthy and ok.files["credentials"] == encryption.Counts(2, 0)
    monkeypatch.setenv("KSWAP_PASSPHRASE", "wrong")
    wrong = encryption.status(tmp_path)
    assert wrong.key_ok is False and not wrong.healthy and "DOES NOT" in encryption.format_status(wrong)
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    missing = encryption.status(tmp_path)
    assert missing.key_source is None and missing.key_ok is None and not missing.healthy
    assert "none found" in encryption.format_status(missing)


def test_the_status_json_names_every_field(crypto, tmp_path):
    _world(tmp_path)
    assert encryption.status_to_json(encryption.status(tmp_path)) == {
        "schemaVersion": 1, "enabled": False, "backendInstalled": True, "keySource": "env", "keyOk": None,
        "files": {"credentials": {"sealed": 0, "plain": 2}, "unclaimed": {"sealed": 0, "plain": 1}, "backups": {"sealed": 0, "plain": 0},
                  "ide": {"sealed": 0, "plain": 0}},
        "profilesWithLogin": 0,
    }


def test_the_change_text_for_both_directions(crypto, tmp_path):
    _world(tmp_path)
    on = encryption.format_change(encryption.enable(tmp_path))
    off = encryption.format_change(encryption.disable(tmp_path))
    assert "on: 3 file(s) sealed" in on and "kiro-cli database" in on
    assert "off: 3 file(s) opened" in off


def test_a_damaged_state_file_is_a_store_error_for_the_status(crypto, tmp_path):
    (tmp_path / "encryption.json").write_text("{")
    with pytest.raises(StoreError):
        encryption.status(tmp_path)


def test_disable_leaves_a_file_that_is_already_plain(crypto, tmp_path):
    _world(tmp_path)
    encryption.enable(tmp_path)
    plain = tmp_path / "unclaimed" / sorted(p.name for p in (tmp_path / "unclaimed").glob("*.json"))[0]
    plain.write_text(json.dumps({"schemaVersion": 1, "rows": {}}))
    change = encryption.disable(tmp_path)
    assert (change.changed, change.already) == (2, 1)


def test_enable_refuses_a_short_passphrase_for_a_new_state_but_goes_on_with_an_existing_one(crypto, tmp_path, monkeypatch):
    _world(tmp_path)
    monkeypatch.setenv("KSWAP_PASSPHRASE", "short")
    with pytest.raises(EncryptionError, match="12 characters"):
        encryption.enable(tmp_path)
    assert not (tmp_path / "encryption.json").exists() and not any(_sealed(p) for p in _files(tmp_path))
    vault.write_state(tmp_path, vault.new_state("short")[0])  # a state that an older kswap made with a short passphrase
    assert encryption.enable(tmp_path).changed == 3  # opening and finishing what exists keeps working
    assert encryption.status(tmp_path).key_ok is True
    assert encryption.disable(tmp_path).enabled is False
