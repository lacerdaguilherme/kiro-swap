"""A fake world for `auto` tests: three accounts, the live one is account 1 ("a"), /usage answered by a fake kiro-cli."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from helpers_db import sample_rows
from helpers_kiro import make_fake_kiro
from helpers_switch import whoami_json

from kiro_swap import autoswitch, kirodb
from kiro_swap.models import Usage
from kiro_swap.usage import UsageCache

NOW = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
TAGS = ("a", "b", "c")


class Clock:
    """A settable clock for Context(clock=...)."""

    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def usage_text(used: float, limit: int = 10000, resets: str = "2027-01-01") -> str:
    percent = used / limit * 100
    return f"Estimated Usage | resets on {resets} | KIRO POWER\nCredits ({used:.2f} of {limit} covered in plan), {percent:.1f}%\nOverages: Disabled\n"


def set_live_usage(world, used: float | None, *, rc: int = 0, limit: int = 10000) -> None:
    """What the fake kiro-cli answers to /usage (the live account); used=None makes it fail."""
    chat = {"stdout": usage_text(used, limit) if used is not None else "", "rc": rc}
    make_fake_kiro(world.cli_dir, whoami={"stdout": whoami_json("a")}, version={"stdout": "kiro-cli 3.13.0\n"}, chat=chat)


def reading(used: float, *, limit: float = 10000.0, resets: str | None = "2027-01-01", age_days: float = 3.0) -> Usage:
    fetched = (NOW - timedelta(days=age_days)).isoformat(timespec="seconds")
    return Usage(status="ok", used=used, limit=limit, percent=used / limit * 100, resets_on=resets, fetched_at=fetched, semantics="used")


def seed(world, cache: UsageCache, readings: dict[int, Usage]) -> None:
    roster = world.store.load()
    for number, usage in readings.items():
        cache.put(roster.accounts[number].fingerprint, usage)


def make_context(world, tmp_path, *, clock: Clock | None = None, default_threshold: float = 99.0) -> autoswitch.Context:
    return autoswitch.Context(
        world.store, world.cli, {"PATH": "/usr/bin", "HOME": str(tmp_path)}, UsageCache(tmp_path / "usage-cache.json"),
        ttl=300.0, default_threshold=default_threshold, clock=clock or Clock(), state_path=tmp_path / "auto-state.json",
    )


def live_fingerprint(world) -> str | None:
    return kirodb.read_account_rows(world.db).fingerprint


def fingerprint_of(tag: str) -> str | None:
    return sample_rows(tag).fingerprint


def with_threshold(world, number: int, threshold: float | None) -> None:
    roster = world.store.load()
    account = replace(roster.accounts[number], threshold=threshold)
    world.store.save(replace(roster, accounts={**roster.accounts, number: account}))


def state(path) -> dict:
    return json.loads(path.read_text())
