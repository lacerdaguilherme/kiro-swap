"""`kswap auto` through main(): flags, exit codes of --once, JSON lines, validation (FR-13, UC-14)."""

from __future__ import annotations

import json
import os
import signal
import threading

import pytest
from helpers_auto import live_fingerprint, fingerprint_of, set_live_usage, usage_text
from helpers_cli import cli_world, run

from kiro_swap import cli, settings


def seed_cache(w, number: int, used: float) -> None:
    from helpers_auto import reading
    from kiro_swap.usage import UsageCache
    from kiro_swap import paths

    from datetime import datetime, timezone

    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    usage = reading(used)
    UsageCache(paths.cache_dir() / "usage.json").put(w.store.load().accounts[number].fingerprint,
                                                    type(usage)(**{**usage.__dict__, "fetched_at": stamp, "resets_on": "2999-01-01"}))


def test_once_switches_and_exits_zero(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    set_live_usage(w, 9950)
    seed_cache(w, 3, 100)

    got = run(capsys, "auto", "--once")

    assert got.code == 0 and got.out.startswith("switched: Switched from account 1") and "account 3" in got.out
    assert live_fingerprint(w) == fingerprint_of("c")


def test_once_exit_two_when_there_is_nothing_to_do(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    set_live_usage(w, 100)

    got = run(capsys, "auto", "--once")

    assert got.code == 2 and got.out.startswith("none: ") and live_fingerprint(w) == fingerprint_of("a")


def test_once_exit_three_when_blocked(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    set_live_usage(w, 9950)
    seed_cache(w, 2, 10000)
    seed_cache(w, 3, 10000)

    got = run(capsys, "auto", "--once")

    assert got.code == 3 and got.out.startswith("blocked: ")


def test_once_exit_one_on_an_error(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    set_live_usage(w, None, rc=1)

    got = run(capsys, "auto", "--once")

    assert got.code == 1 and got.out.startswith("error: ")


def test_json_is_one_object_per_line_with_schema_version_one(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    set_live_usage(w, 9950)
    seed_cache(w, 2, 100)

    got = run(capsys, "auto", "--once", "--json", "--dry-run")

    lines = got.out.splitlines()
    assert got.code == 0 and len(lines) == 1
    doc = json.loads(lines[0])
    assert doc["schemaVersion"] == 1 and doc["action"] == "would-switch" and doc["exitCode"] == 0 and doc["dryRun"] is True
    assert doc["from"] == {"number": 1, "email": "a@example.com"} and doc["to"]["number"] == 2
    assert doc["usedPercent"] == 99.5 and doc["threshold"] == 99.0 and doc["strategy"] == "best" and doc["warnings"] == []
    assert live_fingerprint(w) == fingerprint_of("a")


def test_flags_and_the_account_limit_and_the_config_default_in_that_order(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    set_live_usage(w, 8000)
    assert run(capsys, "auto", "--once", "--dry-run").code == 2
    assert run(capsys, "config", "set", "autoswitch.threshold", "70").code == 0
    assert run(capsys, "auto", "--once", "--dry-run", "--json").json()["threshold"] == 70.0
    assert run(capsys, "threshold", "1", "60").code == 0
    assert run(capsys, "auto", "--once", "--dry-run", "--json").json()["threshold"] == 60.0
    assert run(capsys, "auto", "--once", "--dry-run", "--json", "--threshold", "95").json()["threshold"] == 95.0


def test_the_strategy_flag_and_the_strategy_default_setting(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    set_live_usage(w, 9950)
    assert run(capsys, "config", "set", "strategy.default", "next-available").code == 0
    assert run(capsys, "auto", "--once", "--dry-run", "--json").json()["strategy"] == "next-available"
    assert run(capsys, "auto", "--once", "--dry-run", "--json", "--strategy", "best").json()["strategy"] == "best"


def test_a_warning_goes_to_stderr_in_text_and_into_the_json_otherwise(tmp_path, monkeypatch, capsys):
    from kiro_swap import autoswitch

    w = cli_world(tmp_path, monkeypatch)
    out = autoswitch.Outcome("none", "x", "m", "2026-01-01T00:00:00+00:00", warnings=("careful",))
    monkeypatch.setattr(autoswitch, "run_tick", lambda ctx, opts: out)

    text = run(capsys, "auto", "--once")
    as_json = run(capsys, "auto", "--once", "--json")

    assert "warning: careful" in text.err and as_json.err == "" and as_json.json()["warnings"] == ["careful"]


def test_without_once_it_loops_until_a_signal(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    set_live_usage(w, 100)
    threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGTERM)).start()

    got = run(capsys, "auto", "--interval", "30", "--json")

    docs = [json.loads(line) for line in got.out.splitlines()]
    assert got.code == 0 and [d["action"] for d in docs] == ["none", "stopped"]


@pytest.mark.parametrize("argv", [
    ["auto", "--interval", "0"], ["auto", "--interval", "soon"], ["auto", "--cooldown", "-3"], ["auto", "--threshold", "30"],
    ["auto", "--threshold", "abc"], ["auto", "extra"], ["auto", "--strategy", "rotate"],
    ["list", "--once"], ["switch", "--dry-run"], ["status", "--interval", "5"], ["list", "--cooldown", "5"], ["list", "--threshold", "90"],
])
def test_bad_flags_are_usage_errors(tmp_path, monkeypatch, capsys, argv):
    cli_world(tmp_path, monkeypatch)

    got = run(capsys, *argv)

    assert got.code == 2 and got.out == ""


def test_auto_is_not_first_argument_only_and_needs_no_accounts_listing(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    set_live_usage(w, 100)

    assert run(capsys, "--json", "auto", "--once").code == 2
    assert run(capsys, "auto", "--json", "--once").code == 2


def test_help_lists_auto_and_threshold(capsys):
    got = run(capsys, "help")

    assert "auto [--once]" in got.out and "threshold [ACCOUNT] [PCT]" in got.out and "--dry-run" in got.out
