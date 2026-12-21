"""export and import of accounts (UC-09, FR-08).

An export file is plain JSON holding every login row of the chosen accounts, so it
is written 0600 and `-` (stdout) needs `print_secrets=True`. Import validates the
WHOLE file before it writes anything (all or nothing), keeps only allowlisted rows,
and without `force` skips accounts that already exist.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, TextIO

from . import paths
from .exceptions import ConfigError, MixedTokenTypes, ValidationError
from .fsutil import atomic_write_text, read_json
from .kirodb import validate_rows
from .locking import FileLock
from .models import TOKEN_KEYS, Account, AccountRows, normalize_alias, normalize_priority, normalize_threshold
from .store import Roster, Store

FORMAT_VERSION = 1
STDOUT = "-"
_ROW_GROUPS = ("auth_kv", "state")
_STDOUT_WARNING = (
    "the export on stdout holds login credentials in plain text (tokens and client secrets); "
    "whatever captures this output can use them"
)


@dataclass(frozen=True)
class ExportSummary:
    count: int
    path: str | None  # None when the export went to stdout
    warning: str | None  # the caller prints it on stderr


@dataclass(frozen=True)
class ImportSummary:
    added: tuple[int, ...]
    updated: tuple[int, ...]  # --force overwrote the slot of these existing accounts
    skipped: tuple[int, ...]  # numbers of the existing accounts that matched


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- export -------------------------------------------------------------------------


def _entry(store: Store, acct: Account) -> dict[str, Any]:
    out: dict[str, Any] = {
        "number": acct.number,
        "email": acct.email,
        "startUrl": acct.start_url,
        "region": acct.region,
        "profileArn": acct.profile_arn,
        "fingerprint": acct.fingerprint,
        "tokenType": acct.token_type,
        "kiroCliVersion": acct.kiro_cli_version,
        "added": acct.added,
    }
    for key, value, default in (("alias", acct.alias, None), ("disabled", acct.disabled, False),
                                ("priority", acct.priority, 0), ("threshold", acct.threshold, None)):
        if value != default:
            out[key] = value
    out["rows"] = store.read_slot(acct).to_dict()
    return out


def export_accounts(
    store: Store,
    out: Path | str | None,
    *,
    print_secrets: bool = False,
    account: str | None = None,
    stdout: TextIO | None = None,
) -> ExportSummary:
    """Write every account (or just `account`) to `out`; `-` or None means stdout.

    The slot files are the source: the live login of the active account is not read
    here, so its slot may be older than the database if kiro-cli refreshed the token."""
    to_stdout = out is None or str(out) == STDOUT
    if to_stdout and not print_secrets:
        raise ValidationError("exporting to stdout prints credentials in plain text; add --print-secrets or give a file path")
    roster = store.load()
    if not roster.accounts:
        raise ConfigError("no accounts to export: none are managed yet")
    chosen = [store.resolve(roster, account)] if account is not None else [roster.accounts[n] for n in roster.sequence]
    envelope = {"schemaVersion": FORMAT_VERSION, "exportedAt": _now(), "accounts": [_entry(store, a) for a in chosen]}
    text = json.dumps(envelope, indent=2, ensure_ascii=False) + "\n"
    if to_stdout:
        (stdout or sys.stdout).write(text)
        return ExportSummary(len(chosen), None, _STDOUT_WARNING)
    try:
        atomic_write_text(Path(out), text)
    except OSError as exc:
        raise ValidationError(f"cannot write {out}: {exc.strerror or exc}") from exc
    return ExportSummary(len(chosen), str(out), None)


# --- import: validate everything first ------------------------------------------------


@dataclass(frozen=True)
class _Incoming:
    email: str
    start_url: str | None
    region: str | None
    profile_arn: str | None
    kiro_cli_version: str | None
    added: str
    token_type: str
    fingerprint: str | None
    alias: str | None
    disabled: bool
    priority: int
    threshold: float | None
    rows: AccountRows


def _text(entry: Mapping, key: str, *, nullable: bool) -> str | None:
    value = entry.get(key)
    if value is None and nullable:
        return None
    if not isinstance(value, str) or (not nullable and not value.strip()):
        raise ValidationError(f"field {key!r} must be {'text or null' if nullable else 'non-empty text'}")
    return value


def _rows(raw: Any) -> AccountRows:
    if not isinstance(raw, dict) or set(raw) - set(_ROW_GROUPS):
        raise ValidationError("'rows' must hold only auth_kv and state")
    groups = {}
    for name in _ROW_GROUPS:
        part = raw.get(name, {})
        if not isinstance(part, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in part.items()):
            raise ValidationError(f"rows.{name} must map text to text")
        groups[name] = part
    return AccountRows(auth_kv=groups["auth_kv"], state=groups["state"])


def _incoming(entry: Any) -> _Incoming:
    if not isinstance(entry, dict):
        raise ValidationError("must be an object")
    rows = _rows(entry.get("rows"))
    validate_rows(rows)
    token_type = rows.token_type
    if token_type is None or entry.get("tokenType") != token_type:
        raise ValidationError("tokenType does not match the token in the rows")
    if entry.get("fingerprint") != rows.fingerprint:
        raise ValidationError("fingerprint does not match the registration in the rows")
    disabled = entry.get("disabled", False)
    if not isinstance(disabled, bool):
        raise ValidationError("field 'disabled' must be true or false")
    alias, threshold = entry.get("alias"), entry.get("threshold")
    return _Incoming(
        email=_text(entry, "email", nullable=False),
        start_url=_text(entry, "startUrl", nullable=True),
        region=_text(entry, "region", nullable=True),
        profile_arn=_text(entry, "profileArn", nullable=True),
        kiro_cli_version=_text(entry, "kiroCliVersion", nullable=True),
        added=_text(entry, "added", nullable=True) or _now(),
        token_type=token_type,
        fingerprint=rows.fingerprint,
        alias=None if alias is None else normalize_alias(str(alias)),
        disabled=disabled,
        priority=normalize_priority(entry.get("priority", 0)),
        threshold=None if threshold is None else normalize_threshold(threshold),
        rows=rows,
    )


def _check_unique(items: list[_Incoming]) -> None:
    seen: dict[str, set] = {"alias": set(), "fingerprint": set(), "login": set()}
    for index, item in enumerate(items, 1):
        keys = {"alias": item.alias, "fingerprint": item.fingerprint, "login": (item.email.lower(), item.start_url)}
        for kind, value in keys.items():
            if value is not None and value in seen[kind]:
                raise ValidationError(f"account #{index}: duplicates an earlier account in the file ({kind})")
            seen[kind].add(value)


def _read_file(src: Path) -> list[_Incoming]:
    try:
        raw = read_json(src)
    except (OSError, UnicodeDecodeError) as exc:
        raise ValidationError(f"cannot read {src}: {getattr(exc, 'strerror', None) or 'unreadable'}") from exc
    if not isinstance(raw, dict):
        raise ValidationError("the file must hold a JSON object")
    version = raw.get("schemaVersion")
    if version != FORMAT_VERSION or isinstance(version, bool):
        raise ValidationError(f"unsupported schemaVersion {version!r} (this kswap reads {FORMAT_VERSION})")
    entries = raw.get("accounts")
    if not isinstance(entries, list) or not entries:
        raise ValidationError("'accounts' must be a non-empty list")
    items = []
    for index, entry in enumerate(entries, 1):
        try:
            items.append(_incoming(entry))
        except (ValidationError, MixedTokenTypes) as exc:
            raise ValidationError(f"account #{index}: {exc}") from exc
    _check_unique(items)
    return items


# --- import: plan against the roster, then write -----------------------------------------


def _existing(store: Store, roster: Roster, item: _Incoming) -> Account | None:
    by_fingerprint = store.slot_by_fingerprint(roster, item.fingerprint)
    if by_fingerprint is not None:
        return by_fingerprint
    login = (item.email.lower(), item.start_url)
    return next((a for a in roster.accounts.values() if (a.email.lower(), a.start_url) == login), None)


def _new_account(store: Store, roster: Roster, item: _Incoming, taken_ids: set[str]) -> Account:
    if item.alias is not None and any(a.alias == item.alias for a in roster.accounts.values()):
        raise ValidationError(f"alias {item.alias!r} is already used by an account here; nothing was imported")
    slot_id = store.new_id()
    while slot_id in taken_ids:
        slot_id = store.new_id()
    taken_ids.add(slot_id)
    return Account(
        number=store.next_number(roster), id=slot_id, email=item.email, start_url=item.start_url,
        region=item.region, profile_arn=item.profile_arn, fingerprint=item.fingerprint,
        token_type=item.token_type, kiro_cli_version=item.kiro_cli_version, added=item.added,
        alias=item.alias, disabled=item.disabled, priority=item.priority, threshold=item.threshold,
    )


def _apply(store: Store, roster: Roster, items: list[_Incoming], force: bool) -> tuple[Roster, dict[str, AccountRows], ImportSummary]:
    """The roster after the import, the slot files to write, and the summary. Writes nothing."""
    slots: dict[str, AccountRows] = {}
    added: list[int] = []
    updated: list[int] = []
    skipped: list[int] = []
    for item in items:
        match = _existing(store, roster, item)
        if match is None:
            acct = _new_account(store, roster, item, set(slots))
            roster = replace(roster, sequence=(*roster.sequence, acct.number), accounts={**roster.accounts, acct.number: acct})
            slots[acct.id] = item.rows
            added.append(acct.number)
        elif force:
            acct = replace(match, fingerprint=item.fingerprint, token_type=item.token_type, start_url=item.start_url,
                           region=item.region, profile_arn=item.profile_arn, kiro_cli_version=item.kiro_cli_version)
            roster = replace(roster, accounts={**roster.accounts, acct.number: acct})
            slots[acct.id] = item.rows
            updated.append(acct.number)
        else:
            skipped.append(match.number)
    return roster, slots, ImportSummary(tuple(added), tuple(updated), tuple(skipped))


def import_accounts(store: Store, src: Path, *, force: bool = False) -> ImportSummary:
    """Add the accounts of an export file. The file is validated completely first; any
    problem raises ValidationError and nothing is written."""
    items = _read_file(Path(src))
    with FileLock(paths.lock_file()):
        roster, slots, summary = _apply(store, store.load(), items, force)
        for slot_id, rows in slots.items():
            store.write_slot(slot_id, rows)
        if slots:
            store.save(roster)  # last: a crash before this leaves only unreferenced slot files
    return summary
