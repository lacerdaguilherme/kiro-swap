"""Which account to switch to: rotate, best, next-available. Pure functions, no I/O.

Every function returns a Choice: the account to switch to (or None) and a reason from the
set the CLI reports (switched, already-active, only-one-account, no-valid-target,
candidates-exhausted). `already-active` carries the active account.

Credit only goes back to zero on the reading's `resets_on` date, so age does not decide whether an
account is usable (`_standing`): an "exhausted" reading holds while `resets_on` is in the future and
the account is a candidate again once it has passed; a stale reading that was not exhausted still
counts, with the remaining credit it showed; an account with no usable reading is the last resort.
`exclude` (account numbers) removes candidates the caller already ruled out, e.g. one above its own limit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Collection, Mapping, Sequence

from .models import Account, Usage
from .usage import is_fresh, reset_passed

REASON_SWITCHED = "switched"
REASON_ALREADY_ACTIVE = "already-active"
REASON_ONE_ACCOUNT = "only-one-account"
REASON_NO_TARGET = "no-valid-target"
REASON_EXHAUSTED = "candidates-exhausted"

CredentialCheck = Callable[[Account], bool]

_KNOWN, _UNKNOWN, _OUT = "known", "unknown", "exhausted"


@dataclass(frozen=True)
class Choice:
    account: Account | None
    reason: str


@dataclass(frozen=True)
class _Standing:
    kind: str  # _KNOWN (remaining is set), _UNKNOWN (no usable reading) or _OUT (exhausted until it resets)
    remaining: float = 0.0


def _standing(usage: Usage | None, ttl_seconds: float, now: datetime) -> _Standing:
    """What a reading says about the account today (see the module docstring)."""
    remaining = None if usage is None else usage.remaining
    if usage is None or remaining is None:
        return _Standing(_UNKNOWN)
    if reset_passed(usage, now):
        return _Standing(_KNOWN, usage.limit or 0.0)
    if remaining > 0:
        return _Standing(_KNOWN, remaining)
    if usage.resets_on or is_fresh(usage, ttl_seconds, now):  # no reset date: only a fresh reading can be trusted
        return _Standing(_OUT)
    return _Standing(_UNKNOWN)


def _circular(accounts: Sequence[Account], active: int | None) -> list[Account]:
    """By number, starting right after `active` and ending with it (all by number if None)."""
    ordered = sorted(accounts, key=lambda a: a.number)
    if active is None:
        return ordered
    return [a for a in ordered if a.number > active] + [a for a in ordered if a.number <= active]


def _eligible(accounts: Sequence[Account], has_credential: CredentialCheck, exclude: Collection[int] = ()) -> list[Account]:
    return [a for a in accounts if not a.disabled and a.number not in exclude and has_credential(a)]


def _first(candidates: Sequence[Account], active: int | None) -> Choice:
    target = candidates[0]
    return Choice(target, REASON_ALREADY_ACTIVE if target.number == active else REASON_SWITCHED)


def rotate(
    accounts: Sequence[Account], active: int | None, *, has_credential: CredentialCheck, exclude: Collection[int] = ()
) -> Choice:
    """The next enabled account with a credential, in circular order from the active one."""
    if len(accounts) < 2:
        return Choice(None, REASON_ONE_ACCOUNT)
    eligible = _eligible(_circular(accounts, active), has_credential, exclude)
    return _first(eligible, active) if eligible else Choice(None, REASON_NO_TARGET)


def next_available(
    accounts: Sequence[Account],
    active: int | None,
    usages: Mapping[int, Usage],
    *,
    has_credential: CredentialCheck,
    now: datetime,
    ttl_seconds: float,
    exclude: Collection[int] = (),
) -> Choice:
    """rotate that skips exhausted accounts. Other accounts with credit come first, then the ones with no
    usable reading, and the active account only when nothing else is left (`already-active`)."""
    if len(accounts) < 2:
        return Choice(None, REASON_ONE_ACCOUNT)
    eligible = _eligible(_circular(accounts, active), has_credential, exclude)
    if not eligible:
        return Choice(None, REASON_NO_TARGET)
    kinds = [(a, _standing(usages.get(a.number), ttl_seconds, now).kind) for a in eligible]
    others = [(a, kind) for a, kind in kinds if a.number != active]
    mine = [a for a, kind in kinds if a.number == active and kind != _OUT]
    usable = [a for a, kind in others if kind == _KNOWN] + [a for a, kind in others if kind == _UNKNOWN] + mine
    return _first(usable, active) if usable else Choice(None, REASON_EXHAUSTED)


def best(
    accounts: Sequence[Account],
    active: int | None,
    usages: Mapping[int, Usage],
    *,
    has_credential: CredentialCheck,
    now: datetime,
    ttl_seconds: float,
    exclude: Collection[int] = (),
) -> Choice:
    """The account with most credit left; ties: priority, then lowest number.

    Accounts without a usable reading are used only when no account has a known remaining credit:
    then the highest priority, and among equals the next one after the active account.
    """
    if len(accounts) < 2:
        return Choice(None, REASON_ONE_ACCOUNT)
    eligible = _eligible(_circular(accounts, active), has_credential, exclude)
    if not eligible:
        return Choice(None, REASON_NO_TARGET)
    standings = [(a, _standing(usages.get(a.number), ttl_seconds, now)) for a in eligible]
    known = [(a, s.remaining) for a, s in standings if s.kind == _KNOWN]
    if known:
        winner = max(known, key=lambda item: (item[1], item[0].priority, -item[0].number))[0]
        return Choice(winner, REASON_ALREADY_ACTIVE if winner.number == active else REASON_SWITCHED)
    unknown = [a for a, s in standings if s.kind == _UNKNOWN]  # still in circular order: min() keeps the first of equals
    if unknown:
        return _first([min(unknown, key=lambda a: -a.priority)], active)
    return Choice(None, REASON_EXHAUSTED)
