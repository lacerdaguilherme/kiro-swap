"""The Kiro IDE accounts (experimental) under encryption at rest: slots, unclaimed logins and backups."""

import pytest
from helpers_ide import login_files, make_ide_world, read_file, write_files

from kiro_swap import crypt, encryption, ide, idefiles, paths
from kiro_swap.exceptions import EncryptionKeyMissing


@pytest.fixture
def w(tmp_path, monkeypatch, crypto):
    return make_ide_world(tmp_path, monkeypatch)


def _live(w, tag):
    for name in idefiles.LOGIN_FILES:
        (w.cache / name).unlink(missing_ok=True)
    write_files(w.cache, login_files(tag))


def _two(w):
    _live(w, "a")
    ide.add_login(w.store, w.cache, alias="first")
    _live(w, "b")
    ide.add_login(w.store, w.cache, alias="second")


def _ide_files(w):
    return [p for p in w.root.rglob("*.json") if p.parent.name in ("credentials", "unclaimed") or p.parent.parent.name == "backups"]


def _sealed(path):
    return crypt.is_sealed(path.read_text())


def test_ide_slots_added_with_encryption_on_are_sealed_and_switch_still_works(w):
    encryption.enable(paths.data_root())
    _two(w)
    slots = list((w.root / "credentials").glob("*.json"))
    assert len(slots) == 2 and all(_sealed(p) and "FAKE-ACCESS" not in p.read_text() for p in slots)
    result = ide.switch_to(w.store, w.cache, target="first", force=True)
    assert result.switched and read_file(w.cache, "kiro-auth-token.json")["accessToken"] == "FAKE-ACCESS-a"
    backups = [p for p in (w.root / "backups").rglob("*.json")]
    assert backups and all(_sealed(p) and "FAKE-" not in p.read_text() for p in backups)


def test_enable_seals_the_existing_ide_files_and_disable_opens_them(w):
    _two(w)
    ide.switch_to(w.store, w.cache, target="first", force=True)
    plain = {p: p.read_text() for p in _ide_files(w)}
    assert len(plain) >= 3
    change = encryption.enable(paths.data_root())
    assert change.changed >= 3 and all(_sealed(p) for p in _ide_files(w))
    assert encryption.status(paths.data_root()).files["ide"].plain == 0
    assert w.store.read_slot(w.store.load().accounts[1]).files  # still readable
    encryption.disable(paths.data_root())
    assert {p: p.read_text() for p in _ide_files(w)} == plain


def test_the_ide_unclaimed_count_needs_no_passphrase_but_a_slot_does(w, monkeypatch):
    _two(w)
    encryption.enable(paths.data_root())
    _live(w, "c")
    ide.switch_to(w.store, w.cache, target="first", force=True)  # keeps the unknown live login in unclaimed
    assert w.store.unclaimed_count() == 1
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    assert w.store.unclaimed_count() == 1
    with pytest.raises(EncryptionKeyMissing):
        w.store.read_slot(w.store.load().accounts[1])


def test_the_ide_store_has_no_cipher_while_encryption_is_off(w):
    assert w.store.cipher() is None
    encryption.enable(paths.data_root())
    assert w.store.cipher() is not None


def test_a_missing_ide_folder_is_not_a_target(crypto, tmp_path, monkeypatch):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "k"))
    assert encryption.status(tmp_path / "k").files["ide"] == encryption.Counts(0, 0)
