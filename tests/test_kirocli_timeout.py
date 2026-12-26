"""A kiro-cli that times out is killed with everything it started (its runtime may be a grandchild)."""

from __future__ import annotations

import os
import stat
import sys
import time
from pathlib import Path

import pytest
from helpers_kiro import base_env

from kiro_swap.exceptions import KiroCliError
from kiro_swap.kirocli import whoami

_SCRIPT = """#!{python}
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
open({pidfile!r}, "w").write(str(child.pid))
time.sleep(60)
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat_text = Path(f"/proc/{pid}/stat").read_text() if Path(f"/proc/{pid}/stat").exists() else ""
    return not stat_text.rpartition(")")[2].split()[:1] == ["Z"]


def test_timeout_kills_the_grandchild_too(tmp_path):
    pidfile = tmp_path / "grandchild.pid"
    cli = tmp_path / "kiro-cli"
    cli.write_text(_SCRIPT.format(python=sys.executable, pidfile=str(pidfile)))
    cli.chmod(cli.stat().st_mode | stat.S_IXUSR)

    with pytest.raises(KiroCliError, match="timed out"):
        whoami(cli, base_env(), timeout=2.5)

    grandchild = int(pidfile.read_text())
    deadline = time.monotonic() + 3
    while _alive(grandchild) and time.monotonic() < deadline:
        time.sleep(0.05)
    still = _alive(grandchild)
    if still:
        os.kill(grandchild, 9)
    assert not still
