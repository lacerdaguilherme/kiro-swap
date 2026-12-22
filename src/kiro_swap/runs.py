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
* for as long as a run is in progress its account holds an flock (`profiles/<id>.lock`, released by the
  kernel when the process dies), and switch, remove and auto refuse that account (`AccountBusy`);
* the 447 MB `runtime/` that the interactive kiro-cli unpacks is shared with the real data directory by a
  symlink, and the 209 MB `run/chat-cli-*` by a hard link (measured, see the README).
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import shutil
import signal
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Mapping, Sequence

from . import kirodb, listing, paths
from .exceptions import AccountBusy, KiroCliError, KswapError
from .fsutil import FILE_MODE, ensure_dir
from .kirocli import clean_env, whoami
from .locking import FileLock
from .models import Account, AccountRows
from .ownership import writeback_problem
from .store import Roster, Store
from .textsafe import printable

LOCK_SUFFIX = ".lock"
XDG_NAME = "xdg"
RUNTIME_NAME = "runtime"
RUN_NAME = "run"
BINARY_PREFIX = "chat-cli-"
_PID_BYTES = 32

Runner = Callable[[Sequence[str], Mapping[str, str]], int]


def _child_env(base: Mapping[str, str], xdg: Path | None = None) -> dict[str, str]:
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
    return printable(f"account {account.number} ({account.email})")


# --- the run lock ------------------------------------------------------------------------------------------


class RunLock:
    """Held for as long as a run of `account` is in progress. A second run, or a switch to, a removal of or an
    `auto` move to that account, finds it held and refuses (AccountBusy)."""

    def __init__(self, account: Account) -> None:
        self.account = account
        self._fd: int | None = None

    def __enter__(self) -> "RunLock":
        ensure_dir(paths.profiles_dir())
        fd = os.open(_lock_path(self.account), os.O_RDWR | os.O_CREAT, FILE_MODE)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pid = _read_pid(fd)
            os.close(fd)
            raise AccountBusy(_busy_message(self.account, pid)) from None
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        self._fd = fd
        return self

    def __exit__(self, *exc_info: object) -> None:
        if self._fd is not None:
            os.close(self._fd)  # closing the descriptor releases the flock
            self._fd = None


def _read_pid(fd: int) -> int | None:
    text = os.pread(fd, _PID_BYTES, 0).decode(errors="replace").strip()
    return int(text) if text.isdigit() else None


def _busy_message(account: Account, pid: int | None) -> str:
    who = f" (PID {pid})" if pid else ""
    return f"{_label(account)} has a `kswap run` in progress{who}; nothing was changed. Wait for it to end"


def holder(account: Account) -> tuple[bool, int | None]:
    """(whether a run of `account` is in progress, its PID when known). Never creates the lock file."""
    try:
        fd = os.open(_lock_path(account), os.O_RDONLY)
    except OSError:  # no lock file (or no profiles directory): nothing ever ran
        return False, None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True, _read_pid(fd)
        return False, None
    finally:
        os.close(fd)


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
            raise KiroCliError(f"kiro-cli did not create its database in the profile {profile_kiro}")
    return db


def _sync_login(store: Store, account: Account, db: Path, slot: AccountRows) -> None:
    """Put the slot's login in the profile, unless the profile holds a later one of the same account (a
    killed run): that one goes to the slot instead. A login of another account is kept in unclaimed first."""

    def decide(current: AccountRows) -> AccountRows | None:
        if current.token_type is None:
            return slot
        if current.fingerprint != slot.fingerprint:
            store.stash_unclaimed_report(current)
            return slot
        if writeback_problem(current, slot) is None:
            if current.auth_kv != slot.auth_kv:
                store.write_slot(account.id, current)
            return None
        return slot

    kirodb.swap_account_rows(db, decide)


def prepare_profile(store: Store, account: Account, cli: Path, base_env: Mapping[str, str]) -> dict[str, str]:
    """The environment to run kiro-cli as `account` in its own profile (created on first use)."""
    xdg = ensure_dir(profile_dir(account) / XDG_NAME)
    env = _child_env(base_env, xdg)
    profile_kiro = ensure_dir(xdg / "kiro-cli")
    db = _create_database(profile_kiro, cli, env)
    _share_runtime(profile_kiro, paths.kiro_data_dir())
    _sync_login(store, account, db, store.read_slot(account))
    return env


def write_back(store: Store, account: Account) -> list[str]:
    """After the run: the profile's login (maybe refreshed by kiro-cli) into the slot. Returns warnings."""
    db = profile_dir(account) / XDG_NAME / "kiro-cli" / "data.sqlite3"
    with FileLock(paths.lock_file()):
        rows = kirodb.read_account_rows(db)
        slot = store.read_slot(account)
        if rows.token_type is None or rows.auth_kv == slot.auth_kv:
            return []
        if rows.fingerprint != slot.fingerprint:
            stash = store.stash_unclaimed_report(rows)
            return [f"the login in the profile is no longer {_label(account)}'s; it was kept in unclaimed ({stash.id})"]
        problem = writeback_problem(rows, slot)
        if problem is not None:
            return [f"the login was not saved to account {account.number}: {problem}"]
        store.write_slot(account.id, rows)
    return []


def remove_profile(account: Account) -> None:
    """Delete the account's profile and lock file (a symlink inside is unlinked, never followed)."""
    profile = profile_dir(account)
    if not profile.is_symlink():
        shutil.rmtree(profile, ignore_errors=True)
    _lock_path(account).unlink(missing_ok=True)


# --- running -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RunResult:
    exit_code: int
    mode: str  # "profile" (isolated login) or "live" (the live login)
    warnings: tuple[str, ...] = ()


@contextlib.contextmanager
def _forward_signals(child: subprocess.Popen) -> Iterator[None]:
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


def _exit_code(returncode: int) -> int:
    return 128 - returncode if returncode < 0 else returncode


def inherit_terminal(argv: Sequence[str], env: Mapping[str, str]) -> int:
    """Run in the user's own directory attached to the terminal; wait through Ctrl-C (the child gets it too)."""
    try:
        child = subprocess.Popen(list(argv), env=dict(env))
    except OSError as exc:
        raise KiroCliError(f"cannot run kiro-cli: {exc.strerror or exc}") from None
    with _forward_signals(child):
        while True:
            try:
                return _exit_code(child.wait())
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
    run = runner or inherit_terminal
    with contextlib.ExitStack() as held:
        with FileLock(paths.lock_file()):
            roster = store.load()
            current = roster.accounts.get(account.number)
            if current is None or current.id != account.id:
                raise KswapError("the accounts changed while starting; nothing was run, run the command again")
            held.enter_context(RunLock(current))
            live = _is_live(store, roster, current)
            env = _child_env(base_env) if live else prepare_profile(store, current, cli, base_env)
        warnings: list[str] = []
        try:
            code = run([str(cli), *args], env)
        finally:
            if not live:
                warnings.extend(write_back(store, current))
    return RunResult(code, "live" if live else "profile", tuple(warnings))
