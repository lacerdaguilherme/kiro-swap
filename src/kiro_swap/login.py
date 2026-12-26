"""login: get a new account from `kiro-cli login` without touching the live login (ST-008).

`kiro-cli login` is interactive (browser, device code), so it runs with the terminal's own
stdin/stdout/stderr: kswap never captures, parses or logs what it prints. It runs with
`XDG_DATA_HOME` pointing at a fresh private profile under kswap's scratch directory (DD-2), so the
real kiro-cli database is neither read nor written. Afterwards the account rows are read from the
profile's database, the identity from `whoami` run in that same profile, and the slot and roster
are written under kswap's lock. The profile is removed in a `finally`; while the login runs,
SIGTERM and SIGHUP end it as SystemExit so that `finally` runs too, and a failed, cancelled or
terminated login leaves no token on disk. Only a hard kill (SIGKILL, power loss) leaves a profile:
its pid-file holds the pid and the process start time, and the sweep at the start of the next
login deletes the profiles whose pid is gone or now belongs to another process (DD-14).

The active account is never changed here: `login` only adds or refreshes a slot.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence
from urllib.parse import parse_qs, urlsplit

from . import kirodb, paths
from .accounts import Identity, Plan, commit_login, find_existing, new_account
from .exceptions import ConfigError, KiroCliError, ValidationError
from .fsutil import FILE_MODE, ensure_dir
from .kirocli import clean_env, kiro_cli_version, whoami
from .locking import FileLock
from .models import Account, AccountRows, normalize_alias
from .ownership import REGION_KEY, START_URL_KEY, profile_arn, same_account, state_text
from .store import Roster, Store
from .textsafe import printable
from .i18n import _

SCHEMA_VERSION = 1
SCRATCH_PREFIX = "kswap-login-"
PID_FILE = ".pid"
SOCIAL_PROVIDERS = ("google", "github")
# where kiro-cli keeps its database under its XDG data dir (as paths.kiro_db())
_PROFILE_DB = Path("kiro-cli") / "data.sqlite3"
# "us-east-2", "eu-west-1": a real AWS region name; `my-org-prod-1` is not one
_REGION_NAME = re.compile(r"(?:af|ap|ca|cn|eu|il|me|mx|sa|us)-(?:gov-)?[a-z]+-\d")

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
        raise ValidationError(_("--{flag} needs a plain value (not empty, not starting with '-')", flag=flag))
    return value


def _url_has_region(url: str) -> bool:
    """A region name as a whole host label (`...us-east-1.awsapps.com`) or as a `region=` value in the query or after the `#/?`."""
    parts = urlsplit(url)
    labels = (parts.hostname or "").split(".")
    queried = [*parse_qs(parts.query).get("region", []), *parse_qs(parts.fragment.partition("?")[2]).get("region", [])]
    return any(_REGION_NAME.fullmatch(text) for text in (*labels, *queried))


def _provider_args(identity_provider: str | None, region: str | None, social: str | None) -> list[str]:
    args: list[str] = []
    if social is not None and identity_provider is not None:
        raise ValidationError(_("--social and --identity-provider cannot be used together"))
    if identity_provider is not None:
        url = _plain("identity-provider", identity_provider)
        if not url.startswith("https://"):
            raise ValidationError(_("--identity-provider must be an https:// URL"))
        if region is None and not _url_has_region(url):
            raise ValidationError(
                _("--region is required with --identity-provider when the start URL does not carry a region")
            )
        args += ["--identity-provider", url]
    if region is not None:
        args += ["--region", _plain("region", region)]
    if social is not None:
        if social not in SOCIAL_PROVIDERS:
            raise ValidationError(_("--social must be one of: {items}", items=', '.join(SOCIAL_PROVIDERS)))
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


def _start_time(pid: int) -> str | None:
    """Field 22 of /proc/<pid>/stat (the process start, in clock ticks since boot); None off Linux or when gone."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = stat.rpartition(")")[2].split()  # the name (field 2) may hold spaces and ")": cut after the last one
    return fields[19] if len(fields) > 19 else None


def _new_profile(parent: Path) -> Path:
    """A fresh 0700 directory under `parent` holding a pid-file with this process id and its start time."""
    ensure_dir(parent)
    profile = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX, dir=parent))  # mkdtemp creates it 0700
    try:
        fd = os.open(profile / PID_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, FILE_MODE)
        with os.fdopen(fd, "w") as handle:
            handle.write(" ".join(filter(None, (str(os.getpid()), _start_time(os.getpid())))))
    except BaseException:
        _remove_profile(profile)
        raise
    return profile


def _remove_profile(profile: Path) -> bool:
    """Delete the profile tree (a symlink inside is unlinked, never followed); True when it is gone."""
    shutil.rmtree(profile, ignore_errors=True)
    return not os.path.lexists(profile)


def _owner_alive(profile: Path) -> bool:
    """Whether the kswap that made `profile` may still run: its pid exists AND has the start time the
    pid-file recorded (a reused pid is another process). Anything unreadable counts as alive: kswap
    never deletes what it cannot vouch for. Where /proc cannot tell (not Linux), the pid decides."""
    try:
        fd = os.open(profile / PID_FILE, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as handle:
            text = handle.read(64).split()
        pid = int(text[0])
    except (OSError, ValueError, IndexError):
        return True
    if pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    now = _start_time(pid)
    recorded = text[1] if len(text) > 1 else None
    return now is None or now == recorded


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


def _inherit_terminal(timeout: float | None, cwd: Path) -> InteractiveRunner:
    """Run the command attached to the user's terminal (no capture) in `cwd` (the private profile,
    never the directory kswap was started in), killing it after `timeout`."""

    def run(argv: Sequence[str], env: Mapping[str, str]) -> int:
        try:
            return subprocess.run(list(argv), env=dict(env), cwd=cwd, timeout=timeout, check=False).returncode
        except subprocess.TimeoutExpired:
            raise KiroCliError(_("kiro-cli login timed out after {timeout:g}s", timeout=timeout)) from None
        except OSError as exc:
            raise KiroCliError(_("cannot run kiro-cli login: {strerror}", strerror=exc.strerror or exc)) from None

    return run


def _capture(profile: Path, argv: Sequence[str], cli: Path, env: Mapping[str, str], runner: InteractiveRunner):
    """Run the login in `profile`, then read the new account rows and the identity from it."""
    profile_env = clean_env(env, xdg_data_home=profile)
    code = runner(argv, profile_env)
    if code != 0:
        raise KiroCliError(_("kiro-cli login exited with code {code}; nothing was saved", code=code))
    db = profile / _PROFILE_DB
    rows = kirodb.read_account_rows(db) if db.is_file() else AccountRows()
    token_type = rows.token_type  # None: no login; two types: MixedTokenTypes
    if token_type is None:
        raise KiroCliError(_("kiro-cli login did not finish: no login was created; nothing was saved"))
    kirodb.validate_rows(rows)
    who = whoami(cli, profile_env)
    if not who.email:
        raise ValidationError(
            _("kiro-cli whoami gave no e-mail for the new login (no network?); nothing was saved, try again online")
        )
    ident = Identity(
        email=who.email,
        start_url=who.start_url or state_text(rows, START_URL_KEY),
        region=who.region or state_text(rows, REGION_KEY),
        profile_arn=profile_arn(rows),
        fingerprint=rows.fingerprint,
        token_type=token_type,
        kiro_cli_version=kiro_cli_version(cli, profile_env),
    )
    return rows, ident


# --- recording the account -------------------------------------------------------------------------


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


def _checked_slot(roster: Roster, target: Account, ident: Identity) -> Account:
    """Under the lock: the target is still the same slot and the login that came back is its account."""
    current = roster.accounts.get(target.number)
    if current is None or current.id != target.id:
        raise ConfigError(_("account {number} changed while logging in; nothing was changed, run login again", number=target.number))
    if not same_account(current, fingerprint=ident.fingerprint, email=ident.email, start_url=ident.start_url):
        raise ConfigError(
            _("kiro-cli logged in a different account ({email}) than slot {number}; nothing was changed",
              email=printable(ident.email), number=current.number)
        )
    return current


def _record(store: Store, target: Account | None, ident: Identity, rows: AccountRows, alias: str | None):
    """Write the slot, then the roster, under the lock; the slot is put back if the roster fails."""
    with FileLock(paths.lock_file()):
        roster = store.load()
        if target is not None:
            existing = _checked_slot(roster, target, ident)
        else:
            existing = find_existing(roster, ident)
        if existing is not None and existing.email.lower() == ident.email.lower():
            ident = replace(ident, email=existing.email)  # a case-only difference is not a change
        number = existing.number if existing is not None else store.next_number(roster)
        placed = _place(roster, new_account(store, Plan(number, existing, None), ident))
        if alias is not None:
            placed = store.set_alias(placed, number, alias)
        account = placed.accounts[number]
        commit_login(store, account, placed, rows, existing)
    return account, existing is None


@contextlib.contextmanager
def _signals_unwind() -> Iterator[None]:
    """While a login runs, SIGTERM and SIGHUP (terminal closed) end as SystemExit, so the `finally`
    that deletes the profile with the new token runs; the old handlers come back afterwards.
    Signals can only be handled in the main thread; elsewhere this does nothing."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def unwind(signum: int, frame: object) -> None:
        raise SystemExit(128 + signum)

    previous = {sig: signal.signal(sig, unwind) for sig in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler if handler is not None else signal.SIG_DFL)


def _login_in_profile(
    store: Store, target: Account | None, args: list[str], cli: Path, env: Mapping[str, str],
    runner: InteractiveRunner | None, timeout: float | None, parent: Path, alias: str | None,
) -> LoginResult:
    """Run the login in a new profile and record it; the profile is deleted whatever happens."""
    failed = True
    with _signals_unwind():
        profile = _new_profile(parent)
        try:
            run = runner if runner is not None else _inherit_terminal(timeout, profile)
            rows, ident = _capture(profile, [str(cli), *args], cli, env, run)
            account, created = _record(store, target, ident, rows, alias)
            failed = False
        finally:
            removed = _remove_profile(profile)
            if failed and not removed:
                print(_("kswap: could not remove the temporary login profile {profile}; delete it by hand", profile=profile), file=sys.stderr)
    note = () if removed else (_("could not remove the temporary profile {profile}; delete it by hand", profile=profile),)
    return LoginResult(account=account, created=created, warnings=note)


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
    return _login_in_profile(store, target_account, args, cli, env, interactive_runner, timeout, parent, new_alias)
