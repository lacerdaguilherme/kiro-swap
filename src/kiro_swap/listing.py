"""UC-05 list and UC-06 status: who is active, what each account's credits are.

Both only read: no exclusive lock, and nothing written by kswap to a slot, the roster or the
kiro-cli database. The one thing kswap may write is the disposable usage cache. (The `kiro-cli chat`
child that answers /usage is kiro-cli's own process: it may touch the database and its sessions.)

Only the ACTIVE account is read through kiro-cli (`/usage` always reports the live login).
Inactive accounts show the last cached reading marked `stale`, with its age, and never cause a
network call or a token refresh (DD-8). One account failing to read leaves that account
`unavailable` and the rest of the command goes on (ST-005/AC-4).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence

from . import kirocli, paths
from .exceptions import DbError, KiroCliError, StoreError, ValidationError
from .kirodb import read_account_rows
from .models import USAGE_STALE, USAGE_UNAVAILABLE, Account, Usage
from .store import Roster, Store
from .usage import UsageCache, is_fresh, parse_usage_text

SLOT_MISMATCH = "slot-mismatch"
_ERROR_MAX = 200


@dataclass(frozen=True)
class LiveLogin:
    """What the kiro-cli database holds right now and which managed account owns it."""

    logged_in: bool
    owner: Account | None
    error: str | None = None
    unverified: bool = False  # the owner is only the roster's active account: the login has no fingerprint to prove it

    @property
    def unmanaged(self) -> bool:
        return self.logged_in and self.owner is None


@dataclass(frozen=True)
class AccountView:
    account: Account
    active: bool
    usage: Usage
    slot_problem: str | None = None  # SLOT_MISMATCH when the account's slot file cannot be read as its own
    unverified: bool = False  # active only by the roster's marker (a login without a fingerprint)

    @property
    def usable_at(self) -> str | None:
        """When an exhausted account has credit again: its reset date. None while unproven (OQ-01)."""
        return self.usage.resets_on if self.usage.exhausted else None


@dataclass(frozen=True)
class ListResult:
    active_number: int | None
    unmanaged: bool
    accounts: tuple[AccountView, ...]
    db_error: str | None = None


@dataclass(frozen=True)
class StatusResult:
    logged_in: bool
    unmanaged: bool
    active: AccountView | None
    email: str | None  # from `kiro-cli whoami`: informational only
    kiro_cli_version: str | None
    running_pids: tuple[int, ...]
    db_is_symlink: bool
    total_accounts: int
    db_error: str | None = None

    @property
    def plan(self) -> str | None:
        return self.active.usage.plan if self.active else None


def _short_error(exc: BaseException) -> str:
    """One short line for a database error: first line, `~` for the home directory, capped."""
    line = (str(exc).splitlines() or [type(exc).__name__])[0]
    try:
        line = line.replace(str(Path.home()), "~")
    except (RuntimeError, KeyError):  # no home folder to hide
        pass
    return line[:_ERROR_MAX]


def read_live(store: Store, roster: Roster, db: Path | None = None) -> LiveLogin:
    """The live login and its owner: matched by fingerprint, never by the roster's own marker.

    A login with no fingerprint (no OIDC registration) falls back to the roster's active account,
    but only if that account has no fingerprint either; that owner is then `unverified` (kiro-cli
    may hold another social or external-idp login than the one the roster last recorded, [to be measured]:
    only tested with IdC). An unreadable database means no login.
    """
    try:
        rows = read_account_rows(paths.kiro_db() if db is None else db)
        logged_in = rows.token_type is not None
    except DbError as exc:
        return LiveLogin(False, None, _short_error(exc))
    if not logged_in:
        return LiveLogin(False, None)
    if rows.fingerprint is not None:
        return LiveLogin(True, store.slot_by_fingerprint(roster, rows.fingerprint))
    candidate = roster.accounts.get(roster.active) if roster.active is not None else None
    if candidate is None or candidate.fingerprint is not None:
        return LiveLogin(True, None)
    return LiveLogin(True, candidate, unverified=True)


def _read_active(acct: Account, cli: Path, env: Mapping[str, str], cache: UsageCache,
                 ttl_seconds: float, refresh: bool, now: datetime,
                 login_unchanged: Callable[[], bool]) -> Usage:
    cached = cache.get(acct.fingerprint) if acct.fingerprint else None
    if cached is not None and not refresh and is_fresh(cached, ttl_seconds, now):
        return cached
    try:
        usage = parse_usage_text(kirocli.usage_text(cli, env), now=now.isoformat(timespec="seconds"))
    except KiroCliError:
        return Usage(status=USAGE_UNAVAILABLE)
    if not login_unchanged():  # a switch landed while /usage ran: the text may be another account's
        return Usage(status=USAGE_UNAVAILABLE)
    if usage.status != USAGE_UNAVAILABLE and acct.fingerprint:
        try:
            cache.put(acct.fingerprint, usage)
        except (OSError, ValidationError):  # the cache is disposable: a reading that cannot be stored is still shown
            pass
    return usage


def _last_reading(acct: Account, cache: UsageCache) -> Usage:
    cached = cache.get(acct.fingerprint) if acct.fingerprint else None
    return Usage() if cached is None else replace(cached, status=USAGE_STALE)


def collect_usage(
    store: Store,
    roster: Roster,
    cli: Path,
    env: Mapping[str, str],
    cache: UsageCache,
    *,
    ttl_seconds: float,
    refresh: bool = False,
    now: datetime | None = None,
    db: Path | None = None,
    live: LiveLogin | None = None,
) -> dict[int, Usage]:
    """Account number -> Usage. kiro-cli is asked at most once: for the active account.

    ponytail: one account is read, so no thread pool; add one if inactive accounts ever get read.
    """
    now = now or datetime.now(timezone.utc)
    live = live or read_live(store, roster, db)
    owner = live.owner.number if live.owner else None

    def login_unchanged() -> bool:
        return read_live(store, roster, db).owner == live.owner

    return {
        number: _read_active(acct, cli, env, cache, ttl_seconds, refresh, now, login_unchanged)
        if number == owner
        else _last_reading(acct, cache)
        for number in roster.sequence
        for acct in (roster.accounts[number],)
    }


def _usable_rank(view: AccountView) -> int:
    if view.account.disabled:
        return 3
    remaining = view.usage.remaining
    if remaining is None:
        return 1
    return 0 if remaining > 0 else 2


def order_usable_first(views: Sequence[AccountView]) -> list[AccountView]:
    """Credit left first (higher priority first), then unknown, then exhausted, disabled last.

    sorted() is stable: accounts with equal keys keep the order they came in.
    """
    return sorted(views, key=lambda v: (_usable_rank(v), -v.account.priority))


def _slot_problem(store: Store, acct: Account) -> str | None:
    """SLOT_MISMATCH when the slot file is missing, unreadable or holds another login (never its content)."""
    try:
        store.read_slot(acct)
    except StoreError:
        return SLOT_MISMATCH
    return None


def _views(store: Store, roster: Roster, live: LiveLogin, usages: Mapping[int, Usage]) -> tuple[AccountView, ...]:
    owner = live.owner.number if live.owner else None
    return tuple(
        AccountView(roster.accounts[n], n == owner, usages[n], _slot_problem(store, roster.accounts[n]),
                    unverified=n == owner and live.unverified)
        for n in sorted(roster.accounts)
    )


def list_accounts(
    store: Store,
    roster: Roster,
    cli: Path,
    env: Mapping[str, str],
    cache: UsageCache,
    *,
    ttl_seconds: float,
    refresh: bool = False,
    usable_first: bool = False,
    now: datetime | None = None,
    db: Path | None = None,
) -> ListResult:
    live = read_live(store, roster, db)
    usages = collect_usage(store, roster, cli, env, cache, ttl_seconds=ttl_seconds, refresh=refresh,
                           now=now, db=db, live=live)
    views = _views(store, roster, live, usages)
    if usable_first:
        views = tuple(order_usable_first(views))
    return ListResult(
        active_number=live.owner.number if live.owner else None,
        unmanaged=live.unmanaged,
        accounts=views,
        db_error=live.error,
    )


def _whoami_email(cli: Path, env: Mapping[str, str]) -> str | None:
    try:
        return kirocli.whoami(cli, env).email
    except KiroCliError:
        return None


def status(
    store: Store,
    roster: Roster,
    cli: Path,
    env: Mapping[str, str],
    cache: UsageCache,
    *,
    ttl_seconds: float,
    refresh: bool = False,
    now: datetime | None = None,
    db: Path | None = None,
    proc_root: Path = Path("/proc"),
) -> StatusResult:
    """The live login, its managed account and credits, kiro-cli version and running processes."""
    db_path = paths.kiro_db() if db is None else db
    live = read_live(store, roster, db_path)
    usages = collect_usage(store, roster, cli, env, cache, ttl_seconds=ttl_seconds, refresh=refresh,
                           now=now, db=db_path, live=live)
    views = _views(store, roster, live, usages)
    return StatusResult(
        logged_in=live.logged_in,
        unmanaged=live.unmanaged,
        active=next((v for v in views if v.active), None),
        email=_whoami_email(cli, env) if live.logged_in else None,
        kiro_cli_version=kirocli.kiro_cli_version(cli, env),
        running_pids=tuple(kirocli.running_pids(cli, proc_root)),
        db_is_symlink=os.path.islink(db_path),
        total_accounts=len(roster.accounts),
        db_error=live.error,
    )
