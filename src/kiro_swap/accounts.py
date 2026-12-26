"""Managing the roster: add, remove, alias/disable/priority/threshold, swap, move (ST-004).

Every change to the roster happens under kswap's file lock and starts by re-reading
sequence.json inside that lock, so two kswap processes never overwrite each other. Network
(`whoami`) and questions to the user run before the lock is taken. Nothing here reads stdin:
the CLI passes `confirm` callbacks, and a missing callback means "no way to ask", which is an
error. Slot files are named by an immutable id, so swap and move rewrite only sequence.json
(DD-11), and nothing prints or logs a token or slot contents.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Callable, Mapping

from . import kirodb, paths, pathmap, runs
from .exceptions import AmbiguousAccount, ConfigError, EmptyLiveLogin, KswapError, StoreError, ValidationError
from .kirocli import WhoAmI, kiro_cli_version, whoami
from .locking import FileLock
from .models import (
    Account,
    AccountRows,
    normalize_alias,
    normalize_priority,
    normalize_threshold,
)
from .ownership import REGION_KEY, START_URL_KEY, email_matches, find_owner, live_identity, profile_arn, state_text
from .store import Roster, Store
from .textsafe import printable
from .i18n import _

Confirm = Callable[[str], bool]

SLOT_CAP = 99  # move accepts a destination up to max(SLOT_CAP, highest slot in use), as the cswap does
MAX_SLOT = 9999  # no command takes a slot above this, however many accounts exist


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
        raise ValidationError(_("{prompt}\nThere is no way to ask here; {hint}", prompt=prompt, hint=hint))
    if not confirm(prompt):
        raise Declined(_("cancelled; nothing was changed"))


# --- add -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Identity:
    email: str
    start_url: str | None
    region: str | None
    profile_arn: str | None
    fingerprint: str | None
    token_type: str
    kiro_cli_version: str | None


@dataclass(frozen=True)
class Plan:
    """Where an added login goes: its number, the account it updates, the account it replaces."""

    number: int
    existing: Account | None
    replaced: Account | None


def _read_live(db) -> AccountRows:
    live = kirodb.read_account_rows(db)
    if live.token_type is None:
        raise EmptyLiveLogin(_("there is no live kiro-cli login to add; run `kiro-cli login` first"))
    kirodb.validate_rows(live)
    return live


def _identity(live: AccountRows, who: WhoAmI, version: str | None) -> Identity:
    if not who.logged_in or not who.email:
        raise ValidationError(
            _("kiro-cli whoami gave no e-mail for the live login (no network?); nothing was saved, try again online")
        )
    token_type = live.token_type
    assert token_type is not None  # _read_live refused a login without a token
    return Identity(
        email=who.email,
        start_url=who.start_url or state_text(live, START_URL_KEY),
        region=who.region or state_text(live, REGION_KEY),
        profile_arn=profile_arn(live),
        fingerprint=live.fingerprint,
        token_type=token_type,
        kiro_cli_version=version,
    )


def find_existing(roster: Roster, ident: Identity) -> Account | None:
    """The account this login already belongs to (DD-3): same fingerprint, else same e-mail and start URL.

    Two accounts with that e-mail and start URL are an error: saving would overwrite one of them by guess.
    """
    owner = find_owner(roster, fingerprint=ident.fingerprint, email=ident.email, start_url=ident.start_url)
    twins = email_matches(roster, email=ident.email, start_url=ident.start_url)
    if owner is None and len(twins) > 1:
        numbers = _(" and ").join(str(a.number) for a in twins)
        raise AmbiguousAccount(_("accounts {numbers} both match {email}; remove one with `kswap remove` and run this again", numbers=numbers, email=printable(ident.email)))
    return owner


def _plan(store: Store, roster: Roster, ident: Identity, slot: int | None) -> Plan:
    existing = find_existing(roster, ident)
    if slot is None:
        return Plan(existing.number if existing else store.next_number(roster), existing, None)
    occupant = roster.accounts.get(slot)
    other = occupant is not None and (existing is None or occupant.number != existing.number)
    return Plan(slot, existing, occupant if other else None)


def new_account(store: Store, plan: Plan, ident: Identity) -> Account:
    """The updated account keeps alias, disabled, priority and threshold; a new one starts clean."""
    fields = dict(
        number=plan.number, email=ident.email, start_url=ident.start_url, region=ident.region,
        profile_arn=ident.profile_arn, fingerprint=ident.fingerprint, token_type=ident.token_type,
        kiro_cli_version=ident.kiro_cli_version,
    )
    if plan.existing is not None:
        return replace(plan.existing, **fields)
    return Account(id=store.new_id(), added=_utc_now(), **fields)


def _place(roster: Roster, plan: Plan, account: Account) -> Roster:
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


def _confirm_overwrite(store: Store, ident: Identity, slot: int | None, confirm: Confirm | None, no_input: bool) -> Account | None:
    """Before the lock: ask about overwriting another account's slot. Returns the account confirmed."""
    plan = _plan(store, store.load(), ident, slot)
    if plan.replaced is None:
        return None
    prompt = _("Slot {slot} already holds account {email}. Overwrite slot {slot}? [y/N]", slot=slot, email=printable(plan.replaced.email))
    if no_input:
        confirm = None
    _ask(prompt, confirm, hint=_("slot {slot} is used by another account and is not overwritten without confirmation", slot=slot))
    return plan.replaced


def _store_login(store: Store, db, live: AccountRows, ident: Identity, slot: int | None, alias: str | None, confirmed: Account | None) -> Account:
    """Under the lock: re-check roster and login, write the slot, then the roster, then drop the replaced slot."""
    roster = store.load()
    plan = _plan(store, roster, ident, slot)
    if plan.replaced is not None and (confirmed is None or confirmed.id != plan.replaced.id):
        raise ConfigError(_("slot {slot} changed while waiting for the answer; nothing was changed, run add again", slot=slot))
    rows = _read_live(db)
    if live_identity(rows) != live_identity(live):
        raise ValidationError(_("the live login changed while adding; nothing was saved, run add again"))
    account = new_account(store, plan, ident)
    placed = _place(roster, plan, account)
    if alias is not None:
        placed = store.set_alias(placed, plan.number, alias)
    account = placed.accounts[plan.number]
    commit_login(store, account, placed, rows, plan.existing)
    if plan.replaced is not None:
        store.delete_slot(plan.replaced.id)
    return account


def commit_login(store: Store, account: Account, roster: Roster, rows: AccountRows, existing: Account | None) -> None:
    """Under the lock: write the slot, then the roster; the slot is put back if the roster fails.

    A hard kill between the two writes of a login whose fingerprint changed leaves the slot ahead
    of the roster; a note in `pending/` lets the next command bring the roster in line.
    """
    previous = previous_rows(store, existing)
    ahead = existing is not None and existing.fingerprint != rows.fingerprint
    if ahead:  # a kill between the two writes is made good by the next command (Store.repair_pending)
        store.mark_pending(account.id, rows.fingerprint)
    store.write_slot(account.id, rows)
    try:
        store.save(roster)
    except BaseException:
        undo_slot(store, account, previous)
        if ahead:
            store.clear_pending(account.id)
        raise
    if ahead:
        store.clear_pending(account.id)


def previous_rows(store: Store, existing: Account | None) -> AccountRows | None:
    """The slot's current rows, or None when there is no slot or it is unreadable (a repair overwrites it)."""
    if existing is None:
        return None
    try:
        return store.read_slot(existing)
    except KswapError:
        return None


def undo_slot(store: Store, account: Account, previous: AccountRows | None) -> None:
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
    if slot is not None and not 1 <= slot <= MAX_SLOT:
        raise ValidationError(_("slot must be between 1 and {max_slot}", max_slot=MAX_SLOT))
    db = paths.kiro_db()
    live = _read_live(db)
    ident = _identity(live, whoami(cli, env), kiro_cli_version(cli, env))
    confirmed = _confirm_overwrite(store, ident, slot, confirm, no_input)
    with FileLock(paths.lock_file()):
        return _store_login(store, db, live, ident, slot, new_alias, confirmed)


# --- remove --------------------------------------------------------------------------------------


def _is_live_login(roster: Roster, account: Account) -> bool:
    """True when the login kiro-cli holds right now may be this account's (so removing it may lose it).

    A database that cannot be read says nothing, so it counts as live: the reinforced question is
    asked rather than skipped. Only a database that does not exist is "no live login".
    """
    db = paths.kiro_db()
    if not db.exists() and not db.is_symlink():
        return False
    try:
        live = kirodb.read_account_rows(db)
    except KswapError:
        return True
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
    runs.ensure_free(account)
    label = printable(_("account {number} ({email})", number=account.number, email=account.email))
    if not yes:
        _ask(_("Remove {label} and its saved login? [y/N]", label=label), confirm, hint=_("pass --yes to remove without asking"))
    if _is_live_login(roster, account):
        _ask(
            _("Account {number} ({email}) is the login kiro-cli is using right now; this slot may be its only "
              "saved copy. Remove it anyway? [y/N]", number=account.number, email=printable(account.email)),
            confirm_active,
            hint=_("the account is logged in to kiro-cli now; confirm explicitly (--yes does not cover the live login)"),
        )
    with FileLock(paths.lock_file()):
        current = store.load()
        if current.accounts.get(account.number) != account:
            raise ConfigError(_("{label} changed while waiting; nothing was removed, run remove again", label=label))
        runs.ensure_free(account)
        store.save(_without(current, account.number))
        store.delete_slot(account.id)
        _clean_leftovers(account, label)
    return account


def _clean_leftovers(account: Account, label: str) -> None:
    """The mappings and the profile (a copy of the login) of a removed account. Both steps always run, so a
    maps.json that cannot be read does not leave the profile behind; whatever failed is reported."""
    problems = []
    for step in (pathmap.forget_account, runs.remove_profile):
        try:
            step(account)
        except (KswapError, OSError) as exc:
            problems.append(printable(str(exc)))
    if problems:
        raise StoreError(_("{label} was removed, but cleaning up after it failed: {items}", label=label, items='; '.join(problems)))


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
    text = str(value).strip()
    if not (text.isascii() and text.isdigit()) or len(text) > len(str(MAX_SLOT)):
        raise ValidationError(_("{value!r} is not a slot number", value=value))
    number = int(text)
    cap = min(MAX_SLOT, max(SLOT_CAP, *roster.accounts))
    if not 1 <= number <= cap:
        raise ValidationError(_("slot must be between 1 and {cap}", cap=cap))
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
            raise ValidationError(_("swap needs two different accounts"))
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
