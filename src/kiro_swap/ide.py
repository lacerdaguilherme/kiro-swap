"""`kswap ide`: the Kiro IDE accounts (experimental, v2 of the project): list, status, add, switch, remove.

The IDE has a roster of its own (`idestore`) with its own numbers and aliases. A switch follows the order of
the kiro-cli switch (`switcher`): find who owns the live login, save the live login back to that owner's slot
when that is safe (the IDE renews its token by itself), then replace the login files (`idefiles`: backup,
atomic 0600 writes, read-back, roll back). The owner proof is the start URL plus the client id hash; a login
without them (Google, GitHub) is owned only by a slot that holds the very same refresh token. A live login
with no owner is never overwritten silently: `switch` refuses, and `--force` keeps it in `ide/unclaimed/`.

Nothing here was tried against a real IDE switch. Nothing prints or logs a token.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from . import idefiles, paths
from .accounts import Declined
from .exceptions import ConfigError, EmptyLiveLogin, KswapError, ValidationError
from .idefiles import IdeLogin
from .idestore import IdeAccount, IdeRoster, IdeStore
from .locking import FileLock
from .models import normalize_alias
from .strategy import REASON_ALREADY_ACTIVE, REASON_NO_TARGET, REASON_ONE_ACCOUNT, REASON_SWITCHED
from .textsafe import printable
from .usage import parse_timestamp
from .i18n import N_, _

SCHEMA_VERSION = 1
REASON_ACTIVATED = "activated"
REASON_UNMANAGED = "unmanaged-account"
MAX_SLOT = 9999
SLOT_PROBLEM = N_("its saved login is missing or unreadable")  # a msgid: translated where a view is made
Confirm = Callable[[str], bool]

_NO_SWITCH_MESSAGES = {  # msgids: `_()` translates them where they are shown
    REASON_ONE_ACCOUNT: N_("Only one IDE account is managed; there is nothing to switch to"),
    REASON_NO_TARGET: N_("No other IDE account has a stored login"),
    REASON_UNMANAGED: N_(
        "The live IDE login does not belong to any managed IDE account; nothing was changed. "
        "Run `kswap ide add` to keep it, or switch with --force to replace it"
    ),
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def url_host(url: str | None) -> str | None:
    try:
        return urlsplit(url).hostname if url else None
    except ValueError:
        return None


def start_host(account: IdeAccount) -> str | None:
    return url_host(account.start_url)


def label(account: IdeAccount) -> str:
    """`IDE account 2 (work)`: the alias when there is one, else what the login says about itself."""
    name = account.alias or " ".join(filter(None, [account.provider, start_host(account)])) or _("no details")
    return printable(_("IDE account {number} ({name})", number=account.number, name=name))


def _reference(account: IdeAccount | None) -> dict[str, Any] | None:
    return None if account is None else {"number": account.number, "alias": account.alias}


# --- who owns the live login -----------------------------------------------------------------------------------


def owner_of_live(store: IdeStore, roster: IdeRoster, live: IdeLogin) -> IdeAccount | None:
    """The one account the live login belongs to, else None; nothing is guessed.

    A login with a proof belongs to the account with that proof (two accounts with one proof prove nothing).
    A login without one belongs to the account whose slot holds the same refresh token, and only to it.
    """
    if live.is_empty:
        return None
    accounts = [roster.accounts[n] for n in roster.sequence]
    if live.proof is not None:
        matches = [a for a in accounts if a.proof == live.proof]
        return matches[0] if len(matches) == 1 else None
    tokens = live.refresh_tokens
    for account in (a for a in accounts if a.proof is None and tokens):
        try:
            if store.read_slot(account).refresh_tokens == tokens:
                return account
        except KswapError:
            continue
    return None


def _live_or_problem(cache_dir: Path) -> tuple[IdeLogin | None, str | None]:
    try:
        return idefiles.read_login(cache_dir), None
    except (KswapError, OSError) as exc:
        return None, printable(str(exc))


# --- list and status -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class IdeView:
    account: IdeAccount
    active: bool
    expires_at: str | None
    problem: str | None


@dataclass(frozen=True)
class IdeList:
    accounts: tuple[IdeView, ...]
    live_problem: str | None
    unclaimed: int


def _view(store: IdeStore, account: IdeAccount, active: bool) -> IdeView:
    try:
        return IdeView(account, active, store.read_slot(account).expires_at, None)
    except KswapError:
        return IdeView(account, active, None, _(SLOT_PROBLEM))


def list_accounts(store: IdeStore, cache_dir: Path) -> IdeList:
    roster = store.load()
    live, problem = _live_or_problem(cache_dir)
    owner = owner_of_live(store, roster, live) if live is not None else None
    views = tuple(_view(store, roster.accounts[n], owner is not None and owner.number == n) for n in roster.sequence)
    return IdeList(views, problem, store.unclaimed_count())


@dataclass(frozen=True)
class IdeStatus:
    login: IdeLogin | None
    problem: str | None
    owner: IdeAccount | None
    total: int
    pids: tuple[int, ...]
    unclaimed: int


def status(store: IdeStore, cache_dir: Path, proc_root: Path = Path("/proc")) -> IdeStatus:
    roster = store.load()
    live, problem = _live_or_problem(cache_dir)
    owner = owner_of_live(store, roster, live) if live is not None else None
    return IdeStatus(live, problem, owner, len(roster.accounts), tuple(idefiles.ide_pids(proc_root)), store.unclaimed_count())


# --- add -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Plan:
    number: int
    existing: IdeAccount | None
    replaced: IdeAccount | None


def _plan(store: IdeStore, roster: IdeRoster, live: IdeLogin, slot: int | None) -> _Plan:
    existing = owner_of_live(store, roster, live)
    if slot is None:
        return _Plan(existing.number if existing else store.next_number(roster), existing, None)
    if existing is not None and existing.number != slot:
        raise ValidationError(_("this login is already {label}; run `kswap ide add` without --slot to refresh it", label=label(existing)))
    return _Plan(slot, existing, roster.accounts.get(slot) if existing is None else None)


def _ask(prompt: str, confirm: Confirm | None, *, hint: str) -> None:
    if confirm is None:
        raise ValidationError(_("{prompt}\nThere is no way to ask here; {hint}", prompt=prompt, hint=hint))
    if not confirm(prompt):
        raise Declined(_("cancelled; nothing was changed"))


def _read_live_for_add(cache_dir: Path) -> IdeLogin:
    live = idefiles.read_login(cache_dir)
    if live.is_empty:
        raise EmptyLiveLogin(_("there is no Kiro IDE login to add; sign in to the IDE first"))
    idefiles.validate(live)
    return live


def _new_account(store: IdeStore, plan: _Plan, live: IdeLogin) -> IdeAccount:
    base = plan.existing or IdeAccount(plan.number, store.new_id(), _utc_now())
    return replace(base, provider=live.provider, auth_method=live.auth_method, region=live.region,
                   start_url=live.start_url, proof=live.proof)


def _place(roster: IdeRoster, account: IdeAccount) -> IdeRoster:
    sequence = roster.sequence if account.number in roster.accounts else (*roster.sequence, account.number)
    return IdeRoster(account.number, sequence, {**roster.accounts, account.number: account})


def _differs(old: IdeLogin | None, incoming: IdeLogin) -> bool:
    """True when `old` holds a refresh token that `incoming` does not: overwriting it would drop that login."""
    return old is not None and bool(old.refresh_tokens) and old.refresh_tokens != incoming.refresh_tokens


def _is_refresh(old: IdeLogin, incoming: IdeLogin) -> bool:
    """True when `incoming` is provably the same login renewed: the same owner proof and a strictly later expiresAt."""
    if old.proof is None or old.proof != incoming.proof:
        return False
    before, after = parse_timestamp(old.expires_at), parse_timestamp(incoming.expires_at)
    return before is not None and after is not None and after > before


def _refuse_another_user(plan: _Plan, old: IdeLogin | None, live: IdeLogin, alias: str | None) -> None:
    """A login that proves to be an account (same start URL and client) but holds another refresh token, saved under
    another alias: very likely another user of the same client. Its proof is the same, so it cannot be a second
    account; saving it here would rename the first one and overwrite its login."""
    existing = plan.existing
    if alias is not None and existing is not None and existing.alias not in (None, alias) and _differs(old, live):
        raise ValidationError(_("this login matches {label}, but its refresh token is another one and --alias {alias} names someone else. "
                                "Two users of the same Kiro IDE client cannot be told apart yet, so it cannot be saved as a second "
                                "account. To refresh {label}, run add without --alias", label=label(existing), alias=alias))


def _keep_replaced(store: IdeStore, old: IdeLogin | None, live: IdeLogin, account: IdeAccount, notes: list[str] | None) -> None:
    """Before a slot is overwritten by a login with another refresh token, keep the old one in unclaimed.
    A provable refresh of the same login is not kept: the old token is superseded, and copies of it would push
    the logins of other users out of the capped unclaimed folder."""
    if old is not None and _differs(old, live) and not _is_refresh(old, live):
        stash = store.stash_unclaimed(old)
        if notes is not None:
            notes.append(_("the login that {label} held (another refresh token) was kept in unclaimed ({id})", label=label(account), id=stash.id))
            notes.extend(_("unclaimed IDE login {gone} was dropped to keep the newest ones", gone=gone) for gone in stash.pruned)


def _store_login(store: IdeStore, cache_dir: Path, live: IdeLogin, slot: int | None, alias: str | None, confirmed: IdeAccount | None,
                 notes: list[str] | None = None) -> IdeAccount:
    roster = store.load()
    plan = _plan(store, roster, live, slot)
    previous = _slot_or_none(store, plan.existing)
    _refuse_another_user(plan, previous, live, alias)
    if plan.replaced is not None and (confirmed is None or confirmed.id != plan.replaced.id):
        raise ConfigError(_("slot {slot} changed while waiting for the answer; nothing was changed, run add again", slot=slot))
    if idefiles.read_login(cache_dir).files != live.files:
        raise ValidationError(_("the IDE login changed while adding; nothing was saved, run add again"))
    account = _new_account(store, plan, live)
    placed = _place(roster, account)
    if alias is not None:
        placed = store.with_alias(placed, account.number, alias)
    _keep_replaced(store, previous, live, account, notes)
    store.write_slot(account.id, live.for_slot())
    try:
        store.save(placed)
    except BaseException:
        store.delete_slot(account.id) if previous is None else store.write_slot(account.id, previous)
        raise
    if plan.replaced is not None:
        store.delete_slot(plan.replaced.id)
    return placed.accounts[account.number]


def _slot_or_none(store: IdeStore, account: IdeAccount | None) -> IdeLogin | None:
    """The slot's login, or None when there is no account or its slot cannot be read (a repair overwrites it)."""
    if account is None:
        return None
    try:
        return store.read_slot(account)
    except KswapError:
        return None


def add_login(store: IdeStore, cache_dir: Path, *, slot: int | None = None, alias: str | None = None, confirm: Confirm | None = None,
              notes: list[str] | None = None) -> IdeAccount:
    """Save the live IDE login as an account and make it the active one; adding it again refreshes its slot.

    The same login (same proof, or the same refresh token for a login without one) updates its account and
    keeps the alias. `slot` that holds ANOTHER account asks `confirm` first; without `confirm` that is an error.
    A slot whose refresh token differs from the new login's is kept in unclaimed first (said in `notes`), and a login
    that names another alias than the account it matches while holding another refresh token is refused.
    """
    new_alias = None if alias is None else normalize_alias(alias)
    if slot is not None and not 1 <= slot <= MAX_SLOT:
        raise ValidationError(_("slot must be between 1 and {max_slot}", max_slot=MAX_SLOT))
    live = _read_live_for_add(cache_dir)
    plan = _plan(store, store.load(), live, slot)
    if plan.replaced is not None:
        _ask(_("Slot {slot} already holds {label}. Overwrite slot {slot}? [y/N]", slot=slot, label=label(plan.replaced)), confirm,
             hint=_("slot {slot} is used by another IDE account and is not overwritten without confirmation", slot=slot))
    with FileLock(paths.lock_file()):
        return _store_login(store, cache_dir, live, slot, new_alias, plan.replaced, notes)


# --- switch ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class IdeSwitchResult:
    switched: bool
    from_: IdeAccount | None
    to: IdeAccount | None
    reason: str
    message: str
    warnings: tuple[str, ...] = ()
    ide_running: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"schemaVersion": SCHEMA_VERSION, "experimental": True, "switched": self.switched,
                "from": _reference(self.from_), "to": _reference(self.to), "reason": self.reason,
                "message": self.message, "warnings": list(self.warnings), "ideRunning": self.ide_running}


def _running_warning(pids: list[int]) -> str:
    shown = ", ".join(str(p) for p in pids[:5]) + (_(" and {more} more", more=len(pids) - 5) if len(pids) > 5 else "")
    return (_("the Kiro IDE seems to be running (PID {shown}); it may keep the previous login in memory or "
              "write it back: close and open it again after the switch (not verified)", shown=shown))


def _rotate(store: IdeStore, roster: IdeRoster, current: int | None) -> IdeAccount | None:
    order = list(roster.sequence)
    start = order.index(current) + 1 if current in order else 0
    for number in [*order[start:], *order[:start]]:
        if number != current and _slot_or_none(store, roster.accounts[number]) is not None:
            return roster.accounts[number]
    return None


def _pick(store: IdeStore, roster: IdeRoster, live: IdeLogin, owner: IdeAccount | None, target: str | None) -> tuple[IdeAccount | None, str]:
    """(the account to switch to, the reason when there is none)."""
    if target is not None:
        return store.resolve(roster, target), REASON_SWITCHED
    if live.is_empty:
        return (roster.accounts[roster.active] if roster.active in roster.accounts else roster.accounts[roster.sequence[0]]), REASON_ACTIVATED
    chosen = _rotate(store, roster, owner.number if owner else roster.active)
    if chosen is None:
        return None, REASON_ONE_ACCOUNT if len(roster.accounts) == 1 else REASON_NO_TARGET
    return chosen, REASON_SWITCHED


class _Switch:
    """One switch under kswap's lock; `warnings` collects what the caller must say."""

    def __init__(self, store: IdeStore, cache_dir: Path, backups: dict[str, int]) -> None:
        self.store, self.cache_dir, self.backups = store, cache_dir, backups
        self.warnings: list[str] = []

    def keep_unsaved(self, live: IdeLogin) -> None:
        stash = self.store.stash_unclaimed(live.for_slot())
        self.warnings.append(_("the live IDE login was kept in unclaimed ({id}, under {folder})", id=stash.id, folder=self.store.root / "unclaimed"))
        self.warnings.extend(_("unclaimed IDE login {gone} was dropped to keep the newest ones", gone=gone) for gone in stash.pruned)

    def write_back(self, live: IdeLogin, owner: IdeAccount) -> None:
        """Save the live login (the IDE may have renewed it) in the owner's slot; when that is refused, keep it in unclaimed."""
        previous = self.store.read_slot(owner)
        problem = idefiles.writeback_problem(live, previous)
        if problem is None:
            _keep_replaced(self.store, previous, live, owner, self.warnings)
            self.store.write_slot(owner.id, live.for_slot())
            return
        self.warnings.append(_("the live IDE login was not saved to {label}: {problem}", label=label(owner), problem=problem))
        if live.for_slot().files != previous.files:
            self.keep_unsaved(live)

    def apply(self, wanted: IdeLogin, live: IdeLogin) -> None:
        idefiles.apply_login(self.cache_dir, wanted, live, self.store.backups_dir, keep=self.backups["backups_keep"],
                             max_age_days=self.backups["backups_max_age_days"], cipher=self.store.cipher())


def _outcome(owner: IdeAccount | None, target: IdeAccount, reason: str, run: _Switch, running: bool) -> IdeSwitchResult:
    messages = {
        REASON_SWITCHED: _("Switched to {label}", label=label(target)),
        REASON_ACTIVATED: _("Activated {label}; there was no live IDE login", label=label(target)),
        REASON_ALREADY_ACTIVE: _("{label} is already active", label=label(target)),
    }
    message = messages.get(reason) or _(_NO_SWITCH_MESSAGES[reason])
    changed = reason in (REASON_SWITCHED, REASON_ACTIVATED)
    return IdeSwitchResult(changed, owner,
                           target if reason != REASON_UNMANAGED else None, reason, message, tuple(run.warnings), running)


def _save_active(store: IdeStore, roster: IdeRoster, number: int, warnings: list[str]) -> None:
    try:
        store.save(replace(roster, active=number))
    except (KswapError, OSError) as exc:
        warnings.append(_("the IDE login was switched, but the active account could not be recorded ({exc}); the next "
                          "command finds it again", exc=exc))


def switch_to(
    store: IdeStore, cache_dir: Path, *, target: str | None = None, force: bool = False, backups_keep: int = 5,
    backups_max_age_days: int = 0, proc_root: Path = Path("/proc"),
) -> IdeSwitchResult:
    """Switch the live IDE login to `target` (a number or an alias), or to the next account.

    Errors before the first file is written leave the login and the slots as they were; an error while
    writing puts the login files back. No live login: the target (or the active account) is activated.
    A live login that no account owns is refused unless `force`, which keeps it in unclaimed first.
    """
    if not store.load().accounts:
        raise ConfigError(_("No IDE accounts are managed yet; run `kswap ide add` first"))
    pids = idefiles.ide_pids(proc_root)
    run = _Switch(store, cache_dir, {"backups_keep": backups_keep, "backups_max_age_days": backups_max_age_days})
    if pids:
        run.warnings.append(_running_warning(pids))
    with FileLock(paths.lock_file()):
        roster = store.load()
        live = idefiles.read_login(cache_dir)
        owner = owner_of_live(store, roster, live)
        picked, reason = _pick(store, roster, live, owner, target)
        if picked is None:
            return IdeSwitchResult(False, owner, None, reason, _(_NO_SWITCH_MESSAGES[reason]), tuple(run.warnings), bool(pids))
        wanted = store.read_slot(picked)
        reason = _decide(run, live, owner, picked, reason, force)
        if reason in (REASON_SWITCHED, REASON_ACTIVATED):
            run.apply(wanted, live)
        if reason != REASON_UNMANAGED and roster.active != picked.number:
            _save_active(store, roster, picked.number, run.warnings)
    return _outcome(owner, picked, reason, run, bool(pids))


def _decide(run: _Switch, live: IdeLogin, owner: IdeAccount | None, target: IdeAccount, reason: str, force: bool) -> str:
    """What the switch does with the live login: returns the reason; saves or keeps the live login first."""
    if live.is_empty:
        return REASON_ACTIVATED
    if owner is not None and owner.number == target.number:
        return REASON_ALREADY_ACTIVE
    if owner is not None:
        run.write_back(live, owner)
    elif not force:
        return REASON_UNMANAGED
    else:
        run.keep_unsaved(live)
    return reason


# --- remove ----------------------------------------------------------------------------------------------------


def _is_live_login(store: IdeStore, cache_dir: Path, account: IdeAccount) -> bool:
    """True when the login the IDE holds now may be this account's. A login that cannot be read counts as live."""
    live, _problem = _live_or_problem(cache_dir)
    if live is None:
        return True
    owner = owner_of_live(store, store.load(), live)
    return owner is not None and owner.id == account.id


def remove_account(
    store: IdeStore, cache_dir: Path, target: str, *, yes: bool = False, confirm: Confirm | None = None, confirm_active: Confirm | None = None
) -> IdeAccount:
    """Delete an account's slot and roster entry; the other accounts keep their numbers.

    `yes` skips the [y/N] question, never the reinforced one: when the account's login is the one the IDE holds now,
    its slot may be the only saved copy, and `confirm_active` must say yes.
    """
    account = store.resolve(store.load(), target)
    if not yes:
        _ask(_("Remove {label} and its saved login? [y/N]", label=label(account)), confirm, hint=_("pass --yes to remove without asking"))
    if _is_live_login(store, cache_dir, account):
        _ask(_("{label} is the login the Kiro IDE is using right now; this slot may be its only saved copy. "
               "Remove it anyway? [y/N]", label=label(account)),
             confirm_active, hint=_("the account is logged in to the IDE now; confirm explicitly (--yes does not cover the live "
                                    "login)"))
    with FileLock(paths.lock_file()):
        current = store.load()
        if current.accounts.get(account.number) != account:
            raise ConfigError(_("{label} changed while waiting; nothing was removed, run remove again", label=label(account)))
        store.save(IdeRoster(
            None if current.active == account.number else current.active,
            tuple(n for n in current.sequence if n != account.number),
            {n: a for n, a in current.accounts.items() if n != account.number},
        ))
        store.delete_slot(account.id)
    return account
