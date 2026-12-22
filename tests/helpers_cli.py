"""A fake world for CLI tests: main([...]) against a temporary KSWAP_HOME, database and fake kiro-cli.

Every value is fake; nothing here touches the real kiro-cli or kswap directories.
"""

from __future__ import annotations

import io
import json
import sys
import types
from dataclasses import dataclass
from datetime import datetime, timezone

import pytest
from helpers_switch import World, make_world, whoami_json
from helpers_kiro import make_fake_kiro

from kiro_swap import cli

USAGE_OUT = (
    "Estimated Usage | resets on 2027-01-01 | KIRO POWER\n"
    "Credits (2310.00 of 10000 covered in plan), 23.1%\n"
    "Overages: Disabled\n"
)


@dataclass
class Out:
    code: int
    out: str
    err: str

    def json(self) -> dict:
        return json.loads(self.out)


def run(capsys, *argv: str) -> Out:
    """main(argv) with stdout/stderr captured; never raises SystemExit."""
    capsys.readouterr()
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    return Out(code, captured.out, captured.err)


def cli_world(tmp_path, monkeypatch, **kwargs) -> World:
    """make_world plus KSWAP_KIRO_CLI pointing at the fake, and a `/usage` answer for it."""
    monkeypatch.delenv("KSWAP_ALLOW_ROOT", raising=False)
    world = make_world(tmp_path, monkeypatch, **kwargs)
    monkeypatch.setenv("KSWAP_KIRO_CLI", str(world.cli))
    who = kwargs.get("whoami_tag", "live")
    tag = (kwargs.get("tags") or ("a", "b", "c"))[0] if who == "live" else who
    make_fake_kiro(
        world.cli_dir,
        whoami={"stdout": whoami_json(tag)},
        version={"stdout": "kiro-cli 3.13.0\n"},
        chat={"stdout": USAGE_OUT},
    )
    return world


class TtyStream(io.StringIO):
    def isatty(self) -> bool:
        return True


def tty_stdin(monkeypatch, answers: str = "") -> None:
    monkeypatch.setattr(sys, "stdin", TtyStream(answers))


def tty_stdout(monkeypatch) -> TtyStream:
    stream = TtyStream()
    monkeypatch.setattr(sys, "stdout", stream)
    return stream


def fake_login_module(monkeypatch, *, number: int = 4, email: str = "new@example.com", created: bool = True,
                      warnings: tuple[str, ...] = ()) -> list[dict]:
    """Install a fake `kiro_swap.login`; returns the list that records every run_login call."""
    seen: list[dict] = []

    class Result:
        account = types.SimpleNamespace(number=number, email=email)

        def __init__(self) -> None:
            self.created = created
            self.warnings = warnings

        def to_dict(self) -> dict:
            return {"number": number, "email": email, "created": created}

    def run_login(store, target, **kwargs):
        seen.append({"store": store, "target": target, **kwargs})
        return Result()

    module = types.ModuleType("kiro_swap.login")
    module.run_login = run_login
    monkeypatch.setitem(sys.modules, "kiro_swap.login", module)
    # `from . import login` prefers the package attribute, which exists once the real module was imported
    monkeypatch.setattr(sys.modules["kiro_swap"], "login", module, raising=False)
    return seen


def usage_with_remaining(remaining: float, *, limit: float = 1000.0):
    """A Usage whose `remaining` is known (semantics `used`)."""
    from kiro_swap.models import Usage

    return Usage(status="ok", used=limit - remaining, limit=limit, percent=0.0, semantics="used",
                 fetched_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
