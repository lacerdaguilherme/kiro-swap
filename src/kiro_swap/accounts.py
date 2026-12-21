"""Managing the roster: add, remove, alias/disable/priority/threshold, swap, move (ST-004).

Every change to the roster happens under kswap's file lock and starts by re-reading
sequence.json inside that lock, so two kswap processes never overwrite each other. Network
(`whoami`) and questions to the user run before the lock is taken. Nothing here reads stdin:
the CLI passes `confirm` callbacks, and a missing callback means "no way to ask", which is an
error. Slot files are named by an immutable id, so swap and move rewrite only sequence.json
(DD-11), and nothing prints or logs a token or slot contents.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Callable, Mapping

from . import kirodb, paths
from .exceptions import ConfigError, EmptyLiveLogin, KswapError, ValidationError
from .kirocli import WhoAmI, kiro_cli_version, whoami
from .locking import FileLock
from .models import (
    Account,
    AccountRows,
    normalize_alias,
    normalize_priority,
    normalize_threshold,
)
from .store import Roster, Store

Confirm = Callable[[str], bool]

_START_URL_KEY = "auth.idc.start-url"
_REGION_KEY = "auth.idc.region"
_PROFILE_KEY = "api.codewhisperer.profile"
SLOT_CAP = 99  # move accepts a destination up to max(SLOT_CAP, highest slot in use), as the cswap does


class Declined(ConfigError):
    """The user answered no to a confirmation; nothing was changed."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _edit_roster(store: Store, edit: Callable[[Roster], Roster]) -> Roster:
    """Re-read the roster under the lock, apply `edit`, and write it only when it changed."""
    with FileLock(paths.lock_file()):
        roster = store.load()
        edited = edit(roster)
        if edited != roster:
            store.save(edited)
        return edited


def _ask(prompt: str, confirm: Confirm | None, *, hint: str) -> None:
    """Ask the question; a missing callback cannot ask, which is an error, and `no` raises Declined."""
    if confirm is None:
        raise ValidationError(f"{prompt}\nThere is no way to ask here; {hint}")
    if not confirm(prompt):
        raise Declined("cancelled; nothing was changed")


# --- add -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Identity:
    email: str
    start_url: str | None
    region: str | None
    profile_arn: str | None
    fingerprint: str | None
    token_type: str
    kiro_cli_version: str | None


@dataclass(frozen=True)
class _Plan:
    """Where an added login goes: its number, the account it updates, the account it replaces."""

    number: int
    existing: Account | None
    replaced: Account | None


def _state_text(rows: AccountRows, key: str) -> str | None:
    """kiro-cli stores some strings JSON-quoted; return the bare text."""
    raw = rows.state.get(key)
    if raw is not None and raw.startswith('"'):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, str) else None


def _profile_arn(rows: AccountRows) -> str | None:
    try:
        arn = json.loads(rows.state[_PROFILE_KEY]).get("arn")
    except (KeyError, ValueError, AttributeError):
        return None
    return arn if isinstance(arn, str) else None


def _read_live(db) -> AccountRows:
    live = kirodb.read_account_rows(db)
    if live.token_type is None:
        raise EmptyLiveLogin("there is no live kiro-cli login to add; run `kiro-cli login` first")
    kirodb.validate_rows(live)
    return live


def _identity(live: AccountRows, who: WhoAmI, version: str | None) -> _Identity:
    if not who.logged_in or not who.email:
        raise ValidationError(
            "kiro-cli whoami gave no e-mail for the live login (no network?); nothing was saved, try again online"
        )
    token_type = live.token_type
    assert token_type is not None  # _read_live refused a login without a token
    return _Identity(
        email=who.email,
        start_url=who.start_url or _state_text(live, _START_URL_KEY),
        region=who.region or _state_text(live, _REGION_KEY),
        profile_arn=_profile_arn(live),
        fingerprint=live.fingerprint,
        token_type=token_type,
        kiro_cli_version=version,
    )


def _find_existing(store: Store, roster: Roster, ident: _Identity) -> Account | None:
    """The account this login already belongs to: same fingerprint, else same e-mail and start URL."""
    by_fingerprint = store.slot_by_fingerprint(roster, ident.fingerprint)
    if by_fingerprint is not None:
        return by_fingerprint
    for number in roster.sequence:
        acct = roster.accounts[number]
        if acct.email.lower() == ident.email.lower() and acct.start_url == ident.start_url:
            return acct
    return None


def _plan(store: Store, roster: Roster, ident: _Identity, slot: int | None) -> _Plan:
    existing = _find_existing(store, roster, ident)
    if slot is None:
        return _Plan(existing.number if existing else store.next_number(roster), existing, None)
    occupant = roster.accounts.get(slot)
    other = occupant is not None and (existing is None or occupant.number != existing.number)
    return _Plan(slot, existing, occupant if other else None)


def _new_account(store: Store, plan: _Plan, ident: _Identity) -> Account:
    """The updated account keeps alias, disabled, priority and threshold; a new one starts clean."""
    fields = dict(
        number=plan.number, email=ident.email, start_url=ident.start_url, region=ident.region,
        profile_arn=ident.profile_arn, fingerprint=ident.fingerprint, token_type=ident.token_type,
        kiro_cli_version=ident.kiro_cli_version,
    )
    if plan.existing is not None:
        return replace(plan.existing, **fields)
    return Account(id=store.new_id(), added=_utc_now(), **fields)


def _place(roster: Roster, plan: _Plan, account: Account) -> Roster:
    """The roster with `account` at plan.number; the account it moved from or replaced is gone."""
    old = plan.existing.number if plan.existing is not None else None
    sequence = list(roster.sequence)
    if old is not None and old != plan.number:
        if plan.number in roster.accounts:
            sequence.remove(old)
        else:
            sequence[sequence.index(old)] = plan.number
    elif plan.number not in roster.accounts:
        sequence.append(plan.number)
    accounts = {n: a for n, a in roster.accounts.items() if n != old or old == plan.number}
    accounts[plan.number] = account
    return Roster(active=plan.number, sequence=tuple(sequence), accounts=accounts)


def _confirm_overwrite(store: Store, ident: _Identity, slot: int | None, confirm: Confirm | None, no_input: bool) -> Account | None:
    """Before the lock: ask about overwriting another account's slot. Returns the account confirmed."""
    plan = _plan(store, store.load(), ident, slot)
    if plan.replaced is None:
        return None
    prompt = f"Slot {slot} already holds account {plan.replaced.email}. Overwrite slot {slot}? [y/N]"
    if no_input:
        confirm = None
    _ask(prompt, confirm, hint=f"slot {slot} is used by another account and is not overwritten without confirmation")
    return plan.replaced


def _store_login(store: Store, db, live: AccountRows, ident: _Identity, slot: int | None, alias: str | None, confirmed: Account | None) -> Account:
    """Under the lock: re-check roster and login, write the slot, then the roster, then drop the replaced slot."""
    roster = store.load()
    plan = _plan(store, roster, ident, slot)
    if plan.replaced is not None and (confirmed is None or confirmed.id != plan.replaced.id):
        raise ConfigError(f"slot {slot} changed while waiting for the answer; nothing was changed, run add again")
    rows = _read_live(db)
    if (rows.fingerprint, rows.token_type, _state_text(rows, _START_URL_KEY)) != (
        live.fingerprint, live.token_type, _state_text(live, _START_URL_KEY)
    ):
        raise ValidationError("the live login changed while adding; nothing was saved, run add again")
    account = _new_account(store, plan, ident)
    placed = _place(roster, plan, account)
    if alias is not None:
        placed = store.set_alias(placed, plan.number, alias)
    account = placed.accounts[plan.number]
    previous = _previous_rows(store, plan.existing)
    store.write_slot(account.id, rows)
    try:
        store.save(placed)
    except BaseException:
        _undo_slot(store, account, previous)
        raise
    if plan.replaced is not None:
        store.delete_slot(plan.replaced.id)
    return account


def _previous_rows(store: Store, existing: Account | None) -> AccountRows | None:
    if existing is None:
        return None
    try:
        return store.read_slot(existing)
    except KswapError:
        return None


def _undo_slot(store: Store, account: Account, previous: AccountRows | None) -> None:
    """The roster could not be written: put the slot file back as it was (or remove a new one)."""
    if previous is None:
        store.delete_slot(account.id)
    else:
        store.write_slot(account.id, previous)


def add_account(
    store: Store,
    cli,
    env: Mapping[str, str],
    *,
    slot: int | None = None,
    alias: str | None = None,
    confirm: Confirm | None = None,
    no_input: bool = False,
) -> Account:
    """Save the live kiro-cli login as an account (UC-01) and make it the active one.

    The e-mail and start URL come from `whoami` (network, outside the lock); no live login, or no
    e-mail, is an error that writes nothing. Adding a login that is already in the roster updates
    its slot and keeps alias, disabled, priority and threshold. `slot` that holds ANOTHER account
    asks `confirm` first; with no `confirm` or `no_input` that is an error.
    """
    new_alias = None if alias is None else normalize_alias(alias)
    if slot is not None and slot < 1:
        raise ValidationError("slot must be 1 or higher")
    db = paths.kiro_db()
    live = _read_live(db)
    ident = _identity(live, whoami(cli, env), kiro_cli_version(cli, env))
    confirmed = _confirm_overwrite(store, ident, slot, confirm, no_input)
    with FileLock(paths.lock_file()):
        return _store_login(store, db, live, ident, slot, new_alias, confirmed)


# --- remove --------------------------------------------------------------------------------------


def _is_live_login(roster: Roster, account: Account) -> bool:
    """True when the login kiro-cli holds right now is this account's (so removing it loses it)."""
    try:
        live = kirodb.read_account_rows(paths.kiro_db())
    except KswapError:
        return False
    if account.fingerprint is not None:
        return live.fingerprint == account.fingerprint
    return roster.active == account.number and live.token_type is not None


def remove_account(
    store: Store,
    target: str,
    *,
    yes: bool = False,
    confirm: Confirm | None = None,
    confirm_active: Confirm | None = None,
) -> Account:
    """Delete an account's slot and roster entry (UC-08); the other accounts keep their numbers.

    `yes` skips the [y/N] question, never the reinforced one: when the account's login is the one
    kiro-cli holds now, `confirm_active` must say yes, because the slot may be its only copy.
    """
    roster = store.load()
    account = store.resolve(roster, target)
    label = f"account {account.number} ({account.email})"
    if not yes:
        _ask(f"Remove {label} and its saved login? [y/N]", confirm, hint="pass --yes to remove without asking")
    if _is_live_login(roster, account):
        _ask(
            f"Account {account.number} ({account.email}) is the login kiro-cli is using right now; this slot may be its only saved copy. Remove it anyway? [y/N]",
            confirm_active,
            hint="the account is logged in to kiro-cli now; confirm explicitly (--yes does not cover the live login)",
        )
    with FileLock(paths.lock_file()):
        current = store.load()
        if current.accounts.get(account.number) != account:
            raise ConfigError(f"{label} changed while waiting; nothing was removed, run remove again")
        store.save(_without(current, account.number))
        store.delete_slot(account.id)
    return account


def _without(roster: Roster, number: int) -> Roster:
    return Roster(
        active=None if roster.active == number else roster.active,
        sequence=tuple(n for n in roster.sequence if n != number),
        accounts={n: a for n, a in roster.accounts.items() if n != number},
    )


# --- alias, disable/enable, priority, threshold ------------------------------------------------------


def _update(store: Store, target: str, change: Callable[[Roster, Account], Roster]) -> Account:
    """Apply `change` to the resolved account under the lock; an unchanged roster is not rewritten."""
    resolved: list[Account] = []

    def edit(roster: Roster) -> Roster:
        account = store.resolve(roster, target)
        resolved.append(account)
        return change(roster, account)

    return _edit_roster(store, edit).accounts[resolved[0].number]


def _with(**fields) -> Callable[[Roster, Account], Roster]:
    def change(roster: Roster, account: Account) -> Roster:
        return replace(roster, accounts={**roster.accounts, account.number: replace(account, **fields)})

    return change


def set_alias(store: Store, target: str, value: str | None) -> Account:
    """Set the alias (lower-case, unique; None clears it)."""
    new = None if value is None else normalize_alias(value)
    return _update(store, target, lambda roster, account: store.set_alias(roster, account.number, new))


def set_disabled(store: Store, target: str, value: bool) -> Account:
    return _update(store, target, _with(disabled=bool(value)))


def set_priority(store: Store, target: str, value: int | str) -> Account:
    return _update(store, target, _with(priority=normalize_priority(value)))


def set_threshold(store: Store, target: str, value: float | str | None) -> Account:
    """Set the auto-switch threshold in percent (None clears it)."""
    return _update(store, target, _with(threshold=None if value is None else normalize_threshold(value)))


# --- swap and move ---------------------------------------------------------------------------------


def _slot_number(roster: Roster, value: int | str) -> int:
    try:
        number = int(str(value).strip())
    except ValueError:
        raise ValidationError(f"{value!r} is not a slot number") from None
    cap = max(SLOT_CAP, *roster.accounts)
    if not 1 <= number <= cap:
        raise ValidationError(f"slot must be between 1 and {cap}")
    return number


def _swap_numbers(roster: Roster, first: int, second: int) -> Roster:
    """The two accounts trade numbers (aliases and slot ids travel with them); the sequence of
    numbers stays as it is and the active number follows its account."""
    flip = {first: second, second: first}
    accounts = {flip.get(n, n): replace(a, number=flip.get(n, n)) for n, a in roster.accounts.items()}
    active = None if roster.active is None else flip.get(roster.active, roster.active)
    return replace(roster, active=active, accounts=accounts)


def _renumber(roster: Roster, old: int, new: int) -> Roster:
    """One account takes a free number, keeping its place in the sequence."""
    accounts = {(new if n == old else n): (replace(a, number=new) if n == old else a) for n, a in roster.accounts.items()}
    sequence = tuple(new if n == old else n for n in roster.sequence)
    return Roster(active=new if roster.active == old else roster.active, sequence=sequence, accounts=accounts)


def swap_accounts(store: Store, first: str, second: str) -> Roster:
    """Exchange the numbers of two accounts: one atomic write of sequence.json (UC-07)."""

    def edit(roster: Roster) -> Roster:
        a, b = store.resolve(roster, first), store.resolve(roster, second)
        if a.number == b.number:
            raise ValidationError("swap needs two different accounts")
        return _swap_numbers(roster, a.number, b.number)

    return _edit_roster(store, edit)


def move_account(store: Store, source: str, destination: int | str) -> Roster:
    """Give an account another number: a free slot is taken, an occupied one is swapped with."""

    def edit(roster: Roster) -> Roster:
        account = store.resolve(roster, source)
        number = _slot_number(roster, destination)
        if number == account.number:
            return roster
        if number in roster.accounts:
            return _swap_numbers(roster, account.number, number)
        return _renumber(roster, account.number, number)

    return _edit_roster(store, edit)
