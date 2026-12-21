"""Which account to switch to: rotate, best, next-available. Pure functions, no I/O.

Every function returns a Choice: the account to switch to (or None) and a reason from the
set the CLI reports (switched, already-active, only-one-account, no-valid-target,
candidates-exhausted). `already-active` carries the active account.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Mapping, Sequence

from .models import Account, Usage
from .usage import is_fresh

REASON_SWITCHED = "switched"
REASON_ALREADY_ACTIVE = "already-active"
REASON_ONE_ACCOUNT = "only-one-account"
REASON_NO_TARGET = "no-valid-target"
REASON_EXHAUSTED = "candidates-exhausted"

CredentialCheck = Callable[[Account], bool]


@dataclass(frozen=True)
class Choice:
    account: Account | None
    reason: str


def _circular(accounts: Sequence[Account], active: int | None) -> list[Account]:
    """By number, starting right after `active` and ending with it (all by number if None)."""
    ordered = sorted(accounts, key=lambda a: a.number)
    if active is None:
        return ordered
    return [a for a in ordered if a.number > active] + [a for a in ordered if a.number <= active]


def _eligible(accounts: Sequence[Account], has_credential: CredentialCheck) -> list[Account]:
    return [a for a in accounts if not a.disabled and has_credential(a)]


def _first(candidates: Sequence[Account], active: int | None) -> Choice:
    target = candidates[0]
    return Choice(target, REASON_ALREADY_ACTIVE if target.number == active else REASON_SWITCHED)


def rotate(accounts: Sequence[Account], active: int | None, *, has_credential: CredentialCheck) -> Choice:
    """The next enabled account with a credential, in circular order from the active one."""
    if len(accounts) < 2:
        return Choice(None, REASON_ONE_ACCOUNT)
    eligible = _eligible(_circular(accounts, active), has_credential)
    return _first(eligible, active) if eligible else Choice(None, REASON_NO_TARGET)


def _is_fresh_exhausted(usage: Usage | None, ttl_seconds: float, now: datetime) -> bool:
    return usage is not None and usage.exhausted is True and is_fresh(usage, ttl_seconds, now)


def next_available(
    accounts: Sequence[Account],
    active: int | None,
    usages: Mapping[int, Usage],
    *,
    has_credential: CredentialCheck,
    now: datetime,
    ttl_seconds: float,
) -> Choice:
    """rotate that also skips accounts whose fresh reading says exhausted."""
    if len(accounts) < 2:
        return Choice(None, REASON_ONE_ACCOUNT)
    eligible = _eligible(_circular(accounts, active), has_credential)
    if not eligible:
        return Choice(None, REASON_NO_TARGET)
    usable = [a for a in eligible if not _is_fresh_exhausted(usages.get(a.number), ttl_seconds, now)]
    return _first(usable, active) if usable else Choice(None, REASON_EXHAUSTED)


def best(
    accounts: Sequence[Account],
    active: int | None,
    usages: Mapping[int, Usage],
    *,
    has_credential: CredentialCheck,
    now: datetime,
    ttl_seconds: float,
) -> Choice:
    """The account with most credit left among fresh readings; ties: priority, then lowest number."""
    if len(accounts) < 2:
        return Choice(None, REASON_ONE_ACCOUNT)
    readable = [
        (a, usages[a.number].remaining)
        for a in _eligible(accounts, has_credential)
        if a.number in usages
        and is_fresh(usages[a.number], ttl_seconds, now)
        and usages[a.number].remaining is not None
    ]
    if not readable:
        return Choice(None, REASON_NO_TARGET)
    with_credit = [(a, rem) for a, rem in readable if rem > 0]
    if not with_credit:
        return Choice(None, REASON_EXHAUSTED)
    winner = max(with_credit, key=lambda item: (item[1], item[0].priority, -item[0].number))[0]
    return Choice(winner, REASON_ALREADY_ACTIVE if winner.number == active else REASON_SWITCHED)
