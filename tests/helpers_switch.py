"""A fake world for switcher/accounts tests: temp KSWAP_HOME, temp kiro-cli database, fake kiro-cli.

Every value is fake; nothing here touches the real kiro-cli or kswap directories.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from helpers_db import make_db, sample_rows
from helpers_kiro import make_fake_kiro

from kiro_swap import paths
from kiro_swap.models import Account, AccountRows
from kiro_swap.store import Roster, Store

START_URL = "https://{tag}.example.invalid/start/#/"


@dataclass
class World:
    root: Path
    db: Path
    store: Store
    cli: Path
    cli_dir: Path
    env: dict[str, str]


def rows_for(tag: str, *, expires_at: str | None = None) -> AccountRows:
    """sample_rows(tag), optionally with another token expires_at."""
    rows = sample_rows(tag)
    if expires_at is None:
        return rows
    key = "kirocli:odic:token"
    token = json.loads(rows.auth_kv[key])
    token["expires_at"] = expires_at
    return replace(rows, auth_kv={**rows.auth_kv, key: json.dumps(token)})


def account_for(number: int, tag: str, slot_id: str, **overrides) -> Account:
    rows = sample_rows(tag)
    base = Account(
        number=number,
        id=slot_id,
        email=f"{tag}@example.com",
        start_url=START_URL.format(tag=tag),
        region="us-east-2",
        profile_arn=None,
        fingerprint=rows.fingerprint,
        token_type="odic",
        kiro_cli_version="3.13.0",
        added="2026-12-21T10:00:00Z",
    )
    return replace(base, **overrides)


def whoami_json(tag: str | None, *, email: str | None = "") -> str:
    """The `kiro-cli whoami -f json` stdout; email "" means tag@example.com, None means null (offline)."""
    if tag is None:
        return "Not logged in\n"
    mail = f"{tag}@example.com" if email == "" else email
    obj = {"accountType": "IamIdentityCenter", "startUrl": START_URL.format(tag=tag), "region": "us-east-2", "email": mail}
    return json.dumps(obj) + "\nProfile: fake\n"


def make_world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    tags: tuple[str, ...] = ("a", "b", "c"),
    live: AccountRows | None | str = "first",
    active: int | None = 1,
    whoami_tag: str | None | str = "live",
    whoami_email: str | None = "",
) -> World:
    """Accounts 1..n named by `tags` with slot files, a database holding `live`, a fake kiro-cli.

    live="first" means the login of the first tag; None means no login at all.
    whoami_tag="live" means whoami reports the first tag's identity.
    """
    root = tmp_path / "kswap"
    monkeypatch.setenv("KSWAP_HOME", str(root))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    store = Store(root)
    accounts = [account_for(i, tag, f"{i:08x}") for i, tag in enumerate(tags, start=1)]
    for acct, tag in zip(accounts, tags):
        store.write_slot(acct.id, sample_rows(tag))
    if accounts:
        store.save(Roster(active=active, sequence=tuple(a.number for a in accounts), accounts={a.number: a for a in accounts}))
    live_rows = sample_rows(tags[0]) if live == "first" else live
    db_dir = tmp_path / "xdg" / "kiro-cli"
    db_dir.mkdir(parents=True)
    db = make_db(db_dir / "data.sqlite3", live_rows)
    who = tags[0] if whoami_tag == "live" else whoami_tag
    cli_dir = tmp_path / "bin"
    cli = make_fake_kiro(
        cli_dir,
        whoami={"stdout": whoami_json(who, email=whoami_email)},
        version={"stdout": "kiro-cli 3.13.0\n"},
    )
    assert paths.kiro_db() == db
    return World(root=root, db=db, store=store, cli=cli, cli_dir=cli_dir, env={"PATH": "/usr/bin", "HOME": str(tmp_path)})
