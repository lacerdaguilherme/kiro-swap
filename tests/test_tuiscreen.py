"""The curses side of the dashboard, against a fake curses module and fake windows (the real one: test_tui_pty)."""

from __future__ import annotations

import io
import os
import signal
import sys
import types

import pytest

from kiro_swap import tuimodel as m
from kiro_swap import tuiscreen
from kiro_swap.exceptions import TerminalUnavailable


class FakeError(Exception):
    pass


class FakeWindow:
    def __init__(self, size=(100, 20), keys=(), fail_addstr=None):
        self.size, self.keys, self.fail_addstr = size, list(keys), fail_addstr
        self.added: list[tuple[int, str, int]] = []
        self.timeouts: list[int] = []
        self.erased = self.refreshed = 0
        self.keypad_calls: list[bool] = []

    def getmaxyx(self):
        return self.size[1], self.size[0]

    def erase(self):
        self.erased += 1

    def refresh(self):
        self.refreshed += 1

    def addstr(self, y, x, text, attr):
        if self.fail_addstr:
            raise self.fail_addstr
        self.added.append((y, text, attr))

    def timeout(self, ms):
        self.timeouts.append(ms)

    def getch(self):
        return self.keys.pop(0)

    def keypad(self, flag):
        self.keypad_calls.append(flag)


def fake_curses(window=None, *, colors=True, init_error=None, color_error=False):
    calls: list[str] = []
    mod = types.SimpleNamespace(
        error=FakeError, A_BOLD=1, A_REVERSE=2, A_DIM=4, KEY_UP=259, KEY_DOWN=258, KEY_ENTER=343, KEY_RESIZE=410,
        COLOR_GREEN=2, COLOR_RED=1, calls=calls)

    def initscr():
        calls.append("initscr")
        if init_error:
            raise init_error
        return window

    def has_colors():
        return colors

    def start_color():
        if color_error:
            raise FakeError("no colors")
        calls.append("start_color")

    mod.initscr, mod.has_colors, mod.start_color = initscr, has_colors, start_color
    mod.use_default_colors = lambda: calls.append("default_colors")
    mod.init_pair = lambda n, fg, bg: calls.append(f"pair{n}")
    mod.color_pair = lambda n: n * 256
    for name in ("noecho", "cbreak", "nocbreak", "echo", "endwin"):
        setattr(mod, name, (lambda n: lambda: calls.append(n))(name))
    mod.curs_set = lambda n: calls.append(f"curs_set{n}")
    return mod


class Tty(io.StringIO):
    def isatty(self):
        return True


# --- check_terminal --------------------------------------------------------------------------------------


def check(env, stdin=None, stdout=None, size=(100, 30), monkeypatch=None):
    monkeypatch.setattr(tuiscreen, "_terminal_size", lambda stream: size)
    tuiscreen.check_terminal(env, stdin or Tty(), stdout or Tty())


def test_a_normal_terminal_passes(monkeypatch):
    check({"TERM": "xterm-256color"}, monkeypatch=monkeypatch)


@pytest.mark.parametrize("stdin, stdout", [(io.StringIO(), None), (None, io.StringIO()), (io.StringIO(), io.StringIO())])
def test_without_a_tty_it_says_so_and_points_to_list(monkeypatch, stdin, stdout):
    with pytest.raises(TerminalUnavailable, match=r"interactive terminal.*kswap list"):
        check({"TERM": "xterm"}, stdin, stdout, monkeypatch=monkeypatch)


@pytest.mark.parametrize("env, word", [({"TERM": "dumb"}, "dumb"), ({}, "(unset)"), ({"TERM": ""}, "(unset)")])
def test_a_term_that_cannot_move_the_cursor_is_refused(monkeypatch, env, word):
    with pytest.raises(TerminalUnavailable, match=rf"TERM={word.replace('(', r'\(').replace(')', r'\)')}"):
        check(env, monkeypatch=monkeypatch)


def test_a_terminal_that_is_too_small_is_refused_with_its_size(monkeypatch):
    with pytest.raises(TerminalUnavailable, match=r"too small \(39x30\).*40x8"):
        check({"TERM": "xterm"}, size=(39, 30), monkeypatch=monkeypatch)
    with pytest.raises(TerminalUnavailable, match=r"too small \(100x7\)"):
        check({"TERM": "xterm"}, size=(100, 7), monkeypatch=monkeypatch)


def test_a_terminal_whose_size_is_unknown_is_not_refused_for_it(monkeypatch):
    check({"TERM": "xterm"}, size=None, monkeypatch=monkeypatch)


def test_the_size_comes_from_the_file_descriptor_of_stdout(monkeypatch):
    monkeypatch.setattr(os, "get_terminal_size", lambda fd: os.terminal_size((90, 25)))

    class Stream:
        def fileno(self):
            return 7

    assert tuiscreen._terminal_size(Stream()) == (90, 25)
    assert tuiscreen._terminal_size(io.StringIO()) is None  # no fileno

    def boom(fd):
        raise OSError

    monkeypatch.setattr(os, "get_terminal_size", boom)
    assert tuiscreen._terminal_size(Stream()) is None


def test_a_python_without_curses_gets_a_clear_message(monkeypatch):
    monkeypatch.setitem(sys.modules, "curses", None)  # import curses -> ImportError

    with pytest.raises(TerminalUnavailable, match=r"no curses module.*kswap list"):
        tuiscreen._load_curses()


def test_curses_is_loaded_when_it_exists():
    assert tuiscreen._load_curses().__name__ == "curses"


# --- the screen ------------------------------------------------------------------------------------------


def screen(window=None, *, color=True, **kwargs):
    window = window or FakeWindow()
    curses = fake_curses(window, **kwargs)
    return tuiscreen.CursesScreen(curses, window, color=color), window, curses


def test_size_is_width_then_height():
    scr, _, _ = screen(FakeWindow(size=(80, 24)))

    assert scr.size() == (80, 24)


def test_a_frame_is_drawn_line_by_line_with_the_style_of_each_line():
    scr, window, _ = screen()

    scr.draw([m.Line("title", m.STYLE_HEADER), m.Line("row", m.STYLE_ACTIVE), m.Line("cur", m.STYLE_NORMAL, selected=True)])

    assert window.erased == 1 and window.refreshed == 1
    (_, t0, a0), (_, t1, a1), (y2, t2, a2) = window.added
    assert (t0, a0) == ("title", 1) and (t1, a1) == ("row", 1 | 256) and y2 == 2
    assert a2 == 2 and t2 == "cur".ljust(99)  # reverse video over the whole width


def test_lines_past_the_height_and_text_past_the_width_are_cut():
    scr, window, _ = screen(FakeWindow(size=(10, 2)))

    scr.draw([m.Line("x" * 30), m.Line("b"), m.Line("c")])

    assert [t for _, t, _ in window.added] == ["x" * 9, "b"]


def test_without_color_the_styles_use_bold_and_dim_only():
    scr, window, curses = screen(color=False)
    scr.draw([m.Line("a", m.STYLE_ACTIVE), m.Line("b", m.STYLE_BAD), m.Line("c", m.STYLE_DIM)])

    assert [a for *_, a in window.added] == [1, 1, 4] and "start_color" not in curses.calls


def test_a_terminal_with_no_colors_or_a_color_error_falls_back():
    for kwargs in ({"colors": False}, {"color_error": True}):
        scr, window, _ = screen(**kwargs)
        scr.draw([m.Line("a", m.STYLE_BAD)])
        assert window.added[0][2] == 1


def test_a_character_the_locale_cannot_show_is_drawn_as_a_question_mark():
    window = FakeWindow()
    real = window.addstr

    def addstr(y, x, text, attr):
        if "é" in text:
            raise UnicodeEncodeError("ascii", text, 0, 1, "no")
        real(y, x, text, attr)

    window.addstr = addstr
    scr, _, _ = screen(window)

    scr.draw([m.Line("caf\u00e9")])

    assert window.added[0][1] == "caf?"


def test_a_write_the_window_refuses_is_ignored():
    scr, window, _ = screen(FakeWindow(fail_addstr=FakeError("beyond the edge")))

    scr.draw([m.Line("x")])

    assert window.refreshed == 1


@pytest.mark.parametrize("code, name", [
    (259, "up"), (258, "down"), (10, "enter"), (13, "enter"), (343, "enter"), (410, "resize"),
    (ord("q"), "q"), (ord("J"), "J"), (27, "other"), (265, "other"), (400, "other"), (-1, None),
])
def test_keys_get_names(code, name):
    scr, window, _ = screen(FakeWindow(keys=[code]))

    assert scr.key(2.5) == name and window.timeouts == [2500]


def test_a_very_long_wait_is_capped():
    scr, window, _ = screen(FakeWindow(keys=[-1]))

    scr.key(31_536_000)

    assert window.timeouts == [tuiscreen._MAX_WAIT_MS]


# --- launch ----------------------------------------------------------------------------------------------


class QuitApp:
    def snapshot(self, refresh):
        return m.Snapshot((), "12:00:00", ())


def start(monkeypatch, curses, **kwargs):
    monkeypatch.setattr(tuiscreen, "_load_curses", lambda: curses)
    monkeypatch.setattr(tuiscreen, "_terminal_size", lambda stream: (100, 30))
    return tuiscreen.launch(QuitApp(), mode=m.MODE_TUI, interval=30, auto=False, env={"TERM": "xterm"}, stdin=Tty(), stdout=Tty(), **kwargs)


def test_launch_sets_the_terminal_up_runs_the_loop_and_always_puts_it_back(monkeypatch):
    window = FakeWindow(keys=[ord("q")])
    curses = fake_curses(window)

    assert start(monkeypatch, curses) == 0

    assert curses.calls[0] == "initscr" and "noecho" in curses.calls and "cbreak" in curses.calls and "curs_set0" in curses.calls
    assert curses.calls[-3:] == ["nocbreak", "echo", "endwin"] and window.keypad_calls == [True, False]


def test_the_terminal_is_put_back_when_ctrl_c_arrives(monkeypatch):
    window = FakeWindow(keys=[])  # getch -> IndexError would be a test bug: raise Ctrl-C instead
    window.getch = lambda: (_ for _ in ()).throw(KeyboardInterrupt)
    curses = fake_curses(window)

    with pytest.raises(KeyboardInterrupt):
        start(monkeypatch, curses)

    assert curses.calls[-1] == "endwin"


def test_sigterm_during_the_dashboard_is_an_interrupt_and_the_handler_is_put_back(monkeypatch):
    before = signal.getsignal(signal.SIGTERM)
    window = FakeWindow()
    window.getch = lambda: os.kill(os.getpid(), signal.SIGTERM) or -1
    curses = fake_curses(window)

    with pytest.raises(KeyboardInterrupt):
        start(monkeypatch, curses)

    assert curses.calls[-1] == "endwin" and signal.getsignal(signal.SIGTERM) == before


def test_a_terminal_curses_cannot_start_on_is_a_clear_error(monkeypatch):
    curses = fake_curses(init_error=FakeError("setupterm: could not find terminal"))

    with pytest.raises(TerminalUnavailable, match=r"could not start.*could not find terminal.*kswap list"):
        start(monkeypatch, curses)

    assert "endwin" not in curses.calls


def test_a_curses_error_while_restoring_does_not_hide_endwin(monkeypatch):
    window = FakeWindow(keys=[ord("q")])
    window.keypad = lambda flag: (_ for _ in ()).throw(FakeError("bad")) if flag is False else None
    curses = fake_curses(window)

    start(monkeypatch, curses)

    assert curses.calls[-1] == "endwin"


def test_launch_checks_the_terminal_before_touching_it(monkeypatch):
    curses = fake_curses(FakeWindow())
    monkeypatch.setattr(tuiscreen, "_load_curses", lambda: curses)

    with pytest.raises(TerminalUnavailable):
        tuiscreen.launch(QuitApp(), mode=m.MODE_TUI, interval=30, auto=False, env={"TERM": "dumb"}, stdin=Tty(), stdout=Tty())

    assert curses.calls == []


def test_launch_without_arguments_looks_at_the_real_streams(monkeypatch):
    monkeypatch.setattr(tuiscreen, "_load_curses", lambda: fake_curses(FakeWindow()))
    monkeypatch.setenv("TERM", "xterm")

    with pytest.raises(TerminalUnavailable, match="interactive terminal"):  # pytest's stdin is not a TTY
        tuiscreen.launch(QuitApp(), mode=m.MODE_TUI, interval=30, auto=False)
