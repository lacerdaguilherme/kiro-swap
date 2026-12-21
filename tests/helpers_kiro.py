"""Test helpers: a fake kiro-cli (a Python script) so no test ever runs the real one.

The fake reads its behavior from `config.json` next to it and appends every call
(argv, cwd, a few env facts) to `calls.jsonl`.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

_SCRIPT = """#!{python}
import json, os, sys, time
here = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(here, "config.json")))
with open(os.path.join(here, "calls.jsonl"), "a") as fh:
    fh.write(json.dumps({{
        "argv": sys.argv[1:],
        "cwd": os.getcwd(),
        "cwd_mode": os.stat(".").st_mode & 0o777,
        "cwd_uid": os.stat(".").st_uid,
        "has_api_key": "KIRO_API_KEY" in os.environ,
        "xdg": os.environ.get("XDG_DATA_HOME"),
        "no_color": os.environ.get("NO_COLOR"),
    }}) + "\\n")
args = sys.argv[1:]
kind = "version" if args[:1] == ["--version"] else args[0] if args else ""
spec = cfg.get(kind, {{}})
if spec.get("sleep"):
    time.sleep(spec["sleep"])
sys.stdout.write(spec.get("stdout", ""))
sys.stderr.write(spec.get("stderr", ""))
sys.exit(spec.get("rc", 0))
"""


def make_fake_kiro(directory: Path, name: str = "kiro-cli", **behavior: dict) -> Path:
    """Create an executable fake. behavior keys: whoami, chat, version -> {stdout, stderr, rc, sleep}."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "config.json").write_text(json.dumps(behavior))
    exe = directory / name
    exe.write_text(_SCRIPT.format(python=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return exe


def calls(directory: Path) -> list[dict]:
    log = directory / "calls.jsonl"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines()]


def base_env(extra_path: str = "") -> dict[str, str]:
    """A minimal environment that never inherits the developer's real kiro/kswap setup."""
    return {"PATH": extra_path or os.defpath, "HOME": "/nonexistent-home"}
