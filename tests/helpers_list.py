"""Scenario builder for list/status tests: a temporary store, a live database and a fake kiro-cli.

Every value is fake. Account N has the fake login `sample_rows(tag N)`; the live database holds
the login of `live` (None = empty database). The fake kiro-cli records every call.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from helpers_db import make_db, sample_rows
from helpers_foundation import make_account, make_roster
from helpers_kiro import base_env, calls, make_fake_kiro
from kiro_swap.kirocli import clean_env
from kiro_swap.models import Account, AccountRows
from kiro_swap.store import Roster, Store
from kiro_swap.usage import UsageCache

NOW = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
TTL = 300.0
USAGE_OUT = (
    "Estimated Usage | resets on 2027-01-01 | KIRO POWER\n"
    "Credits (2310.00 of 10000 covered in plan), 23.1%\n"
    "Overages: Disabled\n"
)
WHOAMI_OUT = json.dumps({"accountType": "IamIdentityCenter", "email": "live@example.com", "region": "us-east-2"})


def rows_of(number: int) -> AccountRows:
    return sample_rows(f"acct{number}")


@dataclass
class Scenario:
    store: Store
    roster: Roster
    cache: UsageCache
    cli: Path
    env: dict[str, str]
    db: Path
    kiro_dir: Path
    root: Path

    def cli_calls(self, kind: str | None = None) -> list[dict]:
        found = calls(self.kiro_dir)
        return found if kind is None else [c for c in found if c["argv"][:1] == [kind]]

    def cache_reading(self, number: int, **fields) -> None:
        """Put a reading for account `number` into the cache (fetched at NOW unless told otherwise)."""
        from kiro_swap.models import Usage

        values = {"status": "unknown", "used": 100.0, "limit": 1000.0, "percent": 10.0, "plan": "KIRO POWER",
                  "resets_on": "2027-01-01", "fetched_at": NOW.isoformat(timespec="seconds")}
        self.cache.put(self.roster.accounts[number].fingerprint, Usage(**{**values, **fields}))


def build(tmp_path: Path, *, count: int = 2, live: int | None = 1, active: int | None = None,
          chat: dict | None = None, whoami: dict | None = None, version: str = "kiro-cli 3.13.0",
          **account_fields: dict) -> Scenario:
    """`account_fields` maps "acct<N>" to Account overrides (alias, disabled, priority)."""
    root = tmp_path / "kswap"
    store = Store(root)
    accounts: list[Account] = []
    for n in range(1, count + 1):
        rows = rows_of(n)
        slot_id = f"{n:08x}"
        store.write_slot(slot_id, rows)
        accounts.append(make_account(n, slot_id, fingerprint=rows.fingerprint, **account_fields.get(f"acct{n}", {})))
    roster = make_roster(*accounts, active=active if active is not None else live)
    if accounts:
        store.save(roster)
    db = make_db(tmp_path / "data.sqlite3", rows_of(live) if live is not None else None)
    kiro_dir = tmp_path / "bin"
    cli = make_fake_kiro(
        kiro_dir,
        chat=chat or {"stdout": USAGE_OUT},
        whoami=whoami or {"stdout": WHOAMI_OUT},
        version={"stdout": version},
    )
    return Scenario(store, roster, UsageCache(root / "cache" / "usage.json"), cli, clean_env(base_env()), db, kiro_dir, root)
