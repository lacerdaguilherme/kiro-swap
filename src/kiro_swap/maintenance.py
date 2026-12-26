"""unclaimed logins, purge and upgrade (UC-11, UC-12, FR-10).

purge removes only what kswap itself keeps, from an explicit list; it never touches
the kiro-cli database or any other kiro-cli file, and never follows a symlink.
upgrade runs `uv tool upgrade` or `pipx upgrade` for the kiro-swap package.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from . import kirocli, paths, runs
from .exceptions import ConfigError, ValidationError
from .locking import FileLock
from .store import Store
from .i18n import _

PACKAGE = "kiro-swap"
PROBE_TIMEOUT = 30

# Everything kswap writes under its data root, oldest-to-newest risk first: the roster goes
# before the slots it names, the backups last. `profiles` holds a copy of the login of every account that
# `kswap run` used; `ide` holds the roster, slots, unclaimed logins and backups of the Kiro IDE accounts
# (the IDE's own login files in ~/.aws/sso/cache are never touched). `.lock` stays: another kswap may hold it.
PURGE_TARGETS: tuple[str, ...] = (
    "sequence.json", "maps.json", "profiles", "credentials", "unclaimed", "pending", "cache", "scratch", "settings.json", "backups", "ide", "encryption.json",
)


@dataclass(frozen=True)
class PurgeSummary:
    removed: tuple[str, ...]
    declined: bool = False


# --- unclaimed -------------------------------------------------------------------------


def unclaimed_list(store: Store) -> list[dict[str, Any]]:
    """Metadata of each stashed login (id, savedAt, fingerprint, token types, key names): no values."""
    return store.list_unclaimed()


def unclaimed_purge(store: Store, uid: str) -> None:
    store.purge_unclaimed(uid)


# --- purge -----------------------------------------------------------------------------


def _present(root: Path) -> list[Path]:
    """Targets that exist, a dangling symlink included."""
    return [p for p in (root / name for name in PURGE_TARGETS) if p.exists() or p.is_symlink()]


def _refuse_if_it_holds_the_kiro_database(targets: list[Path]) -> None:
    db = paths.kiro_db().resolve()
    for target in targets:
        if target.is_dir() and not target.is_symlink() and db.is_relative_to(target.resolve()):
            raise ValidationError(_("refusing to purge: the kiro-cli database {db} is inside {target}", db=db, target=target))


def _refuse_a_root_of_another_user(root: Path) -> None:
    """KSWAP_HOME may point at a shared or foreign folder: purge deletes only what the current user owns the folder of."""
    if root.exists() and root.stat().st_uid != os.getuid():
        raise ValidationError(_("refusing to purge: {root} is not owned by you (KSWAP_HOME points at another user's folder); "
                                "nothing was removed", root=root))


def _refuse_if_a_run_is_in_progress() -> None:
    """A run's profile is in use and its lock file must outlive it: purge waits for the run to end."""
    pids = runs.runs_in_progress()
    if pids:
        who = ", ".join(_("PID {pid}", pid=pid) if pid else _("PID unknown") for pid in pids)
        raise ValidationError(_("refusing to purge: a `kswap run` is in progress ({who}); nothing was removed. Wait for it to end", who=who))


def _remove(target: Path) -> None:
    """A symlink is unlinked (never its target); rmtree unlinks links inside a folder, it does not follow them."""
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target)
    else:
        target.unlink()


def purge_all(
    store: Store,
    *,
    yes: bool,
    confirm: Callable[[str], bool] | None,
) -> PurgeSummary:
    """Delete kswap's own data. Without `yes`, `confirm(message)` must say True; with neither, ValidationError."""
    if not yes and confirm is None:
        raise ValidationError(_("purge needs a confirmation: pass --yes when there is no terminal to ask on"))
    _refuse_a_root_of_another_user(store.root)
    targets = _present(store.root)
    if not targets:
        return PurgeSummary(())
    _refuse_if_it_holds_the_kiro_database(targets)
    _refuse_if_a_run_is_in_progress()
    if not yes:
        names = ", ".join(t.name for t in targets)
        message = (
            _("Remove kswap's data under {root}: {names}. The kiro-cli login ({kiro_db}) is not touched. "
              "Continue? [y/N]", root=store.root, names=names, kiro_db=paths.kiro_db())
        )
        if not confirm(message):
            return PurgeSummary((), declined=True)
    removed: list[str] = []
    failed: list[str] = []
    with FileLock(paths.lock_file()):
        now = _present(store.root)  # again under the lock: another kswap may have changed it
        _refuse_if_a_run_is_in_progress()  # a run may have started while the question was open
        for target in now:
            try:
                _remove(target)
            except OSError as exc:  # keep going: the roster is probably gone already, say what is left
                failed.append(f"{target.name} ({exc.strerror or type(exc).__name__})")
            else:
                removed.append(target.name)
    if failed:
        raise ValidationError(_("purge was partial; removed: {removed}; could not remove: {failed}",
                                removed=", ".join(removed) or _("nothing"), failed=", ".join(failed)))
    return PurgeSummary(tuple(removed))


# --- upgrade ---------------------------------------------------------------------------

Runner = Callable[..., Any]

# tool -> (arguments that list what it installed, arguments that upgrade kiro-swap)
_INSTALLERS: Mapping[str, tuple[list[str], list[str]]] = {
    "uv": (["tool", "list"], ["tool", "upgrade", PACKAGE]),
    "pipx": (["list", "--short"], ["upgrade", PACKAGE]),
}


def _find_tool(tool: str, env: Mapping[str, str]) -> str | None:
    """The absolute path of `tool` in the absolute entries of PATH; relative and empty entries (the
    current directory) are ignored, so a hostile checkout cannot plant its own `uv` (NFR-F5)."""
    entries = [e for e in env.get("PATH", "").split(os.pathsep) if e and os.path.isabs(e)]
    found = shutil.which(tool, path=os.pathsep.join(entries))
    return os.path.abspath(found) if found else None


def _lists_kiro_swap(probe: list[str], env: Mapping[str, str], runner: Runner) -> bool:
    try:
        done = runner(probe, env=dict(env), capture_output=True, text=True, timeout=PROBE_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and any(line.split()[:1] == [PACKAGE] for line in done.stdout.splitlines())


def upgrade_command(env: Mapping[str, str], runner: Runner = subprocess.run) -> list[str] | None:
    """The command (the tool's absolute path first) that upgrades kiro-swap with the tool that installed it (uv first), or None."""
    for tool, (probe, upgrade) in _INSTALLERS.items():
        exe = _find_tool(tool, env)
        if exe is not None and _lists_kiro_swap([exe, *probe], env, runner):
            return [exe, *upgrade]
    return None


def run_upgrade(env: Mapping[str, str], runner: Runner = subprocess.run) -> int:
    """Run the upgrade command and return its exit code; ConfigError when kiro-swap came from neither tool."""
    env = {k: v for k, v in env.items() if k not in kirocli.SECRET_ENV}  # neither `tool list` nor the upgrade gets it
    command = upgrade_command(env, runner)
    if command is None:
        raise ConfigError(
            _("cannot tell how {package} was installed (it is not in `uv tool list` or `pipx list`); upgrade "
              "it the way you installed it, for example `uv tool upgrade {package}` or `pipx upgrade {package}`", package=PACKAGE)
        )
    return runner(command, env=env).returncode
