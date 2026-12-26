"""Talking to the real kiro-cli: locate it, whoami, /usage, version, running PIDs.

Every call runs with an explicit environment (see clean_env) and never logs in,
logs out or touches the database; kswap never runs `kiro-cli logout`.
The commands and outputs were observed on kiro-cli 3.13.0.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Mapping

from .exceptions import KiroCliError
from .textsafe import is_clean
from .i18n import _

CLI_NAME = "kiro-cli"
ENV_OVERRIDE = "KSWAP_KIRO_CLI"
SHIM_DIR_PARTS = (".kswap", "bin")
SHIM_CONTENT_MARKS = (b"shimRunner", b".kswap")
SHIM_PEEK_BYTES = 4096

# variables that would point kiro-cli at another login or database (DD-13). KIRO_DATA_DIR was
# measured to have no effect on the database and stays dropped as harmless.
# [to be measured] KIRO_TEST_DB_PATH: the name is in the binary; that it moves the database
# is not measured, so it is dropped to be safe. KIRO_RUNTIME_DIR is likewise unmeasured and kept.
DROPPED_ENV = (
    "KIRO_API_KEY", "KIRO_HOME", "KIRO_DATA_DIR", "KIRO_DAEMON_DIR", "KIRO_SESSION_ID", "KIRO_TEST_DB_PATH",
)
# KSWAP_PASSPHRASE opens every sealed file: no child process (kiro-cli, its agent tools and MCP servers, the
# upgrade tool) has a use for it, so none gets it.
SECRET_ENV = ("KSWAP_PASSPHRASE",)

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_VERSION_RE = re.compile(r"(\d+\.\d+\.\d+[\w.+-]*)")


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _is_executable_file(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _in_shim_dir(path: Path) -> bool:
    """`.../.kswap/bin/...` as consecutive path components (`.kswap/binaries` does not match)."""
    parts = path.parts
    return any(parts[i:i + 2] == SHIM_DIR_PARTS for i in range(len(parts) - 1))


def _is_shim(path: Path) -> bool:
    """Anything in ~/.kswap/bin (directly or via a symlink), or a file naming the shim runner."""
    if _in_shim_dir(path) or _in_shim_dir(path.resolve()):
        return True
    try:
        with path.open("rb") as fh:
            head = fh.read(SHIM_PEEK_BYTES)
    except OSError:
        return False
    return any(mark in head for mark in SHIM_CONTENT_MARKS)


def locate_kiro_cli(env: Mapping[str, str] | None = None) -> Path:
    """KSWAP_KIRO_CLI if set, else the first real kiro-cli on PATH (never the kiro-swap shim).

    Always an absolute path: a relative override is made absolute here, and relative PATH entries
    (like empty ones) are ignored, since they would trust the current directory (NFR-F5).
    """
    env = os.environ if env is None else env
    override = env.get(ENV_OVERRIDE)
    if override:
        path = Path(os.path.abspath(override))
        if not _is_executable_file(path):
            raise KiroCliError(_("{env_override} is not an executable file: {override}", env_override=ENV_OVERRIDE, override=override))
        return path
    for entry in env.get("PATH", "").split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        candidate = Path(entry) / CLI_NAME
        if _is_executable_file(candidate) and not _is_shim(candidate):
            return candidate
    raise KiroCliError(_("kiro-cli not found on PATH (the kiro-swap shim in ~/.kswap/bin is skipped)"))


def clean_env(base: Mapping[str, str], *, xdg_data_home: Path | None = None) -> dict[str, str]:
    """A copy of `base` for kiro-cli children: no API key, home or daemon overrides, no colors.

    A relative or empty XDG_DATA_HOME is dropped: paths.py ignores it too (the XDG rule), so the
    child and kswap then look at the same database.
    """
    env = {k: v for k, v in base.items() if k not in DROPPED_ENV and k not in SECRET_ENV}
    if not os.path.isabs(env.get("XDG_DATA_HOME", "/")):
        del env["XDG_DATA_HOME"]
    if xdg_data_home is not None:
        env["XDG_DATA_HOME"] = str(xdg_data_home)
    env["NO_COLOR"] = "1"
    return env


@contextlib.contextmanager
def private_cwd() -> Iterator[str]:
    """A fresh private (0700) directory that kswap creates and removes, to run a kiro-cli child in.

    kiro-cli may load workspace config (hooks, agents, MCP) from its cwd, so no child runs in the
    directory kswap was started in, nor in the shared temp dir where another local user could plant a `.kiro/`.
    """
    try:
        workdir = tempfile.mkdtemp(prefix="kswap-kiro-")
    except OSError as exc:  # disk full, bad TMPDIR: the caller's failure path, not a traceback
        raise KiroCliError(_("cannot create a private directory to run kiro-cli in: {strerror}", strerror=exc.strerror or exc)) from None
    try:
        yield workdir
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


DRAIN_SECONDS = 2.0  # after the kill: how long to wait for the pipes to close


def _kill_group(proc: subprocess.Popen) -> None:
    """SIGKILL the child's whole process group: the v3 runtime may be a grandchild that would outlive it."""
    with contextlib.suppress(OSError):  # the group is already gone
        os.killpg(proc.pid, signal.SIGKILL)


def _run(cli: Path, args: list[str], env: Mapping[str, str], timeout: float):
    """Run kiro-cli in a private directory, in its own process group; on a timeout the whole group is killed."""
    try:
        with private_cwd() as workdir:
            proc = subprocess.Popen(
                [str(cli), *args], env=dict(env), cwd=workdir, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True,
            )
            try:
                out, err = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                _kill_group(proc)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.communicate(timeout=DRAIN_SECONDS)
                raise KiroCliError(_("kiro-cli {command} timed out after {timeout:g}s", command=args[0], timeout=timeout)) from None
            return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
    except OSError as exc:
        raise KiroCliError(_("cannot run kiro-cli {command}: {strerror}", command=args[0], strerror=exc.strerror or exc)) from None


@dataclass(frozen=True)
class WhoAmI:
    account_type: str | None
    start_url: str | None
    region: str | None
    email: str | None

    @property
    def logged_in(self) -> bool:
        return self.account_type is not None


def _text_or_none(value: object) -> str | None:
    """The text, or None when it is not text or holds a control character (an e-mail with a newline or
    an ESC is not a usable proof: the caller sees "not verifiable")."""
    return value if isinstance(value, str) and is_clean(value) else None


def whoami(cli: Path, env: Mapping[str, str], timeout: float = 20.0) -> WhoAmI:
    """`kiro-cli whoami -f json`. The JSON object is followed by plain `Profile:` lines."""
    proc = _run(cli, ["whoami", "-f", "json"], env, timeout)
    out = strip_ansi(proc.stdout)
    start = out.find("{")
    if start < 0:
        if "not logged in" in out.lower():
            return WhoAmI(None, None, None, None)
        raise KiroCliError(_("kiro-cli whoami gave no JSON (exit {returncode})", returncode=proc.returncode))
    try:
        data, _end = json.JSONDecoder().raw_decode(out[start:])
    except ValueError:
        raise KiroCliError(_("kiro-cli whoami JSON is unreadable")) from None
    return WhoAmI(
        account_type=_text_or_none(data.get("accountType")),
        start_url=_text_or_none(data.get("startUrl")),
        region=_text_or_none(data.get("region")),
        email=_text_or_none(data.get("email")),
    )


def kiro_cli_version(cli: Path, env: Mapping[str, str], timeout: float = 10.0) -> str | None:
    """`kiro-cli --version` ("kiro-cli 3.13.0" -> "3.13.0"); None when it cannot be read."""
    try:
        proc = _run(cli, ["--version"], env, timeout)
    except KiroCliError:
        return None
    match = _VERSION_RE.search(strip_ansi(proc.stdout))
    return match.group(1) if match else None


def _exe_of(proc_dir: Path) -> str | None:
    try:
        target = os.readlink(proc_dir / "exe")
    except OSError:  # exited meanwhile, or not ours to read
        return None
    return target.removesuffix(" (deleted)")


def _is_runtime_chat(exe: Path) -> bool:
    parts = exe.parts
    under_run = any(a == "kiro-cli" and b == "run" for a, b in zip(parts, parts[1:]))
    return exe.name.startswith("chat-cli") and under_run


def running_pids(cli: Path, proc_root: Path = Path("/proc")) -> list[int]:
    """PIDs of running kiro-cli processes, minus this process only.

    The parent is NOT skipped: a kiro-cli that is our parent (`bash -c 'kswap switch'` run by it)
    is a running kiro-cli that the switch must warn about (ST-003/AC-6).

    [to be measured] heuristic: a process counts when its exe is the same file as `cli`, or is a
    `chat-cli*` runtime binary under a `kiro-cli/run/` directory. Which processes the
    kiro-cli v3 really spawns was not measured.
    """
    real = str(cli.resolve())
    me = os.getpid()
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return []
    pids = []
    for entry in entries:
        if not entry.name.isdigit() or int(entry.name) == me:
            continue
        exe = _exe_of(entry)
        if exe is not None and (exe == real or _is_runtime_chat(Path(exe))):
            pids.append(int(entry.name))
    return sorted(pids)


def usage_text(cli: Path, env: Mapping[str, str], timeout: float = 20.0) -> str:
    """Output of `kiro-cli chat --no-interactive "/usage" --v2` (stdout + stderr, no ANSI).

    `chat` loads workspace config (hooks, agents, MCP) from its cwd and trusts the workspace by
    default; `_run` runs it in a private directory (see `private_cwd`).
    """
    proc = _run(cli, ["chat", "--no-interactive", "/usage", "--v2"], env, timeout)
    if proc.returncode != 0:
        raise KiroCliError(_("kiro-cli /usage exited with {returncode}", returncode=proc.returncode))
    return strip_ansi(proc.stdout + proc.stderr)
