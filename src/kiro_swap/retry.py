"""`kswap exec -- ARGS`: run kiro-cli on the live login and, when it fails for lack of credit, run it again
as another account (UC-16).

kiro-cli on an exhausted account exits with code 1 and says `UsageLimitReachedError` on stderr. Then:
the account that was live is marked exhausted (in memory, for this command: the refusal is the proof), the
login is switched with the `best` strategy (`switch_to`: it skips an account a `kswap run` holds, writes the
live login back to its slot, and keeps the backup and unclaimed rules), and the same ARGS run again, as they
came: `--resume` is never added. Each account is tried at most once, so the loop ends; when no account is left
the last exit code and stderr are the result.

stdin and stdout are the user's own; stderr is passed through as it arrives and only its tail is kept to look
for the marker. That makes this command for non-interactive use (`chat --no-interactive ...`): an interactive
session should use `kswap run` or a plain kiro-cli.

The `auto` cooldown does not hold a retry back (kiro-cli itself refused the account, the same case in which
`auto` does not wait), but the switch is recorded, so a later `auto` honors its cooldown from here.
"""

from __future__ import annotations

import subprocess
import sys
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence

from . import autoswitch, kirocli, listing, runs, switcher
from .exceptions import ConfigError, KiroCliError, KswapError
from .kirocli import strip_ansi
from .models import SEMANTICS_USED, USAGE_OK, Account, Usage
from .store import Store
from .textsafe import printable
from .usage import UsageCache
from .i18n import _

LIMIT_MARK = "UsageLimitReachedError"
TAIL_BYTES = 64 * 1024
STRATEGIES = ("best", "next-available")
DEFAULT_STRATEGY = "best"

ChildRunner = Callable[[Sequence[str], Mapping[str, str]], "tuple[int, str]"]
Notify = Callable[[str], None]


def hit_limit(code: int, stderr_tail: str) -> bool:
    """kiro-cli refused for lack of credit: exit 1 with the error's name on stderr."""
    return code == 1 and LIMIT_MARK in strip_ansi(stderr_tail)


def run_child(argv: Sequence[str], env: Mapping[str, str]) -> tuple[int, str]:
    """Run `argv` with the user's stdin and stdout; stderr goes to ours as it arrives. Returns (exit code, the tail of stderr)."""
    try:
        child = subprocess.Popen(list(argv), env=dict(env), stderr=subprocess.PIPE)
    except OSError as exc:
        raise KiroCliError(_("cannot run kiro-cli: {strerror}", strerror=exc.strerror or exc)) from None
    tail = bytearray()
    pump = threading.Thread(target=_pump, args=(child, tail), daemon=True)
    pump.start()
    with runs.forward_signals(child):
        while True:
            try:
                code = runs.exit_code(child.wait())
                break
            except KeyboardInterrupt:  # Ctrl-C reached the child as well: wait for it
                continue
    pump.join()
    return code, tail.decode(errors="replace")


def _pump(child: subprocess.Popen, tail: bytearray) -> None:
    out = getattr(sys.stderr, "buffer", None)
    for chunk in iter(lambda: child.stderr.read1(4096), b""):
        if out is not None:
            out.write(chunk)
            out.flush()
        tail += chunk
        del tail[:-TAIL_BYTES]


@dataclass(frozen=True)
class ExecContext:
    store: Store
    cli: Path
    base_env: Mapping[str, str]
    cache: UsageCache
    ttl: float
    backups: Mapping[str, object] = field(default_factory=dict)  # settings.backup_options()
    strategy: str = DEFAULT_STRATEGY
    child: ChildRunner = run_child
    notify: Notify = lambda message: print(f"kswap: {message}", file=sys.stderr)


def _label(account: Account) -> str:
    return printable(_("account {number} ({email})", number=account.number, email=account.email))


def _exhausted_reading(now: datetime) -> Usage:
    """What kiro-cli's refusal proves: nothing is left. Only ever held in memory."""
    return Usage(status=USAGE_OK, used=1.0, limit=1.0, percent=100.0, semantics=SEMANTICS_USED,
                 fetched_at=now.isoformat(timespec="seconds"))


def _live_owner(ctx: ExecContext) -> Account | None:
    roster = ctx.store.load()
    return listing.read_live(ctx.store, roster).owner if roster.accounts else None


def _usages_after_refusal(ctx: ExecContext, failed: dict[int, Account], now: datetime) -> dict[int, Usage]:
    """The readings `best` goes by: the cached ones (the live account's refreshed, when kiro-cli answers), with
    every account that refused in this command marked exhausted."""
    usages = listing.collect_usage(ctx.store, ctx.store.load(), ctx.cli, kirocli.clean_env(ctx.base_env), ctx.cache,
                                   ttl_seconds=ctx.ttl, refresh=True, now=now)  # a reading kiro-cli cannot give stays `unavailable`
    return {**usages, **{number: _exhausted_reading(now) for number in failed}}


def _switch_away(ctx: ExecContext, failed: dict[int, Account]) -> switcher.SwitchResult:
    now = datetime.now(timezone.utc)
    usages = _usages_after_refusal(ctx, failed, now)
    return switcher.switch_to(ctx.store, strategy=ctx.strategy, ttl=ctx.ttl, usages=usages, **ctx.backups,
                              cli=ctx.cli, env=kirocli.clean_env(ctx.base_env), now=now)


def exec_with_retry(ctx: ExecContext, args: Sequence[str]) -> int:
    """Run `kiro-cli ARGS`; on a credit refusal switch account and run it again, once per account that is left.
    Returns the exit code of the last run. KswapError (no accounts, a switch that failed before it changed anything)
    is raised only before the first run; later ones are reported and the last exit code is returned."""
    if not ctx.store.load().accounts:
        raise ConfigError(_("No accounts are managed yet; run `kswap add` first"))
    env = runs.child_env(ctx.base_env)
    failed: dict[int, Account] = {}
    while True:
        code, tail = ctx.child([str(ctx.cli), *args], env)
        if not hit_limit(code, tail):
            return code
        owner = _live_owner(ctx)
        if owner is None:
            ctx.notify(_("the usage limit was reached, but the live login is not a managed account; not switching"))
            return code
        failed[owner.number] = owner
        ctx.notify(_("{label} reached its usage limit", label=_label(owner)))
        try:
            result = _switch_away(ctx, failed)
        except KswapError as exc:
            ctx.notify(_("could not switch to another account: {exc}", exc=printable(str(exc))))
            return code
        for message in result.warnings:
            ctx.notify(_("warning: {message}", message=printable(message)))
        if not result.switched or result.to is None or result.to.number in failed:
            ctx.notify(_("no other account to try ({message})", message=printable(result.message)))
            return code
        autoswitch.record_switch(None, datetime.now(timezone.utc), owner, result.to)
        ctx.notify(_("switched to {label}; running the command again", label=_label(result.to)))

