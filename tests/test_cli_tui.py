"""`kswap tui`, `kswap watch` and `kswap` alone on a terminal, through main() with the terminal faked."""

from __future__ import annotations

import sys

import pytest
from helpers_cli import TtyStream, cli_world, run, tty_stdin, tty_stdout

from kiro_swap import cli, tuimodel, tuiscreen


@pytest.fixture
def launched(monkeypatch):
    """Replace the terminal part: record what the dashboard was started with."""
    seen: dict = {}

    def fake(app, **kwargs):
        seen.update(kwargs, app=app)
        return 0

    monkeypatch.setattr(tuiscreen, "launch", fake)
    return seen


@pytest.fixture
def world(tmp_path, monkeypatch):
    return cli_world(tmp_path, monkeypatch)


def test_tui_starts_the_dashboard_with_the_default_interval(world, launched, capsys):
    got = run(capsys, "tui")

    assert got.code == 0 and (launched["mode"], launched["interval"], launched["auto"]) == (tuimodel.MODE_TUI, 30.0, False)


def test_watch_takes_an_interval_and_auto(world, launched, capsys):
    got = run(capsys, "watch", "--interval", "5", "--auto")

    assert got.code == 0 and (launched["mode"], launched["interval"], launched["auto"]) == (tuimodel.MODE_WATCH, 5.0, True)


@pytest.mark.parametrize("legacy, mode", [("--tui", tuimodel.MODE_TUI), ("--watch", tuimodel.MODE_WATCH)])
def test_the_legacy_spellings_work(world, launched, capsys, legacy, mode):
    assert run(capsys, legacy).code == 0 and launched["mode"] == mode


def test_the_dashboard_the_command_builds_reads_the_real_roster(world, launched, capsys):
    run(capsys, "tui")

    shot = launched["app"].snapshot(refresh=False)

    assert [r.number for r in shot.rows] == [1, 2, 3]


@pytest.mark.parametrize("argv, message", [
    (["tui", "--json"], "--json only applies to"),
    (["watch", "--once"], "--once only applies to 'auto'"),
    (["list", "--auto"], "--auto only applies to 'tui' and 'watch'"),
    (["list", "--interval", "5"], "--interval only applies to auto, tui and watch"),
    (["tui", "--interval", "0.1"], "--interval must be between 1"),
    (["tui", "--interval", "soon"], "--interval must be a number"),
    (["watch", "now"], "'watch' takes at most 0 arguments"),
    (["tui", "--threshold", "90"], "--threshold only applies to 'auto'"),
])
def test_the_flags_that_do_not_fit_are_usage_errors(world, launched, capsys, argv, message):
    got = run(capsys, *argv)

    assert got.code == 2 and message in got.err and got.out == "" and not launched


def test_kswap_alone_on_a_terminal_opens_the_dashboard(world, launched, monkeypatch, capsys):
    tty_stdin(monkeypatch)
    tty_stdout(monkeypatch)

    code = cli.main([])

    assert code == 0 and launched["mode"] == tuimodel.MODE_TUI


def test_kswap_alone_with_only_stdout_on_a_terminal_still_prints_the_help(world, launched, monkeypatch):
    stream = tty_stdout(monkeypatch)

    assert cli.main([]) == 0 and stream.getvalue().startswith("usage: kswap") and not launched


def test_kswap_alone_without_a_terminal_is_still_the_usage_error(world, launched, capsys):
    got = run(capsys)

    assert got.code == 2 and "no command given" in got.err and not launched


@pytest.mark.parametrize("why", ["dumb", "no curses", "launch refused"])
def test_kswap_alone_on_a_terminal_that_cannot_draw_the_dashboard_prints_the_help_not_an_error(world, monkeypatch, why):
    tty_stdin(monkeypatch)
    stream = tty_stdout(monkeypatch)
    if why == "dumb":
        monkeypatch.setenv("TERM", "dumb")
    elif why == "no curses":
        monkeypatch.setitem(sys.modules, "curses", None)
    else:
        monkeypatch.setattr(tuiscreen, "launch", lambda app, **k: (_ for _ in ()).throw(cli.TerminalUnavailable("curses could not start")))

    assert cli.main([]) == 0 and stream.getvalue().startswith("usage: kswap")


def test_kswap_tui_asked_for_by_name_still_fails_where_the_dashboard_cannot_run(world, monkeypatch, capsys):
    tty_stdin(monkeypatch)
    monkeypatch.setattr(sys, "stdout", TtyStream())
    monkeypatch.setenv("TERM", "dumb")

    assert cli.main(["tui"]) == 1


def test_the_dashboard_goes_through_the_checks_of_every_command(world, launched, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_refuse_root", lambda: (_ for _ in ()).throw(cli.KswapError("no root")))

    got = run(capsys, "tui")

    assert got.code == 1 and "no root" in got.err and not launched


def test_ctrl_c_in_the_dashboard_exits_130(world, monkeypatch, capsys):
    monkeypatch.setattr(tuiscreen, "launch", lambda app, **k: (_ for _ in ()).throw(KeyboardInterrupt))

    assert run(capsys, "tui").code == 130


def test_without_a_tty_the_message_says_what_to_do_and_there_is_no_traceback(world, capsys):
    got = run(capsys, "tui")

    assert got.code == 1 and got.out == ""
    assert got.err == "kswap: error: the dashboard needs an interactive terminal (stdin and stdout must be a TTY); use `kswap list` or `kswap status` instead\n"


def test_term_dumb_is_refused_with_its_name(world, monkeypatch, capsys):
    tty_stdin(monkeypatch)
    monkeypatch.setattr(sys, "stdout", TtyStream())
    monkeypatch.setenv("TERM", "dumb")

    code = cli.main(["watch"])

    assert code == 1
    assert "TERM=dumb" in capsys.readouterr().err


def test_a_python_without_curses_is_refused_clearly(world, monkeypatch, capsys):
    tty_stdin(monkeypatch)
    monkeypatch.setattr(sys, "stdout", TtyStream())
    monkeypatch.setitem(sys.modules, "curses", None)

    assert cli.main(["tui"]) == 1
    assert "no curses module" in capsys.readouterr().err


def test_the_help_lists_both_commands(world, capsys):
    out = run(capsys, "help").out

    assert "tui [--interval S] [--auto]" in out and "watch [--interval S] [--auto]" in out
