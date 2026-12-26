"""`kswap run`, `map`, `unmap` through main(): operands, `--`, mappings, exit codes (FR-14, UC-15)."""

from __future__ import annotations

import os

import pytest
from helpers_auto import live_fingerprint, fingerprint_of
from helpers_cli import cli_world, run
from helpers_run import child_calls, configure, make_run_kiro

from kiro_swap import accounts, autoswitch, cliparse, paths, runs


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = cli_world(tmp_path, monkeypatch)
    make_run_kiro(w.cli_dir)
    monkeypatch.chdir(tmp_path)
    return w


def test_run_passes_everything_after_the_double_dash_to_kiro_cli(world, tmp_path, capsys):
    got = run(capsys, "run", "2", "--", "chat", "--no-interactive", "--model", "x", "--json", "-h")

    call = child_calls(world.cli_dir)[-1]
    assert got.code == 0 and got.out == ""
    assert call["argv"] == ["chat", "--no-interactive", "--model", "x", "--json", "-h"]
    assert call["access_token"] == "FAKE-ACCESS-b" and live_fingerprint(world) == fingerprint_of("a")


def test_run_without_arguments_runs_plain_kiro_cli(world, capsys):
    assert run(capsys, "run", "2").code == 0
    assert child_calls(world.cli_dir)[-1]["argv"] == []


def test_run_returns_the_exit_code_of_kiro_cli(world, capsys):
    configure(world.cli_dir, rc=9)

    assert run(capsys, "run", "2", "--", "chat").code == 9


def test_run_takes_an_alias_or_an_email_and_the_global_flags_before_it(world, capsys):
    assert run(capsys, "alias", "3", "work").code == 0

    assert run(capsys, "run", "work", "--", "x").code == 0
    assert run(capsys, "--debug", "run", "b@example.com", "--", "y").code == 0
    assert [c["access_token"] for c in child_calls(world.cli_dir)[-2:]] == ["FAKE-ACCESS-c", "FAKE-ACCESS-b"]


def test_run_with_the_live_account_uses_the_live_login(world, tmp_path, capsys):
    assert run(capsys, "run", "1", "--", "chat").code == 0

    call = child_calls(world.cli_dir)[-1]
    assert call["xdg"] == str(tmp_path / "xdg") and call["access_token"] == "FAKE-ACCESS-a"


def test_run_without_an_account_uses_the_mapping_of_the_directory(world, tmp_path, capsys):
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    assert run(capsys, "map", "3", str(project)).code == 0
    os.chdir(project / "src")

    assert run(capsys, "run", "--", "chat").code == 0

    call = child_calls(world.cli_dir)[-1]
    assert call["access_token"] == "FAKE-ACCESS-c" and call["cwd"] == str((project / "src").resolve())


def test_run_without_an_account_and_without_a_mapping_is_an_error(world, capsys):
    got = run(capsys, "run", "--", "chat")

    assert got.code == 1 and "not mapped" in got.err and child_calls(world.cli_dir) == []


def test_a_mapping_to_a_removed_account_says_so(world, tmp_path, capsys):
    assert run(capsys, "map", "2").code == 0
    drop_from_roster(world, 2)

    got = run(capsys, "run")

    assert got.code == 1 and "was removed" in got.err


def test_removing_an_account_forgets_its_mappings(world, capsys):
    assert run(capsys, "map", "2").code == 0
    assert run(capsys, "remove", "2", "--yes").code == 0

    assert run(capsys, "map").out.strip() == "No directories are mapped."


def drop_from_roster(world, number):
    from dataclasses import replace

    roster = world.store.load()
    world.store.save(replace(roster, sequence=tuple(n for n in roster.sequence if n != number),
                             accounts={n: a for n, a in roster.accounts.items() if n != number}))


def test_run_with_an_unknown_account_or_no_accounts_is_an_error(world, capsys):
    assert run(capsys, "run", "9").code == 1
    assert run(capsys, "map", "9").code == 1


def test_run_with_no_accounts_at_all_asks_for_add(tmp_path, monkeypatch, capsys):
    from helpers_switch import make_world

    monkeypatch.delenv("KSWAP_ALLOW_ROOT", raising=False)
    w = make_world(tmp_path, monkeypatch, tags=("a",), live=None, whoami_tag=None)
    monkeypatch.setenv("KSWAP_KIRO_CLI", str(w.cli))
    import shutil
    shutil.rmtree(w.root)

    got = run(capsys, "run", "1")

    assert got.code == 1 and "kswap add" in got.err


def test_run_warnings_go_to_stderr(world, capsys):
    configure(world.cli_dir, refresh={"expires_at": "2029-01-01T00:00:00.000000000Z"})

    got = run(capsys, "run", "2", "--", "chat")

    assert got.code == 0 and "warning: the login was not saved to account 2" in got.err


def test_a_busy_account_is_refused_by_the_command_line_too(world, capsys):
    holder = []

    def inside(argv, env):
        holder.append((run(capsys, "switch", "2"), run(capsys, "remove", "2", "--yes"), run(capsys, "run", "2")))
        return 0

    account = world_account(world, 2)
    runs.run_account(world.store, account, [], cli=world.cli, base_env=os.environ, runner=inside)

    assert [g.code for g in holder[0]] == [1, 1, 1] and all("in progress" in g.err for g in holder[0])


def world_account(world, number):
    return world.store.load().accounts[number]


def test_auto_leaves_out_a_candidate_with_a_run_in_progress(world, tmp_path, monkeypatch, capsys):
    from helpers_auto import set_live_usage, reading, seed
    from kiro_swap.usage import UsageCache

    set_live_usage(world, 9950)
    cache = UsageCache(paths.cache_dir() / "usage.json")
    seed(world, cache, {2: reading(100), 3: reading(5000)})

    with runs.RunLock(world_account(world, 2)):
        got = run(capsys, "auto", "--once", "--dry-run", "--json")

    assert got.json()["to"]["number"] == 3


def test_auto_blocked_when_the_only_candidate_is_running(world, capsys):
    from helpers_auto import set_live_usage, reading, seed
    from kiro_swap.usage import UsageCache

    set_live_usage(world, 9950)
    seed(world, UsageCache(paths.cache_dir() / "usage.json"), {2: reading(100), 3: reading(10000)})

    with runs.RunLock(world_account(world, 2)):
        got = run(capsys, "auto", "--once", "--json")

    assert got.code == 3 and got.json()["reason"] == "no-valid-target"
    assert live_fingerprint(world) == fingerprint_of("a")


def test_auto_reports_a_run_that_started_between_the_choice_and_the_switch(world, monkeypatch, capsys):
    from helpers_auto import set_live_usage, reading, seed
    from kiro_swap import switcher
    from kiro_swap.exceptions import AccountBusy
    from kiro_swap.usage import UsageCache

    set_live_usage(world, 9950)
    seed(world, UsageCache(paths.cache_dir() / "usage.json"), {2: reading(100)})

    def busy(*a, **k):
        raise AccountBusy("account 2 has a `kswap run` in progress")

    monkeypatch.setattr(switcher, "switch_to", busy)

    got = run(capsys, "auto", "--once", "--json")

    assert got.code == 3 and got.json()["reason"] == "account-busy"


# ---- map and unmap ----


def test_map_lists_adds_and_unmaps(world, tmp_path, capsys):
    project = tmp_path / "project"
    project.mkdir()
    assert run(capsys, "map").out.strip() == "No directories are mapped."

    got = run(capsys, "map", "2", str(project))
    assert got.code == 0 and got.out.strip() == f"Mapped {project.resolve()} to account 2 (b@example.com)"
    assert run(capsys, "map").out.strip() == f"{project.resolve()}  ->  2  b@example.com"

    assert run(capsys, "unmap", str(project)).out.strip() == f"Unmapped {project.resolve()}"
    assert run(capsys, "unmap", str(project)).out.strip() == "This directory was not mapped."
    assert run(capsys, "map").out.strip() == "No directories are mapped."


def test_map_and_unmap_default_to_the_current_directory(world, tmp_path, capsys):
    assert run(capsys, "map", "3").code == 0
    assert run(capsys, "map").out.startswith(str(tmp_path.resolve()))
    assert run(capsys, "unmap").out.strip() == f"Unmapped {tmp_path.resolve()}"


def test_map_to_a_directory_that_does_not_exist_is_an_error(world, tmp_path, capsys):
    got = run(capsys, "map", "2", str(tmp_path / "missing"))

    assert got.code == 1 and "not a directory" in got.err


def test_the_list_marks_a_mapping_whose_account_vanished(world, tmp_path, capsys):
    from kiro_swap import pathmap

    pathmap.add(str(tmp_path), world_account(world, 2))
    drop_from_roster(world, 2)

    assert "(removed account)" in run(capsys, "map").out


@pytest.mark.parametrize("argv", [
    ["run", "1", "2"], ["map", "1", "2", "3"], ["unmap", "a", "b"], ["run", ""], ["run", "--json"], ["map", "--once"],
])
def test_bad_arguments_are_usage_errors(world, capsys, argv):
    got = run(capsys, *argv)

    assert got.code == 2 and child_calls(world.cli_dir) == []


def test_split_passthrough_only_applies_to_run():
    from kiro_swap import cli

    assert cliparse.split_passthrough(["run", "2", "--", "chat", "--", "x"]) == (["run", "2"], ["chat", "--", "x"])
    assert cliparse.split_passthrough(["--debug", "--json", "run", "--", "a"]) == (["--debug", "--json", "run"], ["a"])
    assert cliparse.split_passthrough(["list", "--", "a"]) == (["list", "--", "a"], [])
    assert cliparse.split_passthrough(["run", "2"]) == (["run", "2"], [])
    assert cliparse.split_passthrough([]) == ([], [])


def test_help_lists_run_map_and_unmap(capsys):
    out = run(capsys, "help").out

    assert "run [ACCOUNT] [-- ARGS]" in out and "EXPERIMENTAL" in out and "map [ACCOUNT [PATH]]" in out and "unmap [PATH]" in out
