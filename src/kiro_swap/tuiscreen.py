"""The terminal side of `tui` and `watch`: checks, curses setup, drawing and keys.

curses is imported only here and only when a dashboard starts, so every other command works on a Python
without `_curses` (a few minimal builds). Whatever makes a dashboard impossible (no `_curses`, no TTY,
TERM unset or `dumb`, a terminal too small, a TERM that terminfo does not know) is a TerminalUnavailable
with a message that says what to do; it never shows a traceback.
"""

from __future__ import annotations

import contextlib
import locale
import os
import signal
import sys
from types import ModuleType
from typing import Iterator, Mapping, Sequence, TextIO

from . import tuimodel as m
from .exceptions import TerminalUnavailable
from .tuiloop import App, Loop
from .i18n import N_, _

_MAX_WAIT_MS = 3_600_000  # curses takes an int of milliseconds; a longer wait only wakes up and waits again
_FALLBACK = N_("use `kswap list` or `kswap status` instead")  # a msgid: `_(_FALLBACK)` where it is shown


def _load_curses() -> ModuleType:
    try:
        import curses
    except ImportError:
        raise TerminalUnavailable(_("this Python has no curses module (_curses), which the dashboard needs; {fallback}", fallback=_(_FALLBACK))) from None
    return curses


def _terminal_size(stream: TextIO) -> tuple[int, int] | None:
    try:
        size = os.get_terminal_size(stream.fileno())
    except (OSError, ValueError, AttributeError):
        return None
    return size.columns, size.lines


def check_terminal(env: Mapping[str, str], stdin: TextIO, stdout: TextIO) -> None:
    """Raise TerminalUnavailable unless a dashboard can be drawn here."""
    if not (stdin.isatty() and stdout.isatty()):
        raise TerminalUnavailable(_("the dashboard needs an interactive terminal (stdin and stdout must be a TTY); {fallback}", fallback=_(_FALLBACK)))
    if env.get("TERM", "") in ("", "dumb"):
        raise TerminalUnavailable(_("the dashboard cannot run with TERM={term}: set TERM to your terminal's type (for example "
                                    "xterm-256color); {fallback}", term=env.get('TERM') or _("(unset)"), fallback=_(_FALLBACK)))
    size = _terminal_size(stdout)
    if size is not None and not m.fits(*size):
        raise TerminalUnavailable(_("the terminal is too small ({width}x{height}); the dashboard needs at least "
                                    "{min_width}x{min_height}", width=size[0], height=size[1], min_width=m.MIN_WIDTH, min_height=m.MIN_HEIGHT))


class CursesScreen:
    """The Screen of `tuiloop` on a curses window. `curses` is passed in so a fake can stand for it."""

    def __init__(self, curses: ModuleType, window, color: bool) -> None:
        self.curses, self.window = curses, window
        bold, reverse, dim = curses.A_BOLD, curses.A_REVERSE, curses.A_DIM
        self.attrs = {m.STYLE_NORMAL: 0, m.STYLE_ACTIVE: bold, m.STYLE_BAD: bold, m.STYLE_DIM: dim,
                      m.STYLE_HEADER: bold, m.STYLE_ERROR: bold}
        self.reverse = reverse
        if color and self._start_colors():
            self.attrs[m.STYLE_ACTIVE] = bold | curses.color_pair(1)
            self.attrs[m.STYLE_BAD] = curses.color_pair(2)
            self.attrs[m.STYLE_ERROR] = bold | curses.color_pair(2)

    def _start_colors(self) -> bool:
        curses = self.curses
        try:
            if not curses.has_colors():
                return False
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_GREEN, -1)
            curses.init_pair(2, curses.COLOR_RED, -1)
        except curses.error:
            return False
        return True

    def size(self) -> tuple[int, int]:
        height, width = self.window.getmaxyx()
        return width, height

    def _put(self, y: int, text: str, attr: int) -> None:
        try:
            self.window.addstr(y, 0, text, attr)
        except UnicodeEncodeError:  # a locale that cannot show the character
            self._put(y, text.encode("ascii", "replace").decode("ascii"), attr)
        except self.curses.error:  # the window shrank under us: the next frame fits
            pass

    def draw(self, lines: Sequence[m.Line]) -> None:
        width, height = self.size()
        self.window.erase()
        for y, line in enumerate(lines[:height]):
            text = line.text[:max(width - 1, 0)]
            attr = self.attrs[line.style]
            if line.selected:
                text, attr = text.ljust(max(width - 1, 0)), attr | self.reverse
            self._put(y, text, attr)
        self.window.refresh()

    def _name(self, code: int) -> str:
        curses = self.curses
        if code in (curses.KEY_ENTER, 10, 13):
            return "enter"
        named = {curses.KEY_UP: "up", curses.KEY_DOWN: "down", curses.KEY_RESIZE: "resize"}
        if code in named:
            return named[code]
        return chr(code) if 32 <= code < 127 else "other"

    def key(self, timeout: float) -> str | None:
        self.window.timeout(min(int(timeout * 1000), _MAX_WAIT_MS))
        code = self.window.getch()
        return None if code == -1 else self._name(code)


def _to_interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


@contextlib.contextmanager
def _terminate_as_interrupt() -> Iterator[None]:
    """SIGTERM ends the dashboard like Ctrl-C does, so the terminal is put back."""
    previous = signal.signal(signal.SIGTERM, _to_interrupt)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


@contextlib.contextmanager
def _session(curses: ModuleType) -> Iterator[CursesScreen]:
    with contextlib.suppress(locale.Error):
        locale.setlocale(locale.LC_ALL, "")  # the user's encoding, so non-ASCII text is drawn
    try:
        window = curses.initscr()
    except curses.error as exc:
        raise TerminalUnavailable(_("curses could not start on TERM={term!r} ({exc}); {fallback}",
                                    term=os.environ.get("TERM", ""), exc=exc, fallback=_(_FALLBACK))) from None
    try:
        curses.noecho()
        curses.cbreak()
        window.keypad(True)
        with contextlib.suppress(curses.error):
            curses.curs_set(0)
        yield CursesScreen(curses, window, color=not os.environ.get("NO_COLOR"))
    finally:
        with contextlib.suppress(curses.error):
            window.keypad(False)
            curses.nocbreak()
            curses.echo()
        curses.endwin()


def launch(app: App, *, mode: str, interval: float, auto: bool,
           env: Mapping[str, str] | None = None, stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
    """Open the dashboard and run it until the user quits (0). Ctrl-C and SIGTERM raise KeyboardInterrupt."""
    curses = _load_curses()
    check_terminal(os.environ if env is None else env, stdin or sys.stdin, stdout or sys.stdout)
    state = m.initial_state(mode, interval=interval, auto=auto)
    with _terminate_as_interrupt(), _session(curses) as screen:
        return Loop(app, screen, state).run()
