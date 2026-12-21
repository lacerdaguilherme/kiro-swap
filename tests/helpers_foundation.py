"""Builders for the foundation tests (store, models). All values are fake."""

from __future__ import annotations

import json
from dataclasses import replace

from kiro_swap.models import REGISTRATION_KEY, TOKEN_KEYS, Account, AccountRows


def make_rows(client_id: str = "client-a", expires_at: str = "2030-01-01T00:00:00Z") -> AccountRows:
    token = {"access_token": f"FAKE-ACCESS-{client_id}", "refresh_token": f"FAKE-REFRESH-{client_id}", "expires_at": expires_at}
    return AccountRows(
        auth_kv={
            TOKEN_KEYS["odic"]: json.dumps(token),
            REGISTRATION_KEY: json.dumps({"client_id": client_id, "client_secret": "FAKE-SECRET"}),
        },
        state={"auth.idc.start-url": "https://example.awsapps.com/start", "auth.idc.region": "us-east-1"},
    )


def make_account(number: int, slot_id: str, email: str | None = None, **overrides) -> Account:
    base = Account(
        number=number,
        id=slot_id,
        email=email or f"user{number}@example.com",
        start_url="https://example.awsapps.com/start",
        region="us-east-1",
        profile_arn=None,
        fingerprint=None,
        token_type="odic",
        kiro_cli_version="3.13.0",
        added="2026-12-21T10:00:00Z",
    )
    return replace(base, **overrides)


def make_roster(*accounts: Account, active: int | None = None):
    from kiro_swap.store import Roster  # lazy: test_models must not need store.py

    return Roster(
        active=active,
        sequence=tuple(a.number for a in accounts),
        accounts={a.number: a for a in accounts},
    )
