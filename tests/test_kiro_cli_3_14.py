"""kiro-cli 3.14.0 compatibility: the keys observed there (auth_kv `kirocli:odic:token` and
`kirocli:odic:device-registration`; state `telemetry-*`, `v3Launch.existingUser`, `auth.idc.*`,
`api.codewhisperer.profile`) are read, and kswap never touches the rows that are not a login.
Nothing in kswap compares a kiro-cli version: it only records the text of `--version`."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from helpers_db import make_db, sample_rows
from helpers_kiro import base_env, make_fake_kiro

from kiro_swap import kirodb
from kiro_swap.kirocli import kiro_cli_version
from kiro_swap.models import AUTH_KV_ACCOUNT_KEYS, STATE_ACCOUNT_KEYS

EXTRA_STATE = {
    "telemetry-client-id": "fake-telemetry",
    "telemetry-cognito-credentials": '{"access_key_id": "FAKE"}',
    "telemetry-anything-else": "x",
    "v3Launch.existingUser": "true",
    "auth.idc.something-new": '"a 3.14 value no one has seen"',
}


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = make_db(tmp_path / "data.sqlite3", sample_rows("a"))
    conn = sqlite3.connect(path)
    conn.executemany("INSERT OR REPLACE INTO state VALUES (?, ?)", EXTRA_STATE.items())
    conn.commit()
    conn.close()
    return path


def _state(path: Path) -> dict[str, str]:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return dict(conn.execute("SELECT key, value FROM state"))
    finally:
        conn.close()


def test_the_account_keys_are_exactly_the_ones_seen_on_3_14_0():
    assert "kirocli:odic:token" in AUTH_KV_ACCOUNT_KEYS and "kirocli:odic:device-registration" in AUTH_KV_ACCOUNT_KEYS
    assert {"auth.idc.start-url", "auth.idc.region", "api.codewhisperer.profile"} <= set(STATE_ACCOUNT_KEYS)


def test_reading_a_3_14_database_captures_only_the_login(db):
    rows = kirodb.read_account_rows(db)

    assert rows == sample_rows("a")
    assert not any(key in rows.state for key in EXTRA_STATE)  # telemetry-*, v3Launch.* and unknown auth.idc.* are not the login


def test_a_switch_leaves_every_row_that_is_not_the_login_alone(db, tmp_path):
    before = {k: v for k, v in _state(db).items() if k not in STATE_ACCOUNT_KEYS}

    kirodb.swap_account_rows(db, lambda _r: sample_rows("b"), backup_dir=tmp_path / "bk")

    after = _state(db)
    assert {k: v for k, v in after.items() if k not in STATE_ACCOUNT_KEYS} == before
    assert all(after[key] == value for key, value in EXTRA_STATE.items())
    assert kirodb.read_account_rows(db) == sample_rows("b")


def test_an_unknown_kirocli_auth_key_still_stops_kswap_instead_of_guessing(db):
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO auth_kv VALUES ('kirocli:odic:something-new', '{}')")
    conn.commit()
    conn.close()

    with pytest.raises(kirodb.UnknownAuthKey):
        kirodb.read_account_rows(db)


@pytest.mark.parametrize("text, version", [("kiro-cli 3.14.0\n", "3.14.0"), ("kiro-cli 3.13.0\n", "3.13.0"), ("kiro-cli 3.14.1-rc.2\n", "3.14.1-rc.2")])
def test_any_kiro_cli_version_is_recorded_as_printed(tmp_path, text, version):
    cli = make_fake_kiro(tmp_path / "bin", version={"stdout": text})
    assert kiro_cli_version(cli, base_env()) == version
