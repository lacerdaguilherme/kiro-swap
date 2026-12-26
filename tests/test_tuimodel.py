"""The state, keys and text of the dashboard: all of it testable without a terminal."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

import pytest
from helpers_switch import account_for

from kiro_swap import tuimodel as m
from kiro_swap.listing import SLOT_MISMATCH, AccountView
from kiro_swap.models import Usage

NOW = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)


def usage(used: float = 2310.0, **fields) -> Usage:
    return Usage(status="ok", used=used, limit=10000.0, percent=used / 100, plan="KIRO POWER", resets_on="2027-01-01",
                 fetched_at=NOW.isoformat(), semantics="used", **fields)


def view(number: int = 1, tag: str = "a", *, active: bool = False, reading: Usage | None = None, **account) -> AccountView:
    return AccountView(account_for(number, tag, f"{number:08x}", **account), active, reading or usage())


def snap(*views: AccountView, problems: tuple[str, ...] = ()) -> m.Snapshot:
    return m.snapshot_from(views, "12:00:01", default_threshold=99.0, now=NOW, problems=problems)


def texts(lines) -> list[str]:
    return [line.text for line in lines]


# --- rows ------------------------------------------------------------------------------------------------


def test_a_row_carries_credit_reset_alias_threshold_and_the_active_marker():
    row = snap(view(1, active=True, alias="work", threshold=90.0)).rows[0]

    assert (row.number, row.active, row.email, row.alias) == (1, True, "a@example.com", "work")
    assert (row.plan, row.credits, row.percent, row.resets) == ("KIRO POWER", "2310 / 10000", "23%", "2027-01-01")
    assert row.threshold == "90%" and row.style == m.STYLE_ACTIVE


def test_the_threshold_of_an_account_without_one_is_the_setting_in_parentheses():
    assert snap(view()).rows[0].threshold == "(99%)"


def test_a_disabled_account_is_dim_and_says_so():
    row = snap(view(disabled=True)).rows[0]

    assert row.disabled and row.style == m.STYLE_DIM and "disabled" in row.notes


@pytest.mark.parametrize("reading", [Usage(status="unavailable"), usage(10000.0)])
def test_an_exhausted_or_unreadable_account_is_marked_bad(reading):
    assert snap(view(reading=reading)).rows[0].style == m.STYLE_BAD


def test_a_row_without_a_reading_shows_dashes():
    row = snap(view(reading=Usage())).rows[0]

    assert (row.credits, row.percent, row.resets, row.plan) == ("-", "-", "-", "-")


def test_text_from_outside_is_made_printable():
    row = snap(view(alias="x", email="a\x1b[2Jb@example.com")).rows[0]

    assert "\x1b" not in row.email


def test_a_slot_problem_is_a_note_and_a_warning():
    shot = snap(AccountView(account_for(1, "a", "00000001"), False, usage(), SLOT_MISMATCH))

    assert SLOT_MISMATCH in shot.rows[0].notes


# --- state and movement ----------------------------------------------------------------------------------


def test_the_cursor_stays_inside_the_list():
    state = m.initial_state(m.MODE_TUI, interval=30, auto=False)
    state = m.with_snapshot(state, snap(view(1), view(2, "b"), view(3, "c")))

    assert state.cursor == 0
    assert m.move(state, -1).cursor == 0
    assert m.move(m.move(m.move(state, 1), 1), 1).cursor == 2
    assert m.selected(m.move(state, 1)).number == 2


def test_a_refresh_keeps_the_cursor_on_the_same_account_even_when_it_moved():
    state = m.initial_state(m.MODE_TUI, interval=30, auto=False)
    state = m.move(m.with_snapshot(state, snap(view(1), view(2, "b"), view(3, "c"))), 2)

    state = m.with_snapshot(state, snap(view(3, "c"), view(1)))

    assert m.selected(state).number == 3


def test_a_refresh_that_loses_the_account_clamps_the_cursor():
    state = m.initial_state(m.MODE_TUI, interval=30, auto=False)
    state = m.move(m.with_snapshot(state, snap(view(1), view(2, "b"))), 1)

    state = m.with_snapshot(state, snap(view(1)))

    assert state.cursor == 0


def test_nothing_is_selected_in_an_empty_list():
    state = m.with_snapshot(m.initial_state(m.MODE_TUI, interval=30, auto=False), snap())

    assert m.selected(state) is None and m.move(state, 1).cursor == 0


def test_notices_replace_the_message_and_remember_if_it_is_an_error():
    state = m.notify(m.initial_state(m.MODE_TUI, interval=30, auto=False), m.Notice("boom", error=True))

    assert (state.message, state.message_error) == ("boom", True)


# --- keys ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("key, action", [
    ("up", m.UP), ("k", m.UP), ("down", m.DOWN), ("j", m.DOWN), ("enter", m.SWITCH), ("r", m.REFRESH),
    ("d", m.TOGGLE_DISABLED), ("a", m.TOGGLE_AUTO), ("w", m.WATCH), ("q", m.QUIT), ("Q", m.QUIT), ("x", None), ("resize", None),
])
def test_the_keys_of_the_tui(key, action):
    assert m.action_for(m.initial_state(m.MODE_TUI, interval=30, auto=False), key) == action


def test_the_watch_has_no_key_that_changes_anything():
    state = m.initial_state(m.MODE_WATCH, interval=30, auto=False)

    assert [m.action_for(state, k) for k in ("enter", "d", "a", "w", "j", "up")] == [None] * 6
    assert (m.action_for(state, "q"), m.action_for(state, "r"), m.action_for(state, "t")) == (m.QUIT, m.REFRESH, None)


def test_the_watch_opened_from_the_tui_can_go_back():
    state = replace(m.initial_state(m.MODE_WATCH, interval=30, auto=False), can_return=True)

    assert m.action_for(state, "t") == m.BACK


# --- drawing ---------------------------------------------------------------------------------------------


def shown(*views, width=100, height=20, mode=m.MODE_TUI, auto=False, problems=(), cursor=0):
    state = m.with_snapshot(m.initial_state(mode, interval=30, auto=auto), snap(*views, problems=problems))
    return m.render(m.move(state, cursor), width, height), state


def test_the_frame_has_a_title_a_header_the_rows_and_the_keys():
    lines, _ = shown(view(1, active=True), view(2, "b"))
    out = texts(lines)

    assert out[0].startswith("kswap tui") and "auto off" in out[0] and "12:00:01" in out[0]
    assert out[1].split()[:3] == ["#", "Account", "Alias"]
    assert out[2].lstrip().startswith("*") and "a@example.com" in out[2] and "b@example.com" in out[3]
    assert "Enter" in out[-1] and "q quit" in out[-1]
    assert lines[1].style == m.STYLE_HEADER and lines[2].style == m.STYLE_ACTIVE


def test_the_cursor_row_is_selected_and_no_other():
    lines, _ = shown(view(1), view(2, "b"), cursor=1)

    assert [line.selected for line in lines[2:4]] == [False, True]


def test_the_watch_title_says_it_is_read_only_and_its_keys_are_shorter():
    lines, _ = shown(view(1), mode=m.MODE_WATCH)

    assert "read-only" in lines[0].text and "Enter" not in lines[-1].text and "q quit" in lines[-1].text
    assert "auto on" in shown(view(1), mode=m.MODE_WATCH, auto=True)[0][0].text


def test_the_watch_with_auto_is_not_read_only():
    assert "read-only" not in shown(view(1), mode=m.MODE_WATCH, auto=True)[0][0].text


def test_the_watch_opened_from_the_tui_offers_the_way_back():
    state = replace(m.with_snapshot(m.initial_state(m.MODE_WATCH, interval=30, auto=False), snap(view())), can_return=True)

    assert "t tui" in m.render(state, 100, 20)[-1].text


def test_an_empty_roster_says_so_instead_of_an_empty_table():
    lines, _ = shown(problems=("No accounts are managed yet; run `kswap add`",))

    assert any("No accounts are managed yet" in t for t in texts(lines))


def test_problems_and_the_message_come_before_the_keys():
    state = m.notify(m.with_snapshot(m.initial_state(m.MODE_TUI, interval=30, auto=False), snap(view(), problems=("db is odd",))),
                     m.Notice("it failed", error=True))
    lines = m.render(state, 100, 20)
    out = texts(lines)

    assert "db is odd" in out[-3] and "it failed" in out[-2] and lines[-2].style == m.STYLE_ERROR


def test_a_narrow_terminal_drops_columns_and_shortens_the_account_before_it_clips():
    lines, _ = shown(view(1, active=True, email="a-very-long-address-indeed@example.com"), width=60)

    assert all(len(line.text) <= 60 for line in lines)
    assert "Account" in lines[1].text and "Plan" not in lines[1].text


def test_a_long_list_scrolls_to_keep_the_cursor_visible():
    views = [view(n, f"t{n}") for n in range(1, 21)]

    lines, _ = shown(*views, height=10, cursor=15)
    out = texts(lines)

    assert len(lines) <= 10 and sum(line.selected for line in lines) == 1
    assert any("t16@example.com" in t for t in out) and not any("t1@example.com" in t for t in out)


def test_a_terminal_that_is_too_small_gets_a_notice_instead_of_a_frame():
    lines, _ = shown(view(), width=30, height=5)

    assert len(lines) == 1 and "too small" in lines[0].text and "30x5" in lines[0].text


def test_fits_reports_whether_a_terminal_is_big_enough():
    assert m.fits(m.MIN_WIDTH, m.MIN_HEIGHT) and not m.fits(m.MIN_WIDTH - 1, m.MIN_HEIGHT) and not m.fits(m.MIN_WIDTH, m.MIN_HEIGHT - 1)
