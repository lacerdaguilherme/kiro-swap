"""kirodb: read, validate and swap the account rows of kiro-cli's SQLite (TK-003 / ST-002)."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import sqlite3
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from helpers_db import MACHINE_AUTH_KV, dump, machine_dump, make_db, sample_rows

from kiro_swap import kirodb
from kiro_swap.exceptions import (
    DbError,
    MixedTokenTypes,
    SwitchVerifyError,
    SymlinkedDatabase,
    UnknownAuthKey,
    ValidationError,
)
from kiro_swap.models import REGISTRATION_KEY, TOKEN_KEYS, AccountRows


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return make_db(tmp_path / "data.sqlite3", sample_rows("a"))


# --- ST-002/AC-1: capture ------------------------------------------------------


def test_st_002_ac_1_read_captures_only_account_rows(db: Path) -> None:
    rows = kirodb.read_account_rows(db)

    expected = sample_rows("a")
    assert dict(rows.auth_kv) == dict(expected.auth_kv)
    assert dict(rows.state) == dict(expected.state)
    assert "kirocli:auth:last-forced-refresh-at" not in rows.auth_kv
    assert "other:key" not in rows.auth_kv
    assert "telemetryClientId" not in rows.state


def test_st_002_ac_1_read_unknown_kirocli_key_is_refused(db: Path) -> None:
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO auth_kv VALUES ('kirocli:future:token', '{}')")
    conn.commit()
    conn.close()

    with pytest.raises(UnknownAuthKey) as exc:
        kirodb.read_account_rows(db)
    assert "kirocli:future:token" in str(exc.value)


def test_st_002_ac_1_read_more_than_one_token_type_is_refused(tmp_path: Path) -> None:
    both = AccountRows(
        auth_kv={**sample_rows("a").auth_kv, TOKEN_KEYS["social"]: "{}"}, state=sample_rows("a").state
    )
    db = make_db(tmp_path / "mixed.sqlite3", both)

    with pytest.raises(MixedTokenTypes):
        kirodb.read_account_rows(db)


def test_st_002_ac_1_read_empty_login_is_empty_rows(tmp_path: Path) -> None:
    db = make_db(tmp_path / "empty.sqlite3", None)

    assert kirodb.read_account_rows(db).is_empty


def test_st_002_ac_1_read_decodes_blob_state_values(db: Path) -> None:
    conn = sqlite3.connect(db)
    conn.execute("UPDATE state SET value = ? WHERE key = 'auth.idc.region'", ('"eu-west-1"'.encode(),))
    conn.commit()
    conn.close()

    assert kirodb.read_account_rows(db).state["auth.idc.region"] == '"eu-west-1"'


def test_st_002_ac_1_read_never_creates_or_changes_the_file(tmp_path: Path) -> None:
    missing = tmp_path / "nope.sqlite3"
    with pytest.raises(DbError):
        kirodb.read_account_rows(missing)
    assert not missing.exists()

    db = make_db(tmp_path / "data.sqlite3", sample_rows("a"))
    before = sha(db)
    kirodb.read_account_rows(db)
    assert sha(db) == before


# --- ST-002/AC-2: allowlist and validation -------------------------------------


def test_st_002_ac_2_validate_accepts_a_real_shaped_login() -> None:
    assert kirodb.validate_rows(sample_rows("a")) is None
    assert kirodb.validate_rows(sample_rows("b", ttype="social")) is None
    assert kirodb.validate_rows(AccountRows()) is None


@pytest.mark.parametrize("region", ['"us-east-2"', "us-east-2", '"eu-central-1"', "ap-southeast-2"])
def test_st_002_ac_2_validate_accepts_region_with_or_without_json_quotes(region: str) -> None:
    rows = sample_rows("a")
    assert kirodb.validate_rows(replace(rows, state={**rows.state, "auth.idc.region": region})) is None


def _with_state(key: str, value: str) -> AccountRows:
    rows = sample_rows("a")
    return replace(rows, state={**rows.state, key: value})


def _with_auth(key: str, value: str) -> AccountRows:
    rows = sample_rows("a")
    return replace(rows, auth_kv={**rows.auth_kv, key: value})


BAD_ROWS = {
    "unknown-kirocli-key": _with_auth("kirocli:future:token", "{}"),
    "machine-kirocli-key": _with_auth("kirocli:auth:last-forced-refresh-at", "{}"),
    "non-kirocli-key": _with_auth("other:key", "{}"),
    "machine-state-telemetry": _with_state("telemetryClientId", "x"),
    "machine-state-v3launch": _with_state("v3Launch.existingUser", "1"),
    "registration-not-json": _with_auth(REGISTRATION_KEY, "not json"),
    "registration-json-list": _with_auth(REGISTRATION_KEY, "[1, 2]"),
    "registration-json-string": _with_auth(REGISTRATION_KEY, '"a string"'),
    "start-url-http": _with_state("auth.idc.start-url", '"http://x.example.invalid/start"'),
    "start-url-ftp": _with_state("auth.idc.start-url", "ftp://x.example.invalid"),
    "start-url-empty": _with_state("auth.idc.start-url", ""),
    "region-uppercase": _with_state("auth.idc.region", '"US-EAST-2"'),
    "region-no-number": _with_state("auth.idc.region", "us-east"),
    "region-injection": _with_state("auth.idc.region", '"us-east-2; DROP"'),
    "region-empty": _with_state("auth.idc.region", ""),
    "region-not-text": _with_state("auth.idc.region", "5"),
    "profile-json-list": _with_state("api.codewhisperer.profile", "[1]"),
    "profile-not-json": _with_state("api.codewhisperer.profile", "oops"),
    "two-token-types": _with_auth(TOKEN_KEYS["social"], "{}"),
}


@pytest.mark.parametrize("rows", BAD_ROWS.values(), ids=BAD_ROWS.keys())
def test_st_002_ac_2_validate_rejects_bad_rows(rows: AccountRows) -> None:
    with pytest.raises((ValidationError, MixedTokenTypes)):
        kirodb.validate_rows(rows)


def test_st_002_ac_2_swap_with_off_allowlist_key_writes_nothing(db: Path, tmp_path: Path) -> None:
    before_file = sha(db)
    bad = _with_state("telemetryClientId", "hijacked")

    with pytest.raises(ValidationError):
        kirodb.swap_account_rows(db, lambda _rows: bad, backup_dir=tmp_path / "bk")

    assert sha(db) == before_file
    assert not (tmp_path / "bk").exists()


# --- ST-002/AC-6: symlinks -----------------------------------------------------


def test_st_002_ac_6_check_writable_accepts_a_regular_file(db: Path) -> None:
    assert not db.is_symlink()
    assert kirodb.check_writable(db) is None


def test_st_002_ac_6_symlinked_db_is_read_ok_and_write_refused(tmp_path: Path) -> None:
    real = make_db(tmp_path / "account-a.sqlite3", sample_rows("a"))
    link = tmp_path / "data.sqlite3"
    link.symlink_to(real)
    target_before = sha(real)

    assert kirodb.read_account_rows(link) == kirodb.read_account_rows(real)
    with pytest.raises(SymlinkedDatabase):
        kirodb.check_writable(link)
    with pytest.raises(SymlinkedDatabase):
        kirodb.swap_account_rows(link, lambda _rows: sample_rows("b"))

    assert link.is_symlink()
    assert sha(real) == target_before


def test_st_002_ac_6_symlink_message_is_a_command_that_materializes_the_file(tmp_path: Path) -> None:
    real = make_db(tmp_path / "account a.sqlite3", sample_rows("a"))  # a space: the command must quote it
    link = tmp_path / "data.sqlite3"
    link.symlink_to(real)

    with pytest.raises(SymlinkedDatabase) as exc:
        kirodb.check_writable(link)
    message = str(exc.value)
    command = next(line.strip() for line in message.splitlines() if line.strip().startswith("cp "))
    assert shlex.split(command)[1] == "--remove-destination"

    subprocess.run(shlex.split(command), check=True)  # the instruction is exactly what the user would paste
    assert not link.is_symlink()
    assert sha(link) == sha(real)
    kirodb.check_writable(link)


# --- the swap itself (writes and flow checks) --------------------------------------


def _typeof(db: Path, table: str, key: str) -> str:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(f"SELECT typeof(value) FROM {table} WHERE key = ?", (key,)).fetchone()[0]
    finally:
        conn.close()


def _exec(db: Path, sql: str, *params: object) -> None:
    conn = sqlite3.connect(db)
    conn.execute(sql, params)
    conn.commit()
    conn.close()


def test_st_002_ac_2_swap_replaces_every_account_row_and_nothing_else(tmp_path: Path) -> None:
    social = AccountRows(auth_kv={TOKEN_KEYS["social"]: "{}"}, state={"api.selectedCustomization": "x"})
    db = make_db(tmp_path / "data.sqlite3", social)
    machine = machine_dump(db)
    inode = os.stat(db).st_ino

    result = kirodb.swap_account_rows(db, lambda _rows: sample_rows("b"))

    assert result.changed
    assert result.before == social
    assert kirodb.read_account_rows(db) == sample_rows("b") == result.after
    assert TOKEN_KEYS["social"] not in kirodb.read_account_rows(db).auth_kv  # the other token type is gone
    assert "api.selectedCustomization" not in kirodb.read_account_rows(db).state
    assert machine_dump(db) == machine
    assert os.stat(db).st_ino == inode
    assert _typeof(db, "state", "auth.idc.region") == "text"
    assert _typeof(db, "auth_kv", "kirocli:odic:token") == "text"


def test_st_002_ac_2_swap_to_empty_rows_removes_the_login(db: Path) -> None:
    result = kirodb.swap_account_rows(db, lambda _rows: AccountRows())

    assert result.changed
    assert kirodb.read_account_rows(db).is_empty
    assert dict(dump(db, "auth_kv")) == MACHINE_AUTH_KV


def test_st_002_ac_2_swap_validates_before_touching_the_database(db: Path) -> None:
    before = sha(db)
    bad = _with_state("auth.idc.region", '"nowhere"')

    with pytest.raises(ValidationError):
        kirodb.swap_account_rows(db, lambda _rows: bad)
    assert sha(db) == before


# --- ST-002/AC-3: one BEGIN IMMEDIATE transaction -------------------------------------


def test_st_002_ac_3_decide_sees_a_refresh_that_finished_before_the_lock(db: Path) -> None:
    refreshed = json.dumps({"access_token": "FAKE-REFRESHED", "refresh_token": "FAKE-R2"})
    _exec(db, "UPDATE auth_kv SET value = ? WHERE key = ?", refreshed, TOKEN_KEYS["odic"])
    seen: list[AccountRows] = []

    def decide(rows: AccountRows) -> AccountRows:
        seen.append(rows)
        return sample_rows("b")

    result = kirodb.swap_account_rows(db, decide)

    assert seen[0].auth_kv[TOKEN_KEYS["odic"]] == refreshed
    assert result.before.auth_kv[TOKEN_KEYS["odic"]] == refreshed


def test_st_002_ac_3_no_other_writer_gets_in_between_read_and_write(db: Path) -> None:
    outcome: dict[str, object] = {}

    def decide(rows: AccountRows) -> AccountRows:
        other = sqlite3.connect(db, timeout=0)
        try:
            other.execute("UPDATE auth_kv SET value = 'x' WHERE key = ?", (TOKEN_KEYS["odic"],))
        except sqlite3.OperationalError as exc:
            outcome["error"] = str(exc)
        finally:
            other.close()
        return sample_rows("b")

    kirodb.swap_account_rows(db, decide)

    assert "locked" in str(outcome["error"])
    assert kirodb.read_account_rows(db) == sample_rows("b")


def test_st_002_ac_3_busy_database_times_out_as_db_error_without_calling_decide(db: Path, monkeypatch) -> None:
    monkeypatch.setattr(kirodb, "BUSY_TIMEOUT_S", 0.05)
    holder = sqlite3.connect(db, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    calls: list[AccountRows] = []
    try:
        with pytest.raises(DbError, match="locked"):
            kirodb.swap_account_rows(db, lambda rows: calls.append(rows) or sample_rows("b"))
    finally:
        holder.execute("ROLLBACK")
        holder.close()

    assert calls == []
    assert kirodb.read_account_rows(db) == sample_rows("a")


def test_st_002_ac_3_decide_none_means_nothing_to_do(db: Path, tmp_path: Path) -> None:
    before = sha(db)

    result = kirodb.swap_account_rows(db, lambda _rows: None, backup_dir=tmp_path / "bk")

    assert not result.changed
    assert result.before == result.after == sample_rows("a")
    assert result.backup is None
    assert sha(db) == before
    assert not (tmp_path / "bk").exists()


def test_st_002_ac_3_decide_returning_the_same_rows_is_not_a_change(db: Path) -> None:
    result = kirodb.swap_account_rows(db, lambda rows: rows)

    assert not result.changed


def test_st_002_ac_3_decide_error_rolls_back_and_propagates(db: Path) -> None:
    before = sha(db)

    def decide(_rows: AccountRows) -> AccountRows:
        raise RuntimeError("decide blew up")

    with pytest.raises(RuntimeError, match="decide blew up"):
        kirodb.swap_account_rows(db, decide)

    assert sha(db) == before
    assert kirodb.swap_account_rows(db, lambda _rows: sample_rows("b")).changed  # no lock left behind


# --- ST-002/AC-4: rollback is an inverse of the account rows, never a file copy ----------


def _trigger(db: Path, sql: str) -> None:
    _exec(db, sql)


def test_st_002_ac_4_failed_readback_restores_only_the_account_rows(db: Path) -> None:
    _trigger(
        db,
        "CREATE TRIGGER mangle AFTER INSERT ON auth_kv WHEN NEW.value LIKE '%FAKE-ACCESS-b%' "
        "BEGIN UPDATE auth_kv SET value = '{\"mangled\": true}' WHERE key = NEW.key; END",
    )
    machine, inode = machine_dump(db), os.stat(db).st_ino

    with pytest.raises(SwitchVerifyError):
        kirodb.swap_account_rows(db, lambda _rows: sample_rows("b"))

    assert kirodb.read_account_rows(db) == sample_rows("a")
    assert machine_dump(db) == machine
    assert os.stat(db).st_ino == inode  # the file was not replaced by a copy
    assert [p.name for p in db.parent.iterdir()] == [db.name]  # no journal or temp file left


def test_st_002_ac_4_failed_readback_and_failed_inverse_still_leaves_the_old_rows(db: Path) -> None:
    _trigger(
        db,
        "CREATE TRIGGER mangle AFTER INSERT ON auth_kv WHEN NEW.key = 'kirocli:odic:token' "
        "BEGIN UPDATE auth_kv SET value = '{\"mangled\": true}' WHERE key = NEW.key; END",
    )
    machine, inode = machine_dump(db), os.stat(db).st_ino

    with pytest.raises(SwitchVerifyError):
        kirodb.swap_account_rows(db, lambda _rows: sample_rows("b"))

    assert kirodb.read_account_rows(db) == sample_rows("a")
    assert machine_dump(db) == machine
    assert os.stat(db).st_ino == inode


def test_st_002_ac_4_write_failing_in_the_middle_leaves_no_half_written_login(db: Path) -> None:
    _trigger(
        db,
        "CREATE TRIGGER boom BEFORE INSERT ON state WHEN NEW.key = 'api.codewhisperer.profile' "
        "BEGIN SELECT RAISE(ABORT, 'injected failure'); END",
    )
    machine, inode = machine_dump(db), os.stat(db).st_ino

    with pytest.raises(DbError, match="injected failure"):
        kirodb.swap_account_rows(db, lambda _rows: sample_rows("b"))

    assert kirodb.read_account_rows(db) == sample_rows("a")  # the deletes that ran first were undone too
    assert machine_dump(db) == machine
    assert os.stat(db).st_ino == inode


def test_st_002_ac_4_failing_commit_leaves_the_old_rows(db: Path, monkeypatch) -> None:
    class FailCommit:
        def __init__(self, conn: sqlite3.Connection) -> None:
            self._conn = conn

        def execute(self, sql: str, *args: object):
            if sql.strip().upper() == "COMMIT":
                raise sqlite3.OperationalError("disk I/O error")
            return self._conn.execute(sql, *args)

        def __getattr__(self, name: str):
            return getattr(self._conn, name)

    real_connect = kirodb._connect_rw
    monkeypatch.setattr(kirodb, "_connect_rw", lambda path: FailCommit(real_connect(path)))
    machine, inode = machine_dump(db), os.stat(db).st_ino

    with pytest.raises(DbError, match="disk I/O error"):
        kirodb.swap_account_rows(db, lambda _rows: sample_rows("b"))

    assert kirodb.read_account_rows(db) == sample_rows("a")
    assert machine_dump(db) == machine
    assert os.stat(db).st_ino == inode


def test_st_002_ac_4_undo_never_copies_the_database_file(db: Path, monkeypatch) -> None:
    import shutil

    for name in ("copy", "copy2", "copyfile", "move"):
        monkeypatch.setattr(shutil, name, lambda *a, **k: pytest.fail("a file copy was attempted"))
    monkeypatch.setattr(os, "replace", lambda *a, **k: pytest.fail("the file was replaced"))
    monkeypatch.setattr(os, "rename", lambda *a, **k: pytest.fail("the file was renamed"))
    _trigger(db, "CREATE TRIGGER boom BEFORE INSERT ON state BEGIN SELECT RAISE(ABORT, 'x'); END")

    with pytest.raises(DbError):
        kirodb.swap_account_rows(db, lambda _rows: sample_rows("b"))

    assert kirodb.read_account_rows(db) == sample_rows("a")


# --- ST-002/AC-5: disaster backup ---------------------------------------------------------


def _backups(backup_dir: Path) -> list[str]:
    return sorted(p.name for p in backup_dir.iterdir())


def test_st_002_ac_5_backup_is_a_0600_sqlite_in_a_0700_dir_holding_the_old_rows(db: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(kirodb, "_timestamp", lambda: "20261221-120000")
    old_umask = os.umask(0)  # a permissive umask must not widen the modes
    try:
        result = kirodb.swap_account_rows(db, lambda _rows: sample_rows("b"), backup_dir=tmp_path / "bk")
    finally:
        os.umask(old_umask)

    assert result.backup == tmp_path / "bk" / "data-20261221-120000.sqlite3"
    assert _backups(tmp_path / "bk") == ["data-20261221-120000.sqlite3"]
    assert (os.stat(tmp_path / "bk").st_mode & 0o777) == 0o700
    assert (os.stat(result.backup).st_mode & 0o777) == 0o600
    assert kirodb.read_account_rows(result.backup) == sample_rows("a")  # the state before the write
    assert dump(result.backup, "history") == dump(db, "history")  # a whole-database copy, not just rows
    assert kirodb.read_account_rows(db) == sample_rows("b")


def test_st_002_ac_5_two_backups_in_the_same_second_do_not_overwrite(db: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(kirodb, "_timestamp", lambda: "20261221-120000")

    first = kirodb.swap_account_rows(db, lambda _rows: sample_rows("b"), backup_dir=tmp_path / "bk")
    second = kirodb.swap_account_rows(db, lambda _rows: sample_rows("c"), backup_dir=tmp_path / "bk")

    assert first.backup != second.backup
    assert kirodb.read_account_rows(first.backup) == sample_rows("a")
    assert kirodb.read_account_rows(second.backup) == sample_rows("b")


def _seed_backups(backup_dir: Path, stamps: list[str]) -> None:
    backup_dir.mkdir(mode=0o700, exist_ok=True)
    for stamp in stamps:
        fd = os.open(backup_dir / f"data-{stamp}.sqlite3", os.O_WRONLY | os.O_CREAT, 0o600)
        os.close(fd)


def test_st_002_ac_5_keeps_the_newest_backups_with_a_floor_of_five(db: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(kirodb, "_timestamp", lambda: "20261221-120000")
    bk = tmp_path / "bk"
    _seed_backups(bk, [f"2026121{d}-000000" for d in range(1, 9)])
    (bk / "notes.txt").write_text("not a backup")

    kirodb.swap_account_rows(db, lambda _rows: sample_rows("b"), backup_dir=bk, backups_keep=2)  # 2 < floor

    assert _backups(bk) == [
        "data-20261215-000000.sqlite3",
        "data-20261216-000000.sqlite3",
        "data-20261217-000000.sqlite3",
        "data-20261218-000000.sqlite3",
        "data-20261221-120000.sqlite3",
        "notes.txt",
    ]


def test_st_002_ac_5_a_larger_keep_is_honoured(db: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(kirodb, "_timestamp", lambda: "20261221-120000")
    bk = tmp_path / "bk"
    _seed_backups(bk, [f"2026121{d}-000000" for d in range(1, 9)])

    kirodb.swap_account_rows(db, lambda _rows: sample_rows("b"), backup_dir=bk, backups_keep=7)

    names = _backups(bk)
    assert len(names) == 7
    assert names[-1] == "data-20261221-120000.sqlite3"
    assert names[0] == "data-20261213-000000.sqlite3"


def test_st_002_ac_5_the_new_backup_survives_even_with_a_skewed_clock(db: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(kirodb, "_timestamp", lambda: "20200101-000000")  # older than everything in the dir
    bk = tmp_path / "bk"
    _seed_backups(bk, [f"2026121{d}-000000" for d in range(1, 8)])

    result = kirodb.swap_account_rows(db, lambda _rows: sample_rows("b"), backup_dir=bk, backups_keep=5)

    assert result.backup is not None and result.backup.exists()
    assert len(_backups(bk)) >= 5


def test_st_002_ac_5_backup_failure_aborts_the_swap_untouched(db: Path, tmp_path: Path) -> None:
    not_a_dir = tmp_path / "bk"
    not_a_dir.write_text("I am a file")
    before = sha(db)

    with pytest.raises(DbError):
        kirodb.swap_account_rows(db, lambda _rows: sample_rows("b"), backup_dir=not_a_dir)

    assert sha(db) == before


def test_st_002_ac_5_no_backup_dir_means_no_backup(db: Path) -> None:
    assert kirodb.swap_account_rows(db, lambda _rows: sample_rows("b")).backup is None


# --- ST-002/AC-6: islink and realpath are checked again right before the COMMIT -----------------


def test_st_002_ac_6_a_symlink_appearing_during_the_swap_aborts_before_commit(db: Path, tmp_path: Path) -> None:
    moved = tmp_path / "moved.sqlite3"

    def decide(_rows: AccountRows) -> AccountRows:
        os.rename(db, moved)  # an open file can be renamed on Linux; the transaction keeps going on it
        os.symlink(moved, db)
        return sample_rows("b")

    with pytest.raises(SymlinkedDatabase):
        kirodb.swap_account_rows(db, decide)

    assert kirodb.read_account_rows(moved) == sample_rows("a")  # rolled back, nothing committed


def test_st_002_ac_6_a_changed_realpath_during_the_swap_aborts_before_commit(tmp_path: Path) -> None:
    folder = tmp_path / "kiro-cli"
    folder.mkdir()
    db = make_db(folder / "data.sqlite3", sample_rows("a"))

    def decide(_rows: AccountRows) -> AccountRows:
        os.rename(folder, tmp_path / "kiro-cli-real")
        os.symlink(tmp_path / "kiro-cli-real", folder)  # db itself is still not a link
        return sample_rows("b")

    assert not os.path.islink(db)
    with pytest.raises(SymlinkedDatabase):
        kirodb.swap_account_rows(db, decide)

    assert kirodb.read_account_rows(tmp_path / "kiro-cli-real" / "data.sqlite3") == sample_rows("a")


def test_st_002_ac_6_swap_does_not_create_a_missing_database(tmp_path: Path) -> None:
    missing = tmp_path / "nope.sqlite3"

    with pytest.raises(DbError):
        kirodb.swap_account_rows(missing, lambda _rows: sample_rows("b"))

    assert not missing.exists()


# --- review fixes (fix-core) -------------------------------------------------------------------


def _write_account(db: Path, rows: AccountRows) -> None:
    """What kiro-cli does on a login: replace the account rows of both tables in one commit."""
    c = sqlite3.connect(db)
    c.execute("DELETE FROM auth_kv WHERE key LIKE 'kirocli:odic%'")
    c.execute("DELETE FROM state WHERE key LIKE 'auth.idc.%' OR key LIKE 'api.%'")
    c.executemany("INSERT INTO auth_kv VALUES (?, ?)", rows.auth_kv.items())
    c.executemany("INSERT INTO state VALUES (?, ?)", rows.state.items())
    c.commit()
    c.close()


def test_st_002_ac_1_read_account_rows_is_one_consistent_snapshot(db: Path, monkeypatch) -> None:
    """kiro-cli logs in as b while the reader is between building its queries: never half a and half b."""
    fired: list[int] = []

    class Keys(tuple):
        def __len__(self) -> int:  # called by _read_rows while it prepares the state query
            if not fired:
                fired.append(1)
                _write_account(db, sample_rows("b"))
            return tuple.__len__(self)

    monkeypatch.setattr(kirodb, "STATE_ACCOUNT_KEYS", Keys(kirodb.STATE_ACCOUNT_KEYS))

    got = kirodb.read_account_rows(db)

    assert fired
    assert got in (sample_rows("a"), sample_rows("b")), "torn read: auth_kv of one account with state of another"


def test_st_002_ac_1_a_login_between_the_two_tables_is_never_seen_half_way(db: Path, monkeypatch) -> None:
    """Same race, injected where it hurts: after the auth_kv rows were fetched, before the state rows."""
    real_connect = sqlite3.connect
    seen: list[str] = []

    class Spy(sqlite3.Connection):
        def execute(self, sql, *args):  # type: ignore[override]
            seen.append(sql)
            if len(seen) == 2:  # a second statement means the tables are read separately
                _write_account(db, sample_rows("b"))
            return super().execute(sql, *args)

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real_connect(*a, **{**k, "factory": Spy}))

    got = kirodb.read_account_rows(db)

    assert got == sample_rows("a")  # one statement, one snapshot: nothing could slip in between
    assert len(seen) == 1


def test_st_002_ac_4_repr_of_swap_result_and_holders_never_shows_a_login(db: Path) -> None:
    rows = AccountRows(
        auth_kv={TOKEN_KEYS["odic"]: '{"access_token": "SECRET-MARK-1"}'},
        state={"auth.idc.start-url": json.dumps("https://SECRET-MARK-2.example.invalid/")},
    )
    result = kirodb.SwapResult(True, rows, rows, None)
    for obj in (result, [result], {"r": result}, f"{result}", repr(rows), str(rows)):
        assert "MARK" not in repr(obj) and "MARK" not in str(obj)
    real = kirodb.swap_account_rows(db, lambda _r: sample_rows("b"))
    assert "FAKE" not in repr(real) and "FAKE" not in str(real)


def test_st_002_ac_4_snapshot_survives_a_decide_that_mutates_its_argument(db: Path) -> None:
    """The in-memory rollback snapshot is the very object decide receives: it must not be mutable."""
    c = sqlite3.connect(db)
    c.execute(
        "CREATE TRIGGER mangle AFTER INSERT ON auth_kv WHEN NEW.value LIKE '%FAKE-ACCESS-b%' "
        "BEGIN UPDATE auth_kv SET value = '{\"m\": true}' WHERE key = NEW.key; END"
    )
    c.commit()
    c.close()

    def decide(rows: AccountRows) -> AccountRows:
        rows.auth_kv.clear()  # type: ignore[attr-defined]
        return sample_rows("b")

    with pytest.raises(AttributeError):
        kirodb.swap_account_rows(db, decide)

    assert kirodb.read_account_rows(db) == sample_rows("a")


def test_st_002_ac_5_backup_parent_dirs_are_private(tmp_path: Path, db: Path) -> None:
    old = os.umask(0o022)
    try:
        backup_dir = tmp_path / "newroot" / "backups"
        kirodb.swap_account_rows(db, lambda _r: sample_rows("b"), backup_dir=backup_dir)
    finally:
        os.umask(old)

    assert (os.stat(backup_dir).st_mode & 0o777) == 0o700
    assert (os.stat(backup_dir.parent).st_mode & 0o777) == 0o700


def test_st_002_ac_5_an_existing_loose_backup_dir_is_tightened(tmp_path: Path, db: Path) -> None:
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    os.chmod(backup_dir, 0o755)

    kirodb.swap_account_rows(db, lambda _r: sample_rows("b"), backup_dir=backup_dir)

    assert (os.stat(backup_dir).st_mode & 0o777) == 0o700


def test_st_002_ac_5_a_dangling_symlink_as_backup_dir_is_a_db_error_and_the_swap_is_untouched(tmp_path: Path, db: Path) -> None:
    link = tmp_path / "bk"
    link.symlink_to(tmp_path / "nowhere")
    before = sha(db)

    with pytest.raises(DbError):
        kirodb.swap_account_rows(db, lambda _r: sample_rows("b"), backup_dir=link)

    assert sha(db) == before and not (tmp_path / "nowhere").exists()


def test_st_002_ac_3_a_swap_that_changes_nothing_makes_no_backup_and_does_not_write(db: Path, tmp_path: Path) -> None:
    bdir = tmp_path / "b"
    before = sha(db)

    result = kirodb.swap_account_rows(db, lambda r: AccountRows(dict(r.auth_kv), dict(r.state)), backup_dir=bdir)

    assert not result.changed and result.backup is None
    assert not bdir.exists()
    assert sha(db) == before


def test_st_002_ac_3_a_noop_swap_still_refuses_a_database_replaced_by_a_symlink(db: Path, tmp_path: Path) -> None:
    def decide(rows: AccountRows) -> AccountRows:
        real = tmp_path / "real.sqlite3"
        os.replace(db, real)
        os.symlink(real, db)
        return rows

    with pytest.raises(SymlinkedDatabase):
        kirodb.swap_account_rows(db, decide)


def test_a_write_connection_overwrites_what_it_deletes(tmp_path):
    db = make_db(tmp_path / "data.sqlite3")
    conn = kirodb._connect_rw(db)
    try:
        assert conn.execute("PRAGMA secure_delete").fetchone()[0] == 1
    finally:
        conn.close()


def test_a_scrub_swap_leaves_no_old_login_bytes_in_the_file_even_when_the_database_does_not_overwrite(tmp_path):
    rows = sample_rows("scrub")
    db = make_db(tmp_path / "data.sqlite3", rows)
    with sqlite3.connect(db) as conn:  # a database as kiro-cli keeps it: free pages are not overwritten
        conn.execute("PRAGMA secure_delete=OFF")
        conn.execute("UPDATE auth_kv SET value = value || 'x'")
    marker = b"FAKE-REFRESH-scrub"
    assert marker in db.read_bytes()
    kirodb.swap_account_rows(db, lambda current: AccountRows(), scrub=True)
    assert marker not in b"".join(f.read_bytes() for f in tmp_path.glob("data.sqlite3*"))
    assert kirodb.read_account_rows(db).auth_kv == {}


def test_a_scrub_swap_also_empties_the_write_ahead_log(tmp_path):
    db = make_db(tmp_path / "data.sqlite3", sample_rows("wal"))
    with sqlite3.connect(db) as conn:
        conn.execute("PRAGMA journal_mode=wal")
    kirodb.swap_account_rows(db, lambda current: AccountRows(), scrub=True)
    assert b"FAKE-REFRESH-wal" not in b"".join(f.read_bytes() for f in tmp_path.glob("data.sqlite3*"))
    wal = tmp_path / "data.sqlite3-wal"
    assert not wal.exists() or wal.stat().st_size == 0
