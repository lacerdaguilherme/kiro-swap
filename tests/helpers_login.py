"""A fake world for login tests: a fake kiro-cli that can `login`, whoami and --version.

On `login` the fake copies a prepared database (real schema, FAKE rows) to
`$XDG_DATA_HOME/kiro-cli/data.sqlite3`, the way the real one writes its login. It logs every call
(argv, the profile directory it was given, that directory's mode, the pid-file text). Nothing here
touches the real kiro-cli or kswap directories.
"""

from __future__ import annotations

import json
import stat
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from helpers_db import make_db, sample_rows
from helpers_switch import World, make_world, whoami_json

from kiro_swap import paths
from kiro_swap.models import REGISTRATION_KEY, AccountRows

_SCRIPT = """#!{python}
import json, os, shutil, sys, time
here = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(here, "config.json")))
args = sys.argv[1:]
kind = "version" if args[:1] == ["--version"] else args[0] if args else ""
xdg = os.environ.get("XDG_DATA_HOME")
pid_file = os.path.join(xdg, ".pid") if xdg else ""
with open(os.path.join(here, "calls.jsonl"), "a") as fh:
    fh.write(json.dumps({{
        "kind": kind,
        "argv": args,
        "xdg": xdg,
        "cwd": os.getcwd(),
        "xdg_mode": os.stat(xdg).st_mode & 0o777 if xdg and os.path.isdir(xdg) else None,
        "pid_text": open(pid_file).read() if os.path.isfile(pid_file) else None,
        "has_api_key": "KIRO_API_KEY" in os.environ,
    }}) + "\\n")
spec = cfg.get(kind, {{}})
if kind == "login" and spec.get("db"):
    target = os.path.join(xdg, "kiro-cli")
    os.makedirs(target, exist_ok=True)
    shutil.copy(spec["db"], os.path.join(target, "data.sqlite3"))
if spec.get("sleep"):
    time.sleep(spec["sleep"])
sys.stdout.write(spec.get("stdout", ""))
sys.stderr.write(spec.get("stderr", ""))
sys.exit(spec.get("rc", 0))
"""


def relogin_rows(tag: str, client_id: str = "fake-client-new") -> AccountRows:
    """The same account as sample_rows(tag) after a new login: a new OIDC client_id, so a new fingerprint."""
    rows = sample_rows(tag)
    registration = {"client_id": client_id, "client_secret": "FAKE", "region": "us-east-2"}
    return replace(rows, auth_kv={**rows.auth_kv, REGISTRATION_KEY: json.dumps(registration)})


def mixed_rows(tag: str = "m") -> AccountRows:
    """An odic login that also carries a social token: the database refuses to say which wins."""
    rows = sample_rows(tag)
    return replace(rows, auth_kv={**rows.auth_kv, "kirocli:social:token": json.dumps({"access_token": "FAKE"})})


def install_login_cli(
    w: World,
    rows: AccountRows | None,
    *,
    who_tag: str | None,
    who_email: str | None = "",
    login: dict | None = None,
) -> Path:
    """Replace the world's fake kiro-cli with one whose `login` writes `rows` (None: writes no database)."""
    template = None
    if rows is not None:
        template = make_db(w.cli_dir / "template.sqlite3", rows, machine=False)
    config = {
        "login": {"db": str(template) if template else None, **(login or {})},
        "whoami": {"stdout": whoami_json(who_tag, email=who_email)},
        "version": {"stdout": "kiro-cli 3.13.0\n"},
    }
    (w.cli_dir / "config.json").write_text(json.dumps(config))
    w.cli.write_text(_SCRIPT.format(python=sys.executable))
    w.cli.chmod(w.cli.stat().st_mode | stat.S_IXUSR)
    return w.cli


def login_world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rows: AccountRows | None,
    *,
    who_tag: str | None,
    who_email: str | None = "",
    tags: tuple[str, ...] = ("a", "b"),
    login: dict | None = None,
) -> World:
    """Accounts 1..n (active 1) with a real-looking live database, and a kiro-cli whose login yields `rows`."""
    w = make_world(tmp_path, monkeypatch, tags=tags, active=1 if tags else None, live="first" if tags else None, whoami_tag="live" if tags else None)
    install_login_cli(w, rows, who_tag=who_tag, who_email=who_email, login=login)
    return w


def login_calls(w: World, kind: str = "login") -> list[dict]:
    log = w.cli_dir / "calls.jsonl"
    entries = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return [e for e in entries if e["kind"] == kind]


def scratch_files() -> list[Path]:
    """Every path left under kswap's scratch directory (empty when there is none)."""
    root = paths.scratch_dir()
    return sorted(root.rglob("*")) if root.exists() else []


def slot_bytes(w: World) -> dict[str, bytes]:
    folder = w.root / "credentials"
    return {p.name: p.read_bytes() for p in sorted(folder.glob("*.json"))} if folder.is_dir() else {}


def state_bytes(w: World) -> tuple[bytes, dict[str, bytes]]:
    """The roster file and every slot file, byte for byte."""
    return w.store.sequence_path.read_bytes(), slot_bytes(w)
