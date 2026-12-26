"""switch_to: change the live kiro-cli login to another account without losing either (ST-003).

Order of a switch (cp-analysis-design.md, Design Model and DD-3..DD-6):

1. pick the target (explicit, or by strategy) and detect a running kiro-cli;
2. read the live login's identity, then `whoami` outside every lock (network); `whoami` is only
   a witness: its e-mail counts as proof only while the live login still has the identity read
   just before it, an unreadable e-mail means "not verifiable", and kswap never runs
   `kiro-cli logout`;
3. under kswap's file lock, re-read the roster and open one SQLite transaction (kirodb) in which
   `_Decision` reads the live login, proves who owns it (ownership.find_owner), saves it back to
   that owner's slot when that is safe, and returns the target slot's rows; kirodb reads the
   result back before COMMIT;
4. record the new active account (a failure here is a warning: the database already switched) and
   run `whoami` once more, only to warn.

Nothing here prints or logs a token: warnings and messages name slots and keys only.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Mapping

from . import paths, runs
from .exceptions import ConfigError, EmptyLiveLogin, KiroCliError, KiroCliRunning, KswapError
from .kirocli import WhoAmI, running_pids, whoami
from .kirodb import SwapResult, read_account_rows, swap_account_rows
from .locking import FileLock
from .models import REGISTRATION_KEY, Account, AccountRows, Usage
from .ownership import LoginIdentity, find_owner, live_identity, owner_of_live, writeback_problem
from .store import UNCLAIMED_CAP, Roster, Store
from .textsafe import printable
from .strategy import (
    REASON_ALREADY_ACTIVE,
    REASON_EXHAUSTED,
    REASON_NO_TARGET,
    REASON_ONE_ACCOUNT,
    REASON_SWITCHED,
    best,
    next_available,
    rotate,
)
from .usage import parse_timestamp
from .i18n import N_, _

SCHEMA_VERSION = 1
STRATEGIES = ("rotate", "best", "next-available")
STRATEGY_DIRECT = "direct"
REASON_ACTIVATED = "activated"
REASON_UNMANAGED = "unmanaged-account"
DEFAULT_TTL_SECONDS = 300.0

_NO_SWITCH_MESSAGES = {  # msgids: `_()` translates them where they are shown
    REASON_ONE_ACCOUNT: N_("Only one account is managed; there is nothing to switch to"),
    REASON_NO_TARGET: N_("No other enabled account has a stored login"),
    REASON_EXHAUSTED: N_("Every candidate account is out of credits"),
    REASON_UNMANAGED: N_(
        "The live login does not belong to any managed account; nothing was changed. "
        "Run `kswap add` to keep it, or switch with --force to replace it"
    ),
}


@dataclass(frozen=True)
class SwitchResult:
    """What a switch did, or why it did nothing. `to_dict()` is the `switch --json` payload."""

    switched: bool
    from_: Account | None
    to: Account | None
    strategy: str
    reason: str
    message: str
    warnings: tuple[str, ...] = ()
    kiro_cli_running: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "switched": self.switched,
            "from": _ref(self.from_),
            "to": _ref(self.to),
            "strategy": self.strategy,
            "reason": self.reason,
            "message": self.message,
            "warnings": list(self.warnings),
            "kiroCliRunning": self.kiro_cli_running,
        }


def _ref(account: Account | None) -> dict[str, Any] | None:
    return None if account is None else {"number": account.number, "email": account.email}


# --- choosing the target ----------------------------------------------------------------------


@dataclass(frozen=True)
class _Pick:
    account: Account | None
    reason: str
    strategy: str


def has_login(store: Store, account: Account) -> bool:
    """True when the account's slot holds a token (an unreadable slot is not switchable).

    No passphrase, or a wrong one, is raised: it is not that the account has no login."""
    store.cipher()
    try:
        return store.read_slot(account).token_type is not None
    except KswapError:
        return False


def _choose(store: Store, roster: Roster, active: int | None, name: str, usages: Mapping[int, Usage], ttl: float, now: datetime) -> _Pick:
    accounts = [roster.accounts[n] for n in roster.sequence]
    busy = runs.busy_accounts(roster) - {active}  # the active one is judged when the switch starts

    def has_credential(account: Account) -> bool:
        return has_login(store, account)

    if name == "rotate":
        choice = rotate(accounts, active, has_credential=has_credential, exclude=busy)
    else:
        pick = best if name == "best" else next_available
        choice = pick(accounts, active, usages, has_credential=has_credential, now=now, ttl_seconds=ttl, exclude=busy)
    return _Pick(choice.account, choice.reason, name)


def _first_to_activate(roster: Roster) -> Account:
    """With no live login: the active account, else the first of the sequence."""
    if roster.active in roster.accounts:
        return roster.accounts[roster.active]
    return roster.accounts[roster.sequence[0]]


def _active_number(roster: Roster, live: AccountRows) -> int | None:
    """The account the live login belongs to (its fingerprint), else the roster's active one: after
    a crash between the COMMIT and the save of `active`, or a `kiro-cli login` made outside kswap,
    the roster's own record is the one that can be stale."""
    owner = owner_of_live(roster, live)
    return owner.number if owner is not None else roster.active


def _pick(
    store: Store, roster: Roster, live: AccountRows, target: str | None, name: str,
    usages: Mapping[int, Usage], ttl: float, now: datetime,
) -> _Pick:
    if target is not None:
        return _Pick(store.resolve(roster, target), REASON_SWITCHED, STRATEGY_DIRECT)
    if live.token_type is None:
        return _Pick(_first_to_activate(roster), REASON_ACTIVATED, name)
    return _choose(store, roster, _active_number(roster, live), name, usages, ttl, now)


# --- the decision that runs inside the transaction ----------------------------------------------


class _Decision:
    """The `decide` callable of kirodb.swap_account_rows: records what it decided for the caller.

    `seen` is the identity of the live login read just before `whoami` ran. `whoami` described that
    login, so its e-mail and start URL are used as proof only when the login read inside the
    transaction still has the same identity; if another account logged in meanwhile, only the
    fingerprint can prove an owner.
    """

    def __init__(self, store: Store, roster: Roster, target: Account, who: WhoAmI, seen: LoginIdentity, force: bool) -> None:
        self.store, self.roster, self.target, self.who, self.seen, self.force = store, roster, target, who, seen, force
        self.reason = REASON_SWITCHED
        self.owner: Account | None = None
        self.warnings: list[str] = []

    def __call__(self, live: AccountRows) -> AccountRows | None:
        """Nothing is written (slot, unclaimed, database) before every account involved is known to be free."""
        if live.token_type is None:
            rows = self._target_rows(no_login=True)
            self.reason = REASON_ACTIVATED
            return rows
        return self._forced(live) if self.force else self._proven(live)

    def _forced(self, live: AccountRows) -> AccountRows | None:
        if self._is_target(live):
            return self._already_active(self.target)
        leaving = owner_of_live(self.roster, live)
        if leaving is not None:
            runs.ensure_free(leaving)  # its `kswap run` (live mode) reads this very login
        rows = self._target_rows(no_login=False)
        self._keep_unsaved(live, rows)
        return rows

    def _proven(self, live: AccountRows) -> AccountRows | None:
        self.owner = self._prove_owner(live)
        if self.owner is None:
            self.reason = REASON_UNMANAGED
            return None
        if self.owner.number == self.target.number:
            return self._already_active(self.owner)
        runs.ensure_free(self.owner)
        rows = self._target_rows(no_login=False)
        self._write_back(live, self.owner, rows)
        return rows

    def _prove_owner(self, live: AccountRows) -> Account | None:
        who = self.who if live_identity(live) == self.seen else WhoAmI(None, None, None, None)
        return find_owner(self.roster, fingerprint=live.fingerprint, email=who.email, start_url=who.start_url)

    def _is_target(self, live: AccountRows) -> bool:
        """--force to the account that is already live (same fingerprint) must not swap in an older token."""
        return self.target.fingerprint is not None and live.fingerprint == self.target.fingerprint

    def _already_active(self, owner: Account) -> None:
        self.owner = owner
        self.reason = REASON_ALREADY_ACTIVE

    def _target_rows(self, *, no_login: bool) -> AccountRows:
        runs.ensure_free(self.target)  # a `kswap run` of the target is using its refresh token
        self.warnings.extend(runs.reconcile(self.store, self.target))  # a killed run's newer token first
        rows = self.store.read_slot(self.target)
        if rows.token_type is not None:
            return rows
        problem = _("account {number} has no stored login", number=self.target.number)
        if no_login:
            raise EmptyLiveLogin(_("{problem} and there is no live login to activate instead", problem=problem))
        raise ConfigError(problem)

    def _keep_unsaved(self, live: AccountRows, target_rows: AccountRows) -> None:
        """A login that no slot will hold and that the switch overwrites is kept in unclaimed (DD-5):
        `--force` skips the write-back, and a refused write-back leaves the live login unsaved."""
        if live.auth_kv == target_rows.auth_kv:
            return
        stash = self.store.stash_unclaimed_report(live)
        self.warnings.append(_("the live login was kept in unclaimed ({id})", id=stash.id))
        self.warnings.extend(_("unclaimed login {gone} was dropped to keep {unclaimed_cap}", gone=gone, unclaimed_cap=UNCLAIMED_CAP) for gone in stash.pruned)

    def _write_back(self, live: AccountRows, owner: Account, target_rows: AccountRows) -> None:
        """Save the live login (possibly refreshed by kiro-cli) in the owner's slot, before the COMMIT.

        When that is refused the live login is about to be overwritten: unless the slot already
        holds it, it is kept in unclaimed, so the (maybe rotated) refresh token is not lost."""
        previous = self.store.read_slot(owner)
        problem = writeback_problem(live, previous)
        if problem is not None:
            self.warnings.append(_("the live login was not saved to account {number}: {problem}", number=owner.number, problem=problem))
            if live.auth_kv != previous.auth_kv:
                self._keep_unsaved(live, target_rows)
            return
        if live.fingerprint == owner.fingerprint:
            self.store.write_slot(owner.id, live)
            return
        # a new `kiro-cli login` of the same account has a new client_id: the roster must follow the slot
        self.store.mark_pending(owner.id, live.fingerprint)  # a kill in between is made good by the next command
        self.store.write_slot(owner.id, live)
        updated = replace(self.roster, accounts={**self.roster.accounts, owner.number: replace(owner, fingerprint=live.fingerprint)})
        try:
            self.store.save(updated)
        except BaseException:
            self.store.write_slot(owner.id, previous)
            self.store.clear_pending(owner.id)
            raise
        self.store.clear_pending(owner.id)
        self.roster = updated


# --- the public entry point ---------------------------------------------------------------------


def _whoami_or_unknown(cli, env: Mapping[str, str], warnings: list[str]) -> WhoAmI:
    """whoami never decides anything: a failure only means the e-mail cannot be verified."""
    try:
        return whoami(cli, env)
    except KiroCliError as exc:
        warnings.append(_("kiro-cli whoami failed ({exc}); the e-mail could not be verified", exc=exc))
        return WhoAmI(None, None, None, None)


def _same_account(roster: Roster, picked: Account) -> Account:
    current = roster.accounts.get(picked.number)
    if current is None or current.id != picked.id:
        raise ConfigError(_("the accounts changed while switching; nothing was changed, run the command again"))
    return current


def _running_warning(pids: list[int]) -> str:
    listed = ", ".join(str(p) for p in pids)
    return _("kiro-cli is running (PID {listed}); it may keep using the previous login (not verified, POC-3)", listed=listed)


def _final_reason(reason: str, swap: SwapResult) -> str:
    """A switch whose rows were already in place is reported as already-active."""
    if reason in (REASON_SWITCHED, REASON_ACTIVATED) and not swap.changed:
        return REASON_ALREADY_ACTIVE
    return reason


def _message(reason: str, target: Account) -> str:
    label = printable(_("account {number} ({email})", number=target.number, email=target.email))
    return {
        REASON_SWITCHED: _("Switched to {label}", label=label),
        REASON_ACTIVATED: _("Activated {label}; there was no live login", label=label),
        REASON_ALREADY_ACTIVE: _("Account {number} ({email}) is already active", number=target.number, email=printable(target.email)),
    }.get(reason) or _(_NO_SWITCH_MESSAGES[reason])


def _save_active(store: Store, roster: Roster, number: int, warnings: list[str]) -> None:
    """Record the active account. The database has already switched, so a failure here is a warning:
    the live login's fingerprint finds its owner anyway, and the next command repairs `active`."""
    try:
        store.save(replace(roster, active=number))
    except (KswapError, OSError) as exc:
        warnings.append(
            _("the login was switched, but the active account in sequence.json could not be updated ({exc}); "
              "the next kswap command repairs it", exc=exc)
        )


def _perform(
    store: Store, picked: Account, who: WhoAmI, seen: LoginIdentity, force: bool, backups: Mapping[str, Any]
) -> tuple[Account, _Decision, str]:
    """Under the file lock: one transaction, then the roster's active account."""
    with FileLock(paths.lock_file()):
        roster = store.load()
        target = _same_account(roster, picked)
        decision = _Decision(store, roster, target, who, seen, force)
        swap = swap_account_rows(paths.kiro_db(), decision, backup_dir=paths.backups_dir(), backups_cipher=store.cipher(), **backups)
        reason = _final_reason(decision.reason, swap)
        roster = decision.roster
        if reason != REASON_UNMANAGED and roster.active != target.number:
            _save_active(store, roster, target.number, decision.warnings)
    return target, decision, reason


def switch_to(
    store: Store,
    *,
    target: str | None = None,
    force: bool = False,
    strategy: str = "rotate",
    require_idle: bool = False,
    ttl: float = DEFAULT_TTL_SECONDS,
    usages: Mapping[int, Usage] | None = None,
    backups_keep: int = 5,
    backups_mode: str = "full",
    backups_max_age_days: int = 0,
    cli,
    env: Mapping[str, str],
    now: datetime | None = None,
) -> SwitchResult:
    """Switch the live login to `target` (NUM, alias or e-mail), or to the one `strategy` picks.

    `usages` (account number -> Usage) comes from the caller; this module never reads credits.
    A no-op returns switched=False with a reason. Errors before the COMMIT (ConfigError, StoreError,
    DbError, SwitchVerifyError, KiroCliRunning, ...) leave the live login, the slots and the roster
    as they were. The COMMIT is the point of no return: recording the new active account comes
    after it, and if that write fails the switch stands, a warning says so, and the live login's
    owner (found by fingerprint) is what later commands go by. Without `target`, rotate/best/
    next-available start from the owner of the live login, not from the roster's possibly stale
    `active`. `--force` to the account that is already live is a no-op (`already-active`).
    """
    if strategy not in STRATEGIES:
        raise ConfigError(_("unknown strategy {strategy!r}; use one of {items}", strategy=strategy, items=', '.join(STRATEGIES)))
    roster = store.load()
    if not roster.accounts:
        raise ConfigError(_("No accounts are managed yet; run `kswap add` first"))
    live = read_account_rows(paths.kiro_db())
    seen = live_identity(live)
    pick = _pick(store, roster, live, target, strategy, usages or {}, ttl, now or datetime.now(timezone.utc))
    pids = running_pids(cli)
    if pids and require_idle and pick.account is not None:
        raise KiroCliRunning(_("kiro-cli is running (PID {items}) and --require-idle was given; nothing was changed", items=', '.join(map(str, pids))))
    warnings = [_running_warning(pids)] if pids else []
    running = bool(pids)
    active = _active_number(roster, live)
    if pick.account is None:
        return _no_target(roster, active, pick, warnings, running)

    who = _whoami_or_unknown(cli, env, warnings)
    chosen, decision, reason = _perform(store, pick.account, who, seen, force,
                                              {"backups_keep": backups_keep, "backups_mode": backups_mode, "backups_max_age_days": backups_max_age_days})
    warnings.extend(decision.warnings)
    if switched := reason in (REASON_SWITCHED, REASON_ACTIVATED):
        _warn_if_whoami_disagrees(cli, env, chosen, warnings)
    leaving = decision.owner or (roster.accounts.get(active) if reason == REASON_SWITCHED else None)
    return SwitchResult(switched, leaving, chosen, pick.strategy, reason, _message(reason, chosen), tuple(warnings), running)


def _no_target(roster: Roster, active: int | None, pick: _Pick, warnings: list[str], running: bool) -> SwitchResult:
    current = roster.accounts.get(active) if active is not None else None
    return SwitchResult(False, current, None, pick.strategy, pick.reason, _(_NO_SWITCH_MESSAGES[pick.reason]), tuple(warnings), running)


def _warn_if_whoami_disagrees(cli, env: Mapping[str, str], target: Account, warnings: list[str]) -> None:
    """DD-6: the informative check after the switch; a mismatch warns and never rolls back."""
    seen = _whoami_or_unknown(cli, env, warnings)
    if seen.email and seen.email.lower() != target.email.lower():
        warnings.append(_("kiro-cli whoami reports {reported} but account {number} is {saved}",
                          reported=printable(seen.email), number=target.number, saved=printable(target.email)))
