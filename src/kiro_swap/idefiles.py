"""The Kiro IDE login on disk (experimental): read it, prove who owns it, replace it, undo the replacement.

The IDE keeps its login in the AWS SSO cache folder (`~/.aws/sso/cache`), next to files of other AWS
tools that are never read or written here. Observed on Linux (field names only):

- `kiro-auth-token.json`: accessToken, authMethod, clientIdHash, expiresAt, provider, refreshToken, region
  and, on some machines, amplitudeDeviceId (an id of the machine, kept as the live login has it);
- `kiro-connection.json`: authMethod, provider, region, startUrl;
- `<clientIdHash>.json`: clientId, clientSecret, expiresAt (the client registration the token names).

The `-code` variants (`kiro-auth-token-code.json`, `kiro-connection-code.json`) are handled as a second,
independent login. Nothing here is proven against a real IDE switch: see the README.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from .crypt import Cipher
from .exceptions import SwitchVerifyError, ValidationError
from .fsutil import atomic_write_text, ensure_dir
from .textsafe import is_clean
from .usage import parse_timestamp
from .i18n import _

BACKUP_FLOOR = 5  # backups are never pruned below this many (by count)
MACHINE_FIELD = "amplitudeDeviceId"  # belongs to the machine, not to the account
PROOF_LEN = 16
IDE_PROCESS_NAME = "kiro"

_HASH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_BACKUP_RE = re.compile(r"(\d{8}-\d{6})-[0-9a-f]+")
_SUMMARY_FIELDS = ("provider", "authMethod", "region", "startUrl")


@dataclass(frozen=True)
class Variant:
    name: str
    token_file: str
    connection_file: str


VARIANTS = (
    Variant("base", "kiro-auth-token.json", "kiro-connection.json"),
    Variant("code", "kiro-auth-token-code.json", "kiro-connection-code.json"),
)
LOGIN_FILES = frozenset(name for v in VARIANTS for name in (v.token_file, v.connection_file))


def registration_name(token: Mapping[str, Any]) -> str | None:
    """`<clientIdHash>.json` when the token names a registration file that cannot leave the folder or be a login file."""
    value = token.get("clientIdHash")
    if not isinstance(value, str) or not _HASH_RE.fullmatch(value) or f"{value}.json" in LOGIN_FILES:
        return None
    return f"{value}.json"


@dataclass(frozen=True, repr=False)
class IdeLogin:
    """The files of one IDE login: file name -> parsed JSON object. repr shows file names only, never a value."""

    files: Mapping[str, dict]

    def __repr__(self) -> str:
        return f"IdeLogin(files={sorted(self.files)})"

    @property
    def variants(self) -> tuple[str, ...]:
        return tuple(v.name for v in VARIANTS if v.token_file in self.files)

    @property
    def is_empty(self) -> bool:
        return not self.variants

    def _primary(self) -> Variant | None:
        return next((v for v in VARIANTS if v.token_file in self.files), None)

    def _field(self, key: str) -> str | None:
        variant = self._primary()
        if variant is None:
            return None
        for name in (variant.token_file, variant.connection_file):
            value = self.files.get(name, {}).get(key)
            if isinstance(value, str):
                return value
        return None

    @property
    def provider(self) -> str | None:
        return self._field("provider")

    @property
    def auth_method(self) -> str | None:
        return self._field("authMethod")

    @property
    def region(self) -> str | None:
        return self._field("region")

    @property
    def start_url(self) -> str | None:
        variant = self._primary()
        value = self.files.get(variant.connection_file, {}).get("startUrl") if variant else None
        return value if isinstance(value, str) and value else None

    @property
    def expires_at(self) -> str | None:
        variant = self._primary()
        value = self.files[variant.token_file].get("expiresAt") if variant else None
        return value if isinstance(value, str) else None

    @property
    def proof(self) -> str | None:
        """The owner proof: sha256 of (variant, startUrl, clientIdHash) of every variant, or None when any is missing.

        A login without a client registration (Google, GitHub) has no proof: kswap never guesses who owns it.
        """
        key = []
        for variant in VARIANTS:
            if variant.token_file not in self.files:
                continue
            client_hash = self.files[variant.token_file].get("clientIdHash")
            start_url = self.files.get(variant.connection_file, {}).get("startUrl")
            if registration_name(self.files[variant.token_file]) is None or not isinstance(start_url, str) or not start_url:
                return None
            key.append([variant.name, start_url, client_hash])
        if not key:
            return None
        return hashlib.sha256(json.dumps(key).encode()).hexdigest()[:PROOF_LEN]

    @property
    def refresh_tokens(self) -> tuple[str, ...]:
        found = (self.files[v.token_file].get("refreshToken") for v in VARIANTS if v.token_file in self.files)
        return tuple(t for t in found if isinstance(t, str) and t)

    def for_slot(self) -> "IdeLogin":
        """The copy a slot keeps: without the machine's own id."""
        return IdeLogin({name: {k: v for k, v in obj.items() if k != MACHINE_FIELD} for name, obj in self.files.items()})


# --- reading ---------------------------------------------------------------------------------------------------


def _read_object(cache_dir: Path, name: str) -> dict | None:
    """The parsed JSON object of one file; None when the file is absent. Content is never quoted in an error."""
    try:
        text = (cache_dir / name).read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return None
    except UnicodeDecodeError:
        raise ValidationError(_("{name} is not valid UTF-8 text", name=name)) from None
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        raise ValidationError(_("{name} is not valid JSON", name=name)) from None
    if not isinstance(data, dict):
        raise ValidationError(_("{name} is not a JSON object", name=name))
    return data


def read_login(cache_dir: Path) -> IdeLogin:
    """The live IDE login: the token and connection files of each variant and the registration each token names."""
    cache_dir = Path(cache_dir)
    files: dict[str, dict] = {}
    for variant in VARIANTS:
        token = _read_object(cache_dir, variant.token_file)
        if token is None:
            continue
        files[variant.token_file] = token
        wanted = [variant.connection_file, registration_name(token)]
        for name in filter(None, wanted):
            if (obj := _read_object(cache_dir, name)) is not None:
                files[name] = obj
    return IdeLogin(files)


def validate(login: IdeLogin) -> None:
    """A login worth saving: a token with both tokens, and summary fields that are clean text."""
    if login.is_empty:
        raise ValidationError(_("there is no IDE login to save"))
    for variant in VARIANTS:
        token = login.files.get(variant.token_file)
        if token is None:
            continue
        for key in ("accessToken", "refreshToken"):
            if not isinstance(token.get(key), str) or not token[key]:
                raise ValidationError(_("{token_file} has no {key}", token_file=variant.token_file, key=key))
        for name in (variant.token_file, variant.connection_file):
            for key in _SUMMARY_FIELDS:
                value = login.files.get(name, {}).get(key)
                if value is not None and (not isinstance(value, str) or not is_clean(value)):
                    raise ValidationError(_("{name}: {key} is not plain text (control characters)", name=name, key=key))


def writeback_problem(live: IdeLogin, slot: IdeLogin) -> str | None:
    """Why the live login must not overwrite the owner's slot, or None when it may."""
    if live.variants != slot.variants:
        return _("the login variants differ (live {live}, slot {slot})", live=", ".join(live.variants), slot=", ".join(slot.variants))
    for variant in VARIANTS:
        token = live.files.get(variant.token_file)
        if token is None:
            continue
        name = registration_name(token)
        if name is not None and name not in live.files:
            return _("the live login is incomplete (the client registration is missing)")
        live_expiry = parse_timestamp(token.get("expiresAt"))
        if live_expiry is None:
            return _("the live token has no readable expiresAt")
        slot_expiry = parse_timestamp(slot.files[variant.token_file].get("expiresAt"))
        if slot_expiry is not None and live_expiry < slot_expiry:
            return _("the live token is older than the one in the slot (it expires earlier)")
    return None


# --- writing ---------------------------------------------------------------------------------------------------


def _text(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


def _device_id(live: IdeLogin) -> str | None:
    ids = (live.files[v.token_file].get(MACHINE_FIELD) for v in VARIANTS if v.token_file in live.files)
    return next((i for i in ids if isinstance(i, str) and i), None)


def _plan(target: IdeLogin, live: IdeLogin) -> tuple[dict[str, dict], list[str]]:
    """(files to write in order: registrations, connections, tokens; login files of the live login to remove)."""
    device_id = _device_id(live)
    tokens = {v.token_file for v in VARIANTS}
    connections = {v.connection_file for v in VARIANTS}
    registrations = [n for n in target.files if n not in LOGIN_FILES]
    ordered = [*registrations, *(n for n in target.files if n in connections), *(n for n in target.files if n in tokens)]
    writes: dict[str, dict] = {}
    for name in ordered:
        obj = dict(target.files[name])
        if name in tokens:
            obj.pop(MACHINE_FIELD, None)
            if device_id is not None:
                obj[MACHINE_FIELD] = device_id
        writes[name] = obj
    removals = [n for n in live.files if n in LOGIN_FILES and n not in writes]
    return writes, removals


def _refuse_symlinks(cache_dir: Path, names: list[str]) -> None:
    for path in (cache_dir, *(cache_dir / n for n in names)):
        if path.is_symlink():
            raise ValidationError(_("refusing to write through a symlink: {path}", path=path))


def _current_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _backup_folders(backup_dir: Path) -> list[Path]:
    if not backup_dir.is_dir():
        return []
    return [p for p in backup_dir.iterdir() if _BACKUP_RE.fullmatch(p.name) and p.is_dir() and not p.is_symlink()]


def _prune(backup_dir: Path, keep: int, protected: Path, max_age_days: int) -> None:
    """The newest max(keep, BACKUP_FLOOR) backups stay (the one just made always); then those older than max_age_days go."""
    others = sorted((p for p in _backup_folders(backup_dir) if p != protected), key=lambda p: p.name, reverse=True)
    room = max(keep, BACKUP_FLOOR) - 1
    for folder in others[room:]:
        shutil.rmtree(folder, ignore_errors=True)
    if max_age_days > 0:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).strftime("%Y%m%d-%H%M%S")
        for folder in others[:room]:
            if folder.name < cutoff:
                shutil.rmtree(folder, ignore_errors=True)


def _save_backup(backup_dir: Path, before: Mapping[str, str | None], keep: int, max_age_days: int, cipher: Cipher | None = None) -> Path | None:
    """The login files as they are now, in a private folder of their own (each sealed when `cipher` is given);
    None when there is nothing to save."""
    existing = {name: text for name, text in before.items() if text is not None}
    if not existing:
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    folder = backup_dir / f"{stamp}-{secrets.token_hex(2)}"
    ensure_dir(folder)
    for name, text in existing.items():
        atomic_write_text(folder / name, text if cipher is None else cipher.seal(text.encode("utf-8")))
    _prune(backup_dir, keep, folder, max_age_days)
    return folder


def _roll_back(cache_dir: Path, before: Mapping[str, str | None], backup: Path | None) -> None:
    """Put every file back as it was (a file that did not exist is removed); say which ones could not be."""
    failed = []
    for name, text in before.items():
        try:
            if text is None:
                (cache_dir / name).unlink(missing_ok=True)
            else:
                atomic_write_text(cache_dir / name, text)
        except OSError:
            failed.append(name)
    if failed:
        files = ", ".join(failed)
        if backup:
            raise ValidationError(_("the previous login files could not be put back: {files}; the backup is in {backup}", files=files, backup=backup))
        raise ValidationError(_("the previous login files could not be put back: {files}", files=files))


def _verify(cache_dir: Path, writes: Mapping[str, dict], removals: list[str]) -> None:
    got = read_login(cache_dir).files
    if any(got.get(name) != obj for name, obj in writes.items()) or any(name in got for name in removals):
        raise SwitchVerifyError(_("the IDE login files did not read back as written"))


def apply_login(
    cache_dir: Path, target: IdeLogin, live: IdeLogin, backup_dir: Path, *, keep: int = BACKUP_FLOOR, max_age_days: int = 0,
    cipher: Cipher | None = None,
) -> None:
    """Replace the live login by `target` (a slot's login): back up, write every file atomically (0600), read back.

    Only the login files of both logins are touched. A failure at any step puts the files back as they were.
    A symlink in the way (the folder or a file) is refused before anything is written.
    """
    cache_dir = Path(cache_dir)
    writes, removals = _plan(target, live)
    names = [*writes, *removals]
    _refuse_symlinks(cache_dir, names)
    ensure_dir(cache_dir)
    before = {name: _current_text(cache_dir / name) for name in names}
    backup = _save_backup(backup_dir, before, keep, max_age_days, cipher)
    try:
        for name, obj in writes.items():
            atomic_write_text(cache_dir / name, _text(obj))
        for name in removals:
            (cache_dir / name).unlink(missing_ok=True)
        _verify(cache_dir, writes, removals)
    except BaseException:
        _roll_back(cache_dir, before, backup)
        raise


# --- is the IDE running ----------------------------------------------------------------------------------------


def _process_name(entry: Path) -> str | None:
    """The executable's file name, else the kernel's short name; None when neither can be read."""
    try:
        return os.path.basename(os.readlink(entry / "exe").removesuffix(" (deleted)"))
    except OSError:
        pass
    try:
        return (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def ide_pids(proc_root: Path = Path("/proc")) -> list[int]:
    """PIDs of processes named `kiro` (the IDE and its Electron helpers); `kiro-cli` is another name.

    [to be measured] heuristic: the name of the IDE's processes was not measured on every distribution.
    """
    me = os.getpid()
    try:
        entries = list(Path(proc_root).iterdir())
    except OSError:
        return []
    found = [int(e.name) for e in entries if e.name.isdigit() and int(e.name) != me
             and (name := _process_name(e)) is not None and name.lower() == IDE_PROCESS_NAME]
    return sorted(found)
