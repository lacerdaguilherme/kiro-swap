"""`kswap auto`: leave the active account when its credit is nearly gone (UC-14, FR-13).

One tick reads the credit of the ACTIVE account from kiro-cli (/usage, never the cache), compares the
percent used with the account's limit, and when it is at or over it (or the account is exhausted)
switches to the account `best` / `next-available` picks. The limit is, in this order: the
`--threshold` flag, the account's own `threshold`, the `autoswitch.threshold` setting. A candidate
that is itself at or over its limit does not qualify. After a switch no other one happens for
`--cooldown` seconds (the time of the last one is kept in the disposable cache directory, so
`--once` runs honor it too).

A tick never raises for an expected failure: it returns an Outcome whose `exit_code` is what
`auto --once` exits with: 0 switched (or, with --dry-run, would switch), 1 error, 2 nothing to do,
3 blocked (cooldown, no candidate, a candidate or the active account being used by `kswap run`). A live login that is
missing or owned by no managed account is an error (1). The cooldown does not hold back an exhausted account.
`run_loop` repeats ticks every `--interval` seconds until SIGINT/SIGTERM (then it returns 0) and survives a failing
tick; the settings (threshold, ttl, strategy) are read once, when the loop starts.
"""

from __future__ import annotations

import contextlib
import signal
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from . import listing, paths, runs, settings, strategy, switcher
from .exceptions import AccountBusy, KswapError, ValidationError
from .fsutil import atomic_write_json, read_json
from .models import Account, Usage, normalize_threshold
from .store import Roster, Store
from .textsafe import printable
from .usage import UsageCache, parse_timestamp, used_percent
from .i18n import _

SCHEMA_VERSION = 1
STRATEGIES = ("best", "next-available")
DEFAULT_STRATEGY = "best"
DEFAULT_INTERVAL = 60.0
DEFAULT_COOLDOWN = 300.0
MIN_INTERVAL = 1.0

ACTION_SWITCHED = "switched"
ACTION_WOULD_SWITCH = "would-switch"
ACTION_NONE = "none"
ACTION_BLOCKED = "blocked"
ACTION_ERROR = "error"
ACTION_STOPPED = "stopped"
EXIT_CODES = {ACTION_SWITCHED: 0, ACTION_WOULD_SWITCH: 0, ACTION_STOPPED: 0, ACTION_ERROR: 1, ACTION_NONE: 2, ACTION_BLOCKED: 3}

REASON_BELOW = "below-threshold"
REASON_OVER = "over-threshold"
REASON_EXHAUSTED = "exhausted"
REASON_COOLDOWN = "cooldown"
REASON_NO_LOGIN = "no-live-login"
REASON_UNMANAGED = "unmanaged-account"
REASON_NO_USAGE = "usage-unavailable"
REASON_NO_ACCOUNTS = "no-accounts"
REASON_FAILED = "failed"
REASON_BUSY = "account-busy"
REASON_INTERRUPTED = "interrupted"
STATE_FILE = "autoswitch.json"


@dataclass(frozen=True)
class Options:
    """What the command line asked for; `threshold` None means "per account, then the setting"."""

    threshold: float | None = None
    cooldown: float = DEFAULT_COOLDOWN
    strategy: str = DEFAULT_STRATEGY
    dry_run: bool = False
    interval: float = DEFAULT_INTERVAL


@dataclass(frozen=True)
class Context:
    """Everything a tick needs from outside; `clock` is replaceable in tests."""

    store: Store
    cli: Path
    env: Mapping[str, str]
    cache: UsageCache
    ttl: float
    default_threshold: float
    backups_keep: int = 5
    backups_mode: str = "full"
    backups_max_age_days: int = 0
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
    state_path: Path | None = None


@dataclass(frozen=True)
class Outcome:
    """What one tick did or why it did nothing. `to_dict()` is one line of `auto --json`."""

    action: str
    reason: str
    message: str
    at: str
    strategy: str = DEFAULT_STRATEGY
    dry_run: bool = False
    from_: Account | None = None
    to: Account | None = None
    used_percent: float | None = None
    threshold: float | None = None
    warnings: tuple[str, ...] = ()

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.action]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "at": self.at,
            "action": self.action,
            "exitCode": self.exit_code,
            "reason": self.reason,
            "message": self.message,
            "dryRun": self.dry_run,
            "strategy": self.strategy,
            "from": _ref(self.from_),
            "to": _ref(self.to),
            "usedPercent": self.used_percent,
            "threshold": self.threshold,
            "warnings": list(self.warnings),
        }


def _ref(account: Account | None) -> dict[str, Any] | None:
    return None if account is None else {"number": account.number, "email": account.email}


def _capital(text: str) -> str:
    """`text` with a capital first letter and nothing else changed (`str.capitalize` lowercases the e-mail too)."""
    return text[:1].upper() + text[1:]


def _label(account: Account) -> str:
    return printable(_("account {number} ({email})", number=account.number, email=account.email))


def options_from(
    *, threshold: str | None, cooldown: str | None, interval: str | None, strategy_name: str | None,
    dry_run: bool, default_strategy: str,
) -> Options:
    """Validated options from the raw flag text (ValidationError for a bad value; nothing has run yet)."""
    chosen = strategy_name or (default_strategy if default_strategy in STRATEGIES else DEFAULT_STRATEGY)
    return Options(
        threshold=None if threshold is None else normalize_threshold(threshold),
        cooldown=DEFAULT_COOLDOWN if cooldown is None else _seconds("--cooldown", cooldown, 0.0),
        strategy=chosen,
        dry_run=dry_run,
        interval=DEFAULT_INTERVAL if interval is None else _seconds("--interval", interval, MIN_INTERVAL),
    )


def _seconds(flag: str, text: str, low: float) -> float:
    try:
        value = float(text)
    except ValueError:
        raise ValidationError(_("{flag} must be a number of seconds", flag=flag)) from None
    if not low <= value <= 31536000:  # also drops nan; a year is far past any sensible wait
        raise ValidationError(_("{flag} must be between {low:g} and 31536000 seconds", flag=flag, low=low))
    return value


def resolve_threshold(account: Account, flag: float | None, default: float) -> float:
    """Percent of credit used that makes `auto` leave `account`: flag > the account's own > the setting."""
    if flag is not None:
        return flag
    return account.threshold if account.threshold is not None else default


def default_threshold() -> float:
    return float(settings.get(None, "autoswitch.threshold").value)


# --- the cooldown ------------------------------------------------------------------------------------------


def _state_path(ctx: Context) -> Path:
    return ctx.state_path or paths.cache_dir() / STATE_FILE


def _last_switch(ctx: Context) -> datetime | None:
    """When `auto` last switched; an unreadable or absent file means never (it is only a cooldown)."""
    try:
        raw = read_json(_state_path(ctx))
    except (OSError, KswapError):
        return None
    return parse_timestamp(raw.get("lastSwitchAt")) if isinstance(raw, dict) else None


def record_switch(state_path: Path | None, now: datetime, source: Account, target: Account) -> None:
    """Keep the time of a switch for the cooldown (`auto` and `exec` both write it, `auto` reads it)."""
    try:
        atomic_write_json(state_path or paths.cache_dir() / STATE_FILE, {
            "schemaVersion": SCHEMA_VERSION, "lastSwitchAt": now.isoformat(timespec="seconds"),
            "from": source.number, "to": target.number,
        })
    except (OSError, KswapError):  # the switch happened; losing the cooldown record is not an error
        pass


def _cooldown_left(ctx: Context, opts: Options, now: datetime) -> float:
    last = _last_switch(ctx)
    if last is None or opts.cooldown <= 0:
        return 0.0
    return max(opts.cooldown - (now - last).total_seconds(), 0.0) if now >= last else 0.0


# --- one tick ----------------------------------------------------------------------------------------------


def _outcome(ctx: Context, opts: Options, action: str, reason: str, message: str, **fields: Any) -> Outcome:
    return Outcome(action, reason, message, ctx.clock().isoformat(timespec="seconds"), opts.strategy, opts.dry_run, **fields)


def _active_account(ctx: Context, opts: Options, roster: Roster) -> Account | Outcome:
    """The managed account that owns the live login, or the Outcome that says why there is none."""
    if not roster.accounts:
        return _outcome(ctx, opts, ACTION_ERROR, REASON_NO_ACCOUNTS, _("No accounts are managed yet; run `kswap add` first"))
    live = listing.read_live(ctx.store, roster)
    if not live.logged_in:
        return _outcome(ctx, opts, ACTION_ERROR, REASON_NO_LOGIN, live.error or _("kiro-cli has no live login"))
    if live.owner is None:
        return _outcome(ctx, opts, ACTION_ERROR, REASON_UNMANAGED,
                        _("The live login does not belong to any managed account; run `kswap add` to keep it"))
    return live.owner


def _over_own_limit(account: Account, usage: Usage | None, opts: Options, ctx: Context, now: datetime) -> bool:
    """A known reading at or over the account's limit (a reset that already passed counts as zero)."""
    percent = None if usage is None else used_percent(usage, now)
    return percent is not None and percent >= resolve_threshold(account, opts.threshold, ctx.default_threshold)


def _excluded(ctx: Context, opts: Options, roster: Roster, active: Account, usages: Mapping[int, Usage], now: datetime) -> set[int]:
    over = {n for n, a in roster.accounts.items() if _over_own_limit(a, usages.get(n), opts, ctx, now)}
    return {active.number} | runs.busy_accounts(roster) | over  # a `kswap run` holds the busy ones


def _choose(ctx: Context, opts: Options, roster: Roster, active: Account, usages: Mapping[int, Usage], now: datetime) -> strategy.Choice:
    accounts = [roster.accounts[n] for n in roster.sequence]
    pick = strategy.best if opts.strategy == "best" else strategy.next_available
    return pick(accounts, active.number, usages, has_credential=lambda a: switcher.has_login(ctx.store, a),
                now=now, ttl_seconds=ctx.ttl, exclude=_excluded(ctx, opts, roster, active, usages, now))


def _tick(ctx: Context, opts: Options) -> Outcome:
    now = ctx.clock()
    roster = ctx.store.load()
    active = _active_account(ctx, opts, roster)
    if isinstance(active, Outcome):
        return active
    usages = listing.collect_usage(ctx.store, roster, ctx.cli, ctx.env, ctx.cache, ttl_seconds=ctx.ttl,
                                   refresh=True, now=now, live=listing.LiveLogin(True, active))
    percent = used_percent(usages[active.number], now)
    if percent is None:
        return _outcome(ctx, opts, ACTION_ERROR, REASON_NO_USAGE,
                        _("Could not read the credit of {label}; nothing was changed", label=_label(active)), from_=active)
    limit = resolve_threshold(active, opts.threshold, ctx.default_threshold)
    fields = {"from_": active, "used_percent": percent, "threshold": limit}
    exhausted = usages[active.number].exhausted is True
    if not exhausted and percent < limit:
        return _outcome(ctx, opts, ACTION_NONE, REASON_BELOW,
                        _("{label}: {percent:g}% used, limit {limit:g}%; nothing to do", label=_capital(_label(active)), percent=percent, limit=limit), **fields)
    return _leave(ctx, opts, roster, active, usages, now, exhausted, fields)


def _leave(ctx: Context, opts: Options, roster: Roster, active: Account, usages: Mapping[int, Usage],
           now: datetime, exhausted: bool, fields: dict[str, Any]) -> Outcome:
    reason = REASON_EXHAUSTED if exhausted else REASON_OVER
    wait = 0.0 if exhausted else _cooldown_left(ctx, opts, now)  # kiro-cli refuses an exhausted account: no waiting
    if wait > 0:
        return _outcome(ctx, opts, ACTION_BLOCKED, REASON_COOLDOWN,
                        _("{label} is over its limit but the last switch was less than {cooldown:g}s ago; {wait:.0f}s to go", label=_capital(_label(active)), cooldown=opts.cooldown, wait=wait), **fields)
    busy, pid = runs.holder(active)
    if busy:  # a `kswap run` on the live login (live mode) would find it replaced under it
        who = _(" (PID {pid})", pid=pid) if pid else ""
        return _outcome(ctx, opts, ACTION_BLOCKED, REASON_BUSY,
                        _("{label} is over its limit but has a `kswap run` in progress{who}; nothing was changed",
                          label=_capital(_label(active)), who=who), **fields)
    choice = _choose(ctx, opts, roster, active, usages, now)
    if choice.account is None:
        return _outcome(ctx, opts, ACTION_BLOCKED, choice.reason,
                        _("{label} is over its limit but there is no account to go to ({reason})",
                          label=_capital(_label(active)), reason=choice.reason), **fields)
    if opts.dry_run:
        return _outcome(ctx, opts, ACTION_WOULD_SWITCH, reason,
                        _("Would switch from {old} to {new} ({used:g}% used, limit {limit:g}%) [dry run]",
                          old=_label(active), new=_label(choice.account), used=fields['used_percent'], limit=fields['threshold']), to=choice.account, **fields)
    return _switch(ctx, opts, active, choice.account, reason, fields)


def _switch(ctx: Context, opts: Options, active: Account, target: Account, reason: str, fields: dict[str, Any]) -> Outcome:
    result = switcher.switch_to(ctx.store, target=str(target.number), ttl=ctx.ttl, backups_keep=ctx.backups_keep,
                                backups_mode=ctx.backups_mode, backups_max_age_days=ctx.backups_max_age_days, cli=ctx.cli, env=ctx.env, now=ctx.clock())
    if not result.switched:
        action = ACTION_NONE if result.reason == switcher.REASON_ALREADY_ACTIVE else ACTION_BLOCKED
        return _outcome(ctx, opts, action, result.reason, result.message, warnings=result.warnings, **fields)
    record_switch(ctx.state_path, ctx.clock(), active, target)
    return _outcome(ctx, opts, ACTION_SWITCHED, reason,
                    _("Switched from {old} to {new} ({used:g}% used, limit {limit:g}%)",
                      old=_label(active), new=_label(target), used=fields['used_percent'], limit=fields['threshold']),
                    to=target, warnings=result.warnings, **fields)


def run_tick(ctx: Context, opts: Options) -> Outcome:
    """One check, and the switch when it is due. An expected failure (kiro-cli, database, lock, disk) is an
    Outcome with action `error`, never an exception: the loop must outlive it."""
    try:
        return _tick(ctx, opts)
    except AccountBusy as exc:  # a run began between the choice and the switch
        return _outcome(ctx, opts, ACTION_BLOCKED, REASON_BUSY, printable(str(exc)))
    except (KswapError, OSError) as exc:
        return _outcome(ctx, opts, ACTION_ERROR, REASON_FAILED, printable(str(exc) or type(exc).__name__))


# --- the loop ----------------------------------------------------------------------------------------------


@contextlib.contextmanager
def _stop_on_signals(stop: threading.Event) -> Iterator[None]:
    """SIGINT and SIGTERM set `stop` (the loop ends after the tick in progress); handlers are put back."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = {sig: signal.signal(sig, lambda signum, frame: stop.set()) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler if handler is not None else signal.SIG_DFL)


def run_loop(ctx: Context, opts: Options, emit: Callable[[Outcome], None], *, stop: threading.Event | None = None) -> int:
    """Tick every `opts.interval` seconds until `stop` is set (SIGINT/SIGTERM set it); returns 0.

    A tick that fails is reported through `emit` and the loop goes on. The interrupted wait is cut short:
    a signal ends the process within a moment, never after a full interval.
    """
    stop = stop or threading.Event()
    with _stop_on_signals(stop):
        while not stop.is_set():
            emit(run_tick(ctx, opts))
            stop.wait(opts.interval)
    emit(_outcome(ctx, opts, ACTION_STOPPED, REASON_INTERRUPTED, "Stopped"))
    return 0
