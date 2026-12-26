"""`kswap map` / `unmap`: which account `kswap run` uses in which directory (UC-15).

`maps.json` is `{"schemaVersion": 1, "maps": {"<absolute directory>": "<account id>"}}`. The account is
named by its immutable id, so `swap` and `move` do not break a mapping. A run in a directory uses the
mapping of its nearest mapped ancestor (or of itself). Nothing here reads a login.
"""

from __future__ import annotations

import os
from pathlib import Path

from . import paths
from .exceptions import StoreError, ValidationError
from .fsutil import atomic_write_json, read_json
from .locking import FileLock
from .models import Account
from .store import Roster
from .i18n import _

SCHEMA_VERSION = 1


def normalize(path: str | os.PathLike[str]) -> str:
    """Absolute, symlinks resolved, `~` expanded: the key a mapping is stored under."""
    return os.path.realpath(os.path.expanduser(os.fspath(path)))


def load() -> dict[str, str]:
    """directory -> account id; a missing file is no mappings, anything unreadable is a StoreError."""
    try:
        raw = read_json(paths.maps_file())
    except FileNotFoundError:
        return {}
    except (OSError, ValidationError) as exc:
        raise StoreError(_("cannot read {maps_file}: {exc}", maps_file=paths.maps_file(), exc=exc)) from exc
    maps = raw.get("maps") if isinstance(raw, dict) and raw.get("schemaVersion") == SCHEMA_VERSION else None
    if not isinstance(maps, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in maps.items()):
        raise StoreError(_("{maps_file} is not a kswap maps file (schemaVersion {schema_version})",
                           maps_file=paths.maps_file(), schema_version=SCHEMA_VERSION))
    return dict(maps)


def _save(maps: dict[str, str]) -> None:
    atomic_write_json(paths.maps_file(), {"schemaVersion": SCHEMA_VERSION, "maps": dict(sorted(maps.items()))})


def add(path: str, account: Account) -> str:
    """Map an existing directory to `account`; returns the stored (normalized) directory."""
    directory = normalize(path)
    if not os.path.isdir(directory):
        raise ValidationError(_("{directory} is not a directory", directory=directory))
    with FileLock(paths.lock_file()):
        maps = load()
        _save({**maps, directory: account.id})
    return directory


def remove(path: str) -> str | None:
    """Drop the mapping of `path`; returns its directory, or None when it was not mapped."""
    directory = normalize(path)
    with FileLock(paths.lock_file()):
        maps = load()
        if directory not in maps:
            return None
        _save({k: v for k, v in maps.items() if k != directory})
    return directory


def forget_account(account: Account) -> None:
    """Drop every mapping of a removed account (the caller holds the file lock)."""
    maps = load()
    kept = {k: v for k, v in maps.items() if v != account.id}
    if kept != maps:
        _save(kept)


def resolve(directory: str, maps: dict[str, str]) -> tuple[str, str] | None:
    """(mapped directory, account id) of `directory` itself or its nearest mapped ancestor."""
    current = Path(normalize(directory))
    for candidate in (current, *current.parents):
        if str(candidate) in maps:
            return str(candidate), maps[str(candidate)]
    return None


def account_by_id(roster: Roster, account_id: str) -> Account | None:
    return next((a for a in roster.accounts.values() if a.id == account_id), None)
