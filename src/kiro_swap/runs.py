"""`kswap run`: kiro-cli as one account in this process only (UC-15, FR-14).

The child gets `XDG_DATA_HOME` pointing at a per-account profile under kswap's root
(`profiles/<account id>/xdg`, 0700), so it reads and refreshes that account's login and the global
login is never touched. EXPERIMENTAL, see the README:

* the profile's database is created by kiro-cli itself (`whoami`), then the account rows of the slot
  are put in; the profile keeps a copy of the login between runs (0700 directory, 0600 files);
* the refresh token may rotate, so when the child ends the (possibly refreshed) login is written back
  to the slot, unless the slot already holds a later one; a profile left by a killed run is read first,
  so that token is not lost either;
* the account that holds the LIVE login is run on the live login, never on an isolated copy: two
  logins sharing one refresh token would race each other;
* for as long as a run is in progress its account holds an flock (`profiles/<id>.lock`). The child inherits
  the descriptor, so the lock lasts as long as kiro-cli does, even if kswap is killed; the kernel releases
  it when the last holder dies. Switch to, switch away from, remove, purge and auto refuse that account
  (`AccountBusy`);
* the 447 MB `runtime/` that the interactive kiro-cli unpacks is shared with the real data directory by a
  symlink, and the 209 MB `run/chat-cli-*` by a hard link (measured, see the README).
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import functools
import os
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Mapping, Sequence

from . import kirodb, listing, paths
from .exceptions import AccountBusy, ConfigError, KiroCliError, KswapError, StoreError
from .fsutil import FILE_MODE, ensure_dir
from .kirocli import clean_env, whoami
from .locking import FileLock
from .models import Account, AccountRows
from .ownership import WRITEBACK_OLDER, writeback_problem
from .store import Roster, Store
from .textsafe import printable
from .i18n import _

LOCK_SUFFIX = ".lock"
XDG_NAME = "xdg"
RUNTIME_NAME = "runtime"
RUN_NAME = "run"
BINARY_PREFIX = "chat-cli-"
_PID_BYTES = 32
_LOCK_TRIES = 10  # a probe (`holder`) holds the lock for microseconds: a run waits ~0.1 s at most for it
_LOCK_WAIT = 0.01

Runner = Callable[[Sequence[str], Mapping[str, str]], int]


def child_env(base: Mapping[str, str], xdg: Path | None = None) -> dict[str, str]:
    """kswap's clean environment for kiro-cli, but with the user's own colors: this child is interactive."""
    env = clean_env(base, xdg_data_home=xdg)
    if "NO_COLOR" in base:
        env["NO_COLOR"] = base["NO_COLOR"]
    else:
        env.pop("NO_COLOR", None)
    return env


def profile_dir(account: Account) -> Path:
    return paths.profiles_dir() / account.id


def _lock_path(account: Account) -> Path:
    return paths.profiles_dir() / f"{account.id}{LOCK_SUFFIX}"


def _label(account: Account) -> str:
    return printable(_("account {number} ({email})", number=account.number, email=account.email))


# --- the run lock ------------------------------------------------------------------------------------------


class RunLock:
    """Held for as long as a run of `account` is in progress. A second run, or a switch to, a switch away from,
    a removal of or an `auto` move off that account, finds it held and refuses (AccountBusy)."""

    def __init__(self, account: Account) -> None:
        self.account = account
        self._fd: int | None = None

    @property
    def fd(self) -> int:
        """The locked descriptor, to be handed to the child (`pass_fds`) so the lock outlives kswap."""
        if self._fd is None:
            raise KswapError(_("the run lock is not held"))
        return self._fd

    def __enter__(self) -> "RunLock":
        ensure_dir(paths.profiles_dir())
        fd = _open_lock(_lock_path(self.account), os.O_RDWR | os.O_CREAT)
        if not _lock_exclusive(fd):
            pid = _read_pid(fd)
            os.close(fd)
            raise AccountBusy(_busy_message(self.account, pid))
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        self._fd = fd
        return self

    def __exit__(self, *exc_info: object) -> None:
        if self._fd is not None:
            os.close(self._fd)  # closing the descriptor releases the flock (unless a child still holds it)
            self._fd = None


def _open_lock(path: Path, flags: int) -> int:
    """Open the lock file without following a symlink (NFR-S1: nothing is written through a link)."""
    try:
        return os.open(path, flags | os.O_NOFOLLOW, FILE_MODE)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise StoreError(_("refusing to use {path}: it is a symlink; remove it", path=path)) from None
        raise


def _lock_exclusive(fd: int) -> bool:
    """Take the exclusive lock, trying again for a moment: a probe in another kswap may hold it briefly."""
    for attempt in range(_LOCK_TRIES):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if attempt < _LOCK_TRIES - 1:
                time.sleep(_LOCK_WAIT)
    return False


def _read_pid(fd: int) -> int | None:
    text = os.pread(fd, _PID_BYTES, 0).decode(errors="replace").strip()
    return int(text) if text.isdigit() else None


def _busy_message(account: Account, pid: int | None) -> str:
    who = _(" (PID {pid})", pid=pid) if pid else ""
    return _("{label} has a `kswap run` in progress{who}; nothing was changed. Wait for it to end", label=_label(account), who=who)


def _probe(lock: Path) -> tuple[bool, int | None]:
    """(whether a run holds `lock`, its PID when known). The probe takes a SHARED lock: two probes do not
    see each other, only a run (exclusive) is seen."""
    try:
        fd = _open_lock(lock, os.O_RDONLY)
    except (OSError, StoreError):  # no lock file (nothing ever ran), or a symlink (no run can hold it)
        return False, None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True, _read_pid(fd)
        return False, None
    finally:
        os.close(fd)


def holder(account: Account) -> tuple[bool, int | None]:
    """(whether a run of `account` is in progress, its PID when known). Never creates the lock file."""
    return _probe(_lock_path(account))


def runs_in_progress() -> list[int | None]:
    """The PID (None when unknown) of every run in progress, whichever account: found by its lock file, so
    it works even when the roster cannot be read."""
    locks = sorted(paths.profiles_dir().glob(f"*{LOCK_SUFFIX}"))
    return [pid for busy, pid in map(_probe, locks) if busy]


def ensure_free(account: Account) -> None:
    busy, pid = holder(account)
    if busy:
        raise AccountBusy(_busy_message(account, pid))


def busy_accounts(roster: Roster) -> set[int]:
    return {number for number, account in roster.accounts.items() if holder(account)[0]}


# --- the profile -------------------------------------------------------------------------------------------


def _share_runtime(profile_kiro: Path, real_kiro: Path) -> None:
    """Point the profile's `runtime/` at the real one (a symlink) and hard-link its `run/chat-cli-*`.

    Both are measured, see the README: the symlink is kept by kiro-cli and nothing is written through it;
    a symlinked chat-cli is replaced by a 209 MB copy, a hard link is kept. Without a real directory, or when
    the link cannot be made (another filesystem), kiro-cli unpacks its own copy: slower and bigger, not wrong.
    """
    real_runtime = real_kiro / RUNTIME_NAME
    link = profile_kiro / RUNTIME_NAME
    if real_runtime.is_dir() and not real_runtime.is_symlink():
        if link.is_symlink() and not link.exists():  # the real one moved: relink
            link.unlink()
        if not os.path.lexists(link):
            with contextlib.suppress(OSError):
                os.symlink(real_runtime, link)
    real_run = real_kiro / RUN_NAME
    if not real_run.is_dir():
        return
    for binary in sorted(real_run.glob(f"{BINARY_PREFIX}*")):
        target = ensure_dir(profile_kiro / RUN_NAME) / binary.name
        if binary.is_file() and not binary.is_symlink() and not os.path.lexists(target):
            with contextlib.suppress(OSError):
                os.link(binary, target)


def _create_database(profile_kiro: Path, cli: Path, env: Mapping[str, str]) -> Path:
    """The profile's SQLite, created (migrations and all) by kiro-cli itself: `whoami` opens it."""
    db = profile_kiro / "data.sqlite3"
    if not db.is_file():
        try:
            whoami(cli, env)
        except KiroCliError:
            pass  # judged by the file below
        if not db.is_file():
            raise KiroCliError(_("kiro-cli did not create its database in the profile {profile_kiro}", profile_kiro=profile_kiro))
    return db


def _sync_login(store: Store, account: Account, db: Path, slot: AccountRows) -> list[str]:
    """Put the slot's login in the profile, unless the profile holds a later one of the same account (a
    killed run): that one goes to the slot instead. A login the profile has and the slot cannot take (another
    account's, or one the slot refuses) is kept in unclaimed first. Returns warnings."""
    warnings: list[str] = []

    def keep(current: AccountRows, why: str) -> None:
        stash = store.stash_unclaimed_report(current)
        warnings.append(_("the login in the profile of {label} {why}; it was kept in unclaimed ({id})", label=_label(account), why=why, id=stash.id))

    def decide(current: AccountRows) -> AccountRows | None:
        if current.token_type is None:
            return slot
        if current.fingerprint != slot.fingerprint:
            keep(current, _("was another account's"))
            return slot
        problem = writeback_problem(current, slot)
        if problem is None:
            if current.auth_kv != slot.auth_kv:
                store.write_slot(account.id, current)
            return None
        if problem != _(WRITEBACK_OLDER) and current.auth_kv != slot.auth_kv:
            keep(current, _("could not be saved to the slot ({problem})", problem=problem))
        return slot

    kirodb.swap_account_rows(db, decide)
    return warnings


def prepare_profile(
    store: Store, account: Account, cli: Path, base_env: Mapping[str, str]
) -> tuple[dict[str, str], list[str]]:
    """The environment to run kiro-cli as `account` in its own profile (created on first use), and warnings.

    An account whose slot holds no login is refused, as `switch` does, before anything is created."""
    slot = store.read_slot(account)
    if slot.token_type is None:
        raise ConfigError(_("account {number} has no stored login", number=account.number))
    xdg = ensure_dir(profile_dir(account) / XDG_NAME)
    env = child_env(base_env, xdg)
    profile_kiro = ensure_dir(xdg / "kiro-cli")
    db = _create_database(profile_kiro, cli, env)
    _share_runtime(profile_kiro, paths.kiro_data_dir())
    return env, _sync_login(store, account, db, slot)


def _profile_db(account: Account) -> Path:
    return profile_dir(account) / XDG_NAME / "kiro-cli" / "data.sqlite3"


def newer_profile_login(account: Account, slot: AccountRows) -> AccountRows | None:
    """The login in the account's profile when it is the same account's and the slot may take it (it expires
    no earlier): what a killed run left behind. None when there is no such login, when a run is in progress
    (the profile is then in use and the slot is what it is), or when the profile cannot be read. Read-only.

    A login with no registration (social, external idp) cannot be told from another account's: never taken."""
    db = _profile_db(account)
    if slot.fingerprint is None or not db.is_file() or holder(account)[0]:
        return None
    try:
        rows = kirodb.read_account_rows(db)
    except KswapError:
        return None
    if rows.token_type is None or rows.fingerprint != slot.fingerprint or rows.auth_kv == slot.auth_kv:
        return None
    return rows if writeback_problem(rows, slot) is None else None


def reconcile(store: Store, account: Account) -> list[str]:
    """Before anything reads the account's slot (switch, auto): the newer login a killed run left in its
    profile goes to the slot. The caller holds kswap's file lock. Returns warnings."""
    rows = newer_profile_login(account, store.read_slot(account))
    if rows is None:
        return []
    store.write_slot(account.id, rows)
    return [_("{label}: the slot was updated from the login a `kswap run` left in its profile", label=_label(account))]


def freshest_login(account: Account, slot: AccountRows) -> AccountRows:
    """`slot`, or the newer login of the account's profile (see `newer_profile_login`); writes nothing."""
    return newer_profile_login(account, slot) or slot


def write_back(store: Store, account: Account) -> list[str]:
    """After the run: the profile's login (maybe refreshed by kiro-cli) into the slot. Returns warnings."""
    with FileLock(paths.lock_file()):
        rows = kirodb.read_account_rows(_profile_db(account))
        slot = store.read_slot(account)
        if rows.token_type is None or rows.auth_kv == slot.auth_kv:
            return []
        if rows.fingerprint != slot.fingerprint:
            stash = store.stash_unclaimed_report(rows)
            return [_("the login in the profile is no longer {label}'s; it was kept in unclaimed ({id})", label=_label(account), id=stash.id)]
        problem = writeback_problem(rows, slot)
        if problem is None:
            store.write_slot(account.id, rows)
            return []
        if problem == _(WRITEBACK_OLDER):  # the slot moved on during the run: nothing worth keeping
            return [_("the login was not saved to account {number}: {problem}", number=account.number, problem=problem)]
        stash = store.stash_unclaimed_report(rows)
        return [_("the login was not saved to account {number}: {problem}; it was kept in unclaimed ({id})",
                  number=account.number, problem=problem, id=stash.id)]


def profile_has_login(account: Account) -> bool:
    """Whether the account's run profile holds login rows in its database. Read-only; False when unreadable."""
    db = _profile_db(account)
    try:
        return db.is_file() and bool(kirodb.read_account_rows(db).auth_kv)
    except KswapError:
        return False


def scrub_profile(store: Store, account: Account) -> list[str]:
    """With encryption at rest on, take the login out of the account's run profile once it is safe in the slot
    (call it after `write_back`, with the run lock held). kiro-cli opens the profile's database as plain SQLite,
    so the only way to keep a login out of it at rest is to remove it; the next run puts the slot's login back.
    Returns warnings; encryption off means nothing is touched."""
    if store.cipher() is None:
        return []
    try:
        kirodb.swap_account_rows(_profile_db(account), lambda rows: AccountRows() if rows.auth_kv else None, scrub=True)
    except KswapError as exc:
        return [_("the login stays in plain text in the profile of {label}: {exc}", label=_label(account), exc=exc)]
    return []


def remove_profile(account: Account) -> None:
    """Delete the account's profile and lock file (a symlink inside is unlinked, never followed).

    The profile holds a copy of the login: a failure to delete it is raised (StoreError), not hidden."""
    profile = profile_dir(account)
    failures: list[str] = []

    def note(func: Callable, path: str, exc: BaseException) -> None:
        if not isinstance(exc, FileNotFoundError):  # already gone is what we want
            failures.append(printable(getattr(exc, "strerror", None) or type(exc).__name__))

    def note_old(func: Callable, path: str, exc_info: tuple) -> None:  # Python < 3.12 passes (type, value, traceback)
        note(func, path, exc_info[1])

    if not profile.is_symlink():
        try:
            shutil.rmtree(profile, onexc=note)
        except TypeError:  # `onexc` is new in Python 3.12; 3.10 and 3.11 only know `onerror`
            shutil.rmtree(profile, onerror=note_old)
    _lock_path(account).unlink(missing_ok=True)
    if failures:
        raise StoreError(_("could not delete the profile of {label} ({failures}); delete {profile} by hand",
                           label=_label(account), failures=failures[0], profile=profile))


# --- running -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RunResult:
    exit_code: int
    mode: str  # "profile" (isolated login) or "live" (the live login)
    warnings: tuple[str, ...] = ()


@contextlib.contextmanager
def forward_signals(child: subprocess.Popen) -> Iterator[None]:
    """SIGTERM and SIGHUP sent to kswap go to the child (Ctrl-C already reaches it as the foreground group)."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    sigs = (signal.SIGTERM, signal.SIGHUP)
    previous = {sig: signal.signal(sig, lambda signum, frame: child.send_signal(signum)) for sig in sigs}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler if handler is not None else signal.SIG_DFL)


def exit_code(returncode: int) -> int:
    return 128 - returncode if returncode < 0 else returncode


def inherit_terminal(argv: Sequence[str], env: Mapping[str, str], *, pass_fds: Sequence[int] = ()) -> int:
    """Run in the user's own directory attached to the terminal; wait through Ctrl-C (the child gets it too).

    `pass_fds` stay open in the child: the run lock's descriptor, so a killed kswap does not free the account."""
    try:
        child = subprocess.Popen(list(argv), env=dict(env), pass_fds=tuple(pass_fds))
    except OSError as exc:
        raise KiroCliError(_("cannot run kiro-cli: {strerror}", strerror=exc.strerror or exc)) from None
    with forward_signals(child):
        while True:
            try:
                return exit_code(child.wait())
            except KeyboardInterrupt:
                continue


def _is_live(store: Store, roster: Roster, account: Account) -> bool:
    owner = listing.read_live(store, roster).owner
    return owner is not None and owner.number == account.number


def run_account(
    store: Store, account: Account, args: Sequence[str], *, cli: Path, base_env: Mapping[str, str],
    runner: Runner | None = None,
) -> RunResult:
    """Run `kiro-cli ARGS` as `account`; the child's exit code is the result.

    Under kswap's file lock (so a switch cannot slip in between) the run lock is taken and it is decided
    whether the account is the live login. The run lock is held until the write-back is done.
    """
    with contextlib.ExitStack() as held:
        with FileLock(paths.lock_file()):
            roster = store.load()
            current = roster.accounts.get(account.number)
            if current is None or current.id != account.id:
                raise KswapError(_("the accounts changed while starting; nothing was run, run the command again"))
            lock = held.enter_context(RunLock(current))
            run = runner or functools.partial(inherit_terminal, pass_fds=(lock.fd,))
            live = _is_live(store, roster, current)
            env, warnings = (child_env(base_env), []) if live else prepare_profile(store, current, cli, base_env)
        try:
            code = run([str(cli), *args], env)
        finally:
            if not live:
                warnings.extend(write_back(store, current))
                warnings.extend(scrub_profile(store, current))
    return RunResult(code, "live" if live else "profile", tuple(warnings))
