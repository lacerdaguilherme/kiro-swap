"""Files a crash leaves behind, and files that cannot be opened: neither blocks `kswap encryption` for good."""

import pytest
from helpers_data import make_store
from helpers_db import make_db, sample_rows
from helpers_foundation import make_rows

from kiro_swap import crypt, encryption, kirodb
from kiro_swap.exceptions import EncryptionError

STAMP = "data-20260101-000000.sqlite3"


def _backups(root):
    folder = root / "backups"
    folder.mkdir(exist_ok=True)
    return folder


def _world(tmp_path):
    store = make_store(tmp_path, 2)
    store.stash_unclaimed(make_rows("client-u0"))
    return store


# --- a backup is sealed or plain by what it holds, not by its name ----------------------------------------------


def test_a_plain_database_under_an_enc_name_counts_as_plain_and_enable_seals_it(crypto, tmp_path):
    _world(tmp_path)
    leftover = _backups(tmp_path) / (STAMP + ".enc")  # Python 3.10 built the plain copy here and was killed
    make_db(leftover, sample_rows("a"))
    original = leftover.read_bytes()
    assert encryption.status(tmp_path).files["backups"] == encryption.Counts(0, 1)
    encryption.enable(tmp_path)
    assert encryption.status(tmp_path).files["backups"] == encryption.Counts(1, 0)
    assert b"SQLite format" not in leftover.read_bytes() and leftover.name == STAMP + ".enc"
    encryption.disable(tmp_path)
    assert (leftover.parent / STAMP).read_bytes() == original and not leftover.exists()


def test_an_empty_backup_is_no_backup_and_enable_and_disable_remove_it(crypto, tmp_path):
    _world(tmp_path)
    empty = _backups(tmp_path) / (STAMP + ".enc")
    empty.write_bytes(b"")  # kswap was killed between creating the placeholder and filling it
    assert encryption.status(tmp_path).files["backups"] == encryption.Counts(0, 0)
    encryption.enable(tmp_path)
    assert not empty.exists()
    empty.write_bytes(b"")
    change = encryption.disable(tmp_path)
    assert not empty.exists() and not (tmp_path / "encryption.json").exists() and change.changed == 3


def test_disable_is_not_stopped_for_good_by_a_damaged_sealed_file(crypto, tmp_path):
    _world(tmp_path)
    encryption.enable(tmp_path)
    damaged = _backups(tmp_path) / (STAMP + ".enc")
    damaged.write_text('{"kswapEncrypted": 1, "nonce": "AAAAAAAAAAAAAAAA", "data": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"}\n')
    change = encryption.disable(tmp_path)
    assert not (tmp_path / "encryption.json").exists()  # the state can finally go
    assert not damaged.exists() and len(list((tmp_path / "quarantine").iterdir())) == 1
    assert str(tmp_path / "quarantine") in " ".join(change.notes) and damaged.name in " ".join(change.notes)
    assert change.changed == 3


def test_a_sealed_file_with_bytes_that_are_not_ascii_is_quarantined_too(crypto, tmp_path):
    _world(tmp_path)
    encryption.enable(tmp_path)
    broken = _backups(tmp_path) / (STAMP + ".enc")
    broken.write_bytes(b'{"kswapEncrypted": 1, "nonce": "\xff\xfe"}')
    change = encryption.disable(tmp_path)
    assert not broken.exists() and len(change.notes) == 1 and "UnicodeDecodeError" in change.notes[0]


def test_disable_with_the_wrong_passphrase_still_stops_before_touching_anything(crypto, tmp_path, monkeypatch):
    _world(tmp_path)
    encryption.enable(tmp_path)
    monkeypatch.setenv("KSWAP_PASSPHRASE", "another passphrase entirely")
    with pytest.raises(EncryptionError):
        encryption.disable(tmp_path)
    assert (tmp_path / "encryption.json").exists() and not (tmp_path / "quarantine").exists()


# --- staging leftovers of an interrupted migration ----------------------------------------------------------------


def test_a_plain_stage_file_left_by_a_killed_disable_is_counted_and_removed(crypto, tmp_path):
    _world(tmp_path)
    encryption.enable(tmp_path)
    stage = tmp_path / "credentials" / ".00000002.json.new"
    stage.write_text('{"access_token": "FAKE-LEFT-OVER"}')  # what a SIGKILL during `disable` leaves
    assert encryption.status(tmp_path).files["credentials"] == encryption.Counts(2, 1)
    encryption.enable(tmp_path)
    assert not stage.exists() and encryption.status(tmp_path).files["credentials"] == encryption.Counts(2, 0)
    stage.write_text("x")
    encryption.disable(tmp_path)
    assert not stage.exists()


def test_stage_files_of_backups_and_the_ide_folders_are_found_too(crypto, tmp_path):
    _world(tmp_path)
    ide = tmp_path / "ide" / "credentials"
    ide.mkdir(parents=True)
    leftovers = [ide / ".00000001.json.new", _backups(tmp_path) / f".{STAMP}.enc.tmp", _backups(tmp_path) / f".{STAMP}.enc.tmp-journal"]
    for path in leftovers:
        path.write_text("plain")
    assert encryption.status(tmp_path).files["ide"].plain == 1 and encryption.status(tmp_path).files["backups"].plain == 2
    encryption.enable(tmp_path)
    assert not any(p.exists() for p in leftovers)


# --- a state file that is gone ----------------------------------------------------------------------------------


def test_enable_refuses_to_make_a_new_key_over_files_already_sealed(crypto, tmp_path):
    _world(tmp_path)
    encryption.enable(tmp_path)
    (tmp_path / "encryption.json").unlink()
    with pytest.raises(EncryptionError, match="restore encryption.json"):
        encryption.enable(tmp_path)
    assert not (tmp_path / "encryption.json").exists()
    assert crypt.is_sealed((tmp_path / "credentials" / "00000001.json").read_text())


# --- the backup built on Python 3.10 leaves nothing plain behind --------------------------------------------------


def test_the_python_3_10_backup_leaves_no_plain_copy_when_sealing_fails(crypto, tmp_path, monkeypatch):
    monkeypatch.setattr(kirodb, "_has_serialize", lambda: False)
    db = make_db(tmp_path / "data.sqlite3", sample_rows("a"))
    backups = tmp_path / "backups"

    class Boom:
        def seal(self, data):
            assert [p.name for p in backups.iterdir() if p.stat().st_size > 0] == []  # the plain copy is already gone
            raise EncryptionError("boom")

    with pytest.raises(EncryptionError):
        kirodb._backup(db, backups, 5, "full", sample_rows("a"), 0, Boom())
    assert list(backups.iterdir()) == []


def test_the_python_3_10_scratch_copy_is_a_hidden_private_file_that_is_no_backup_name(crypto, tmp_path, monkeypatch):
    monkeypatch.setattr(kirodb, "_has_serialize", lambda: False)
    db = make_db(tmp_path / "data.sqlite3", sample_rows("a"))
    seen = {}
    real = kirodb._write_plain_backup

    def spy(db_, path, mode, rows):
        seen["name"], seen["mode"] = path.name, path.stat().st_mode & 0o777
        real(db_, path, mode, rows)

    monkeypatch.setattr(kirodb, "_write_plain_backup", spy)
    kirodb._backup(db, tmp_path / "backups", 5, "full", sample_rows("a"), 0, kirodb.Cipher(b"k" * 32))
    assert seen["name"].startswith(".") and not kirodb.BACKUP_RE.fullmatch(seen["name"]) and seen["mode"] == 0o600
