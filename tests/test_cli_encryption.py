"""`kswap encryption ...` through main(): grammar, output, JSON and exit codes."""

from __future__ import annotations

import json

import pytest
from helpers_cli import run
from helpers_data import make_store

from kiro_swap import completion


@pytest.fixture
def root(tmp_path, monkeypatch, crypto):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "kswap"))
    monkeypatch.delenv("KSWAP_ALLOW_ROOT", raising=False)
    make_store(tmp_path / "kswap", 2)
    return tmp_path / "kswap"


@pytest.mark.parametrize("argv", [["encryption"], ["encryption", "frobnicate"], ["encryption", "status", "extra"],
                                  ["encryption", "enable", "--json"], ["--json", "encryption", "enable"],
                                  ["status", "encryption"], ["--yes", "encryption", "status"]])
def test_bad_grammar_is_a_usage_error(root, capsys, argv):
    result = run(capsys, *argv)
    assert result.code == 2 and "Try 'kswap help'" in result.err


def test_enable_status_disable_round_trip(root, capsys):
    off = run(capsys, "encryption", "status")
    assert off.code == 0 and "Encryption at rest: off" in off.out
    on = run(capsys, "encryption", "enable")
    assert on.code == 0 and "on: 2 file(s) sealed" in on.out
    status = run(capsys, "encryption", "status")
    assert status.code == 0 and "env, opens the data" in status.out and "2 sealed, 0 plain" in status.out
    gone = run(capsys, "encryption", "disable")
    assert gone.code == 0 and "off: 2 file(s) opened" in gone.out
    assert not (root / "encryption.json").exists()


def test_status_json(root, capsys):
    run(capsys, "encryption", "enable")
    document = run(capsys, "encryption", "status", "--json").json()
    assert document["enabled"] is True and document["keyOk"] is True and document["files"]["credentials"] == {"sealed": 2, "plain": 0}


def test_status_exits_1_when_the_data_cannot_be_opened(root, capsys, monkeypatch):
    run(capsys, "encryption", "enable")
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    result = run(capsys, "encryption", "status")
    assert result.code == 1 and "none found" in result.out and "cannot be opened" in result.err


def test_commands_that_need_the_logins_fail_clearly_without_the_key(root, capsys, monkeypatch):
    run(capsys, "encryption", "enable")
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    result = run(capsys, "export", str(root.parent / "out.json"))
    assert result.code == 1 and "KSWAP_PASSPHRASE" in result.err and "FAKE" not in result.err


def test_disable_without_the_key_is_an_error_and_changes_nothing(root, capsys, monkeypatch):
    run(capsys, "encryption", "enable")
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    result = run(capsys, "encryption", "disable")
    assert result.code == 1 and "passphrase" in result.err and (root / "encryption.json").exists()


def test_enable_without_the_extra_names_the_install_command(root, capsys, monkeypatch):
    from helpers_crypto import remove_cryptography

    remove_cryptography(monkeypatch)
    result = run(capsys, "encryption", "enable")
    assert result.code == 1 and "kiro-swap[encryption]" in result.err


def test_purge_removes_the_state_too(root, capsys):
    run(capsys, "encryption", "enable")
    assert run(capsys, "purge", "--yes").code == 0
    assert not (root / "encryption.json").exists()


def test_the_completion_offers_the_verbs():
    assert "encryption" in completion.script("bash")
    assert "enable disable status" in completion.script("fish")
    assert "1:verb:(enable disable status)" in completion.script("zsh")
