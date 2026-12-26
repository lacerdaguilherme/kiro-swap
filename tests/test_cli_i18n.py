"""The command line in Portuguese: text follows the language, --json and exit codes never do."""

from __future__ import annotations

import io
import json
import sys

import pytest
from helpers_cli import cli_world, run, tty_stdin

from kiro_swap import cli, i18n


@pytest.fixture
def portuguese(monkeypatch):
    monkeypatch.setenv("KSWAP_LANG", "pt_BR")


def _drop_times(value):
    """A document without the moments that differ between two runs."""
    if isinstance(value, dict):
        return {k: _drop_times(v) for k, v in value.items() if k not in ("fetchedAt", "at")}
    if isinstance(value, list):
        return [_drop_times(v) for v in value]
    return value


def test_the_help_is_in_portuguese_and_keeps_the_command_names(tmp_path, monkeypatch, capsys, portuguese):
    cli_world(tmp_path, monkeypatch)
    got = run(capsys, "help")
    assert got.code == 0
    assert got.out.startswith("uso: kswap [--debug] COMMAND [ARGS] [OPTIONS]") and "opções:" in got.out and "comandos:" in got.out
    assert "  switch [ACCOUNT]           troca o login" in got.out and "Códigos de saída: 0 ok" in got.out


def test_the_help_is_in_english_by_default(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    got = run(capsys, "--help")
    assert got.out.startswith("usage: kswap") and "options:" in got.out and "commands:" in got.out


def test_an_error_is_said_in_portuguese_on_stderr_with_the_same_exit_code(tmp_path, monkeypatch, capsys, portuguese):
    cli_world(tmp_path, monkeypatch)
    got = run(capsys, "switch", "nobody")
    assert got.code == 1 and got.out == "" and got.err == "kswap: erro: nenhuma conta corresponde a 'nobody'\n"


def test_a_usage_error_is_said_in_portuguese_with_exit_two(tmp_path, monkeypatch, capsys, portuguese):
    cli_world(tmp_path, monkeypatch)
    got = run(capsys, "list", "--force")
    assert got.code == 2 and got.err.startswith("kswap: erro: --force só vale para 'import', 'switch ACCOUNT' e 'ide switch'\nTente 'kswap help'.")


@pytest.mark.parametrize("argv, expected", [
    (["--strategy", "x", "list"], "argumento --strategy: valor inválido: 'x'"),
    (["list", "--bogus"], "argumentos não reconhecidos: --bogus"),
    (["add", "--slot", "x"], "argumento --slot: valor inteiro inválido: 'x'"),
    (["list", "--alias"], "argumento --alias: esperava um valor"),
])
def test_the_messages_of_argparse_are_translated_too(tmp_path, monkeypatch, capsys, portuguese, argv, expected):
    cli_world(tmp_path, monkeypatch)
    got = run(capsys, *argv)
    assert got.code == 2 and expected in got.err


def test_the_list_table_is_in_portuguese_and_the_json_is_not(tmp_path, monkeypatch, capsys, portuguese):
    cli_world(tmp_path, monkeypatch)
    table = run(capsys, "list")
    assert table.code == 0 and "Conta" in table.out.splitlines()[0] and "Créditos" in table.out.splitlines()[0]
    assert "Account" not in table.out.splitlines()[0]


@pytest.mark.parametrize("argv", [
    ["list", "--json"], ["status", "--json"], ["config", "list", "--json"], ["config", "get", "backups.keep", "--json"],
    ["switch", "nobody", "--json"], ["config", "get", "nope", "--json"],
])
def test_json_and_exit_codes_are_the_same_in_both_languages(tmp_path, monkeypatch, capsys, argv):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setenv("KSWAP_LANG", "en")
    english = run(capsys, *argv)
    monkeypatch.setenv("KSWAP_LANG", "pt_BR")
    portuguese_run = run(capsys, *argv)
    assert portuguese_run.code == english.code
    assert _drop_times(json.loads(portuguese_run.out)) == _drop_times(json.loads(english.out))


def test_the_json_error_message_stays_in_english_whatever_the_language(tmp_path, monkeypatch, capsys, portuguese):
    cli_world(tmp_path, monkeypatch)
    got = run(capsys, "switch", "nobody", "--json")
    assert got.code == 1 and got.json()["error"]["message"] == "no account matches 'nobody'"


def test_a_switch_in_json_mode_is_the_same_in_both_languages(tmp_path, monkeypatch, capsys):
    """A switch changes the world, so each language gets its own: the documents are equal all the same."""
    documents = []
    for language in ("en", "pt_BR"):
        monkeypatch.setenv("KSWAP_LANG", language)
        cli_world(tmp_path / language, monkeypatch)
        got = run(capsys, "switch", "2", "--json")
        assert got.code == 0
        documents.append(_drop_times(got.json()))
    assert documents[0] == documents[1] and documents[0]["message"] == "Switched to account 2 (b@example.com)"


def test_a_warning_on_stderr_in_json_mode_is_in_english_too(tmp_path, monkeypatch, capsys, portuguese):
    cli_world(tmp_path, monkeypatch)
    from kiro_swap import paths

    paths.settings_file().parent.mkdir(parents=True, exist_ok=True)
    paths.settings_file().write_text('{"schemaVersion": 1, "settings": {"future.key": 1}}')
    got = run(capsys, "config", "list", "--json")
    assert got.code == 0 and "unrecognized setting 'future.key'" in got.err and "aviso" not in got.err


# --- which language: KSWAP_LANG, then ui.language, then the locale -----------------------------------------


def _says(capsys, text):
    got = run(capsys, "switch", "nobody")
    return text in got.err


def test_the_variable_beats_the_setting_which_beats_the_locale(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.delenv("KSWAP_LANG")
    monkeypatch.setenv("LANG", "pt_BR.UTF-8")
    assert _says(capsys, "nenhuma conta corresponde")  # the locale
    assert run(capsys, "config", "set", "ui.language", "en").out == "ui.language = en\n"
    assert _says(capsys, "no account matches")  # the setting beats the locale
    monkeypatch.setenv("KSWAP_LANG", "pt_BR")
    assert _says(capsys, "nenhuma conta corresponde")  # the variable beats the setting
    monkeypatch.setenv("KSWAP_LANG", "auto")
    assert _says(capsys, "no account matches")  # auto asks the next source: the setting
    run(capsys, "config", "set", "ui.language", "auto")
    assert _says(capsys, "nenhuma conta corresponde")  # ... and then the locale


def test_ui_language_takes_only_auto_en_and_pt_br(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    assert run(capsys, "config", "set", "ui.language", "fr").code == 1
    assert run(capsys, "config", "get", "ui.language").out == "auto\n"


def test_a_broken_settings_file_does_not_stop_the_locale_from_choosing(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.delenv("KSWAP_LANG")
    monkeypatch.setenv("LC_ALL", "pt_BR.UTF-8")
    from kiro_swap import paths

    paths.settings_file().parent.mkdir(parents=True, exist_ok=True)
    paths.settings_file().write_text("{not json")
    got = run(capsys, "status")
    assert got.code == 1 and "não é um JSON válido" in got.err


# --- confirmation questions --------------------------------------------------------------------------------


@pytest.mark.parametrize("language, answer, removed", [
    ("pt_BR", "s\n", True), ("pt_BR", "sim\n", True), ("pt_BR", "y\n", True), ("pt_BR", "n\n", False), ("pt_BR", "\n", False),
    ("en", "y\n", True), ("en", "yes\n", True), ("en", "s\n", False), ("en", "sim\n", False),
])
def test_a_question_takes_s_or_sim_in_portuguese_and_only_y_or_yes_in_english(tmp_path, monkeypatch, capsys, language, answer, removed):
    cli_world(tmp_path, monkeypatch)
    monkeypatch.setenv("KSWAP_LANG", language)
    tty_stdin(monkeypatch, answer)
    got = run(capsys, "remove", "3")
    assert got.code == 0 and ("[s/N]" in got.err if language == "pt_BR" else "[y/N]" in got.err)
    assert (got.out.startswith("Removeu") or got.out.startswith("Removed")) == removed


# --- the terminal's encoding -------------------------------------------------------------------------------


def _ascii_stream():
    return io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict")


def test_an_ascii_terminal_gets_question_marks_instead_of_a_crash(tmp_path, monkeypatch, capsys, portuguese):
    cli_world(tmp_path, monkeypatch)
    out, err = _ascii_stream(), _ascii_stream()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    code = cli.main(["list", "--force"])
    err.flush()
    assert code == 2
    assert b"s? vale para" in err.buffer.getvalue()  # "só" lost its accent, nothing raised


def test_a_utf8_terminal_is_left_as_it_is(tmp_path, monkeypatch, portuguese):
    cli_world(tmp_path, monkeypatch)
    out, err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8"), io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    cli.main(["list", "--force"])
    err.flush()
    assert "só vale para".encode() in err.buffer.getvalue()


def test_the_language_is_back_to_english_after_each_test_for_the_next_one():
    assert i18n.current() == "en"


def test_with_json_even_an_argparse_refusal_is_in_english(tmp_path, monkeypatch, capsys, portuguese):
    cli_world(tmp_path, monkeypatch)
    got = run(capsys, "list", "--json", "--bogus")
    assert got.code == 2 and "unrecognized arguments" in got.err and "kswap: erro:" not in got.err
    assert "kswap: erro:" in run(capsys, "list", "--bogus").err  # without --json it stays Portuguese


def test_a_json_flag_after_the_double_dash_belongs_to_kiro_cli_and_changes_nothing(tmp_path, monkeypatch, capsys, portuguese):
    cli_world(tmp_path, monkeypatch)
    assert "kswap: erro:" in run(capsys, "exec", "--bogus", "--", "--json").err


def test_an_unknown_kswap_lang_does_not_beat_the_setting(tmp_path, monkeypatch, capsys):
    cli_world(tmp_path, monkeypatch)
    assert run(capsys, "config", "set", "ui.language", "pt_BR").code == 0
    monkeypatch.setenv("KSWAP_LANG", "xx")
    assert _says(capsys, "nenhuma conta corresponde")
