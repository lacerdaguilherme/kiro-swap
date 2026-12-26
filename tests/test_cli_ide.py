"""`kswap ide ...` through main(): grammar, output, JSON and exit codes (experimental)."""

from __future__ import annotations

import json

import pytest
from helpers_cli import run, tty_stdin
from helpers_ide import login_files, make_ide_world, read_file, write_files

from kiro_swap import idefiles


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = make_ide_world(tmp_path, monkeypatch)
    monkeypatch.setenv("KSWAP_KIRO_CLI", str(tmp_path / "no-such-kiro-cli"))  # no ide command may need kiro-cli
    return world


def _live(w, tag, **kwargs):
    for name in idefiles.LOGIN_FILES:
        (w.cache / name).unlink(missing_ok=True)
    write_files(w.cache, login_files(tag, **kwargs))


def _two(capsys, w):
    _live(w, "a")
    assert run(capsys, "ide", "add", "--alias", "work").code == 0
    _live(w, "b")
    assert run(capsys, "ide", "add", "--alias", "home").code == 0
    _live(w, "a")
    assert run(capsys, "ide", "switch", "1", "--force").code == 0


# --- grammar ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("argv", [
    ["ide"],
    ["ide", "bogus"],
    ["ide", "list", "extra"],
    ["ide", "status", "1"],
    ["ide", "add", "1"],
    ["ide", "switch", "1", "2"],
    ["ide", "remove"],
    ["ide", "remove", "1", "2"],
    ["ide", "remove", ""],
    ["ide", "switch", ""],
    ["ide", "list", "--yes"],
    ["ide", "list", "--alias", "x"],
    ["ide", "list", "--force"],
    ["ide", "add", "--json"],
    ["ide", "add", "--force"],
    ["ide", "switch", "--slot", "2"],
    ["ide", "switch", "--yes"],
    ["ide", "status", "--force-active"],
    ["ide", "remove", "1", "--alias", "x"],
    ["ide", "list", "--refresh"],
    ["ide", "list", "--strategy", "best"],
])
def test_ide_usage_errors_exit_2(capsys, w, argv):
    result = run(capsys, *argv)
    assert result.code == 2 and "kswap: error" in result.err


def test_help_describes_ide_as_experimental(capsys, w):
    assert "EXPERIMENTAL: the Kiro IDE accounts" in run(capsys, "help").out


def test_other_commands_still_refuse_the_ide_flags(capsys, w):
    assert run(capsys, "list", "--force-active").code == 2
    assert run(capsys, "purge", "--slot", "1").code == 2


# --- add, list, status -------------------------------------------------------------------------------------------


def test_add_list_and_status(capsys, w):
    _live(w, "a")
    added = run(capsys, "ide", "add", "--alias", "work")
    assert (added.code, added.out) == (0, "Saved IDE account 1 (work)\n")

    listed = run(capsys, "ide", "ls")
    lines = listed.out.splitlines()
    assert listed.code == 0 and lines[0].split() == ["#", "Alias", "Provider", "Start", "URL", "Region", "Expires", "Notes"]
    assert lines[1].split()[:6] == ["*", "1", "work", "Enterprise", "a.example.invalid", "us-east-2"]
    assert "FAKE" not in listed.out

    status = run(capsys, "ide", "status")
    assert status.code == 0 and "Active: IDE account 1 (work)" in status.out and "Kiro IDE: not running" in status.out
    assert "Provider" not in status.out and "Live login: Enterprise, IdC, region us-east-2, start URL host a.example.invalid" in status.out


def test_list_without_accounts_says_what_to_do(capsys, w):
    assert "No IDE accounts are managed yet" in run(capsys, "ide", "list").out


def test_list_json(capsys, w):
    _two(capsys, w)
    document = run(capsys, "ide", "list", "--json").json()
    assert (document["schemaVersion"], document["experimental"], document["activeAccountNumber"]) == (1, True, 1)
    assert [(a["number"], a["alias"], a["active"]) for a in document["accounts"]] == [(1, "work", True), (2, "home", False)]
    assert "FAKE" not in json.dumps(document)


def test_status_json(capsys, w):
    _two(capsys, w)
    document = run(capsys, "ide", "status", "--json").json()
    assert document["loggedIn"] and document["managed"] and document["active"] == {"number": 1, "alias": "work"}
    assert document["login"]["provable"] is True and document["login"]["variants"] == ["base"]
    assert document["ide"] == {"running": False, "pids": []} and "FAKE" not in json.dumps(document)


def test_status_without_a_login_and_with_an_unmanaged_one(capsys, w):
    assert "Not logged in" in run(capsys, "ide", "status").out
    assert run(capsys, "ide", "status", "--json").json()["login"] is None
    _live(w, "x")
    assert "not managed by kswap" in run(capsys, "ide", "status").out
    assert run(capsys, "ide", "status", "--json").json()["managed"] is False


def test_status_and_list_name_an_unreadable_login(capsys, w):
    (w.cache / "kiro-auth-token.json").write_text("junk")
    status = run(capsys, "ide", "status")
    assert status.code == 0 and "cannot be read" in status.out
    assert run(capsys, "ide", "status", "--json").json()["loginProblem"]
    assert "cannot be read" in run(capsys, "ide", "list").out
    assert run(capsys, "ide", "list", "--json").json()["liveProblem"]


def test_list_and_status_mention_unclaimed_logins(capsys, w):
    _two(capsys, w)
    _live(w, "stranger")
    assert run(capsys, "ide", "switch", "2", "--force").code == 0
    assert "1 unclaimed IDE login(s)" in run(capsys, "ide", "list").out
    assert "Unclaimed IDE logins: 1" in run(capsys, "ide", "status").out


def test_status_lists_the_running_ide(capsys, w, monkeypatch):
    monkeypatch.setattr(idefiles, "ide_pids", lambda root=None: [20, 21, 22, 23, 24, 25, 26])
    status = run(capsys, "ide", "status")
    assert "Kiro IDE: running (PIDs 20, 21, 22, 23, 24, ...)" in status.out
    assert run(capsys, "ide", "status", "--json").json()["ide"]["running"] is True


def test_the_table_is_painted_on_a_terminal(capsys, w, monkeypatch):
    _two(capsys, w)
    monkeypatch.setattr("kiro_swap.cli._color", lambda: True)
    assert "\x1b[1;32m" in run(capsys, "ide", "list").out and "\x1b[1;32m" in run(capsys, "ide", "status").out


def test_add_errors_exit_1_and_json_has_the_envelope(capsys, w):
    result = run(capsys, "ide", "add")
    assert result.code == 1 and "sign in to the IDE" in result.err
    assert run(capsys, "ide", "list", "--json").code == 0
    _live(w, "a")
    run(capsys, "ide", "add")
    bad = run(capsys, "ide", "switch", "9", "--json")
    assert bad.code == 1 and bad.json()["error"]["type"] == "ConfigError"


def test_add_into_an_occupied_slot_asks_on_a_terminal(capsys, w, monkeypatch):
    _live(w, "a")
    run(capsys, "ide", "add")
    _live(w, "b")
    tty_stdin(monkeypatch, "n\n")
    declined = run(capsys, "ide", "add", "--slot", "1")
    assert declined.out == "Cancelled\n" and "Overwrite slot 1" in declined.err
    assert run(capsys, "ide", "add", "--slot", "1", "--yes").code == 0


# --- switch ----------------------------------------------------------------------------------------------------


def test_switch_by_alias_number_and_rotation(capsys, w):
    _two(capsys, w)
    assert run(capsys, "ide", "switch", "home").out == "Switched to IDE account 2 (home)\n"
    assert read_file(w.cache, "kiro-auth-token.json")["refreshToken"] == "FAKE-REFRESH-b"
    assert run(capsys, "ide", "switch").out == "Switched to IDE account 1 (work)\n"
    assert run(capsys, "ide", "switch", "1").out == "IDE account 1 (work) is already active\n"
    assert run(capsys, "ide", "switch", "2").code == 0


def test_switch_json(capsys, w):
    _two(capsys, w)
    document = run(capsys, "ide", "switch", "2", "--json").json()
    assert (document["switched"], document["reason"], document["to"], document["experimental"]) == (True, "switched", {"number": 2, "alias": "home"}, True)


def test_switch_refuses_an_unmanaged_login_and_force_keeps_it(capsys, w):
    _two(capsys, w)
    _live(w, "stranger")
    refused = run(capsys, "ide", "switch", "1")
    assert refused.code == 0 and "does not belong to any managed IDE account" in refused.out
    forced = run(capsys, "ide", "switch", "1", "--force")
    assert forced.code == 0 and "kept in unclaimed" in forced.err and "FAKE" not in forced.err + forced.out


def test_switch_warns_when_the_ide_runs(capsys, w, monkeypatch):
    _two(capsys, w)
    monkeypatch.setattr(idefiles, "ide_pids", lambda root=None: [4242])
    result = run(capsys, "ide", "switch", "2")
    assert "PID 4242" in result.err and result.code == 0


# --- remove ----------------------------------------------------------------------------------------------------


def test_remove(capsys, w):
    _two(capsys, w)
    assert run(capsys, "ide", "rm", "home", "--yes").out == "Removed IDE account 2 (home)\n"
    assert "home" not in run(capsys, "ide", "list").out


def test_remove_of_the_live_login_needs_force_active(capsys, w):
    _two(capsys, w)
    refused = run(capsys, "ide", "remove", "1", "--yes")
    assert refused.code == 1 and "--force-active" in refused.err
    assert run(capsys, "ide", "remove", "1", "--yes", "--force-active").out == "Removed IDE account 1 (work)\n"


def test_remove_asks_on_a_terminal(capsys, w, monkeypatch):
    _two(capsys, w)
    tty_stdin(monkeypatch, "n\n")
    assert run(capsys, "ide", "remove", "2").out == "Cancelled\n"
    tty_stdin(monkeypatch, "y\n")
    assert run(capsys, "ide", "remove", "2").out == "Removed IDE account 2 (home)\n"


def test_remove_without_a_terminal_and_without_yes_says_so(capsys, w):
    _two(capsys, w)
    assert "--yes" in run(capsys, "ide", "remove", "2").err


# --- the rest of kswap leaves the IDE alone --------------------------------------------------------------------


def test_purge_removes_the_ide_data_of_kswap_but_not_the_ide_login(capsys, w):
    _two(capsys, w)
    before = {p.name: p.read_text() for p in w.cache.iterdir()}
    assert run(capsys, "purge", "--yes").code == 0
    assert not w.root.exists() and {p.name: p.read_text() for p in w.cache.iterdir()} == before


def test_add_says_where_it_kept_the_login_it_replaced(capsys, w):
    _live(w, "a")
    assert run(capsys, "ide", "add", "--alias", "work").code == 0
    _live(w, "a", refresh="ROTATED")
    result = run(capsys, "ide", "add")
    assert result.code == 0 and "kept in unclaimed" in result.err
