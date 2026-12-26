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
from .i18n import N_, _

NO_ACCOUNTS = N_("No accounts are managed yet; run `kswap add`")  # msgids: `_()` where they are shown
UNMANAGED = N_("The live login is not managed by kswap; run `kswap add` to save it")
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
    found = [_("kiro-cli database: {db_error}", db_error=result.db_error)] if result.db_error else []
    if result.unmanaged:
        found.append(_(UNMANAGED))
    found += [_("account {number}: {slot_problem}: its saved login is missing or is not this account's",
                number=v.account.number, slot_problem=v.slot_problem)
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
            return m.Snapshot((), at, (_(NO_ACCOUNTS),))
        result = listing.list_accounts(sv.store, roster, sv.cli, sv.env, sv.cache, ttl_seconds=sv.ttl, refresh=refresh, now=now)
        return m.snapshot_from(result.accounts, at, default_threshold=sv.default_threshold, now=now, problems=_problems(result))

    def switch(self, number: int) -> m.Notice:
        sv = self.sv
        result = switcher.switch_to(sv.store, target=str(number), cli=sv.cli, env=sv.env, **sv.backups)
        text = printable(result.message)
        if result.warnings:
            text += _(" (warning: {warnings})", warnings=printable(result.warnings[0]))
        return m.Notice(text, error=not result.switched and result.reason != switcher.REASON_ALREADY_ACTIVE)

    def toggle_disabled(self, number: int, disabled: bool) -> m.Notice:
        account = accounts.set_disabled(self.sv.store, str(number), disabled)
        shown = {"number": account.number, "email": account.email}
        text = _("Disabled account {number} ({email})", **shown) if disabled else _("Enabled account {number} ({email})", **shown)
        return m.Notice(printable(text))

    def auto_tick(self) -> m.Notice:
        outcome = autoswitch.run_tick(self.context, self.sv.options)
        return m.Notice(printable(_("auto: {action}: {message}", action=outcome.action, message=outcome.message)), error=outcome.action == autoswitch.ACTION_ERROR)
