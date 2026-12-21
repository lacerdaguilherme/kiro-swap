"""login: get a new account from `kiro-cli login` without touching the live login (ST-008).

`kiro-cli login` is interactive (browser, device code), so it runs with the terminal's own
stdin/stdout/stderr: kswap never captures, parses or logs what it prints. It runs with
`XDG_DATA_HOME` pointing at a fresh private profile under kswap's scratch directory (DD-2), so the
real kiro-cli database is neither read nor written. Afterwards the account rows are read from the
profile's database, the identity from `whoami` run in that same profile, and the slot and roster
are written under kswap's lock. The profile is removed in a `finally`, so a failed or cancelled
login leaves no token on disk; profiles left by a killed kswap are swept at the start of the next
login (DD-14).

The active account is never changed here: `login` only adds or refreshes a slot.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import kirodb, paths
from .accounts import (
    _REGION_KEY,
    _START_URL_KEY,
    _find_existing,
    _Identity,
    _new_account,
    _Plan,
    _previous_rows,
    _profile_arn,
    _state_text,
    _undo_slot,
)
from .exceptions import ConfigError, KiroCliError, ValidationError
from .fsutil import FILE_MODE, ensure_dir
from .kirocli import clean_env, kiro_cli_version, whoami
from .locking import FileLock
from .models import Account, AccountRows, normalize_alias
from .store import Roster, Store

SCHEMA_VERSION = 1
SCRATCH_PREFIX = "kswap-login-"
PID_FILE = ".pid"
SOCIAL_PROVIDERS = ("google", "github")
# where kiro-cli keeps its database under its XDG data dir ([FATO] kiro-auth.md 2.6, as paths.kiro_db())
_PROFILE_DB = Path("kiro-cli") / "data.sqlite3"
# "us-east-2", "eu-west-1": a region name inside a start URL (host or `region=` query)
_REGION_IN_URL = re.compile(r"(?<![\w-])[a-z]{2}(?:-[a-z]+)+-\d(?![\w-])")

InteractiveRunner = Callable[[Sequence[str], Mapping[str, str]], int]


@dataclass(frozen=True)
class LoginResult:
    """The account that was saved, whether it is new, and non-fatal notes (never a secret)."""

    account: Account
    created: bool
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        acct = self.account
        return {
            "schemaVersion": SCHEMA_VERSION,
            "created": self.created,
            "account": {
                "number": acct.number,
                "email": acct.email,
                "alias": acct.alias,
                "startUrl": acct.start_url,
                "region": acct.region,
                "tokenType": acct.token_type,
                "kiroCliVersion": acct.kiro_cli_version,
            },
            "warnings": list(self.warnings),
        }


# --- flags -----------------------------------------------------------------------------------------


def _plain(flag: str, value: str) -> str:
    """A flag value that cannot be mistaken for another option or carry control characters."""
    if not value or value != value.strip() or value.startswith("-") or not value.isprintable():
        raise ValidationError(f"--{flag} needs a plain value (not empty, not starting with '-')")
    return value


def _provider_args(identity_provider: str | None, region: str | None, social: str | None) -> list[str]:
    args: list[str] = []
    if social is not None and identity_provider is not None:
        raise ValidationError("--social and --identity-provider cannot be used together")
    if identity_provider is not None:
        url = _plain("identity-provider", identity_provider)
        if not url.startswith("https://"):
            raise ValidationError("--identity-provider must be an https:// URL")
        if region is None and not _REGION_IN_URL.search(url):
            raise ValidationError(
                "--region is required with --identity-provider when the start URL does not carry a region"
            )
        args += ["--identity-provider", url]
    if region is not None:
        args += ["--region", _plain("region", region)]
    if social is not None:
        if social not in SOCIAL_PROVIDERS:
            raise ValidationError(f"--social must be one of: {', '.join(SOCIAL_PROVIDERS)}")
        args += ["--social", social]
    return args


def login_args(
    *, identity_provider: str | None, region: str | None, license: str | None, social: str | None, use_device_flow: bool
) -> list[str]:
    """The arguments after `kiro-cli`, validated; raises ValidationError before anything runs."""
    args = ["login"]
    if license is not None:
        args += ["--license", _plain("license", license)]
    args += _provider_args(identity_provider, region, social)
    if use_device_flow:
        args.append("--use-device-flow")
    return args


# --- the temporary profile -------------------------------------------------------------------------


def _new_profile(parent: Path) -> Path:
    """A fresh 0700 directory under `parent` holding a pid-file with this process id."""
    ensure_dir(parent)
    profile = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX, dir=parent))  # mkdtemp creates it 0700
    try:
        fd = os.open(profile / PID_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, FILE_MODE)
        with os.fdopen(fd, "w") as handle:
            handle.write(str(os.getpid()))
    except BaseException:
        _remove_profile(profile)
        raise
    return profile


def _remove_profile(profile: Path) -> bool:
    """Delete the profile tree (a symlink inside is unlinked, never followed); True when it is gone."""
    shutil.rmtree(profile, ignore_errors=True)
    return not os.path.lexists(profile)


def _owner_alive(profile: Path) -> bool:
    """Whether the kswap that made `profile` may still run. Anything unreadable counts as alive:
    kswap never deletes what it cannot vouch for. [ponytail: a reused pid keeps a stale profile
    until that process ends; the sweep is best effort]"""
    try:
        fd = os.open(profile / PID_FILE, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as handle:
            pid = int(handle.read(32))
    except (OSError, ValueError):
        return True
    if pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _sweep_one(entry: Path) -> bool:
    """Remove `entry` when it is a real directory of ours, named like a login profile, with a dead owner."""
    if not entry.name.startswith(SCRATCH_PREFIX) or entry.is_symlink() or not entry.is_dir():
        return False
    if entry.lstat().st_uid != os.getuid() or _owner_alive(entry):
        return False
    return _remove_profile(entry)


def sweep_orphans(scratch_parent: Path | None = None) -> int:
    """Delete login profiles whose kswap is gone; returns how many were removed."""
    parent = Path(scratch_parent) if scratch_parent is not None else paths.scratch_dir()
    try:
        entries = list(parent.iterdir())
    except OSError:
        return 0
    return sum(_sweep_one(entry) for entry in entries)


# --- running kiro-cli ------------------------------------------------------------------------------


def _inherit_terminal(timeout: float | None) -> InteractiveRunner:
    """Run the command attached to the user's terminal (no capture), killing it after `timeout`."""

    def run(argv: Sequence[str], env: Mapping[str, str]) -> int:
        try:
            return subprocess.run(list(argv), env=dict(env), timeout=timeout, check=False).returncode
        except subprocess.TimeoutExpired:
            raise KiroCliError(f"kiro-cli login timed out after {timeout:g}s") from None
        except OSError as exc:
            raise KiroCliError(f"cannot run kiro-cli login: {exc.strerror or exc}") from None

    return run


def _capture(profile: Path, argv: Sequence[str], cli: Path, env: Mapping[str, str], runner: InteractiveRunner):
    """Run the login in `profile`, then read the new account rows and the identity from it."""
    profile_env = clean_env(env, xdg_data_home=profile)
    code = runner(argv, profile_env)
    if code != 0:
        raise KiroCliError(f"kiro-cli login exited with code {code}; nothing was saved")
    db = profile / _PROFILE_DB
    rows = kirodb.read_account_rows(db) if db.is_file() else AccountRows()
    token_type = rows.token_type  # None: no login; two types: MixedTokenTypes
    if token_type is None:
        raise KiroCliError("kiro-cli login did not finish: no login was created; nothing was saved")
    kirodb.validate_rows(rows)
    who = whoami(cli, profile_env)
    if not who.email:
        raise ValidationError(
            "kiro-cli whoami gave no e-mail for the new login (no network?); nothing was saved, try again online"
        )
    ident = _Identity(
        email=who.email,
        start_url=who.start_url or _state_text(rows, _START_URL_KEY),
        region=who.region or _state_text(rows, _REGION_KEY),
        profile_arn=_profile_arn(rows),
        fingerprint=rows.fingerprint,
        token_type=token_type,
        kiro_cli_version=kiro_cli_version(cli, profile_env),
    )
    return rows, ident


# --- recording the account -------------------------------------------------------------------------


def _same_account(slot: Account, ident: _Identity) -> bool:
    """The proof of DD-3: same fingerprint, or same e-mail (any case) and start URL.

    A new login makes a new OIDC client, so the fingerprint usually differs and the e-mail and
    start URL carry the proof.
    """
    if slot.fingerprint is not None and slot.fingerprint == ident.fingerprint:
        return True
    return slot.email.lower() == ident.email.lower() and slot.start_url == ident.start_url


def _resolve_target(store: Store, target: str | None, alias: str | None) -> Account | None:
    """The account `login ALVO` must renew; its alias request is checked now, before a login is spent."""
    if target is None:
        return None
    roster = store.load()
    account = store.resolve(roster, target)
    if alias is not None:
        store.set_alias(roster, account.number, alias)  # raises ConfigError when another account has it
    return account


def _place(roster: Roster, account: Account) -> Roster:
    """The roster with `account` in its number; a new number goes last. The active account is kept."""
    sequence = roster.sequence if account.number in roster.accounts else (*roster.sequence, account.number)
    return replace(roster, sequence=sequence, accounts={**roster.accounts, account.number: account})


def _checked_slot(roster: Roster, target: Account, ident: _Identity) -> Account:
    """Under the lock: the target is still the same slot and the login that came back is its account."""
    current = roster.accounts.get(target.number)
    if current is None or current.id != target.id:
        raise ConfigError(f"account {target.number} changed while logging in; nothing was changed, run login again")
    if not _same_account(current, ident):
        raise ConfigError(
            f"kiro-cli logged in a different account ({ident.email}) than slot {current.number}; nothing was changed"
        )
    return current


def _record(store: Store, target: Account | None, ident: _Identity, rows: AccountRows, alias: str | None):
    """Write the slot, then the roster, under the lock; the slot is put back if the roster fails."""
    with FileLock(paths.lock_file()):
        roster = store.load()
        if target is not None:
            existing = _checked_slot(roster, target, ident)
        else:
            existing = _find_existing(store, roster, ident)
        if existing is not None and existing.email.lower() == ident.email.lower():
            ident = replace(ident, email=existing.email)  # a case-only difference is not a change
        number = existing.number if existing is not None else store.next_number(roster)
        placed = _place(roster, _new_account(store, _Plan(number, existing, None), ident))
        if alias is not None:
            placed = store.set_alias(placed, number, alias)
        account = placed.accounts[number]
        previous = _previous_rows(store, existing)
        store.write_slot(account.id, rows)
        try:
            store.save(placed)
        except BaseException:
            _undo_slot(store, account, previous)
            raise
    return account, existing is None


def run_login(
    store: Store,
    target: str | None = None,
    *,
    cli: Path,
    env: Mapping[str, str],
    identity_provider: str | None = None,
    region: str | None = None,
    license: str | None = None,
    social: str | None = None,
    use_device_flow: bool = False,
    alias: str | None = None,
    scratch_parent: Path | None = None,
    timeout: float | None = None,
    interactive_runner: InteractiveRunner | None = None,
) -> LoginResult:
    """Log in to another account in a temporary profile and save it as a slot (UC-02).

    Everything that can be checked (flags, alias, target) is checked before the profile exists.
    With `target` the account that comes back must be the target's, else nothing changes; without
    it a known account (same fingerprint, or e-mail and start URL) is refreshed, any other is added.
    The active account and the real kiro-cli database are never touched.
    """
    args = login_args(
        identity_provider=identity_provider, region=region, license=license, social=social, use_device_flow=use_device_flow
    )
    new_alias = None if alias is None else normalize_alias(alias)
    target_account = _resolve_target(store, target, new_alias)
    parent = Path(scratch_parent) if scratch_parent is not None else paths.scratch_dir()
    sweep_orphans(parent)
    runner = interactive_runner if interactive_runner is not None else _inherit_terminal(timeout)
    profile = _new_profile(parent)
    try:
        rows, ident = _capture(profile, [str(cli), *args], cli, env, runner)
        account, created = _record(store, target_account, ident, rows, new_alias)
    finally:
        removed = _remove_profile(profile)
    note = () if removed else (f"could not remove the temporary profile {profile}; delete it by hand",)
    return LoginResult(account=account, created=created, warnings=note)
