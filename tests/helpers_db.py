"""Temporary kiro-cli-shaped SQLite databases for tests. Every value here is fake.

The schema is the real one (kiro-auth.md section 1.1, kiro-cli 3.13.0): `auth_kv`
holds TEXT, `state` has a BLOB-declared value column, journal mode is `delete`.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from kiro_swap.models import REGISTRATION_KEY, TOKEN_KEYS, AccountRows

SCHEMA = """
CREATE TABLE migrations (id INTEGER PRIMARY KEY, version INTEGER NOT NULL, migration_time INTEGER NOT NULL);
CREATE TABLE history (id INTEGER PRIMARY KEY, command TEXT, shell TEXT, pid INTEGER, session_id TEXT,
                      cwd TEXT, start_time INTEGER, hostname TEXT, exit_code INTEGER, end_time INTEGER,
                      duration INTEGER);
CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE state (key TEXT PRIMARY KEY, value BLOB);
CREATE TABLE conversations (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE conversations_v2 (key TEXT, conversation_id TEXT, value TEXT, created_at INTEGER,
                               updated_at INTEGER, PRIMARY KEY (key, conversation_id));
"""

MACHINE_AUTH_KV = {"kirocli:auth:last-forced-refresh-at": "2026-01-01T00:00:00Z", "other:key": "keep-me"}
MACHINE_STATE = {
    "telemetryClientId": "fake-telemetry-client",
    "telemetry-cognito-credentials": '{"access_key_id": "FAKE", "secret_key": "FAKE"}',
    "v3Launch.existingUser": "1",
}
TABLES = ("migrations", "history", "auth_kv", "state", "conversations", "conversations_v2")


def sample_rows(tag: str = "a", *, ttype: str = "odic") -> AccountRows:
    """A fake IdC-shaped login. `tag` makes two accounts differ; strings are quoted like the real ones."""
    token = {
        "access_token": f"FAKE-ACCESS-{tag}",
        "refresh_token": f"FAKE-REFRESH-{tag}",
        "expires_at": "2030-01-01T00:00:00.000000000Z",
        "telemetry_generation": f"fake-generation-{tag}",
        "region": "us-east-2",
        "start_url": f"https://{tag}.example.invalid/start/#/",
        "oauth_flow": "PKCE",
        "scopes": ["codewhisperer:completions"],
    }
    auth_kv = {TOKEN_KEYS[ttype]: json.dumps(token)}
    state = {
        "auth.idc.start-url": json.dumps(f"https://{tag}.example.invalid/start/#/"),
        "auth.idc.region": json.dumps("us-east-2"),
        "api.codewhisperer.profile": json.dumps(
            {"arn": f"arn:aws:codewhisperer:us-east-1:000000000000:profile/{tag}", "profile_name": f"Fake-{tag}"}
        ),
    }
    if ttype == "odic":
        auth_kv[REGISTRATION_KEY] = json.dumps({"client_id": f"fake-client-{tag}", "client_secret": "FAKE", "region": "us-east-2"})
    return AccountRows(auth_kv=auth_kv, state=state)


def make_db(path: Path, rows: AccountRows | None = None, *, machine: bool = True) -> Path:
    """Create the real schema at `path`, fill the account rows and (optionally) machine rows."""
    conn = sqlite3.connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.execute("PRAGMA journal_mode=delete")
        conn.execute("INSERT INTO migrations VALUES (1, 1, 0)")
        conn.execute("INSERT INTO history (command, pid) VALUES ('fake cmd', 1)")
        conn.execute("INSERT INTO conversations VALUES ('k', 'fake conversation')")
        if rows is not None:
            conn.executemany("INSERT INTO auth_kv VALUES (?, ?)", rows.auth_kv.items())
            conn.executemany("INSERT INTO state VALUES (?, ?)", rows.state.items())
        if machine:
            conn.executemany("INSERT INTO auth_kv VALUES (?, ?)", MACHINE_AUTH_KV.items())
            conn.executemany("INSERT INTO state VALUES (?, ?)", MACHINE_STATE.items())
        conn.commit()
    finally:
        conn.close()
    return path


def dump(path: Path, table: str, *, exclude: tuple[str, ...] = ()) -> list[tuple]:
    """All rows of `table`, sorted, read straight from the file (bytes stay bytes)."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return sorted(r for r in conn.execute(f"SELECT * FROM {table}") if r[0] not in exclude)
    finally:
        conn.close()


def machine_dump(path: Path) -> dict[str, list[tuple]]:
    """Everything that is not an account row: must be identical before and after a swap."""
    from kiro_swap.models import AUTH_KV_ACCOUNT_KEYS, STATE_ACCOUNT_KEYS

    out = {t: dump(path, t) for t in TABLES if t not in ("auth_kv", "state")}
    out["auth_kv"] = [r for r in dump(path, "auth_kv") if r[0] not in AUTH_KV_ACCOUNT_KEYS]
    out["state"] = [r for r in dump(path, "state") if r[0] not in STATE_ACCOUNT_KEYS]
    return out
