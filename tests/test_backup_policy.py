"""Backups: `backups.mode accounts` copies only the account rows, `backups.maxAgeDays` expires old ones.
The defaults (a whole-database copy, never expired) are pinned in test_kirodb.py."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest
from helpers_db import dump, make_db, sample_rows

from kiro_swap import cli, kirodb, settings
from kiro_swap.exceptions import ConfigError


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return make_db(tmp_path / "data.sqlite3", sample_rows("a"))


def _tables(path: Path) -> set[str]:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


def _seed(folder: Path, *stamps: str) -> None:
    folder.mkdir(mode=0o700, exist_ok=True)
    for stamp in stamps:
        (folder / f"data-{stamp}.sqlite3").write_bytes(b"")


def _names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


# --- mode ----------------------------------------------------------------------------------------------------------


def test_accounts_mode_copies_only_the_account_rows(db, tmp_path):
    result = kirodb.swap_account_rows(db, lambda _r: sample_rows("b"), backup_dir=tmp_path / "bk", backups_mode="accounts")

    assert _tables(result.backup) == {"auth_kv", "state"}  # no history, no conversations, no migrations
    assert kirodb.read_account_rows(result.backup) == sample_rows("a")  # the rows as they were before the write
    assert dump(result.backup, "auth_kv") == sorted(dump(result.backup, "auth_kv"))
    assert not any(key.startswith("telemetry") or key == "other:key" for key, _ in dump(result.backup, "auth_kv") + dump(result.backup, "state"))
    assert os.stat(result.backup).st_mode & 0o777 == 0o600


def test_full_mode_is_the_default_and_copies_everything(db, tmp_path):
    result = kirodb.swap_account_rows(db, lambda _r: sample_rows("b"), backup_dir=tmp_path / "bk")

    assert {"history", "conversations", "migrations"} <= _tables(result.backup)


def test_an_unknown_mode_is_refused_before_anything_is_written(db, tmp_path):
    before = dump(db, "auth_kv")
    with pytest.raises(ValueError, match="backups_mode"):
        kirodb.swap_account_rows(db, lambda _r: sample_rows("b"), backup_dir=tmp_path / "bk", backups_mode="half")
    assert dump(db, "auth_kv") == before


# --- age -----------------------------------------------------------------------------------------------------------


def test_backups_older_than_the_limit_are_deleted_even_below_the_floor(db, tmp_path, monkeypatch):
    monkeypatch.setattr(kirodb, "_now", lambda: datetime(2026, 12, 26, 12, 0, 0))
    monkeypatch.setattr(kirodb, "_timestamp", lambda: "20261226-120000")
    bk = tmp_path / "bk"
    _seed(bk, "20261101-000000", "20261120-000000", "20261220-000000", "20261225-000000")

    kirodb.swap_account_rows(db, lambda _r: sample_rows("b"), backup_dir=bk, backups_max_age_days=10)

    assert _names(bk) == ["data-20261220-000000.sqlite3", "data-20261225-000000.sqlite3", "data-20261226-120000.sqlite3"]


def test_zero_days_never_expires_anything(db, tmp_path, monkeypatch):
    monkeypatch.setattr(kirodb, "_now", lambda: datetime(2030, 1, 1))
    bk = tmp_path / "bk"
    _seed(bk, "20200101-000000")

    kirodb.swap_account_rows(db, lambda _r: sample_rows("b"), backup_dir=bk)

    assert "data-20200101-000000.sqlite3" in _names(bk)


def test_the_backup_just_made_survives_even_when_the_clock_says_it_is_old(db, tmp_path, monkeypatch):
    monkeypatch.setattr(kirodb, "_now", lambda: datetime(2030, 1, 1))
    monkeypatch.setattr(kirodb, "_timestamp", lambda: "20261226-120000")
    bk = tmp_path / "bk"

    result = kirodb.swap_account_rows(db, lambda _r: sample_rows("b"), backup_dir=bk, backups_max_age_days=1)

    assert result.backup.exists()


def test_files_that_are_not_backups_or_symlinks_are_left_alone_by_the_age_rule(db, tmp_path, monkeypatch):
    monkeypatch.setattr(kirodb, "_now", lambda: datetime(2026, 12, 26))
    bk = tmp_path / "bk"
    _seed(bk)
    (bk / "notes.txt").write_text("keep")
    keep = tmp_path / "victim"
    keep.write_text("keep")
    (bk / "data-20200101-000000.sqlite3").symlink_to(keep)

    kirodb.swap_account_rows(db, lambda _r: sample_rows("b"), backup_dir=bk, backups_max_age_days=1)

    assert keep.exists() and (bk / "notes.txt").exists()


# --- the settings ------------------------------------------------------------------------------------------------------


def test_the_settings_default_to_the_old_behavior(tmp_path, monkeypatch):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "root"))
    assert settings.backup_options() == {"backups_keep": 5, "backups_mode": "full", "backups_max_age_days": 0}


def test_the_settings_are_validated_and_read(tmp_path, monkeypatch):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "root"))
    settings.set_value(None, "backups.mode", "accounts")
    settings.set_value(None, "backups.maxAgeDays", "30")
    assert settings.backup_options() == {"backups_keep": 5, "backups_mode": "accounts", "backups_max_age_days": 30}
    with pytest.raises(ConfigError):
        settings.set_value(None, "backups.mode", "some")
    with pytest.raises(ConfigError):
        settings.set_value(None, "backups.maxAgeDays", "-1")
    with pytest.raises(ConfigError):
        settings.set_value(None, "backups.maxAgeDays", "99999")


def test_a_switch_through_the_command_line_uses_the_settings(tmp_path, monkeypatch):
    from helpers_cli import cli_world

    w = cli_world(tmp_path, monkeypatch)
    monkeypatch.setenv("KSWAP_ALLOW_ROOT", "1")
    settings.set_value(None, "backups.mode", "accounts")

    assert cli.main(["switch", "2"]) == 0

    (backup,) = (w.root / "backups").iterdir()
    assert _tables(backup) == {"auth_kv", "state"}


def test_a_backup_with_an_impossible_date_in_its_name_does_not_stop_the_expiry(db, tmp_path):
    folder = tmp_path / "bk"
    _seed(folder, "20269999-999999", "20200101-000000")
    result = kirodb.swap_account_rows(db, lambda _r: sample_rows("b"), backup_dir=folder, backups_keep=1, backups_max_age_days=1)
    assert result.changed and "data-20269999-999999.sqlite3" in _names(folder)  # no date, no age: it stays
