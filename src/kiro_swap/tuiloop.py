"""The loop of `tui` and `watch`: draw, wait for a key or for the next reading, act.

It knows no terminal and no kiro-cli: the screen (`size`, `draw`, `key`) and the app (`snapshot`,
`switch`, `toggle_disabled`, `auto_tick`) are passed in, so tests drive it with fakes. A failure of an
action (a KswapError or an OSError) is shown in the message line and the loop goes on; Ctrl-C
(KeyboardInterrupt) is not caught here.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Callable, Protocol, Sequence

from . import tuimodel as m
from .exceptions import KswapError
from .textsafe import printable
from .i18n import _


class Screen(Protocol):
    def size(self) -> tuple[int, int]: ...  # width, height

    def draw(self, lines: Sequence[m.Line]) -> None: ...

    def key(self, timeout: float) -> str | None: ...  # a key name, or None when `timeout` seconds went by


class App(Protocol):
    def snapshot(self, refresh: bool) -> m.Snapshot: ...

    def switch(self, number: int) -> m.Notice: ...

    def toggle_disabled(self, number: int, disabled: bool) -> m.Notice: ...

    def auto_tick(self) -> m.Notice: ...


def _guard(action: Callable[[], m.Notice]) -> m.Notice:
    try:
        return action()
    except (KswapError, OSError) as exc:
        return m.Notice(printable(str(exc) or type(exc).__name__), error=True)


_CHANGING = (m.SWITCH, m.TOGGLE_DISABLED, m.TOGGLE_AUTO)  # the actions that change an account or the auto-switch


class Loop:
    def __init__(self, app: App, screen: Screen, state: m.State, clock: Callable[[], float] = time.monotonic) -> None:
        self.app, self.screen, self.state, self.clock = app, screen, state, clock
        self.next_at = clock()

    # -- helpers -------------------------------------------------------------------------------------------

    def _draw(self) -> None:
        width, height = self.screen.size()
        self.screen.draw(m.render(self.state, width, height))

    def _busy(self, text: str) -> None:
        """Say what is about to take a while (kiro-cli answers in seconds), then draw it."""
        self.state = m.notify(self.state, m.Notice(text))
        self._draw()

    def _reload(self, refresh: bool) -> m.Notice | None:
        """New rows; a failure keeps the old ones and is returned as the notice to show."""
        try:
            self.state = m.with_snapshot(self.state, self.app.snapshot(refresh))
        except (KswapError, OSError) as exc:
            return m.Notice(printable(str(exc) or type(exc).__name__), error=True)
        return None

    def _finish(self, notice: m.Notice | None) -> None:
        self.state = m.notify(self.state, notice or m.Notice(""))
        self.next_at = self.clock() + self.state.interval

    # -- actions -------------------------------------------------------------------------------------------

    def _refresh(self, text: str, refresh: bool) -> None:
        self._busy(text)
        self._finish(self._reload(refresh))

    def _periodic(self) -> None:
        watching = self.state.mode == m.MODE_WATCH
        notice = None
        if self.state.auto:
            self._busy(_("Checking the credit (auto)..."))
            notice = _guard(self.app.auto_tick)
        failed = self._reload(refresh=watching and not self.state.auto)
        self._finish(failed or notice)

    def _change(self, text: str, action: Callable[[], m.Notice]) -> None:
        self._busy(text)
        notice = _guard(action)
        failed = self._reload(refresh=False)
        if failed and not notice.error:
            notice = m.Notice(_("{text} (the list could not be read again: {error})", text=notice.text, error=failed.text), error=True)
        self._finish(notice)

    def _switch(self) -> None:
        row = m.selected(self.state)
        if row is not None:
            self._change(_("Switching to account {number}...", number=row.number), lambda: self.app.switch(row.number))

    def _toggle_disabled(self) -> None:
        row = m.selected(self.state)
        if row is not None:
            text = _("Enabling account {number}...", number=row.number) if row.disabled else _("Disabling account {number}...", number=row.number)
            self._change(text,
                         lambda: self.app.toggle_disabled(row.number, not row.disabled))

    def _toggle_auto(self) -> None:
        on = not self.state.auto
        self.state = m.notify(replace(self.state, auto=on), m.Notice(
            _("Auto-switch on: every {interval:g}s, at each account's threshold", interval=self.state.interval) if on else _("Auto-switch off")))
        self.next_at = self.clock()  # a check now

    def _watch(self, mode: str, can_return: bool) -> None:
        self.state = replace(self.state, mode=mode, can_return=can_return, message="")
        self._refresh(_("Reading..."), refresh=mode == m.MODE_WATCH and not self.state.auto)

    def _act(self, action: str) -> None:
        if action in (m.UP, m.DOWN):
            self.state = m.move(self.state, -1 if action == m.UP else 1)
        elif action == m.REFRESH:
            self._refresh(_("Refreshing..."), refresh=True)
        elif action == m.SWITCH:
            self._switch()
        elif action == m.TOGGLE_DISABLED:
            self._toggle_disabled()
        elif action == m.TOGGLE_AUTO:
            self._toggle_auto()
        elif action == m.WATCH:
            self._watch(m.MODE_WATCH, can_return=True)
        else:  # BACK
            self._watch(m.MODE_TUI, can_return=False)

    # -- the loop ------------------------------------------------------------------------------------------

    def run(self) -> int:
        """Returns 0 when the user quits."""
        self._refresh(_("Reading..."), refresh=self.state.mode == m.MODE_WATCH)
        while True:
            self._draw()
            key = self.screen.key(max(self.next_at - self.clock(), 0.0))
            if key is None:
                if self.clock() >= self.next_at:
                    self._periodic()
                continue
            action = m.action_for(self.state, key)
            if action == m.QUIT:
                return 0
            if action in _CHANGING and not m.fits(*self.screen.size()):
                continue  # the table is not on screen: do not change an account the user cannot see
            if action is not None:
                self._act(action)
