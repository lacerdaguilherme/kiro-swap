"""The dashboard loop, driven by a fake screen and a fake app: keys in, frames and calls out."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from helpers_switch import account_for
from test_tuimodel import snap, usage, view

from kiro_swap import tuimodel as m
from kiro_swap.exceptions import ConfigError
from kiro_swap.tuiloop import Loop

NOW = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)


class FakeScreen:
    """Plays a script of keys (None = a timeout) and records every frame; running out of keys is a test bug."""

    def __init__(self, keys, size=(100, 20), clock=None, tick=0.0):
        self.marks = []
        self.keys, self.frames, self.timeouts, self.size_value, self.clock, self.tick = list(keys), [], [], size, clock, tick

    def size(self):
        return self.size_value

    def draw(self, lines):
        self.frames.append([line.text for line in lines])
        self.marks.append(next((i - 2 for i, line in enumerate(lines) if line.selected), None))

    def key(self, timeout):
        self.timeouts.append(timeout)
        key = self.keys.pop(0)
        if key is None and self.clock is not None:
            self.clock.now += max(timeout, self.tick)  # the wait really took that long
        return key


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeApp:
    def __init__(self, *views, fail_snapshot=False):
        self.views, self.calls, self.fail_snapshot = list(views), [], fail_snapshot
        self.switch_notice = m.Notice("Switched to account 2")
        self.disable_notice = m.Notice("done")
        self.tick_notice = m.Notice("auto: none: nothing to do")
        self.raises: Exception | None = None

    def snapshot(self, refresh):
        self.calls.append(("snapshot", refresh))
        if self.fail_snapshot:
            raise ConfigError("the database is locked")
        return snap(*self.views)

    def _maybe_raise(self):
        if self.raises:
            raise self.raises

    def switch(self, number):
        self.calls.append(("switch", number))
        self._maybe_raise()
        return self.switch_notice

    def toggle_disabled(self, number, disabled):
        self.calls.append(("disable", number, disabled))
        self._maybe_raise()
        return self.disable_notice

    def auto_tick(self):
        self.calls.append(("auto",))
        self._maybe_raise()
        return self.tick_notice


def make(app, keys, *, mode=m.MODE_TUI, auto=False, interval=30.0, **screen):
    clock = Clock()
    state = m.initial_state(mode, interval=interval, auto=auto)
    scr = FakeScreen(keys, clock=clock, **screen)
    return Loop(app, scr, state, clock), scr, clock


def three():
    return FakeApp(view(1, active=True), view(2, "b"), view(3, "c"))


def test_it_reads_once_at_the_start_and_quits_on_q():
    app = three()
    loop, screen, _ = make(app, ["q"])

    assert loop.run() == 0
    assert app.calls == [("snapshot", False)]
    assert "Reading..." in screen.frames[0][-2] and "a@example.com" in screen.frames[1][2]


def test_a_watch_forces_a_reading_at_the_start():
    app = three()
    loop, _, _ = make(app, ["q"], mode=m.MODE_WATCH)

    loop.run()

    assert app.calls == [("snapshot", True)]


def test_the_cursor_follows_the_arrows_and_jk():
    loop, screen, _ = make(three(), ["down", "j", "j", "up", "k", "q"])

    loop.run()

    assert screen.marks[1:] == [0, 1, 2, 2, 1, 0]  # `j` past the last row stays on it


def test_enter_switches_the_selected_account_and_reads_the_list_again():
    app = three()
    loop, screen, _ = make(app, ["down", "enter", "q"])

    loop.run()

    assert ("switch", 2) in app.calls and app.calls[-1] == ("snapshot", False)
    assert loop.state.message == "Switched to account 2"
    assert any("Switching to account 2..." in f[-2] for f in screen.frames)


def test_a_failing_switch_is_shown_and_the_loop_goes_on():
    app = three()
    app.raises = ConfigError("account 2 is busy")
    loop, screen, _ = make(app, ["enter", "q"])

    loop.run()

    assert loop.state.message == "account 2 is busy" and loop.state.message_error


def test_d_disables_an_enabled_account_and_enables_a_disabled_one():
    app = FakeApp(view(1, active=True), view(2, "b", disabled=True))
    loop, screen, _ = make(app, ["d", "down", "d", "q"])

    loop.run()

    assert [c for c in app.calls if c[0] == "disable"] == [("disable", 1, True), ("disable", 2, False)]
    assert any("Enabling account 2..." in f[-2] for f in screen.frames)


def test_enter_and_d_on_an_empty_list_do_nothing():
    app = FakeApp()
    loop, _, _ = make(app, ["enter", "d", "q"])

    loop.run()

    assert app.calls == [("snapshot", False)]


def test_r_forces_a_reading():
    app = three()
    loop, _, _ = make(app, ["r", "q"])

    loop.run()

    assert app.calls[-1] == ("snapshot", True)


def test_a_reading_that_fails_keeps_the_old_rows_and_says_why():
    app = three()
    loop, _, _ = make(app, ["r", "q"])
    original = app.snapshot
    app.snapshot = lambda refresh: original(refresh) if len(app.calls) < 1 else (_ for _ in ()).throw(ConfigError("the database is locked"))

    loop.run()

    assert len(loop.state.rows) == 3 and "the database is locked" in loop.state.message and loop.state.message_error


def test_a_switch_whose_list_cannot_be_read_again_still_reports_the_switch():
    app = three()
    loop, _, _ = make(app, ["enter", "q"])
    original = app.snapshot

    def flaky(refresh):
        if ("switch", 1) in app.calls:
            raise ConfigError("locked")
        return original(refresh)

    app.snapshot = flaky
    loop.run()

    assert "Switched to account 2" in loop.state.message and "locked" in loop.state.message and loop.state.message_error


def test_the_next_reading_comes_when_the_interval_is_over():
    app = three()
    loop, screen, clock = make(app, [None, None, "q"], interval=30)

    loop.run()

    assert screen.timeouts[0] == pytest.approx(30)
    assert app.calls == [("snapshot", False)] * 3  # the first reading, then one per interval that went by
    assert clock.now >= 1030


def test_a_watch_reads_afresh_at_each_interval():
    app = three()
    loop, _, _ = make(app, [None, "q"], mode=m.MODE_WATCH)

    loop.run()

    assert app.calls == [("snapshot", True), ("snapshot", True)]


def test_a_timeout_before_the_interval_is_over_reads_nothing():
    app = three()
    loop, screen, clock = make(app, [None, "q"])
    screen.clock = None  # the wait did not move the clock

    loop.run()

    assert app.calls == [("snapshot", False)]


def test_a_resize_or_an_unknown_key_only_redraws():
    app = three()
    loop, screen, _ = make(app, ["resize", "x", "q"])

    loop.run()

    assert app.calls == [("snapshot", False)] and len(screen.frames) >= 4


def test_a_small_terminal_shows_the_notice_and_a_bigger_one_the_table():
    loop, screen, _ = make(three(), ["q"], size=(20, 5))

    loop.run()

    assert "too small" in screen.frames[-1][0]


def test_a_turns_auto_on_and_checks_at_once_then_at_every_interval():
    app = three()
    loop, screen, _ = make(app, ["a", None, "a", "q"])

    loop.run()

    assert ("auto",) in app.calls and not loop.state.auto
    assert any("Auto-switch on" in f[-2] for f in screen.frames)
    assert loop.state.message == "Auto-switch off"


def test_the_auto_check_runs_before_the_list_is_read_and_its_notice_is_shown():
    app = three()
    loop, _, _ = make(app, [None, "q"], auto=True)

    loop.run()

    assert app.calls[-2:] == [("auto",), ("snapshot", False)]  # the check already read the credit: no second /usage
    assert loop.state.message == "auto: none: nothing to do"


def test_an_auto_check_that_fails_is_shown():
    app = three()
    app.raises = ConfigError("kiro-cli is not logged in")
    loop, _, _ = make(app, [None, "q"], auto=True)

    loop.run()

    assert loop.state.message == "kiro-cli is not logged in" and loop.state.message_error


def test_w_opens_the_watch_and_t_goes_back():
    app = three()
    loop, screen, _ = make(app, ["w", "enter", "t", "q"])

    loop.run()

    assert loop.state.mode == m.MODE_TUI and not loop.state.can_return
    assert any(f[0].startswith("kswap watch") for f in screen.frames)
    assert not any(c[0] == "switch" for c in app.calls)  # Enter does nothing in a watch
    assert ("snapshot", True) in app.calls


def test_a_watch_started_alone_cannot_go_to_the_tui():
    loop, _, _ = make(three(), ["t", "w", "q"], mode=m.MODE_WATCH)

    loop.run()

    assert loop.state.mode == m.MODE_WATCH


def test_an_os_error_in_an_action_is_shown_not_raised():
    app = three()
    app.raises = PermissionError(13, "Permission denied")
    loop, _, _ = make(app, ["enter", "q"])

    loop.run()

    assert "Permission denied" in loop.state.message


def test_ctrl_c_is_not_swallowed():
    class Interrupted(FakeScreen):
        def key(self, timeout):
            raise KeyboardInterrupt

    loop = Loop(three(), Interrupted([]), m.initial_state(m.MODE_TUI, interval=30, auto=False), Clock())

    with pytest.raises(KeyboardInterrupt):
        loop.run()


# --- a terminal that is too small hides the table: no key may change anything there -----------------------------


@pytest.mark.parametrize("key", ["enter", "d", "a"])
def test_keys_that_change_something_do_nothing_while_the_terminal_is_too_small(key):
    app = three()
    loop, screen, _ = make(app, [key, "q"], size=(30, 5))

    loop.run()

    assert app.calls == [("snapshot", False)]  # only the first reading: no switch, no disable, no auto toggle
    assert not loop.state.auto


def test_reading_keys_still_work_while_the_terminal_is_too_small():
    app = three()
    loop, _, _ = make(app, ["r", "q"], size=(30, 5))

    loop.run()

    assert app.calls == [("snapshot", False), ("snapshot", True)]


def test_the_busy_and_refresh_messages_are_translated():
    from kiro_swap import i18n

    app = three()
    loop, screen, _ = make(app, ["r", "q"])
    i18n.use("pt_BR")
    loop.run()
    shown = [frame[-2] for frame in screen.frames]
    assert any("Lendo..." in line for line in shown) and any("Atualizando..." in line for line in shown)
    assert not any("Reading..." in line or "Refreshing..." in line for line in shown)
