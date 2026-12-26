"""kswap's own state for the Kiro IDE accounts (experimental): a roster of its own, one slot file per account,
and the live logins that no account owned when they were replaced.

It lives under `<kswap home>/ide/` and mirrors the kiro-cli store (`store.py`): `sequence.json` is strict,
a slot is `credentials/<id>.json` with an immutable 8-hex id, files are 0600 in 0700 directories, written
atomically, never through a symlink. Account numbers and aliases follow the same rules as the kiro-cli
roster, but the two rosters are independent. Slot contents are never printed or logged.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from . import vault
from .crypt import Cipher
from .exceptions import ConfigError, StoreError, ValidationError
from .fsutil import atomic_write_json, ensure_dir
from .idefiles import IdeLogin
from .models import normalize_alias
from .store import UNCLAIMED_CAP, UnclaimedStash
from .i18n import _

SCHEMA_VERSION = 1
SEQUENCE_NAME = "sequence.json"
CREDENTIALS_DIR = "credentials"
UNCLAIMED_DIR = "unclaimed"
BACKUPS_DIR = "backups"

_ID_RE = re.compile(r"[0-9a-f]{8}")
_DIGITS_RE = re.compile(r"[0-9]+")
MAX_TARGET_DIGITS = 9
_NULLABLE_TEXT = (("provider", "provider"), ("authMethod", "auth_method"), ("region", "region"),
                  ("startUrl", "start_url"), ("proof", "proof"))


@dataclass(frozen=True)
class IdeAccount:
    """One IDE account of the roster. `proof` is the owner proof of its login (None for a login that has none)."""

    number: int
    id: str
    added: str
    provider: str | None = None
    auth_method: str | None = None
    region: str | None = None
    start_url: str | None = None
    proof: str | None = None
    alias: str | None = None


@dataclass(frozen=True)
class IdeRoster:
    active: int | None = None
    sequence: tuple[int, ...] = ()
    accounts: Mapping[int, IdeAccount] = field(default_factory=dict)


def _now(*, micro: bool = False) -> str:
    stamp = datetime.now(timezone.utc)
    return stamp.isoformat(timespec="microseconds") if micro else stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


# --- roster <-> JSON ---------------------------------------------------------------------------------------------


def _account_to_json(account: IdeAccount) -> dict[str, Any]:
    out: dict[str, Any] = {"id": account.id, "added": account.added}
    out.update({key: getattr(account, attr) for key, attr in _NULLABLE_TEXT})
    if account.alias is not None:
        out["alias"] = account.alias
    return out


def _account_from_json(number: int, entry: Any) -> IdeAccount:
    where = _("{sequence_name} IDE account {number}", sequence_name=SEQUENCE_NAME, number=number)
    if not isinstance(entry, dict):
        raise StoreError(_("{where}: must be an object", where=where))
    values: dict[str, Any] = {"number": number}
    for key in ("id", "added"):
        if not isinstance(entry.get(key), str):
            raise StoreError(_("{where}: field {key!r} must be text", where=where, key=key))
        values[key] = entry[key]
    if not _ID_RE.fullmatch(values["id"]):
        raise StoreError(_("{where}: id must be 8 lowercase hex characters", where=where))
    for key, attr in _NULLABLE_TEXT:
        if entry.get(key) is not None and not isinstance(entry[key], str):
            raise StoreError(_("{where}: field {key!r} must be text or null", where=where, key=key))
        values[attr] = entry.get(key)
    if "alias" in entry:
        try:
            values["alias"] = normalize_alias(entry["alias"]) if isinstance(entry["alias"], str) else None
        except ValidationError as exc:
            raise StoreError(_("{where}: invalid alias: {exc}", where=where, exc=exc)) from exc
        if values["alias"] is None:
            raise StoreError(_("{where}: alias must be text", where=where))
    return IdeAccount(**values)


def _check(roster: IdeRoster) -> None:
    """sequence, accounts, active, slot ids and aliases must agree."""
    keys = set(roster.accounts)
    if len(set(roster.sequence)) != len(roster.sequence) or set(roster.sequence) != keys:
        raise StoreError(_("{sequence_name}: sequence {sequence} does not match the IDE accounts {keys}",
                           sequence_name=SEQUENCE_NAME, sequence=list(roster.sequence), keys=sorted(keys)))
    if roster.active is not None and roster.active not in keys:
        raise StoreError(_("{sequence_name}: activeAccountNumber {active} is not an IDE account", sequence_name=SEQUENCE_NAME, active=roster.active))
    if any(a.number != n for n, a in roster.accounts.items()):
        raise StoreError(_("{sequence_name}: an IDE account is stored under another number", sequence_name=SEQUENCE_NAME))
    ids = [a.id for a in roster.accounts.values()]
    if len(set(ids)) != len(ids):
        raise StoreError(_("{sequence_name}: two IDE accounts share one slot id", sequence_name=SEQUENCE_NAME))
    aliases = [a.alias for a in roster.accounts.values() if a.alias is not None]
    if len(set(aliases)) != len(aliases):
        raise StoreError(_("{sequence_name}: two IDE accounts share one alias", sequence_name=SEQUENCE_NAME))


def _roster_from_json(raw: Any) -> IdeRoster:
    if not isinstance(raw, dict):
        raise StoreError(_("{sequence_name}: must be a JSON object", sequence_name=SEQUENCE_NAME))
    version, entries = raw.get("schemaVersion"), raw.get("accounts")
    if not _is_int(version) or version != SCHEMA_VERSION:
        raise StoreError(_("{sequence_name}: unsupported schemaVersion {version!r} (this kswap reads {schema_version})",
                           sequence_name=SEQUENCE_NAME, version=version, schema_version=SCHEMA_VERSION))
    sequence, active = raw.get("sequence"), raw.get("activeAccountNumber")
    if not isinstance(entries, dict) or not isinstance(sequence, list) or not all(_is_int(n) for n in sequence):
        raise StoreError(_("{sequence_name}: 'accounts' must be an object and 'sequence' a list of numbers", sequence_name=SEQUENCE_NAME))
    if active is not None and not _is_int(active):
        raise StoreError(_("{sequence_name}: activeAccountNumber must be a number or null", sequence_name=SEQUENCE_NAME))
    accounts = {}
    for key, entry in entries.items():
        if not _DIGITS_RE.fullmatch(key) or str(int(key)) != key:
            raise StoreError(_("{sequence_name}: account key {key!r} is not a plain number", sequence_name=SEQUENCE_NAME, key=key))
        accounts[int(key)] = _account_from_json(int(key), entry)
    roster = IdeRoster(active, tuple(sequence), accounts)
    _check(roster)
    return roster


def _roster_to_json(roster: IdeRoster) -> dict[str, Any]:
    return {"schemaVersion": SCHEMA_VERSION, "activeAccountNumber": roster.active, "lastUpdated": _now(),
            "sequence": list(roster.sequence), "accounts": {str(n): _account_to_json(roster.accounts[n]) for n in sorted(roster.accounts)}}


# --- slot files --------------------------------------------------------------------------------------------------


def _login_from_json(raw: Any, where: str) -> IdeLogin:
    if not isinstance(raw, dict) or raw.get("schemaVersion") != SCHEMA_VERSION or not _is_int(raw.get("schemaVersion")):
        raise StoreError(_("{where}: not an IDE slot of this version", where=where))
    files = raw.get("files")
    if not isinstance(files, dict) or not all(isinstance(k, str) and isinstance(v, dict) for k, v in files.items()):
        raise StoreError(_("{where}: 'files' must map file names to objects", where=where))
    return IdeLogin(files)


def _login_to_json(login: IdeLogin) -> dict[str, Any]:
    return {"schemaVersion": SCHEMA_VERSION, "savedAt": _now(micro=True), "files": dict(login.files)}


def _load_json(path: Path, vault_root: Path) -> Any:
    """Parsed JSON of a file of the store, opened when it is sealed (`vault_root` holds the key state)."""
    try:
        return vault.read_json(path, vault_root)
    except FileNotFoundError:
        raise
    except (OSError, ValueError, ValidationError) as exc:
        raise StoreError(_("cannot read {path}: {exc}", path=path, exc=exc)) from exc


class IdeStore:
    """Everything kswap keeps for the IDE, under `root` (paths.ide_root())."""

    def __init__(self, root: Path, vault_root: Path | None = None) -> None:
        self.root = Path(root)
        self.vault_root = Path(vault_root) if vault_root is not None else self.root.parent  # where encryption.json lives

    def cipher(self) -> Cipher | None:
        """The cipher that seals the IDE logins; None while encryption at rest is off (`kswap encryption`)."""
        return vault.cipher_for(self.vault_root)

    @property
    def backups_dir(self) -> Path:
        return self.root / BACKUPS_DIR

    def _slot_path(self, slot_id: str, *, folder: str = CREDENTIALS_DIR) -> Path:
        if not isinstance(slot_id, str) or not _ID_RE.fullmatch(slot_id):
            raise StoreError(_("slot id must be 8 lowercase hex characters"))
        return self.root / folder / f"{slot_id}.json"

    # roster

    def load(self) -> IdeRoster:
        """The roster; an absent file is an empty roster, anything unreadable is StoreError."""
        try:
            raw = _load_json(self.root / SEQUENCE_NAME, self.vault_root)
        except FileNotFoundError:
            return IdeRoster()
        return _roster_from_json(raw)

    def save(self, roster: IdeRoster) -> None:
        _check(roster)
        ensure_dir(self.root)
        atomic_write_json(self.root / SEQUENCE_NAME, _roster_to_json(roster))

    def next_number(self, roster: IdeRoster) -> int:
        """Highest number + 1; holes left by removed accounts are not reused."""
        return max(roster.accounts, default=0) + 1

    def resolve(self, roster: IdeRoster, target: str) -> IdeAccount:
        """A number, else an alias."""
        target = target.strip()
        if _DIGITS_RE.fullmatch(target):
            account = roster.accounts.get(int(target)) if len(target) <= MAX_TARGET_DIGITS else None
            if account is None:
                shown = target[:MAX_TARGET_DIGITS] + ("..." if len(target) > MAX_TARGET_DIGITS else "")
                raise ConfigError(_("no IDE account number {target}", target=shown))
            return account
        for number in roster.sequence:
            if roster.accounts[number].alias == target.lower():
                return roster.accounts[number]
        raise ConfigError(_("no IDE account matches {target!r}", target=target))

    def with_alias(self, roster: IdeRoster, number: int, alias: str | None) -> IdeRoster:
        """A new roster with `alias` on the account (None clears it); an alias is unique."""
        new = None if alias is None else normalize_alias(alias)
        for other in roster.accounts.values():
            if new is not None and other.number != number and other.alias == new:
                raise ConfigError(_("alias {new!r} is already used by IDE account {number}", new=new, number=other.number))
        return replace(roster, accounts={**roster.accounts, number: replace(roster.accounts[number], alias=new)})

    # slots

    def new_id(self) -> str:
        while True:
            candidate = secrets.token_hex(4)
            path = self._slot_path(candidate)
            if not (path.exists() or path.is_symlink()):
                return candidate

    def read_slot(self, account: IdeAccount) -> IdeLogin:
        path = self._slot_path(account.id)
        try:
            login = _login_from_json(_load_json(path, self.vault_root), path.name)
        except FileNotFoundError:
            raise StoreError(_("slot file {name} of IDE account {number} is missing", name=path.name, number=account.number)) from None
        if login.is_empty or (account.proof is not None and login.proof != account.proof):
            raise StoreError(_("slot file {name} of IDE account {number} does not hold that account's login; repair it with "
                               "`kswap ide add --slot {number}` while logged in to it", name=path.name, number=account.number))
        return login

    def write_slot(self, account_id: str, login: IdeLogin) -> None:
        path = self._slot_path(account_id)
        ensure_dir(path.parent)
        vault.write_json(path, _login_to_json(login), self.vault_root)

    def delete_slot(self, account_id: str) -> None:
        self._slot_path(account_id).unlink(missing_ok=True)

    # unclaimed

    def stash_unclaimed(self, login: IdeLogin) -> UnclaimedStash:
        """Keep a live login that no slot holds. At most UNCLAIMED_CAP are kept; the oldest ones deleted come back in `pruned`."""
        while True:
            uid = secrets.token_hex(4)
            path = self._slot_path(uid, folder=UNCLAIMED_DIR)
            if not (path.exists() or path.is_symlink()):
                break
        ensure_dir(path.parent)
        vault.write_json(path, _login_to_json(login), self.vault_root)
        return UnclaimedStash(uid, self._prune_unclaimed())

    def _unclaimed_paths(self) -> list[Path]:
        """Oldest first (by name of savedAt, an unreadable file counts as oldest)."""
        folder = self.root / UNCLAIMED_DIR
        found = []
        for path in folder.glob("*.json") if folder.is_dir() else []:
            try:
                raw = vault.read_json(path, self.vault_root)
                saved = raw.get("savedAt", "") if isinstance(raw, dict) else ""
            except (OSError, ValueError, ValidationError):
                saved = ""
            found.append((saved if isinstance(saved, str) else "", path.name, path))
        return [path for _stamp, _name, path in sorted(found)]

    def _prune_unclaimed(self) -> tuple[str, ...]:
        gone = self._unclaimed_paths()[:-UNCLAIMED_CAP]
        for path in gone:
            path.unlink(missing_ok=True)
        return tuple(p.stem for p in gone)

    def unclaimed_count(self) -> int:
        """Counted by file, so it works without the passphrase."""
        folder = self.root / UNCLAIMED_DIR
        return sum(1 for _entry in folder.glob("*.json")) if folder.is_dir() else 0
