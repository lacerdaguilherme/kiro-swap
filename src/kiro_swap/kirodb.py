"""Read and replace the account rows of kiro-cli's SQLite (kiro-cli 3.13.0; the keys of 3.14.0 are the same).

Only the rows in models.AUTH_KV_ACCOUNT_KEYS and models.STATE_ACCOUNT_KEYS are ever read or
written. Machine rows (telemetry, history, conversations) are never touched, and the database
file is never replaced or restored by copy: every undo is SQLite undoing its own transaction.
No function here logs or returns a value in an error message; use AccountRows.redacted().
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import re
import shlex
import sqlite3
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from .crypt import Cipher
from .exceptions import DbError, SwitchVerifyError, SymlinkedDatabase, UnknownAuthKey, ValidationError
from .fsutil import atomic_write_text, ensure_dir
from .models import (
    AUTH_KV_ACCOUNT_KEYS,
    AUTH_KV_MACHINE_KEYS,
    AUTH_KV_PREFIX,
    STATE_ACCOUNT_KEYS,
    AccountRows,
)
from .i18n import _

_REGION_RE = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d$")
_START_URL_KEY = "auth.idc.start-url"
_REGION_KEY = "auth.idc.region"
_PROFILE_KEY = "api.codewhisperer.profile"
BACKUP_SEALED_SUFFIX = ".enc"  # a backup sealed by the optional encryption at rest: data-<stamp>.sqlite3.enc
BACKUP_RE = re.compile(r"data-(\d{8}-\d{6})(?:-(\d+))?\.sqlite3(?:\.enc)?")

BUSY_TIMEOUT_S = 10.0  # how long BEGIN IMMEDIATE waits for another writer (kiro-cli, another kswap)
BACKUP_FLOOR = 5  # backups are never pruned below this many (by count; `backups_max_age_days` is a separate rule)
BACKUP_MODES = ("full", "accounts")


@dataclass(frozen=True)
class SwapResult:
    changed: bool
    before: AccountRows
    after: AccountRows
    backup: Path | None


# --- reading -------------------------------------------------------------------


def _ro_uri(db: Path) -> str:
    return "file:" + urllib.parse.quote(str(db)) + "?mode=ro"


def _text(key: str, value: object) -> str | None:
    """state.value is declared BLOB, so a value may come back as bytes; NULL counts as absent."""
    if value is None:
        return None
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            raise DbError(_("row {key!r} is not valid UTF-8 text", key=key)) from None
    if isinstance(value, str):
        return value
    raise DbError(_("row {key!r} has an unexpected storage type ({type_name})", key=key, type_name=type(value).__name__))


def _read_rows(conn: sqlite3.Connection) -> AccountRows:
    """Both tables in ONE statement, so a login that kiro-cli commits meanwhile is seen whole or not at all."""
    marks = ",".join("?" * len(STATE_ACCOUNT_KEYS))
    query = (
        "SELECT 'auth_kv', key, value FROM auth_kv WHERE substr(key, 1, ?) = ? "
        f"UNION ALL SELECT 'state', key, value FROM state WHERE key IN ({marks})"
    )
    auth_kv: dict[str, str] = {}
    state: dict[str, str] = {}
    for table, key, value in conn.execute(query, (len(AUTH_KV_PREFIX), AUTH_KV_PREFIX, *STATE_ACCOUNT_KEYS)):
        if table == "auth_kv":
            if key in AUTH_KV_MACHINE_KEYS:
                continue
            if key not in AUTH_KV_ACCOUNT_KEYS:
                raise UnknownAuthKey(_("unknown auth_kv key {key!r}: this kiro-cli version stores something kswap does not know", key=key))
        text = _text(key, value)
        if text is not None:
            (auth_kv if table == "auth_kv" else state)[key] = text
    rows = AccountRows(auth_kv=auth_kv, state=state)
    rows.token_type  # raises MixedTokenTypes when more than one type is present
    return rows


def read_account_rows(db: Path) -> AccountRows:
    """Capture the account rows read-only; works when `db` is a symlink and never creates the file."""
    try:
        conn = sqlite3.connect(_ro_uri(db), uri=True)
        try:
            return _read_rows(conn)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise DbError(_("cannot read the kiro-cli database {db}: {exc}", db=db, exc=exc)) from exc


# --- validation ----------------------------------------------------------------


def _json_object(key: str, value: str) -> None:
    try:
        ok = isinstance(json.loads(value), dict)
    except ValueError:
        ok = False
    if not ok:
        raise ValidationError(_("{key}: value must be a JSON object", key=key))


def _unquote(value: str) -> str:
    """kiro-cli stores some strings JSON-quoted ("us-east-2", length 11) and others bare."""
    if value.startswith('"'):
        try:
            parsed = json.loads(value)
        except ValueError:
            return value
        return parsed if isinstance(parsed, str) else value
    return value


def validate_rows(rows: AccountRows) -> None:
    """Refuse anything that is not an account row, or whose value has the wrong shape."""
    for key in rows.auth_kv:
        if key not in AUTH_KV_ACCOUNT_KEYS:
            raise ValidationError(_("auth_kv key {key!r} is not on the account allowlist", key=key))
    for key in rows.state:
        if key not in STATE_ACCOUNT_KEYS:
            raise ValidationError(_("state key {key!r} is not on the account allowlist", key=key))
    for key, value in rows.auth_kv.items():
        _json_object(key, value)
    if _START_URL_KEY in rows.state and not _unquote(rows.state[_START_URL_KEY]).startswith("https://"):
        raise ValidationError(_("{start_url_key}: must start with https://", start_url_key=_START_URL_KEY))
    if _REGION_KEY in rows.state and not _REGION_RE.fullmatch(_unquote(rows.state[_REGION_KEY])):
        raise ValidationError(_("{region_key}: not an AWS region name", region_key=_REGION_KEY))
    if _PROFILE_KEY in rows.state:
        _json_object(_PROFILE_KEY, rows.state[_PROFILE_KEY])
    rows.token_type  # raises MixedTokenTypes


# --- symlink guard ---------------------------------------------------------------


def check_writable(db: Path) -> None:
    """Refuse a symlinked database with the exact command that turns it into a real file."""
    if not os.path.islink(db):
        return
    target = os.path.realpath(db)
    raise SymlinkedDatabase(
        _("{db} is a symlink (to {target}); kswap never writes through a symlink.\nMake it a real file "
          "first by copying the target over the link, then run this again:\n  cp --remove-destination "
          "{target_quoted} {db_quoted}", db=db, target=target,
          target_quoted=shlex.quote(target), db_quoted=shlex.quote(str(db)))
    )


# --- writing ---------------------------------------------------------------------


def _connect_rw(db: Path) -> sqlite3.Connection:
    """Open for writing without ever creating the file; transactions are explicit."""
    uri = "file:" + urllib.parse.quote(str(db)) + "?mode=rw"
    conn = sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_S, isolation_level=None)
    # A deleted login must not stay in a free page: many Python builds (uv, pipx, python-build-standalone) default to 0.
    conn.execute("PRAGMA secure_delete=ON")
    return conn


def _compact(conn: sqlite3.Connection) -> None:
    """Rebuild the file so that no free page keeps an old login, and empty the write-ahead log if there is one."""
    conn.execute("VACUUM")
    if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal":
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def _replace_rows(conn: sqlite3.Connection, rows: AccountRows) -> None:
    """Delete every account row (all token types, registration, account state), insert `rows` as TEXT.

    A BLOB-declared state value is read as text and written back as TEXT; kiro-cli 3.13.0 stores
    TEXT there (KA 1.1, typeof=text). Whether another version stores BLOB is [to be measured].
    """
    auth_marks = ",".join("?" * len(AUTH_KV_ACCOUNT_KEYS))
    state_marks = ",".join("?" * len(STATE_ACCOUNT_KEYS))
    conn.execute(f"DELETE FROM auth_kv WHERE key IN ({auth_marks})", AUTH_KV_ACCOUNT_KEYS)
    conn.execute(f"DELETE FROM state WHERE key IN ({state_marks})", STATE_ACCOUNT_KEYS)
    conn.executemany("INSERT INTO auth_kv (key, value) VALUES (?, ?)", list(rows.auth_kv.items()))
    conn.executemany("INSERT INTO state (key, value) VALUES (?, ?)", list(rows.state.items()))


def _commit(conn: sqlite3.Connection, db: Path, opened: str) -> None:
    """Last guard before the COMMIT: the path must still be the regular file that was opened."""
    if os.path.islink(db) or os.path.realpath(db) != opened:
        raise SymlinkedDatabase(_("{db} changed (symlink or different target) while kswap was writing; nothing was committed", db=db))
    conn.execute("COMMIT")


def _restore_before(conn: sqlite3.Connection, db: Path, opened: str, before: AccountRows) -> None:
    """The read-back did not match: write the in-memory snapshot back (account rows only), then fail.

    If even that does not read back as `before`, the caller's ROLLBACK drops the whole transaction.
    """
    _replace_rows(conn, before)
    if _read_rows(conn) == before:
        _commit(conn, db, opened)
        raise SwitchVerifyError(_("the database did not read back as the new login; the previous login was restored"))
    raise SwitchVerifyError(_("the database did not read back as the new login; the transaction was rolled back"))


def _swap(
    conn: sqlite3.Connection,
    db: Path,
    opened: str,
    decide: Callable[[AccountRows], AccountRows | None],
    backup_dir: Path | None,
    backups_keep: int,
    backups_mode: str,
    backups_max_age_days: int,
    backups_cipher: Cipher | None = None,
) -> SwapResult:
    conn.execute("BEGIN IMMEDIATE")
    try:
        before = _read_rows(conn)
        new = decide(before)
        if new is None or new == before:  # nothing to write: no backup, no DELETE/INSERT, no new mtime
            _commit(conn, db, opened)
            return SwapResult(False, before, before, None)
        validate_rows(new)
        backup = _backup(db, backup_dir, backups_keep, backups_mode, before, backups_max_age_days, backups_cipher) if backup_dir is not None else None
        _replace_rows(conn, new)
        after = _read_rows(conn)
        if after != new:
            _restore_before(conn, db, opened, before)
        _commit(conn, db, opened)
        return SwapResult(after != before, before, after, backup)
    except BaseException:
        if conn.in_transaction:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
        raise


def swap_account_rows(
    db: Path,
    decide: Callable[[AccountRows], AccountRows | None],
    *,
    backup_dir: Path | None = None,
    backups_keep: int = 5,
    backups_mode: str = "full",
    backups_max_age_days: int = 0,
    backups_cipher: Cipher | None = None,
    scrub: bool = False,
) -> SwapResult:
    """Replace the account rows in one BEGIN IMMEDIATE transaction.

    With `scrub`, a change is followed by a VACUUM (and a checkpoint of the write-ahead log), so no old login
    is left in the file's free pages.

    With `backups_cipher` the backup is sealed (built in memory, written as `data-<stamp>.sqlite3.enc`): no plain
    copy of the database reaches the disk, except on Python 3.10 (see `_write_sealed_backup`).

    The backup (when `backup_dir` is given) is the whole database (`backups_mode` "full") or only the account
    rows as they were (`"accounts"`); the oldest are pruned beyond `backups_keep` (at least BACKUP_FLOOR stay)
    and, when `backups_max_age_days` is above 0, every one older than that many days goes (the new one never).

    `decide` runs inside the transaction on the rows just read (so a refresh that finished before
    the lock is seen) and returns the rows to write, or None to change nothing. Any failure leaves
    the account rows as they were; the database file is never copied back or replaced.
    """
    if backups_mode not in BACKUP_MODES:
        raise ValueError(f"backups_mode must be one of {', '.join(BACKUP_MODES)}")
    check_writable(db)
    opened = os.path.realpath(db)
    try:
        conn = _connect_rw(db)
    except sqlite3.Error as exc:
        raise DbError(_("cannot open the kiro-cli database {db} for writing: {exc}", db=db, exc=exc)) from exc
    try:
        result = _swap(conn, db, opened, decide, backup_dir, backups_keep, backups_mode, backups_max_age_days, backups_cipher)
        if scrub and result.changed:
            _compact(conn)
        return result
    except sqlite3.Error as exc:
        raise DbError(_("kiro-cli database {db}: {exc}", db=db, exc=exc)) from exc
    finally:
        conn.close()


# --- disaster backup -----------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now()


def _timestamp() -> str:
    return _now().strftime("%Y%m%d-%H%M%S")


def _create_private_file(backup_dir: Path, suffix: str = "") -> Path:
    """Create data-<stamp>[-N].sqlite3[suffix] with mode 0600 and never over an existing file."""
    stamp = _timestamp()
    for n in itertools.count():
        path = backup_dir / (f"data-{stamp}.sqlite3{suffix}" if n == 0 else f"data-{stamp}-{n}.sqlite3{suffix}")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            continue
        os.close(fd)
        return path
    raise AssertionError("unreachable")


def _backup_key(path: Path) -> tuple[str, int]:
    match = BACKUP_RE.fullmatch(path.name)
    assert match is not None
    return match.group(1), int(match.group(2) or 0)


def _prune(backup_dir: Path, keep: int, protected: Path, max_age_days: int = 0) -> None:
    """Delete the oldest backups beyond max(keep, BACKUP_FLOOR), then any older than `max_age_days` (0: none);
    the file just made is never deleted. Only regular files named like a backup are considered."""
    found = [p for p in backup_dir.iterdir() if BACKUP_RE.fullmatch(p.name) and p.is_file() and not p.is_symlink()]
    found.sort(key=_backup_key, reverse=True)
    for path in found[max(keep, BACKUP_FLOOR) :]:
        if path != protected:
            path.unlink(missing_ok=True)
    if max_age_days > 0:
        cutoff = _now() - timedelta(days=max_age_days)
        for path in found[: max(keep, BACKUP_FLOOR)]:
            stamp = _backup_time(path)
            if path != protected and stamp is not None and stamp < cutoff:
                path.unlink(missing_ok=True)


def _backup_time(path: Path) -> datetime | None:
    """When the backup was made, from its name; None when the name holds a date that does not exist (it has no age)."""
    try:
        return datetime.strptime(_backup_key(path)[0], "%Y%m%d-%H%M%S")
    except ValueError:
        return None


def _copy_database(db: Path, target: sqlite3.Connection) -> None:
    source = sqlite3.connect(_ro_uri(db), uri=True)
    try:
        source.backup(target)
    finally:
        source.close()


def _copy_account_rows(db: Path, target: sqlite3.Connection, rows: AccountRows) -> None:
    """A database with only the `auth_kv` and `state` tables (their own definitions) holding `rows`."""
    source = sqlite3.connect(_ro_uri(db), uri=True)
    try:
        ddl = [sql for (sql,) in source.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name IN ('auth_kv', 'state')")]
    finally:
        source.close()
    for statement in ddl:
        target.execute(statement)
    target.executemany("INSERT INTO auth_kv (key, value) VALUES (?, ?)", list(rows.auth_kv.items()))
    target.executemany("INSERT INTO state (key, value) VALUES (?, ?)", list(rows.state.items()))
    target.commit()


def _build_backup(db: Path, target: sqlite3.Connection, mode: str, rows: AccountRows) -> None:
    _copy_account_rows(db, target, rows) if mode == "accounts" else _copy_database(db, target)


def _write_plain_backup(db: Path, path: Path, mode: str, rows: AccountRows) -> None:
    target = sqlite3.connect(path)
    try:
        _build_backup(db, target, mode, rows)
    finally:
        target.close()


def _has_serialize() -> bool:
    return hasattr(sqlite3.Connection, "serialize")  # new in Python 3.11


def _plain_image_without_serialize(db: Path, path: Path, mode: str, rows: AccountRows) -> bytes:
    """Python 3.10 cannot serialize a database: build it in a hidden 0600 file next to `path` (a name that is no
    backup's, so nothing mistakes it for one) and read it back. The file and its journal are removed even on failure."""
    scratch = path.with_name(f".{path.name}.tmp")
    try:
        os.close(os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600))
        _write_plain_backup(db, scratch, mode, rows)
        return scratch.read_bytes()
    finally:
        for leftover in (scratch, scratch.with_name(scratch.name + "-journal")):
            leftover.unlink(missing_ok=True)


def _write_sealed_backup(db: Path, path: Path, mode: str, rows: AccountRows, cipher: Cipher) -> None:
    """The backup sealed and written over the placeholder `path` (atomic).

    Built in memory. Python 3.10 cannot serialize a database, so there a plain copy exists for a moment in a
    hidden 0600 file in the 0700 backup folder; `kswap encryption` finds and removes one a crash left."""
    if _has_serialize():
        target = sqlite3.connect(":memory:")
        try:
            _build_backup(db, target, mode, rows)
            image = target.serialize()
        finally:
            target.close()
    else:
        image = _plain_image_without_serialize(db, path, mode, rows)
    atomic_write_text(path, cipher.seal(image))


def _backup(db: Path, backup_dir: Path, keep: int, mode: str, rows: AccountRows, max_age_days: int, cipher: Cipher | None = None) -> Path:
    """The backup, into a 0600 file in a 0700 directory: the whole database through SQLite's backup API
    (`mode` "full") or only the account rows `rows` as they are before the write ("accounts").

    Runs inside the writer's BEGIN IMMEDIATE, so nothing changes while it copies. The source is a
    separate read-only connection: Connection.backup on the connection that holds the write lock
    never finishes (SQLite answers BUSY to itself and Python retries forever).
    """
    try:
        ensure_dir(backup_dir)  # 0700, parents included; an existing loose directory is tightened
        path = _create_private_file(backup_dir, BACKUP_SEALED_SUFFIX if cipher is not None else "")
    except (OSError, ValidationError) as exc:
        raise DbError(_("cannot create the backup in {backup_dir}: {exc}", backup_dir=backup_dir, exc=exc)) from exc
    try:
        _write_plain_backup(db, path, mode, rows) if cipher is None else _write_sealed_backup(db, path, mode, rows, cipher)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    _prune(backup_dir, keep, path, max_age_days)
    return path
