"""What the dashboard does to the accounts: read the list, switch, enable or disable, and run an `auto` check.

Every change goes through the code the commands use: `switcher.switch_to` (the file lock, the
`kswap run` refusal, the write-back of the outgoing login, the backup), `accounts.set_disabled` and
`autoswitch.run_tick`. This module only turns their results into rows and one-line notices.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from . import accounts, autoswitch, listing, switcher
from . import tuimodel as m
from .store import Store
from .textsafe import printable
from .usage import UsageCache

NO_ACCOUNTS = "No accounts are managed yet; run `kswap add`"
UNMANAGED = "The live login is not managed by kswap; run `kswap add` to save it"
DEFAULT_INTERVAL = 30.0  # seconds between readings of the tui and the watch


@dataclass(frozen=True)
class Services:
    """What the dashboard needs from outside; the same values the other commands are given."""

    store: Store
    cli: Path
    env: Mapping[str, str]
    cache: UsageCache
    ttl: float
    default_threshold: float
    backups: Mapping[str, Any]
    options: autoswitch.Options
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)


def _problems(result: listing.ListResult) -> tuple[str, ...]:
    found = [f"kiro-cli database: {result.db_error}"] if result.db_error else []
    if result.unmanaged:
        found.append(UNMANAGED)
    found += [f"account {v.account.number}: {v.slot_problem}: its saved login is missing or is not this account's"
              for v in result.accounts if v.slot_problem]
    return tuple(found)


class Dashboard:
    def __init__(self, services: Services) -> None:
        self.sv = services
        self.context = autoswitch.Context(services.store, services.cli, services.env, services.cache, services.ttl,
                                          services.default_threshold, clock=services.clock, **services.backups)

    def snapshot(self, refresh: bool) -> m.Snapshot:
        sv = self.sv
        now = sv.clock()
        at = now.astimezone().strftime("%H:%M:%S")
        roster = sv.store.load()
        if not roster.accounts:
            return m.Snapshot((), at, (NO_ACCOUNTS,))
        result = listing.list_accounts(sv.store, roster, sv.cli, sv.env, sv.cache, ttl_seconds=sv.ttl, refresh=refresh, now=now)
        return m.snapshot_from(result.accounts, at, default_threshold=sv.default_threshold, now=now, problems=_problems(result))

    def switch(self, number: int) -> m.Notice:
        sv = self.sv
        result = switcher.switch_to(sv.store, target=str(number), cli=sv.cli, env=sv.env, **sv.backups)
        text = printable(result.message)
        if result.warnings:
            text += f" (warning: {printable(result.warnings[0])})"
        return m.Notice(text, error=not result.switched and result.reason != switcher.REASON_ALREADY_ACTIVE)

    def toggle_disabled(self, number: int, disabled: bool) -> m.Notice:
        account = accounts.set_disabled(self.sv.store, str(number), disabled)
        return m.Notice(printable(f"{'Disabled' if disabled else 'Enabled'} account {account.number} ({account.email})"))

    def auto_tick(self) -> m.Notice:
        outcome = autoswitch.run_tick(self.context, self.sv.options)
        return m.Notice(printable(f"auto: {outcome.action}: {outcome.message}"), error=outcome.action == autoswitch.ACTION_ERROR)
