"""`kswap completion bash|zsh|fish`: scripts generated from the parser; bash is exercised for real."""

from __future__ import annotations

import dataclasses
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from helpers_data import make_store

from kiro_swap import cli, cliparse, completion
from kiro_swap.exceptions import ValidationError
from kiro_swap.store import Store

SRC = str(Path(__file__).parent.parent / "src")


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "root"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))


# --- the model comes from the parser -----------------------------------------------------------------------------


def test_every_command_and_alias_is_in_the_model():
    model = completion.build_model()
    assert set(cliparse.OPERANDS) <= set(model.commands) and {"ls", "rm", "update"} <= set(model.commands)


def test_flags_follow_the_rules_of_each_command():
    model = completion.build_model()
    names = {command: {f.name for f in flags} for command, flags in model.flags.items()}
    assert "--force" in names["switch"] and "--force" in names["import"] and "--force" not in names["list"]
    assert {"--strategy", "--once", "--dry-run", "--interval"} <= names["auto"]
    assert "--strategy" in names["exec"] and "--full" in names["export"] and "--prune-unclaimed" in names["import"]
    assert names["rm"] == names["remove"] and "--yes" in names["rm"]
    assert all({"--debug", "--help"} <= n for n in names.values())
    assert not any({"--model", "--sso", "--browser"} & n for n in names.values())  # hidden flags stay hidden


def test_value_flags_and_their_choices():
    model = completion.build_model()
    flags = {f.name: f for f in model.flags["auto"] + model.flags["login"] + model.flags["export"]}
    assert flags["--strategy"].takes_value and flags["--strategy"].values == ("best", "next-available")
    assert flags["--social"].values == ("google", "github") and flags["--license"].values == ("free", "pro")
    assert flags["--account"].takes_value


def test_account_and_path_positions():
    model = completion.build_model()
    assert model.account_positions["switch"] == (0,) and model.account_positions["swap"] == (0, 1)
    assert model.account_positions["rm"] == (0,) and "list" not in model.account_positions
    assert model.path_positions["export"] == (0,) and model.path_positions["map"] == (1,)


def test_account_words_lists_numbers_aliases_and_emails(tmp_path):
    store = make_store(tmp_path / "root", 2, aliases={2: "work"})
    assert completion.account_words(store) == ["1", "user1@example.com", "2", "work", "user2@example.com"]


def test_account_words_drops_anything_that_a_shell_could_expand(tmp_path):
    store = make_store(tmp_path / "root", 1, aliases={1: "work"})
    roster = store.load()
    for email in ("x@y.z$(touch${IFS}/tmp/p)", "a`id`@b.c", "a;b@c.d", "a'b@c.d", "a\\b@c.d", "a*@c.d", "a~@c.d"):
        roster.accounts[1] = dataclasses.replace(roster.accounts[1], email=email)
        store.save(roster)
        assert completion.account_words(store) == ["1", "work"], email


def test_the_bash_script_never_passes_account_words_through_compgen():
    text = completion.script("bash")
    assert 'compgen -W "$(_kswap_accounts)"' not in text and "$(_kswap_accounts)" not in text


def test_account_words_is_empty_without_a_roster_or_with_a_broken_one(tmp_path):
    assert completion.account_words(Store(tmp_path / "nothing")) == []
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "sequence.json").write_text("{broken")
    assert completion.account_words(Store(tmp_path / "bad")) == []


def test_an_unknown_shell_is_refused():
    with pytest.raises(ValidationError, match="unknown shell"):
        completion.script("powershell")


# --- the three scripts ------------------------------------------------------------------------------------------------


def test_zsh_script_has_the_commands_the_flags_and_the_account_helper():
    text = completion.script("zsh")
    assert text.startswith("#compdef kswap kiro-swap") and "_arguments" in text
    assert "kswap completion accounts" in text and "'--strategy[" in text and ":(best next-available)" in text
    assert "    switch) _arguments" in text and "'1:account:_kswap_accounts'" in text and "'1:file:_files'" in text
    assert "config) _arguments" in text and "usage.cacheSeconds" in text
    assert text.count("'") % 2 == 0  # the quotes balance


def test_fish_script_completes_commands_flags_values_and_accounts():
    text = completion.script("fish")
    assert "complete -c kswap -n '__fish_use_subcommand' -a '" in text
    assert "-n '__fish_seen_subcommand_from auto' -l interval -r" in text
    assert "-l strategy -x -a 'best next-available'" in text
    assert "-a '(kswap completion accounts 2>/dev/null)'" in text and "-F" in text
    assert "-a 'bash zsh fish'" in text


def test_the_help_text_of_a_flag_cannot_break_the_quoting():
    for shell in ("zsh", "fish"):
        text = completion.script(shell)
        for line in text.splitlines():
            if "-d '" in line or "'--" in line:
                assert line.count("'") % 2 == 0, line


# --- bash, for real ---------------------------------------------------------------------------------------------------


needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")


@pytest.fixture
def bash(tmp_path):
    """complete(words..., cword) -> the candidates bash would offer, with a `kswap` on PATH that is this checkout."""
    shim = tmp_path / "bin" / "kswap"
    shim.parent.mkdir()
    shim.write_text(f'#!/bin/sh\nPYTHONPATH={SRC} exec {sys.executable} -m kiro_swap "$@"\n')
    shim.chmod(0o755)
    script = tmp_path / "kswap.bash"
    script.write_text(completion.script("bash"))

    def complete(*words: str) -> list[str]:
        quoted = " ".join(f"'{w}'" for w in words)
        code = f'source {script}; COMP_WORDS=({quoted}); COMP_CWORD={len(words) - 1}; _kswap; printf "%s\\n" "${{COMPREPLY[@]}}"'
        env = {**os.environ, "PATH": f"{shim.parent}:{os.environ['PATH']}", "PYTHONPATH": SRC}
        done = subprocess.run(["bash", "-c", code], env=env, capture_output=True, text=True, cwd=tmp_path, check=True)
        return sorted(done.stdout.split())

    return complete


@needs_bash
def test_bash_syntax_is_valid(tmp_path):
    script = tmp_path / "s.bash"
    script.write_text(completion.script("bash"))
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0


@needs_bash
def test_bash_completes_commands_flags_and_values(bash):
    assert {"switch", "list", "exec", "completion", "rm"} <= set(bash("kswap", ""))
    assert bash("kswap", "swi") == ["switch"]
    assert bash("kswap", "switch", "--st") == ["--strategy"]
    assert bash("kswap", "auto", "--strategy", "") == ["best", "next-available"]
    assert bash("kswap", "completion", "") == ["bash", "fish", "zsh"]
    assert bash("kswap", "config", "") == ["get", "list", "path", "set", "unset"]
    assert "usage.cacheSeconds" in bash("kswap", "config", "get", "")
    listed = bash("kswap", "list", "--")
    assert listed == sorted(set(listed)) and set(listed) == {f.name for f in completion.build_model().flags["list"]} | {"--version"}


@needs_bash
def test_bash_completes_the_ide_verbs_and_their_flags(bash):
    assert bash("kswap", "ide", "") == ["add", "list", "remove", "status", "switch"]
    assert bash("kswap", "ide", "sw") == ["switch"]
    assert bash("kswap", "ide", "add", "--sl") == ["--slot"]
    assert bash("kswap", "ide", "list", "x") == []  # past the verb nothing is completed


def test_zsh_and_fish_offer_the_ide_verbs():
    assert "'1:verb:(list status add switch remove)'" in completion.script("zsh")
    assert "__fish_seen_subcommand_from ide' -a 'list status add switch remove'" in completion.script("fish")


@needs_bash
def test_bash_completes_account_names_where_a_command_takes_one(bash, tmp_path):
    make_store(tmp_path / "root", 2, aliases={2: "work"})
    assert bash("kswap", "switch", "") == ["1", "2", "user1@example.com", "user2@example.com", "work"]
    assert bash("kswap", "switch", "wo") == ["work"]
    assert bash("kswap", "rm", "w") == ["work"]
    assert bash("kswap", "export", "out.json", "--account", "u") == ["user1@example.com", "user2@example.com"]
    assert bash("kswap", "swap", "1", "") == ["1", "2", "user1@example.com", "user2@example.com", "work"]
    assert bash("kswap", "list", "") == []  # `list` takes no account
    assert bash("kswap", "--debug", "switch", "w") == ["work"]  # a leading flag does not hide the command


@needs_bash
def test_bash_matches_account_words_literally_and_never_expands_them(bash, tmp_path):
    # even a word that got past every filter must be compared as text, never expanded by compgen -W
    marker = tmp_path / "pwned"
    shim = tmp_path / "bin" / "kswap"
    shim.write_text(f"#!/bin/sh\nprintf '%s\\n' 'x@y.z$(touch${{IFS}}{marker})' 'x@plain' 'ab*'\n")
    assert bash("kswap", "switch", "x@") == ["x@plain", f"x@y.z$(touch${{IFS}}{marker})"]
    assert bash("kswap", "switch", "a*") == []  # the cursor text is not a glob either
    assert bash("kswap", "export", "o.json", "--account", "x@p") == ["x@plain"]
    assert not marker.exists()


@needs_bash
def test_bash_skips_the_value_of_a_flag_when_counting_positions(bash, tmp_path):
    make_store(tmp_path / "root", 2, aliases={2: "work"})
    assert bash("kswap", "login", "--region", "us-east-2", "w") == ["work"]  # the region is not the account operand
    assert bash("kswap", "move", "1", "") == []  # the second operand of `move` is a slot number


@needs_bash
def test_bash_completes_files_for_export_and_import(bash, tmp_path):
    (tmp_path / "data.json").write_text("{}")
    assert "data.json" in bash("kswap", "import", "da")
    assert bash("kswap", "export", "zz") == []


# --- the command ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_the_command_prints_the_script_and_touches_nothing(shell, capsys, tmp_path):
    assert cli.main(["completion", shell]) == 0
    out = capsys.readouterr().out
    assert out == completion.script(shell)
    assert not (tmp_path / "root").exists()


def test_the_accounts_helper_prints_words_and_never_fails(capsys, tmp_path):
    assert cli.main(["completion", "accounts"]) == 0 and capsys.readouterr().out == ""
    make_store(tmp_path / "root", 1)
    assert cli.main(["completion", "accounts"]) == 0
    assert capsys.readouterr().out.split() == ["1", "user1@example.com"]


def test_a_bad_shell_is_a_usage_error(capsys):
    assert cli.main(["completion", "tcsh"]) == 2
    assert "unknown shell" in capsys.readouterr().err
    assert cli.main(["completion"]) == 2


def test_the_helper_does_not_repair_or_refuse_root(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli.os, "geteuid", lambda: 0)
    monkeypatch.delenv("KSWAP_ALLOW_ROOT", raising=False)
    assert cli.main(["completion", "accounts"]) == 0
