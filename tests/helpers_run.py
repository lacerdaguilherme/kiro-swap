"""A fake kiro-cli for `kswap run` tests: it keeps a database under $XDG_DATA_HOME like the real one.

`whoami` creates the database (schema only) when it is missing. Every other call is logged (argv, cwd, the
XDG directory, the access token it finds) and may rewrite the token as a refresh would, sleep, and exit with
a chosen code. The behavior is read from config.json next to it, so a test can change it between runs.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

_SCRIPT = """#!{python}
import json, os, sqlite3, sys, time
sys.path[:0] = [{tests!r}, {src!r}]
here = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(here, "config.json")))
xdg = os.environ.get("XDG_DATA_HOME", "")
db = os.path.join(xdg, "kiro-cli", "data.sqlite3")
args = sys.argv[1:]
if args[:1] == ["whoami"]:
    if not os.path.exists(db) and not cfg.get("no_database"):
        from helpers_db import make_db
        os.makedirs(os.path.dirname(db), exist_ok=True)
        make_db(db, None, machine=False)
    print("Not logged in")
    sys.exit(0)
token = None
if os.path.exists(db):
    conn = sqlite3.connect(db)
    row = conn.execute("select value from auth_kv where key = 'kirocli:odic:token'").fetchone()
    token = json.loads(row[0]) if row else None
    if token and cfg.get("refresh"):
        token.update(cfg["refresh"])
        conn.execute("update auth_kv set value = ? where key = 'kirocli:odic:token'", (json.dumps(token),))
        conn.commit()
    if cfg.get("login_as"):
        from helpers_db import sample_rows
        rows = sample_rows(cfg["login_as"])
        for k, v in rows.auth_kv.items():
            conn.execute("insert or replace into auth_kv(key, value) values (?, ?)", (k, v))
        for k, v in rows.state.items():
            conn.execute("insert or replace into state(key, value) values (?, ?)", (k, v))
        conn.commit()
    conn.close()
with open(os.path.join(here, "calls.jsonl"), "a") as fh:
    fh.write(json.dumps({{"pid": os.getpid(), "argv": args, "cwd": os.getcwd(), "xdg": xdg, "no_color": os.environ.get("NO_COLOR"),
                         "access_token": token and token.get("access_token"), "api_key": "KIRO_API_KEY" in os.environ}}) + "\\n")
time.sleep(cfg.get("sleep", 0))
sys.exit(cfg.get("rc", 0))
"""


def make_run_kiro(directory: Path, **behavior) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "config.json").write_text(json.dumps(behavior))
    exe = directory / "kiro-cli"
    tests = str(Path(__file__).parent)
    exe.write_text(_SCRIPT.format(python=sys.executable, tests=tests, src=str(Path(__file__).parent.parent / "src")))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return exe


def configure(directory: Path, **behavior) -> None:
    (directory / "config.json").write_text(json.dumps(behavior))


def child_calls(directory: Path) -> list[dict]:
    log = directory / "calls.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
