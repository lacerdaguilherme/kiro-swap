"""Builders for the settings, transfer and maintenance tests. Every value is fake."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

from helpers_foundation import make_account, make_roster, make_rows

from kiro_swap.store import Store


def make_store(root: Path, count: int = 2, *, aliases: dict[int, str] | None = None) -> Store:
    """A store at `root` with `count` accounts (numbers 1..count), slot files and sequence.json written."""
    store = Store(root)
    accounts = []
    for number in range(1, count + 1):
        rows = make_rows(f"client-{number}")
        slot_id = f"{number:08x}"
        alias = (aliases or {}).get(number)
        accounts.append(make_account(number, slot_id, fingerprint=rows.fingerprint, alias=alias))
        store.write_slot(slot_id, rows)
    store.save(make_roster(*accounts, active=1 if count else None))
    return store


def entry(number: int = 1, client: str | None = None, **over) -> dict:
    """One account of an export file, as export_accounts writes it."""
    rows = make_rows(client or f"client-{number}")
    base = {
        "number": number,
        "email": f"user{number}@example.com",
        "startUrl": "https://example.awsapps.com/start",
        "region": "us-east-1",
        "profileArn": None,
        "fingerprint": rows.fingerprint,
        "tokenType": "odic",
        "kiroCliVersion": "3.13.0",
        "added": "2026-12-21T10:00:00Z",
        "rows": rows.to_dict(),
    }
    base.update(over)
    return base


def bundle(*entries: dict, **over) -> dict:
    data = {"schemaVersion": 1, "exportedAt": "2026-12-21T10:00:00Z", "accounts": list(entries)}
    data.update(over)
    return data


def write_bundle(path: Path, data: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return path


def fake_tool(directory: Path, name: str, *, stdout: str = "", rc: int = 0) -> Path:
    """An executable `name` that logs its argv to `<name>.calls` and prints `stdout`. Never the real tool."""
    directory.mkdir(parents=True, exist_ok=True)
    exe = directory / name
    exe.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"log = os.path.join({str(directory)!r}, {name + '.calls'!r})\n"
        "open(log, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"sys.stdout.write({stdout!r})\n"
        f"sys.exit({rc})\n"
    )
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return exe


def tool_calls(directory: Path, name: str) -> list[list[str]]:
    log = directory / f"{name}.calls"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
