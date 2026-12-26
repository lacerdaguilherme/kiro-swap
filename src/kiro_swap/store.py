"""kswap's own state: the roster (sequence.json), one slot file per account, and the
unclaimed live logins.

- `sequence.json` is strict: unreadable, of an unknown schemaVersion or inconsistent
  means StoreError, never "no accounts" (ST-001/AC-2).
- A slot lives in `credentials/<id>.json` with an immutable 8-hex id (DD-11); the
  account number is only a property of the roster, so swap/move rewrite sequence.json.
- Files are 0600 in 0700 directories, written atomically, never through a symlink.
- Slot contents are never printed or logged (AccountRows.redacted()).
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
from .exceptions import AmbiguousAccount, ConfigError, EncryptionError, KswapError, StoreError, ValidationError
from .fsutil import atomic_write_json, ensure_dir, read_json
from .locking import FileLock
from .models import (
    Account,
    AccountRows,
    normalize_alias,
    normalize_priority,
    normalize_threshold,
)
from .i18n import _

SCHEMA_VERSION = 1
UNCLAIMED_CAP = 5
SEQUENCE_NAME = "sequence.json"
CREDENTIALS_DIR = "credentials"
UNCLAIMED_DIR = "unclaimed"
PENDING_DIR = "pending"
LOCK_NAME = ".lock"

_ID_RE = re.compile(r"[0-9a-f]{8}")
_DIGITS_RE = re.compile(r"[0-9]+")
MAX_TARGET_DIGITS = 9  # a number longer than this cannot be an account; int() of a huge one raises ValueError
_NULLABLE_TEXT = (
    ("startUrl", "start_url"),
    ("region", "region"),
    ("profileArn", "profile_arn"),
    ("fingerprint", "fingerprint"),
    ("kiroCliVersion", "kiro_cli_version"),
)
_REQUIRED_TEXT = (("email", "email"), ("id", "id"), ("tokenType", "token_type"), ("added", "added"))


@dataclass(frozen=True)
class Roster:
    """The accounts kswap knows, in rotation order, and which one is active."""

    active: int | None = None
    sequence: tuple[int, ...] = ()
    accounts: Mapping[int, Account] = field(default_factory=dict)


@dataclass(frozen=True)
class UnclaimedStash:
    """A stashed live login: its id, and the ids of the older unclaimed logins deleted to keep the cap."""

    id: str
    pruned: tuple[str, ...] = ()


def _now(*, micro: bool = False) -> str:
    stamp = datetime.now(timezone.utc)
    if micro:
        return stamp.isoformat(timespec="microseconds")
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


# --- roster <-> JSON ---------------------------------------------------------------


def _account_to_json(acct: Account) -> dict[str, Any]:
    out: dict[str, Any] = {
        "email": acct.email,
        "startUrl": acct.start_url,
        "region": acct.region,
        "profileArn": acct.profile_arn,
        "id": acct.id,
        "fingerprint": acct.fingerprint,
        "tokenType": acct.token_type,
        "kiroCliVersion": acct.kiro_cli_version,
        "added": acct.added,
    }
    if acct.alias is not None:
        out["alias"] = acct.alias
    if acct.disabled:
        out["disabled"] = True
    if acct.priority:
        out["priority"] = acct.priority
    if acct.threshold is not None:
        out["threshold"] = acct.threshold
    return out


def _text_field(entry: dict, key: str, *, nullable: bool, where: str) -> str | None:
    if key not in entry:
        raise StoreError(_("{where}: missing field {key!r}", where=where, key=key))
    value = entry[key]
    if value is None and nullable:
        return None
    if not isinstance(value, str):
        raise StoreError(_("{where}: field {key!r} must be text", where=where, key=key))
    return value


def _account_from_json(number: int, entry: Any) -> Account:
    where = _("{sequence_name} account {number}", sequence_name=SEQUENCE_NAME, number=number)
    if not isinstance(entry, dict):
        raise StoreError(_("{where}: must be an object", where=where))
    values: dict[str, Any] = {"number": number}
    for key, attr in _REQUIRED_TEXT:
        values[attr] = _text_field(entry, key, nullable=False, where=where)
    for key, attr in _NULLABLE_TEXT:
        values[attr] = _text_field(entry, key, nullable=True, where=where)
    if not _ID_RE.fullmatch(values["id"]):
        raise StoreError(_("{where}: id must be 8 lowercase hex characters", where=where))
    try:
        if "alias" in entry:
            if not isinstance(entry["alias"], str):
                raise ValidationError(_("alias must be text"))
            values["alias"] = normalize_alias(entry["alias"])
        if "priority" in entry:
            if isinstance(entry["priority"], str):  # normalize_priority reads digit text; a roster holds a number
                raise ValidationError(_("priority must be a whole number"))
            values["priority"] = normalize_priority(entry["priority"])
        if "threshold" in entry:
            values["threshold"] = normalize_threshold(entry["threshold"])
    except ValidationError as exc:
        raise StoreError(_("{where}: invalid alias, priority or threshold: {exc}", where=where, exc=exc)) from exc
    if "disabled" in entry:
        if not isinstance(entry["disabled"], bool):
            raise StoreError(_("{where}: field 'disabled' must be true or false", where=where))
        values["disabled"] = entry["disabled"]
    return Account(**values)


def _check_structure(roster: Roster) -> None:
    """sequence, accounts and active must agree; slot ids must be unique."""
    keys = list(roster.accounts)
    if len(set(roster.sequence)) != len(roster.sequence) or set(roster.sequence) != set(keys):
        raise StoreError(_("{sequence_name}: sequence {sequence} does not match the accounts {keys}",
                           sequence_name=SEQUENCE_NAME, sequence=list(roster.sequence), keys=sorted(keys)))
    if roster.active is not None and roster.active not in roster.accounts:
        raise StoreError(_("{sequence_name}: activeAccountNumber {active} is not an account", sequence_name=SEQUENCE_NAME, active=roster.active))
    for number, acct in roster.accounts.items():
        if acct.number != number:
            raise StoreError(_("{sequence_name}: account stored as {stored} says it is number {actual}",
                               sequence_name=SEQUENCE_NAME, stored=number, actual=acct.number))
    ids = [a.id for a in roster.accounts.values()]
    if len(set(ids)) != len(ids):
        raise StoreError(_("{sequence_name}: two accounts share one slot id", sequence_name=SEQUENCE_NAME))


def _check_aliases(roster: Roster) -> None:
    seen: dict[str, int] = {}
    for number in roster.sequence:
        alias = roster.accounts[number].alias
        if alias is None:
            continue
        if alias in seen:
            raise ConfigError(_("alias {alias!r} is used by accounts {seen} and {number}", alias=alias, seen=seen[alias], number=number))
        seen[alias] = number


def _roster_from_json(raw: Any) -> Roster:
    if not isinstance(raw, dict):
        raise StoreError(_("{sequence_name}: must be a JSON object", sequence_name=SEQUENCE_NAME))
    version = raw.get("schemaVersion")
    if not _is_int(version) or version != SCHEMA_VERSION:
        raise StoreError(_("{sequence_name}: unsupported schemaVersion {version!r} (this kswap reads {schema_version})",
                           sequence_name=SEQUENCE_NAME, version=version, schema_version=SCHEMA_VERSION))
    entries, sequence, active = raw.get("accounts"), raw.get("sequence"), raw.get("activeAccountNumber")
    if not isinstance(entries, dict) or not isinstance(sequence, list) or not all(_is_int(n) for n in sequence):
        raise StoreError(_("{sequence_name}: 'accounts' must be an object and 'sequence' a list of numbers", sequence_name=SEQUENCE_NAME))
    if active is not None and not _is_int(active):
        raise StoreError(_("{sequence_name}: activeAccountNumber must be a number or null", sequence_name=SEQUENCE_NAME))
    accounts: dict[int, Account] = {}
    for key, entry in entries.items():
        if not _DIGITS_RE.fullmatch(key) or str(int(key)) != key:
            raise StoreError(_("{sequence_name}: account key {key!r} is not a plain number", sequence_name=SEQUENCE_NAME, key=key))
        accounts[int(key)] = _account_from_json(int(key), entry)
    roster = Roster(active=active, sequence=tuple(sequence), accounts=accounts)
    _check_structure(roster)
    try:
        _check_aliases(roster)
    except ConfigError as exc:
        raise StoreError(_("{sequence_name}: {exc}", sequence_name=SEQUENCE_NAME, exc=exc)) from exc
    return roster


def _roster_to_json(roster: Roster) -> dict[str, Any]:
    return {
        "schemaVersion": SCHEMA_VERSION,
        "activeAccountNumber": roster.active,
        "lastUpdated": _now(),
        "sequence": list(roster.sequence),
        "accounts": {str(n): _account_to_json(roster.accounts[n]) for n in sorted(roster.accounts)},
    }


# --- slot files --------------------------------------------------------------------


def _rows_from_json(raw: Any, where: str) -> AccountRows:
    if not isinstance(raw, dict):
        raise StoreError(_("{where}: must be a JSON object", where=where))
    version = raw.get("schemaVersion")
    if not _is_int(version) or version != SCHEMA_VERSION:
        raise StoreError(_("{where}: unsupported schemaVersion {version!r}", where=where, version=version))
    rows = raw.get("rows")
    if not isinstance(rows, dict):
        raise StoreError(_("{where}: 'rows' is missing", where=where))
    for group in ("auth_kv", "state"):
        part = rows.get(group, {})
        if not isinstance(part, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in part.items()):
            raise StoreError(_("{where}: rows.{group} must map text to text", where=where, group=group))
    return AccountRows.from_dict(rows)


def _rows_to_json(rows: AccountRows) -> dict[str, Any]:
    return {"schemaVersion": SCHEMA_VERSION, "savedAt": _now(micro=True), "rows": rows.to_dict()}


def _load_json(path: Path, root: Path) -> Any:
    """Parsed JSON of a kswap file (opened when sealed, `root` holds the key state); unreadable, not UTF-8 text
    or not JSON is StoreError (never a bare ValueError); a missing or wrong passphrase is an EncryptionError."""
    try:
        return vault.read_json(path, root)
    except FileNotFoundError:
        raise
    except UnicodeDecodeError:
        raise StoreError(_("cannot read {path}: it is not UTF-8 text", path=path)) from None
    except (OSError, ValueError, ValidationError) as exc:
        raise StoreError(_("cannot read {path}: {exc}", path=path, exc=exc)) from exc


class Store:
    """Reads and writes everything kswap owns under `root` (paths.data_root())."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    @property
    def sequence_path(self) -> Path:
        return self.root / SEQUENCE_NAME

    def _slot_path(self, slot_id: str, *, folder: str = CREDENTIALS_DIR) -> Path:
        if not isinstance(slot_id, str) or not _ID_RE.fullmatch(slot_id):
            raise StoreError(_("slot id must be 8 lowercase hex characters"))
        return self.root / folder / f"{slot_id}.json"

    # roster

    def load(self) -> Roster:
        """The roster; an absent file is an empty roster, anything unreadable is StoreError."""
        try:
            raw = _load_json(self.sequence_path, self.root)
        except FileNotFoundError:
            return Roster()
        return _roster_from_json(raw)

    def save(self, roster: Roster) -> None:
        _check_structure(roster)
        _check_aliases(roster)
        ensure_dir(self.root)
        atomic_write_json(self.sequence_path, _roster_to_json(roster))

    def next_number(self, roster: Roster) -> int:
        """Highest number + 1; holes left by removed accounts are not reused."""
        return max(roster.accounts, default=0) + 1

    def set_alias(self, roster: Roster, number: int, alias: str | None) -> Roster:
        """A new roster with `alias` on account `number` (None clears it); alias is unique."""
        if number not in roster.accounts:
            raise ConfigError(_("no account number {number}", number=number))
        new_alias = None if alias is None else normalize_alias(alias)
        for other in roster.accounts.values():
            if new_alias is not None and other.number != number and other.alias == new_alias:
                raise ConfigError(_("alias {new_alias!r} is already used by account {number}", new_alias=new_alias, number=other.number))
        accounts = {**roster.accounts, number: replace(roster.accounts[number], alias=new_alias)}
        return replace(roster, accounts=accounts)

    # resolving a target

    def resolve(self, roster: Roster, target: str) -> Account:
        """NUM, then ALIAS, then E-MAIL (case-insensitive); an ambiguous e-mail is an error."""
        target = target.strip()
        if _DIGITS_RE.fullmatch(target):
            acct = roster.accounts.get(int(target)) if len(target) <= MAX_TARGET_DIGITS else None
            if acct is None:
                shown = target[:MAX_TARGET_DIGITS] + ("..." if len(target) > MAX_TARGET_DIGITS else "")
                raise ConfigError(_("no account number {target}", target=shown))
            return acct
        accounts = [roster.accounts[n] for n in roster.sequence]
        for acct in accounts:
            if acct.alias is not None and acct.alias == target.lower():
                return acct
        matches = [a for a in accounts if a.email.lower() == target.lower()]
        if len(matches) > 1:
            numbers = ", ".join(str(a.number) for a in matches)
            raise AmbiguousAccount(_("{target!r} matches accounts {numbers}; use the number or an alias", target=target, numbers=numbers))
        if not matches:
            raise ConfigError(_("no account matches {target!r}", target=target))
        return matches[0]

    def slot_by_fingerprint(self, roster: Roster, fingerprint: str | None) -> Account | None:
        if fingerprint is None:
            return None
        return next((a for n in roster.sequence if (a := roster.accounts[n]).fingerprint == fingerprint), None)

    # slots

    def new_id(self) -> str:
        """8 random hex characters not used by any slot file."""
        while True:
            candidate = secrets.token_hex(4)
            path = self._slot_path(candidate)
            if not (path.exists() or path.is_symlink()):
                return candidate

    def _slot_rows(self, account: Account) -> AccountRows:
        path = self._slot_path(account.id)
        try:
            raw = _load_json(path, self.root)
        except FileNotFoundError:
            raise StoreError(_("slot file {name} of account {number} is missing", name=path.name, number=account.number)) from None
        return _rows_from_json(raw, path.name)

    def read_slot(self, account: Account) -> AccountRows:
        rows = self._slot_rows(account)
        if account.fingerprint is not None and rows.fingerprint != account.fingerprint:
            raise StoreError(
                _("slot file {id}.json of account {number} does not match the fingerprint in {sequence_name} (a "
                  "`kswap add` or `kswap login` was interrupted); repair it with `kswap add` or `kswap login "
                  "{number}` while logged in to that account", id=account.id, number=account.number, sequence_name=SEQUENCE_NAME)
            )
        return rows

    def cipher(self) -> Cipher | None:
        """The cipher that seals the logins this store keeps; None while encryption is off (`kswap encryption`)."""
        return vault.cipher_for(self.root)

    def write_slot(self, account_id: str, rows: AccountRows) -> None:
        path = self._slot_path(account_id)
        ensure_dir(path.parent)
        vault.write_json(path, _rows_to_json(rows), self.root)

    def delete_slot(self, account_id: str) -> None:
        self._slot_path(account_id).unlink(missing_ok=True)

    # a slot written ahead of the roster (a login whose fingerprint changed), made good by the next command

    def _pending_path(self, account_id: str) -> Path:
        return self._slot_path(account_id, folder=PENDING_DIR)

    def mark_pending(self, account_id: str, fingerprint: str | None) -> None:
        """Before a slot gets a new fingerprint that the roster does not hold yet: note what the roster must say
        once the slot is written. `repair_pending` finishes the job if the process dies in between."""
        path = self._pending_path(account_id)
        ensure_dir(path.parent)
        atomic_write_json(path, {"schemaVersion": SCHEMA_VERSION, "fingerprint": fingerprint})

    def clear_pending(self, account_id: str) -> None:
        self._pending_path(account_id).unlink(missing_ok=True)

    def repair_pending(self) -> list[int]:
        """The numbers of the accounts whose roster entry was brought in line with a slot that a killed kswap had
        written ahead of it. Takes kswap's lock; does nothing (and takes no lock) when nothing is pending."""
        folder = self.root / PENDING_DIR
        if not folder.is_dir() or not any(folder.glob("*.json")):
            return []
        with FileLock(self.root / LOCK_NAME):
            return [n for path in sorted(folder.glob("*.json")) if (n := self._repair_one(path)) is not None]

    def _repair_one(self, path: Path) -> int | None:
        """One pending note, under the lock: fix the roster if the slot is the one that moved ahead.

        The note is dropped only when the case is settled: it is junk, its account is gone or already current,
        or the slot never moved. When this run could not tell (no passphrase for a sealed slot, an I/O error, a
        roster that does not load) the note stays for the next command."""
        try:
            note = read_json(path)
        except ValidationError:
            return self._drop_note(path)  # not JSON: junk
        except OSError:
            return None
        wanted = note.get("fingerprint") if isinstance(note, dict) else None
        try:
            roster = self.load()
        except (KswapError, OSError):
            return None
        account = next((a for a in roster.accounts.values() if a.id == path.stem), None)
        if account is None or not isinstance(wanted, str) or account.fingerprint == wanted:
            return self._drop_note(path)
        try:
            rows = self._slot_rows(account)
        except (EncryptionError, OSError):
            return None
        except (KswapError, ValueError):
            return self._drop_note(path)  # the slot is missing or damaged: retrying will not change that
        if rows.fingerprint != wanted or rows.token_type is None:
            return self._drop_note(path)  # the slot never moved
        try:
            self.save(replace(roster, accounts={**roster.accounts, account.number: replace(account, fingerprint=wanted, token_type=rows.token_type)}))
        except (KswapError, OSError):
            return None
        path.unlink(missing_ok=True)
        return account.number

    @staticmethod
    def _drop_note(path: Path) -> None:
        path.unlink(missing_ok=True)
        return None

    # unclaimed live logins (DD-5)

    def stash_unclaimed_report(self, rows: AccountRows) -> UnclaimedStash:
        """Keep a live login that no slot owns. At most UNCLAIMED_CAP are kept: the ids of the
        oldest ones it had to delete come back in `pruned`, so the caller can say so."""
        while True:
            uid = secrets.token_hex(4)
            path = self._slot_path(uid, folder=UNCLAIMED_DIR)
            if not (path.exists() or path.is_symlink()):
                break
        ensure_dir(path.parent)
        self._unclaimed_entries()  # raises before anything is written when the sealed files cannot be told apart from lost ones
        vault.write_json(path, _rows_to_json(rows), self.root)
        return UnclaimedStash(uid, self._prune_unclaimed())

    def stash_unclaimed(self, rows: AccountRows) -> str:
        """`stash_unclaimed_report(rows).id`; use the report when the caller must warn about a pruned login."""
        return self.stash_unclaimed_report(rows).id

    def _unclaimed_entries(self) -> list[tuple[str, Path, Any, bool]]:
        """(savedAt, path, parsed, locked) oldest first. A damaged plain file counts as oldest; a sealed file the key does
        not open is `locked` (kept by pruning). A sealed file with `encryption.json` gone is an error, not a lock."""
        folder = self.root / UNCLAIMED_DIR
        found = []
        paths = list(folder.glob("*.json")) if folder.is_dir() else []
        if paths:
            self.cipher()  # no passphrase or a wrong one is an error of its own, not a folder of unreadable files
        for path in paths:
            locked = False
            try:
                raw = vault.read_json(path, self.root)
                saved = raw.get("savedAt", "") if isinstance(raw, dict) else ""
            except EncryptionError:
                if vault.read_state(self.root) is None:
                    raise  # "restore encryption.json": nothing may be pruned or listed as unreadable meanwhile
                raw, saved, locked = None, "", True
            except (OSError, ValueError, ValidationError):
                raw, saved = None, ""
            found.append((saved if isinstance(saved, str) else "", path, raw, locked))
        return sorted(found, key=lambda e: (e[0], e[1].name))

    def _prune_unclaimed(self) -> tuple[str, ...]:
        """Delete the oldest beyond UNCLAIMED_CAP. Locked files (sealed, not opened by the key) are neither counted nor deleted."""
        pruned = []
        for _stamp, path, _raw, _locked in [e for e in self._unclaimed_entries() if not e[3]][:-UNCLAIMED_CAP]:
            path.unlink(missing_ok=True)
            pruned.append(path.stem)
        return tuple(pruned)

    def unclaimed_count(self) -> int:
        """How many unclaimed logins there are: counted by file, so it works without the passphrase."""
        folder = self.root / UNCLAIMED_DIR
        return sum(1 for _entry in folder.glob("*.json")) if folder.is_dir() else 0

    def list_unclaimed(self) -> list[dict[str, Any]]:
        """Metadata only (id, savedAt, fingerprint, token types, expiry, key names): no values."""
        out = []
        for saved, path, raw, _locked in self._unclaimed_entries():
            item: dict[str, Any] = {"id": path.stem, "savedAt": saved or None}
            try:
                rows = _rows_from_json(raw, path.name)
            except StoreError:
                out.append({**item, "error": "unreadable"})
                continue
            out.append({**item, "fingerprint": rows.fingerprint, "tokenTypes": list(rows.token_types()),
                        "expiresAt": rows.expires_at, "keys": rows.redacted()})
        return out

    def purge_unclaimed(self, uid: str) -> None:
        try:
            path = self._slot_path(uid, folder=UNCLAIMED_DIR)
        except StoreError:
            raise ConfigError(_("no unclaimed login {uid!r}", uid=uid)) from None
        if not path.is_file():
            raise ConfigError(_("no unclaimed login {uid!r}", uid=uid))
        path.unlink()
