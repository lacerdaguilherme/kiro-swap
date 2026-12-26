"""A fake kiro-cli whose answer depends on the login it finds in the live database (XDG_DATA_HOME).

config.json: {"tokens": {"<access token>": {"rc": 1, "stderr": "...", "stdout": "...", "exhausted": true}}}.
`chat --no-interactive /usage --v2` answers with a credit line (exhausted or not); every other call is
logged (argv, the access token) and behaves as the token's entry says.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

_SCRIPT = """#!{python}
import json, os, sqlite3, sys
here = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(here, "config.json")))
db = os.path.join(os.environ["XDG_DATA_HOME"], "kiro-cli", "data.sqlite3")
conn = sqlite3.connect("file:" + db + "?mode=ro", uri=True)
row = conn.execute("select value from auth_kv where key = 'kirocli:odic:token'").fetchone()
token = json.loads(row[0])["access_token"] if row else None
spec = cfg["tokens"].get(token, {{}})
args = sys.argv[1:]
if args[:1] == ["--version"]:
    print("kiro-cli 3.14.0")
    sys.exit(0)
if args[:1] == ["whoami"]:
    print(json.dumps({{"accountType": "IamIdentityCenter", "email": spec.get("email")}}))
    sys.exit(0)
if args[:3] == ["chat", "--no-interactive", "/usage"]:
    used = 10000 if spec.get("exhausted") else 100
    print("Estimated Usage | resets on 2027-01-01 | KIRO POWER")
    print("Credits (%.2f of 10000 covered in plan), %.1f%%" % (used, used / 100))
    print("Overages: Disabled")
    sys.exit(0)
with open(os.path.join(here, "calls.jsonl"), "a") as fh:
    fh.write(json.dumps({{"argv": args, "token": token, "stdin": sys.stdin.read() if spec.get("reads_stdin") else None}}) + "\\n")
sys.stdout.write(spec.get("stdout", "") + "\\n")
sys.stderr.write(spec.get("stderr", ""))
sys.exit(spec.get("rc", 0))
"""

LIMIT = "You've reached your monthly usage limit\nUsageLimitReachedError\n"


def make_exec_kiro(directory: Path, tokens: dict[str, dict]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "config.json").write_text(json.dumps({"tokens": tokens}))
    exe = directory / "kiro-cli"
    exe.write_text(_SCRIPT.format(python=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return exe


def user_calls(directory: Path) -> list[dict]:
    log = directory / "calls.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def exhausted(tag: str, **extra) -> dict:
    return {f"FAKE-ACCESS-{tag}": {"rc": 1, "stderr": LIMIT, "exhausted": True, "email": f"{tag}@example.com", **extra}}


def healthy(tag: str, **extra) -> dict:
    return {f"FAKE-ACCESS-{tag}": {"rc": 0, "stdout": f"answer from {tag}", "email": f"{tag}@example.com", **extra}}
