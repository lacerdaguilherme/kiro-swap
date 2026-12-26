"""`kswap encryption enable|disable|status`: turn the optional encryption at rest on and off, and report it.

Both directions are a migration of files one at a time, and a file is replaced only after its new form was
written next to it, read back and checked to give the same bytes (a sealed file must open to the original, a
plain file must equal what was opened). The state file `encryption.json` is written BEFORE the first file is
sealed and removed AFTER the last one is opened, so at every instant every file is readable with what is on
disk; a failure leaves a mix that every command still reads, never a lost login. Run the command again to
finish, or run the opposite one to go back.

Not covered, by design: kiro-cli's own database (it opens it as plain SQLite), `sequence.json` (e-mails and
start URLs, no tokens) and the other small files of the data root.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from . import crypt, keysource, runs, vault
from .kirodb import BACKUP_SEALED_SUFFIX, BACKUP_RE
from .exceptions import AccountBusy, EncryptionError, EncryptionKeyMissing, KswapError
from .fsutil import atomic_write_bytes, ensure_dir
from .models import Account
from .locking import FileLock
from .store import CREDENTIALS_DIR, LOCK_NAME, UNCLAIMED_DIR, Store
from .i18n import _

GROUP_CREDENTIALS, GROUP_UNCLAIMED, GROUP_BACKUPS, GROUP_IDE = "credentials", "unclaimed", "backups", "ide"
GROUPS = (GROUP_CREDENTIALS, GROUP_UNCLAIMED, GROUP_BACKUPS, GROUP_IDE)


@dataclass(frozen=True)
class Counts:
    sealed: int = 0
    plain: int = 0


@dataclass(frozen=True)
class Status:
    enabled: bool
    backend: bool  # `cryptography` can be imported
    key_source: str | None  # "env" or "keyring"; None: no passphrase is available
    key_ok: bool | None  # the passphrase opens the data key; None while encryption is off or there is no passphrase
    files: Mapping[str, Counts]
    profiles_with_login: int = 0  # `kswap run` profiles whose database still holds a login in plain SQLite

    @property
    def healthy(self) -> bool:
        """False when encryption is on and the data cannot be opened now (scripts check the exit code)."""
        return not self.enabled or bool(self.key_ok and self.backend)


@dataclass(frozen=True)
class Change:
    """What `enable` or `disable` did."""

    enabled: bool  # the state after
    changed: int  # files sealed (enable) or opened (disable)
    already: int  # files that were in the target form before
    key_source: str | None
    new_key: bool  # enable made a new passphrase in the keyring (the caller tells the user where it is)
    files: Mapping[str, Counts]
    profiles: int = 0  # run profiles whose login was taken out of their database (it is in the sealed slot)
    notes: tuple[str, ...] = ()  # warnings of that step


# --- the files --------------------------------------------------------------------------------


def _folder_files(root: Path, group: str) -> Iterator[Path]:
    folder = root / group
    if folder.is_dir() and not folder.is_symlink():
        yield from sorted(p for p in folder.glob("*.json") if p.is_file() and not p.is_symlink())


def _json_files(root: Path) -> Iterator[tuple[str, Path]]:
    for group in (CREDENTIALS_DIR, UNCLAIMED_DIR):
        for path in _folder_files(root, group):
            yield group, path


def _backup_files(root: Path) -> Iterator[tuple[str, Path]]:
    folder = root / GROUP_BACKUPS
    if folder.is_dir() and not folder.is_symlink():
        for path in sorted(folder.iterdir()):
            if BACKUP_RE.fullmatch(path.name) and path.is_file() and not path.is_symlink() and path.stat().st_size > 0:
                yield GROUP_BACKUPS, path  # an empty one is the placeholder of a backup that was never written


def _ide_files(root: Path) -> Iterator[tuple[str, Path]]:
    """The IDE accounts' slots, unclaimed logins and the login files inside each of its backups."""
    ide = root / "ide"
    if not ide.is_dir() or ide.is_symlink():
        return
    for group in (CREDENTIALS_DIR, UNCLAIMED_DIR):
        for path in _folder_files(ide, group):
            yield GROUP_IDE, path
    backups = ide / GROUP_BACKUPS
    for folder in sorted(backups.iterdir()) if backups.is_dir() and not backups.is_symlink() else []:
        if folder.is_dir() and not folder.is_symlink():
            yield from ((GROUP_IDE, p) for p in sorted(folder.glob("*.json")) if p.is_file() and not p.is_symlink())


# What a migration or a backup leaves when it is killed: `.<name>.new` (the staged copy of a file), `.<name>.tmp`
# (the plain database built on Python 3.10) and the journal SQLite keeps beside it.
_STAGE_RE = re.compile(r"\..+\.(?:new|tmp)(?:-journal|-wal|-shm)?")


def _folders(root: Path) -> Iterator[tuple[str, Path]]:
    """Every folder that holds files of a group, with the group."""
    ide = root / "ide"
    yield from ((GROUP_CREDENTIALS, root / CREDENTIALS_DIR), (GROUP_UNCLAIMED, root / UNCLAIMED_DIR), (GROUP_BACKUPS, root / GROUP_BACKUPS),
                (GROUP_IDE, ide / CREDENTIALS_DIR), (GROUP_IDE, ide / UNCLAIMED_DIR))
    backups = ide / GROUP_BACKUPS
    if backups.is_dir() and not backups.is_symlink():
        yield from ((GROUP_IDE, p) for p in sorted(backups.iterdir()) if p.is_dir() and not p.is_symlink())


def _stage_files(root: Path) -> Iterator[tuple[str, Path]]:
    for group, folder in _folders(root):
        if folder.is_dir() and not folder.is_symlink():
            yield from ((group, p) for p in sorted(folder.iterdir()) if _STAGE_RE.fullmatch(p.name) and p.is_file() and not p.is_symlink())


def _empty_backups(root: Path) -> Iterator[Path]:
    folder = root / GROUP_BACKUPS
    if folder.is_dir() and not folder.is_symlink():
        yield from (p for p in sorted(folder.iterdir()) if BACKUP_RE.fullmatch(p.name) and p.is_file() and not p.is_symlink() and p.stat().st_size == 0)


def _clear_leftovers(root: Path) -> None:
    """Delete the staged copies and the empty backup placeholders of a killed run (the originals are never touched)."""
    for path in [*(p for _group, p in _stage_files(root)), *_empty_backups(root)]:
        path.unlink(missing_ok=True)


def _targets(root: Path) -> list[tuple[str, Path]]:
    return [*_json_files(root), *_backup_files(root), *_ide_files(root)]


_ENVELOPE_START = b'{"' + crypt.MARKER.encode("ascii") + b'"'


def _is_backup(path: Path) -> bool:
    return BACKUP_RE.fullmatch(path.name) is not None


def _is_sealed(path: Path) -> bool:
    """Sealed by what the file holds, never by its name: a crash can leave a plain database under an `.enc` name.
    A backup is a SQLite file, so only its first bytes are read; any other file is read as text."""
    if _is_backup(path):
        try:
            with path.open("rb") as handle:
                return handle.read(len(_ENVELOPE_START)) == _ENVELOPE_START
        except OSError:
            return False
    try:
        return crypt.is_sealed(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError):
        return False


def _counts(root: Path) -> dict[str, Counts]:
    sealed: dict[str, int] = {group: 0 for group in GROUPS}
    plain: dict[str, int] = {group: 0 for group in GROUPS}
    for group, path in _targets(root):
        (sealed if _is_sealed(path) else plain)[group] += 1
    for group, _path in _stage_files(root):
        plain[group] += 1
    return {group: Counts(sealed[group], plain[group]) for group in GROUPS}


# --- run profiles ---------------------------------------------------------------------------------


def _profiles_with_login(root: Path) -> list[Account]:
    """The accounts whose `kswap run` profile database holds a login. Never raises: an unreadable roster means none."""
    try:
        roster = Store(root).load()
    except KswapError:
        return []
    return [a for a in roster.accounts.values() if runs.profile_has_login(a)]


def _scrub_profiles(root: Path) -> tuple[int, tuple[str, ...]]:
    """Take the logins out of the run profiles that no run is using, after saving each to its slot first.

    kiro-cli opens a profile's database as plain SQLite, so it cannot be sealed; instead the login leaves it (the
    next `kswap run` puts the slot's back). A profile in use is skipped and said so."""
    store, notes, done = Store(root), [], 0
    for account in _profiles_with_login(root):
        try:
            with runs.RunLock(account):
                notes += runs.write_back(store, account)
                notes += runs.scrub_profile(store, account)
                done += not runs.profile_has_login(account)
        except AccountBusy:
            notes.append(_("account {number}: a `kswap run` is in progress, its profile keeps the login in plain text until "
                           "it ends; run `kswap encryption enable` again then", number=account.number))
        except KswapError as exc:
            notes.append(_("account {number}: its profile keeps the login in plain text ({exc})", number=account.number, exc=exc))
    return done, tuple(notes)


# --- status -------------------------------------------------------------------------------------


def _backend_present() -> bool:
    try:
        crypt.require_backend()
    except EncryptionError:
        return False
    return True


def status(root: Path, environ: Mapping[str, str] | None = None) -> Status:
    """Where encryption stands. Never raises for a missing or wrong passphrase: that is what it reports."""
    state = vault.read_state(root)
    found = keysource.find(environ)
    backend = _backend_present()
    key_ok: bool | None = None
    if state is not None and found is not None and backend:
        try:
            vault.unlock(state, found)
            key_ok = True
        except EncryptionError:
            key_ok = False
    return Status(state is not None, backend, None if found is None else found.source, key_ok, _counts(root),
                  len(_profiles_with_login(root)))


# --- converting one file ----------------------------------------------------------------------


def _replace_checked(path: Path, produced: bytes, verify: Callable[[bytes], bool]) -> None:
    """Write `produced` next to `path`, check it with `verify`, then move it over `path` (atomic)."""
    stage = path.with_name(f".{path.name}.new")
    try:
        atomic_write_bytes(stage, produced)
        if not verify(stage.read_bytes()):
            raise EncryptionError(_("could not verify the converted copy of {name}; the original was kept", name=path.name))
        os.replace(stage, path)
    finally:
        stage.unlink(missing_ok=True)


def _seal(path: Path, cipher: crypt.Cipher) -> bool:
    """Seal one plain file (in place; a backup becomes `<name>.enc`); False when it already was sealed."""
    if _is_sealed(path):
        return False
    data = path.read_bytes()
    sealed = cipher.seal(data).encode("ascii")
    target = path.with_name(path.name + BACKUP_SEALED_SUFFIX) if _is_backup(path) and not path.name.endswith(BACKUP_SEALED_SUFFIX) else path
    _replace_checked(target, sealed, lambda back: cipher.open(back.decode("ascii")) == data)
    if target != path:
        path.unlink()
    return True


def _open(path: Path, cipher: crypt.Cipher) -> bool:
    """Open one sealed file (in place; `<name>.enc` of a backup becomes `<name>`); False when it already was plain."""
    if not _is_sealed(path):
        return False
    data = cipher.open(path.read_text(encoding="ascii"))
    target = path.with_name(path.name.removesuffix(BACKUP_SEALED_SUFFIX)) if _is_backup(path) else path
    _replace_checked(target, data, lambda back: back == data)
    if target != path:
        path.unlink()
    return True


QUARANTINE_DIR = "quarantine"


def _quarantine(root: Path, path: Path, reason: str) -> str:
    """Move a file that cannot be opened out of the way, untouched, and say where it went."""
    folder = ensure_dir(root / QUARANTINE_DIR)
    stem = f"{path.parent.name}-{path.name}"
    target = folder / stem
    for n in range(1, 1000):
        if not target.exists():
            break
        target = folder / f"{stem}.{n}"
    os.replace(path, target)
    return _("{name} cannot be opened ({reason}); it was moved to {where} and nothing was deleted", name=path.name, reason=reason, where=target)


def _convert_all(root: Path, convert: Callable[[Path, crypt.Cipher], bool], cipher: crypt.Cipher,
                 *, quarantine: bool = False) -> tuple[int, int, tuple[str, ...]]:
    """Apply `convert` to every target; (converted, already in the target form, notes). A failure says how far it got.

    With `quarantine`, a file that cannot be opened with the right key (damaged, or sealed under another key) is
    moved to `quarantine/` and said, so that it does not stop the others and the state file can finally go."""
    done = skipped = 0
    notes: list[str] = []
    for _kind, path in _targets(root):
        try:
            converted = convert(path, cipher)
        except (OSError, EncryptionError, ValueError) as exc:
            reason = exc.strerror or type(exc).__name__ if isinstance(exc, OSError) else str(exc) if isinstance(exc, EncryptionError) else type(exc).__name__
            if quarantine and not isinstance(exc, OSError):
                notes.append(_quarantine(root, path, reason))
                continue
            raise EncryptionError(
                _("stopped at {name} after {done} file(s): {reason}. No login was lost: every file is still "
                  "readable. Run the command again to finish, or `kswap encryption disable` to go back", name=path.name, done=done, reason=reason)
            ) from None
        done, skipped = done + converted, skipped + (not converted)
    return done, skipped, tuple(notes)


# --- enable and disable --------------------------------------------------------------------------


def _choose_passphrase(environ: Mapping[str, str] | None) -> tuple[keysource.Passphrase, bool]:
    """The passphrase to protect with: the environment, else the keyring's, else a new one kept in the keyring."""
    found = keysource.find(environ)
    if found is not None:
        return found, False
    if keysource.keyring_tool() is None:
        raise EncryptionKeyMissing(
            _("no passphrase to protect the logins with: set {env_passphrase} (and keep it: without it the "
              "logins stay shut), or install libsecret's `secret-tool` and unlock a desktop keyring so kswap "
              "can keep a passphrase there", env_passphrase=keysource.ENV_PASSPHRASE)
        )
    return keysource.create_in_keyring(), True


def _start(root: Path, environ: Mapping[str, str] | None) -> tuple[crypt.Cipher, str | None, bool]:
    """The cipher to use, the passphrase source, and whether a new keyring passphrase was made. Writes the state if new."""
    state = vault.read_state(root)
    if state is not None:
        found = keysource.find(environ)
        if found is None:
            raise EncryptionKeyMissing(_("encryption is already on and no passphrase is available: {key_hint}", key_hint=vault.key_hint()))
        return vault.unlock(state, found), found.source, False
    if any(_is_sealed(path) for _group, path in _targets(root)):  # the state is written before the first file is sealed
        raise EncryptionError(_("some files are already sealed but encryption.json is gone: restore encryption.json from a "
                                "copy (a new key would shut those files for good)"))
    passphrase, new_key = _choose_passphrase(environ)
    keysource.require_strong(passphrase)
    state, cipher = vault.new_state(passphrase.value)
    vault.write_state(root, state)
    try:
        vault.unlock(vault.read_state(root), passphrase)  # the file on disk must open with what we hold
    except KswapError:
        vault.state_path(root).unlink(missing_ok=True)
        raise EncryptionError(_("the new encryption state did not read back; nothing was changed")) from None
    return cipher, passphrase.source, new_key


def enable(root: Path, environ: Mapping[str, str] | None = None) -> Change:
    """Turn encryption on (or finish an interrupted `enable`): seal every login file."""
    crypt.require_backend()
    ensure_dir(root)
    with FileLock(root / LOCK_NAME):
        _clear_leftovers(root)
        cipher, source, new_key = _start(root, environ)
        done, skipped, _notes = _convert_all(root, _seal, cipher)
    scrubbed, notes = _scrub_profiles(root)  # outside the lock: the write-back takes it itself
    return Change(True, done, skipped, source, new_key, _counts(root), scrubbed, notes)


def disable(root: Path, environ: Mapping[str, str] | None = None) -> Change:
    """Turn encryption off: open every login file, then remove the state. Needs the passphrase."""
    state = vault.read_state(root)
    if state is None:
        return Change(False, 0, 0, None, False, _counts(root))
    found = keysource.find(environ)
    if found is None:
        raise EncryptionKeyMissing(_("cannot turn encryption off without the passphrase: {key_hint}", key_hint=vault.key_hint()))
    crypt.require_backend()
    with FileLock(root / LOCK_NAME):
        cipher = vault.unlock(state, found)
        _clear_leftovers(root)
        done, skipped, notes = _convert_all(root, _open, cipher, quarantine=True)
        vault.state_path(root).unlink(missing_ok=True)
        return Change(False, done, skipped, found.source, False, _counts(root), notes=notes)


# --- text and JSON ---------------------------------------------------------------------------------


def status_to_json(result: Status) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "enabled": result.enabled,
        "backendInstalled": result.backend,
        "keySource": result.key_source,
        "keyOk": result.key_ok,
        "files": {name: {"sealed": c.sealed, "plain": c.plain} for name, c in result.files.items()},
        "profilesWithLogin": result.profiles_with_login,
    }


def _key_line(result: Status) -> str:
    if result.key_source is None:
        return _("none found (set KSWAP_PASSPHRASE or unlock the desktop keyring)")
    verdict = {True: _("opens the data"), False: _("DOES NOT open the data"), None: _("not checked")}[result.key_ok]
    return _("{source}, {verdict}", source=result.key_source, verdict=verdict)


def format_status(result: Status) -> str:
    lines = [_("Encryption at rest: on") if result.enabled else _("Encryption at rest: off"),
             _("Backend (cryptography): installed") if result.backend else _("Backend (cryptography): missing, install kiro-swap[encryption]"),
             _("Passphrase: {key_line}", key_line=_key_line(result))]
    lines += [_("{name}: {sealed} sealed, {plain} plain", name=name, sealed=c.sealed, plain=c.plain) for name, c in result.files.items()]
    lines.append(_("Run profiles whose database holds a plain login: {profiles_with_login}", profiles_with_login=result.profiles_with_login))
    lines.append(_("Never encrypted: the kiro-cli database, sequence.json (no tokens)"))
    return "\n".join(lines)


def format_change(result: Change) -> str:
    head = (_("Encryption is on: {changed} file(s) sealed, {already} already were", changed=result.changed, already=result.already)
            if result.enabled else
            _("Encryption is off: {changed} file(s) opened, {already} already were", changed=result.changed, already=result.already))
    notes = [head]
    if result.new_key:
        notes.append(_("A new passphrase was saved in the desktop keyring (service kiro-swap). Losing it loses these "
                       "logins (you can still log in again with kiro-cli); `secret-tool lookup service kiro-swap "
                       "account default` shows it"))
    if result.profiles:
        notes.append(_("{profiles} `kswap run` profile(s): the login was taken out of the profile's database (it is in "
                       "the sealed slot; the next run puts it back)", profiles=result.profiles))
    notes += result.notes
    if result.enabled:
        notes.append(_("Never encrypted: the kiro-cli database, sequence.json (no tokens)"))
    return "\n".join(notes)

