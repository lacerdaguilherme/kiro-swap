"""Backups under encryption at rest: sealed when made, sealed and opened by the migration, pruned like any other."""

import sqlite3

import pytest
from helpers_db import make_db, sample_rows
from helpers_switch import make_world

from kiro_swap import encryption, kirodb, paths, switcher
from kiro_swap.exceptions import EncryptionKeyMissing


def go(w, **kwargs):
    params = {"target": "2", "force": False, "strategy": "rotate", "require_idle": False, "ttl": 300.0, "usages": {}}
    return switcher.switch_to(w.store, cli=w.cli, env=w.env, **{**params, **kwargs})


def _names():
    return sorted(p.name for p in paths.backups_dir().iterdir())


def _read_sealed(path, w):
    image = w.store.cipher().open(path.read_text())
    copy = path.parent.parent / "image.sqlite3"
    copy.write_bytes(image)
    return sqlite3.connect(copy)


def test_a_switch_with_encryption_on_writes_only_a_sealed_backup(crypto, tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    encryption.enable(w.root)
    go(w)
    assert [n.endswith(".sqlite3.enc") for n in _names()] == [True]
    backup = paths.backups_dir() / _names()[0]
    assert b"FAKE-ACCESS" not in backup.read_bytes() and oct(backup.stat().st_mode & 0o777) == "0o600"
    conn = _read_sealed(backup, w)
    try:
        assert conn.execute("SELECT count(*) FROM auth_kv WHERE key = 'kirocli:odic:token'").fetchone()[0] == 1
    finally:
        conn.close()


def test_the_accounts_only_mode_is_sealed_too(crypto, tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    encryption.enable(w.root)
    go(w, backups_mode="accounts")
    conn = _read_sealed(paths.backups_dir() / _names()[0], w)
    try:
        assert [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")] == ["auth_kv", "state"]
    finally:
        conn.close()


def test_a_switch_without_the_key_stops_before_touching_the_login(crypto, tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    encryption.enable(w.root)
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    with pytest.raises(EncryptionKeyMissing):
        go(w)
    assert kirodb.read_account_rows(w.db) == sample_rows("a") and not paths.backups_dir().exists()


def test_sealed_and_plain_backups_are_pruned_together(crypto, tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    folder = paths.backups_dir()
    folder.mkdir(parents=True)
    for n in range(6):
        (folder / f"data-20250101-00000{n}.sqlite3{'.enc' if n % 2 else ''}").write_text("x")
    encryption.enable(w.root)
    go(w)
    assert len(_names()) == 5 and _names()[-1].startswith("data-2")


def test_enable_seals_the_existing_backups_and_disable_gives_them_back(crypto, tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    go(w)
    plain = paths.backups_dir() / _names()[0]
    original = plain.read_bytes()
    change = encryption.enable(w.root)
    assert change.changed == 3 + 1 and _names() == [plain.name + ".enc"]
    assert encryption.status(w.root).files["backups"] == encryption.Counts(1, 0)
    assert b"SQLite format" not in (paths.backups_dir() / _names()[0]).read_bytes()
    encryption.disable(w.root)
    assert _names() == [plain.name] and plain.read_bytes() == original
    assert encryption.status(w.root).files["backups"] == encryption.Counts(0, 1)


def test_other_files_in_the_backup_folder_and_symlinks_are_left_alone(crypto, tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    folder = paths.backups_dir()
    folder.mkdir(parents=True)
    (folder / "notes.txt").write_text("mine")
    real = tmp_path / "real.sqlite3"
    make_db(real, sample_rows("a"))
    (folder / "data-20250101-000000.sqlite3").symlink_to(real)
    encryption.enable(w.root)
    assert (folder / "notes.txt").read_text() == "mine" and real.read_bytes()[:6] == b"SQLite"
    assert sorted(p.name for p in folder.iterdir()) == ["data-20250101-000000.sqlite3", "notes.txt"]


def test_a_sealed_backup_is_made_without_sqlite_serialize_on_python_3_10(crypto, tmp_path, monkeypatch):
    """`Connection.serialize` is new in 3.11: the backup is then built in its private file and replaced by the sealed copy."""
    monkeypatch.setattr(kirodb, "_has_serialize", lambda: False)
    w = make_world(tmp_path, monkeypatch)
    encryption.enable(w.root)
    go(w)
    backup = paths.backups_dir() / _names()[0]
    assert b"FAKE-ACCESS" not in backup.read_bytes() and oct(backup.stat().st_mode & 0o777) == "0o600"
    conn = _read_sealed(backup, w)
    try:
        assert conn.execute("SELECT count(*) FROM auth_kv WHERE key = 'kirocli:odic:token'").fetchone()[0] == 1
    finally:
        conn.close()
