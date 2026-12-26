"""export and import of accounts (UC-09, FR-08).

An export file is plain JSON holding every login row of the chosen accounts, so it
is written 0600 and `-` (stdout) needs `print_secrets=True`. With `encrypt=True` the JSON is sealed under the
passphrase (KSWAP_PASSPHRASE or the keyring; see crypt.py): stdout is then safe to print, and `import` opens
a sealed file by itself with the same passphrase. Import validates the
WHOLE file before it writes anything (all or nothing), keeps only allowlisted rows,
and without `force` skips accounts that already exist. The format is in docs/formats.md.

`full=True` adds what a slim export leaves out and still travels well between machines: the settings the
user has set (`settings`), each account's last credit reading (`usage`) and the active number
(`activeAccountNumber`, informational). Never exported, because they are about one machine or
one process: unclaimed logins, `maps.json`, run profiles, backups, the autoswitch cooldown.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, TextIO

from . import crypt, keysource, paths, runs, settings
from .exceptions import ConfigError, DbError, EncryptionKeyMissing, MixedTokenTypes, StoreError, ValidationError
from .fsutil import atomic_write_text
from .kirodb import read_account_rows, validate_rows
from .locking import FileLock
from .models import TOKEN_KEYS, Account, AccountRows, Usage, normalize_alias, normalize_priority, normalize_threshold
from .store import UNCLAIMED_CAP, Roster, Store
from .textsafe import is_clean, printable
from .usage import UsageCache, parse_timestamp, reading_from_dict
from .i18n import N_, _

FORMAT_VERSION = 1
STDOUT = "-"
MAX_IMPORT_BYTES = 64 * 1024 * 1024  # an export of a few hundred accounts is well under 1 MiB
_ROW_GROUPS = ("auth_kv", "state")
_STDOUT_WARNING = N_(  # a msgid
    "the export on stdout holds login credentials in plain text (tokens and client secrets); "
    "whatever captures this output can use them"
)


@dataclass(frozen=True)
class ExportSummary:
    count: int
    path: str | None  # None when the export went to stdout
    warning: str | None  # the caller prints it on stderr
    encrypted: bool = False


@dataclass(frozen=True)
class ImportSummary:
    added: tuple[int, ...]
    updated: tuple[int, ...]  # --force overwrote the slot of these existing accounts
    skipped: tuple[int, ...]  # numbers of the existing accounts that matched
    kept: tuple[str, ...] = ()  # unclaimed ids of the replaced logins that are still on disk
    pruned: tuple[str, ...] = ()  # unclaimed ids deleted to keep UNCLAIMED_CAP (replaced logins of this import included)
    settings: tuple[str, ...] = ()  # keys of a full export that were applied here
    not_applied: tuple[str, ...] = ()  # settings keys the file holds that were left alone (no --with-settings, or never taken from a file)
    warnings: tuple[str, ...] = ()
    readings: int = 0  # credit readings of a full export that were adopted


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- export -------------------------------------------------------------------------


def _entry(acct: Account, rows: AccountRows) -> dict[str, Any]:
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
    out["rows"] = rows.to_dict()
    return out


def _live_if_fresher(slot: AccountRows, acct: Account, kiro_db: Path) -> AccountRows:
    """The login kiro-cli holds now when it is this account's (the same registration, so both fingerprints
    exist and are equal, and the same token type) and expires no earlier than the slot (kiro-cli renews
    the token without telling the slot); else the slot. A login without a registration (social,
    external-idp) cannot be told from another one, so its slot is always used. Read-only; a missing or unreadable database is not an error here, the slot is simply used."""
    try:
        live = read_account_rows(kiro_db)
        validate_rows(live)
        live_expiry, slot_expiry = parse_timestamp(live.expires_at), parse_timestamp(slot.expires_at)
        same = acct.fingerprint is not None and live.fingerprint == acct.fingerprint and live.token_types() == (acct.token_type,)
    except (DbError, ValidationError):
        return slot
    if same and live_expiry is not None and (slot_expiry is None or live_expiry >= slot_expiry):
        return live
    return slot


def _rows_to_export(store: Store, roster: Roster, acct: Account, kiro_db: Path | None) -> AccountRows:
    slot = runs.freshest_login(acct, store.read_slot(acct))  # a killed run may have left a newer token in its profile
    if kiro_db is None or roster.active != acct.number:
        return slot
    return _live_if_fresher(slot, acct, kiro_db)


def _full_extras(roster: Roster) -> dict[str, Any]:
    """The top-level fields of a full export; the per-account `usage` goes through `_usage_of`."""
    return {"full": True, "activeAccountNumber": roster.active, "settings": dict(settings.load().values)}


_USAGE_CAMEL = {"resets_on": "resetsOn", "fetched_at": "fetchedAt"}  # the other fields are one word


def _usage_of(acct: Account, cache: UsageCache | None) -> dict[str, Any] | None:
    reading = cache.get(acct.fingerprint) if cache is not None and acct.fingerprint else None
    return None if reading is None else {_USAGE_CAMEL.get(k, k): v for k, v in asdict(reading).items()}


def export_accounts(
    store: Store,
    out: Path | str | None,
    *,
    print_secrets: bool = False,
    account: str | None = None,
    stdout: TextIO | None = None,
    kiro_db: Path | None = None,
    full: bool = False,
    cache: UsageCache | None = None,
    encrypt: bool = False,
) -> ExportSummary:
    """Write every account (or just `account`) to `out`; `-` or None means stdout.

    The slot files are the source, except for the active account: when `kiro_db` holds that
    account's login with a token as new or newer, that one is exported (the file is a login for
    another machine, so a stale token is what would be carried). The database is only read.
    `full` adds the settings, the last credit readings (from `cache`) and the active number.
    `encrypt` seals the file with the passphrase (EncryptionKeyMissing / EncryptionUnavailable before anything is written)."""
    to_stdout = out is None or str(out) == STDOUT
    if to_stdout and not (print_secrets or encrypt):
        raise ValidationError(_("exporting to stdout prints credentials in plain text; add --encrypt, --print-secrets or give a "
                                "file path"))
    passphrase = _export_passphrase(sealing=True) if encrypt else None
    roster = store.load()
    if not roster.accounts:
        raise ConfigError(_("no accounts to export: none are managed yet"))
    chosen = [store.resolve(roster, account)] if account is not None else [roster.accounts[n] for n in roster.sequence]
    entries = [_entry(a, _rows_to_export(store, roster, a, kiro_db)) for a in chosen]
    if full:
        for acct, item in zip(chosen, entries):
            if (reading := _usage_of(acct, cache)) is not None:
                item["usage"] = reading
    envelope = {"schemaVersion": FORMAT_VERSION, "exportedAt": _now(), **(_full_extras(roster) if full else {}), "accounts": entries}
    text = json.dumps(envelope, indent=2, ensure_ascii=False) + "\n"
    if passphrase is not None:
        text = crypt.seal_with_passphrase(text.encode("utf-8"), passphrase)
    if to_stdout:
        (stdout or sys.stdout).write(text)
        return ExportSummary(len(chosen), None, None if encrypt else _(_STDOUT_WARNING), encrypt)
    try:
        atomic_write_text(Path(out), text)
    except OSError as exc:
        raise ValidationError(_("cannot write {out}: {strerror}", out=out, strerror=exc.strerror or exc)) from exc
    return ExportSummary(len(chosen), str(out), None, encrypt)


def _export_passphrase(*, sealing: bool = False) -> str:
    """The passphrase that seals (or opens) an export; the backend and the passphrase are checked before any work.
    A short one may open a file an older kswap sealed, but it does not seal a new one."""
    crypt.require_backend()
    found = keysource.find()
    if found is None:
        raise EncryptionKeyMissing(
            _("an encrypted export needs a passphrase: set {env_passphrase} (the same one opens the file on import)",
              env_passphrase=keysource.ENV_PASSPHRASE))
    if sealing:
        keysource.require_strong(found)
    return found.value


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
    usage: Usage | None
    rows: AccountRows = field(repr=False)  # tokens and client secrets: never in a repr


def _text(entry: Mapping, key: str, *, nullable: bool) -> str | None:
    value = entry.get(key)
    if value is None and nullable:
        return None
    if not isinstance(value, str) or (not nullable and not value.strip()):
        if nullable:
            raise ValidationError(_("field {key!r} must be text or null", key=key))
        raise ValidationError(_("field {key!r} must be non-empty text", key=key))
    if not is_clean(value):
        raise ValidationError(_("field {key!r} must not contain control characters", key=key))
    return value


def _email(entry: Mapping) -> str:
    """The e-mail: clean text without whitespace, which is what `add` accepts. The plain-word rule is only for the
    shell completion, which leaves out any account word it cannot offer safely."""
    value = _text(entry, "email", nullable=False)
    if any(char.isspace() for char in value):
        raise ValidationError(_("field 'email' must not contain whitespace"))
    return value


def _rows(raw: Any) -> AccountRows:
    if not isinstance(raw, dict) or set(raw) - set(_ROW_GROUPS):
        raise ValidationError(_("'rows' must hold only auth_kv and state"))
    groups = {}
    for name in _ROW_GROUPS:
        part = raw.get(name, {})
        if not isinstance(part, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in part.items()):
            raise ValidationError(_("rows.{name} must map text to text", name=name))
        groups[name] = part
    return AccountRows(auth_kv=groups["auth_kv"], state=groups["state"])


def _incoming(entry: Any) -> _Incoming:
    if not isinstance(entry, dict):
        raise ValidationError(_("must be an object"))
    rows = _rows(entry.get("rows"))
    validate_rows(rows)
    token_type = rows.token_type
    if token_type is None or entry.get("tokenType") != token_type:
        raise ValidationError(_("tokenType does not match the token in the rows"))
    if entry.get("fingerprint") != rows.fingerprint:
        raise ValidationError(_("fingerprint does not match the registration in the rows"))
    disabled = entry.get("disabled", False)
    if not isinstance(disabled, bool):
        raise ValidationError(_("field 'disabled' must be true or false"))
    alias, threshold = entry.get("alias"), entry.get("threshold")
    usage = None if entry.get("usage") is None else _reading(entry["usage"])
    return _Incoming(
        email=_email(entry),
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
        usage=usage,
        rows=rows,
    )


def _reading(raw: Any) -> Usage:
    snake = {v: k for k, v in _USAGE_CAMEL.items()}
    usage = reading_from_dict({snake.get(k, k): v for k, v in raw.items()} if isinstance(raw, dict) else raw)
    if usage is None:
        raise ValidationError(_("field 'usage' is not a credit reading"))
    return usage


def _settings_of(raw: Any) -> dict[str, Any]:
    """The `settings` of a full export: only keys this kswap knows (a newer one may have more), each value checked.
    The backup keys are kept apart from the rest by `_FILE_NEVER` when they are applied."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValidationError(_("'settings' must be an object"))
    try:
        return {key: settings.checked(key, value) for key, value in raw.items() if key in settings.KEYS}
    except ConfigError as exc:
        raise ValidationError(_("settings: {exc}", exc=exc)) from exc


def _check_unique(items: list[_Incoming]) -> None:
    seen: dict[str, set] = {"alias": set(), "fingerprint": set(), "login": set()}
    for index, item in enumerate(items, 1):
        keys = {"alias": item.alias, "fingerprint": item.fingerprint, "login": (item.email.lower(), item.start_url)}
        for kind, value in keys.items():
            if value is not None and value in seen[kind]:
                raise ValidationError(_("account #{index}: duplicates an earlier account in the file ({kind})", index=index, kind=kind))
            seen[kind].add(value)


def _read_text(src: Path) -> str:
    """The file's text: regular files only (never /dev/zero or a FIFO) and at most MAX_IMPORT_BYTES."""
    fd = os.open(src, os.O_RDONLY | os.O_NONBLOCK)  # NONBLOCK: opening a FIFO must not wait for a writer
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValidationError(_("{src} is not a regular file", src=src))
        data = handle.read(MAX_IMPORT_BYTES + 1)
    if len(data) > MAX_IMPORT_BYTES:
        raise ValidationError(_("{src} is larger than {megabytes} MiB: not an export file", src=src, megabytes=MAX_IMPORT_BYTES // 2**20))
    return data.decode("utf-8")


@dataclass(frozen=True)
class _Bundle:
    """A validated export: its accounts and, from a full export, the settings to apply."""

    items: list[_Incoming]
    settings: dict[str, Any] = field(default_factory=dict)


def read_stdin(stream: TextIO) -> str:
    """The export text for `import -`: refuses a terminal (it would wait for typing) and input over MAX_IMPORT_BYTES."""
    if stream.isatty():
        raise ValidationError(_("`import -` reads an export from standard input; pipe the file into it (kswap import - < "
                                "file.json)"))
    try:
        text = stream.read(MAX_IMPORT_BYTES + 1)
    except (OSError, UnicodeDecodeError) as exc:
        raise ValidationError(_("cannot read standard input: {reason}", reason=getattr(exc, "strerror", None) or _("not UTF-8 text"))) from exc
    if len(text) > MAX_IMPORT_BYTES:
        raise ValidationError(_("standard input is larger than {megabytes} MiB: not an export file", megabytes=MAX_IMPORT_BYTES // 2**20))
    return text


def _read_file(src: Path) -> _Bundle:
    try:
        text = _read_text(src)
    except (OSError, UnicodeDecodeError) as exc:
        raise ValidationError(_("cannot read {src}: {reason}", src=src, reason=getattr(exc, "strerror", None) or _("unreadable"))) from exc
    return _parse(text, str(src))


def _unseal(text: str, label: str) -> str:
    try:
        return crypt.open_with_passphrase(text, _export_passphrase()).decode("utf-8")
    except EncryptionKeyMissing:
        raise EncryptionKeyMissing(_("{label} is encrypted: set {env_passphrase} to the passphrase it was exported with", label=label, env_passphrase=keysource.ENV_PASSPHRASE)) from None
    except UnicodeDecodeError:
        raise ValidationError(_("{label} does not hold UTF-8 text", label=label)) from None


def _parse(text: str, label: str) -> _Bundle:
    """The accounts of an export's text, all validated; `label` names the source in messages.
    A sealed export is opened first with the passphrase (KSWAP_PASSPHRASE or the keyring)."""
    if crypt.is_sealed(text):
        text = _unseal(text, label)
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ValidationError(_("{label} is not valid JSON: {exc}", label=label, exc=exc)) from exc
    if not isinstance(raw, dict):
        raise ValidationError(_("the file must hold a JSON object"))
    version = raw.get("schemaVersion")
    if version != FORMAT_VERSION or isinstance(version, bool):
        raise ValidationError(_("unsupported schemaVersion {version!r} (this kswap reads {format_version})",
                                version=version, format_version=FORMAT_VERSION))
    entries = raw.get("accounts")
    if not isinstance(entries, list) or not entries:
        raise ValidationError(_("'accounts' must be a non-empty list"))
    items = []
    for index, entry in enumerate(entries, 1):
        try:
            items.append(_incoming(entry))
        except (ValidationError, MixedTokenTypes) as exc:
            raise ValidationError(_("account #{index}: {exc}", index=index, exc=exc)) from exc
    _check_unique(items)
    return _Bundle(items, _settings_of(raw.get("settings")))


# --- import: plan against the roster, then write -----------------------------------------


def _existing(store: Store, roster: Roster, item: _Incoming) -> Account | None:
    by_fingerprint = store.slot_by_fingerprint(roster, item.fingerprint)
    if by_fingerprint is not None:
        return by_fingerprint
    login = (item.email.lower(), item.start_url)
    return next((a for a in roster.accounts.values() if (a.email.lower(), a.start_url) == login), None)


def _new_account(store: Store, roster: Roster, item: _Incoming, taken_ids: set[str]) -> Account:
    if item.alias is not None and any(a.alias == item.alias for a in roster.accounts.values()):
        raise ValidationError(_("alias {alias!r} is already used by an account here; nothing was imported", alias=item.alias))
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


def import_accounts(store: Store, src: Path | None, *, force: bool = False, prune_unclaimed: bool = False,
                    text: str | None = None, cache: UsageCache | None = None, with_settings: bool = False) -> ImportSummary:
    """Add the accounts of an export file (`text` is the file's text when it was read already, as `import -` does).
    The file is validated completely first; any problem raises ValidationError and nothing is written.
    The settings of a full export are applied only with `with_settings`, and never the `backups.*` ones: a file
    from someone else must not decide how long this machine keeps its disaster backups.

    Order under the lock: a copy of every login `force` is about to replace goes to unclaimed/, then
    the slot files, then the roster. A crash before the roster is saved leaves new accounts as
    unreferenced slot files (harmless), but for `force` it can leave a replaced slot whose fingerprint
    no longer matches the roster: a note in `pending/` makes the next kswap command bring the roster in line
    (`Store.repair_pending`). Nothing is lost: the replaced login is in unclaimed/. Only UNCLAIMED_CAP are
    kept, so a `force` that would have to delete older ones is refused (ValidationError, nothing written)
    unless `prune_unclaimed`: the ids of the dropped ones then come back in `pruned`, those still on disk in `kept`."""
    bundle = _parse(text, _("the input")) if text is not None else _read_file(Path(src))
    items = bundle.items
    wanted, not_applied = _settings_plan(bundle.settings, force, with_settings)  # an unreadable settings file stops here, before any write
    with FileLock(paths.lock_file()):
        before = store.load()
        roster, slots, summary = _apply(store, before, items, force)
        copies = {n: old for n in summary.updated if (old := _login_to_keep(store, before.accounts[n], slots[before.accounts[n].id])) is not None}
        _refuse_silent_pruning(store, len(copies), prune_unclaimed)
        stashes = [store.stash_unclaimed_report(old) for old in copies.values()]
        ahead = [before.accounts[n].id for n in summary.updated if before.accounts[n].fingerprint != slots[before.accounts[n].id].fingerprint]
        for slot_id in ahead:  # a kill between the slots and the roster is made good by the next command
            store.mark_pending(slot_id, slots[slot_id].fingerprint)
        for slot_id, rows in slots.items():
            store.write_slot(slot_id, rows)
        if slots:
            store.save(roster)
        for slot_id in ahead:
            store.clear_pending(slot_id)
        applied, warnings = _apply_settings(wanted)
    readings = _adopt_readings(items, cache)
    pruned = tuple(gone for stash in stashes for gone in stash.pruned)
    kept = tuple(stash.id for stash in stashes if stash.id not in pruned)
    return replace(summary, kept=kept, pruned=pruned, settings=applied, readings=readings, not_applied=not_applied, warnings=warnings)


_FILE_NEVER = "backups."  # keys with this prefix are never taken from a file


def _settings_plan(incoming: dict[str, Any], force: bool, with_settings: bool) -> tuple[dict[str, Any], tuple[str, ...]]:
    """(the settings to apply, the keys of the file that are left alone). A key the user has not set here is taken;
    one that is set is kept unless `force`. Reads the settings file now, so a broken one is found before any write."""
    never = [key for key in incoming if key.startswith(_FILE_NEVER)]
    if not with_settings:
        return {}, tuple(incoming)
    current = settings.load()
    taken = {key: value for key, value in incoming.items() if key not in never and (force or not current.is_set(key))}
    return taken, tuple(never)


def _apply_settings(wanted: dict[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Write the planned settings; one that cannot be written is a warning (the accounts are in by now)."""
    applied: list[str] = []
    for key, value in wanted.items():
        try:
            settings.set_value(None, key, str(value))
        except (ConfigError, OSError) as exc:
            reason = exc.strerror or type(exc).__name__ if isinstance(exc, OSError) else str(exc)
            return tuple(applied), (_("setting {key} was not applied: {reason}", key=key, reason=printable(reason)),)
        applied.append(key)
    return tuple(applied), ()


def _adopt_readings(items: list[_Incoming], cache: UsageCache | None) -> int:
    """Credit readings of a full export go to the cache when this machine has none for the account or an older one."""
    adopted = 0
    for item in items:
        if cache is None or item.usage is None or item.fingerprint is None:
            continue
        local = cache.get(item.fingerprint)
        incoming, have = parse_timestamp(item.usage.fetched_at), None if local is None else parse_timestamp(local.fetched_at)
        if local is None or (incoming is not None and (have is None or incoming > have)):
            cache.put(item.fingerprint, item.usage)
            adopted += 1
    return adopted


def _refuse_silent_pruning(store: Store, new_copies: int, allowed: bool) -> None:
    overflow = store.unclaimed_count() + new_copies - UNCLAIMED_CAP
    if overflow > 0 and not allowed:
        raise ValidationError(
            _("--force would delete {overflow} older unclaimed login(s) to keep {unclaimed_cap} (each "
              "overwritten slot keeps a copy there); free some with `kswap unclaimed --purge ID`, or add "
              "--prune-unclaimed to let the oldest go; nothing was imported", overflow=overflow, unclaimed_cap=UNCLAIMED_CAP)
        )


def _login_to_keep(store: Store, acct: Account, incoming: AccountRows) -> AccountRows | None:
    """The login `incoming` will replace, when a copy of it must be kept: not when it is the same login or the slot is unreadable."""
    try:
        old = store.read_slot(acct)
    except StoreError:
        return None  # nothing readable to keep: that slot is exactly what a forced import repairs
    return old if old != incoming else None
