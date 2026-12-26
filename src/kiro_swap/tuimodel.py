"""What the `tui` and `watch` screens show and how keys change it. No terminal in here.

The state is an immutable value, a key becomes an action name (`action_for`), and `render` turns a state
and a terminal size into styled lines of plain text. `tuiscreen` draws those lines with curses and
`tuiloop` runs the keys, so all of this is tested without a terminal. Text that came from outside (an
e-mail, an alias) goes through `printable` before it reaches a line.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Iterable, Sequence

from . import printer
from .listing import AccountView
from .models import USAGE_UNAVAILABLE
from .textsafe import printable
from .i18n import N_, _

MODE_TUI, MODE_WATCH = "tui", "watch"
MIN_WIDTH, MIN_HEIGHT = 40, 8

UP, DOWN, SWITCH, REFRESH, TOGGLE_DISABLED, TOGGLE_AUTO, WATCH, BACK, QUIT = (
    "up", "down", "switch", "refresh", "toggle-disabled", "toggle-auto", "watch", "back", "quit")

STYLE_NORMAL, STYLE_ACTIVE, STYLE_BAD, STYLE_DIM, STYLE_HEADER, STYLE_ERROR = "normal", "active", "bad", "dim", "header", "error"

_TUI_KEYS = {"up": UP, "k": UP, "down": DOWN, "j": DOWN, "enter": SWITCH, "r": REFRESH, "d": TOGGLE_DISABLED,
             "a": TOGGLE_AUTO, "w": WATCH, "q": QUIT}
_WATCH_KEYS = {"r": REFRESH, "q": QUIT, "t": BACK}
_ALIGN = "<><<<><<<<"
_ACCOUNT, _DROP_ORDER, _ACCOUNT_MIN = 2, (4, 3, 7, 8, 5), 12  # the Account column, the columns dropped first, its least width
_PROBLEMS_MAX = 2
_KEYS = {  # msgids: `_()` translates them where they are shown
    MODE_TUI: N_("up/down j/k move  Enter switch  r refresh  d enable/disable  a auto  w watch  q quit"),
    MODE_WATCH: N_("r refresh  q quit"),
}


def _headers() -> tuple[str, ...]:
    return ("", "#", _("Account"), _("Alias"), _("Plan"), _("Credits"), "%", _("Resets"), _("Thr"), _("Notes"))


@dataclass(frozen=True)
class Row:
    number: int
    active: bool
    disabled: bool
    email: str
    alias: str
    plan: str
    credits: str
    percent: str
    resets: str
    threshold: str
    notes: str
    style: str

    def cells(self) -> list[str]:
        return ["*" if self.active else "", str(self.number), self.email, self.alias, self.plan, self.credits,
                self.percent, self.resets, self.threshold, self.notes]


@dataclass(frozen=True)
class Snapshot:
    rows: tuple[Row, ...]
    at: str  # the time of the reading, for the title
    problems: tuple[str, ...] = ()


@dataclass(frozen=True)
class Notice:
    """What an action reports in the message line."""

    text: str
    error: bool = False


@dataclass(frozen=True)
class Line:
    text: str
    style: str = STYLE_NORMAL
    selected: bool = False


@dataclass(frozen=True)
class State:
    mode: str
    interval: float
    auto: bool
    rows: tuple[Row, ...] = ()
    problems: tuple[str, ...] = ()
    updated: str = "-"
    cursor: int = 0
    can_return: bool = False  # a watch opened from the tui may go back to it
    message: str = ""
    message_error: bool = False


def _style(view: AccountView) -> str:
    if view.active:
        return STYLE_ACTIVE
    if view.usage.exhausted or view.usage.status == USAGE_UNAVAILABLE:
        return STYLE_BAD
    return STYLE_DIM if view.account.disabled else STYLE_NORMAL


def _threshold(view: AccountView, default: float) -> str:
    own = view.account.threshold
    return f"({default:g}%)" if own is None else f"{own:g}%"


def _row(view: AccountView, default_threshold: float, now: datetime) -> Row:
    acct, usage = view.account, view.usage
    return Row(acct.number, view.active, acct.disabled, printable(acct.email), printable(acct.alias or "-"),
               printable(usage.plan or "-"), printer.credits_text(usage), printer.percent_text(usage),
               printable(usage.resets_on or "-"), _threshold(view, default_threshold), printer.notes_text(view, now), _style(view))


def snapshot_from(views: Iterable[AccountView], at: str, *, default_threshold: float, now: datetime,
                  problems: Sequence[str] = ()) -> Snapshot:
    return Snapshot(tuple(_row(v, default_threshold, now) for v in views), at, tuple(problems))


# --- state ------------------------------------------------------------------------------------------------


def initial_state(mode: str, *, interval: float, auto: bool) -> State:
    return State(mode=mode, interval=interval, auto=auto)


def selected(state: State) -> Row | None:
    return state.rows[state.cursor] if state.rows else None


def move(state: State, delta: int) -> State:
    last = max(len(state.rows) - 1, 0)
    return replace(state, cursor=min(max(state.cursor + delta, 0), last))


def with_snapshot(state: State, snapshot: Snapshot) -> State:
    """The new rows, with the cursor still on the same account when it is still there."""
    current = selected(state)
    numbers = [row.number for row in snapshot.rows]
    cursor = numbers.index(current.number) if current and current.number in numbers else state.cursor
    cursor = min(cursor, max(len(numbers) - 1, 0))
    return replace(state, rows=snapshot.rows, problems=snapshot.problems, updated=snapshot.at, cursor=cursor)


def notify(state: State, notice: Notice) -> State:
    return replace(state, message=notice.text, message_error=notice.error)


def action_for(state: State, key: str) -> str | None:
    """The action a key asks for in this screen; None for a key that does nothing here."""
    name = key.lower() if len(key) == 1 else key
    if state.mode == MODE_WATCH:
        action = _WATCH_KEYS.get(name)
        return None if action == BACK and not state.can_return else action
    return _TUI_KEYS.get(name)


# --- drawing ----------------------------------------------------------------------------------------------


def fits(width: int, height: int) -> bool:
    return width >= MIN_WIDTH and height >= MIN_HEIGHT


def _title(state: State) -> str:
    name = "kswap tui" if state.mode == MODE_TUI else "kswap watch" + ("" if state.auto else _(" (read-only)"))
    return _("{name} | auto {state} | updated {updated} | every {interval:g}s",
             name=name, state=_("on") if state.auto else _("off"), updated=state.updated, interval=state.interval)


def _footer(state: State) -> str:
    return _(_KEYS[state.mode]) + (_("  t tui") if state.mode == MODE_WATCH and state.can_return else "")


def _widths(table: list[list[str]], width: int) -> tuple[list[int], list[int]]:
    """The columns that stay (indexes) and their widths: Account shrinks first, then optional columns go."""
    keep = list(range(len(table[0])))
    widths = {i: max(len(row[i]) for row in table) for i in keep}

    def total() -> int:
        return sum(widths[i] for i in keep) + 2 * (len(keep) - 1)

    widths[_ACCOUNT] = max(_ACCOUNT_MIN, widths[_ACCOUNT] - max(total() - width, 0))
    for column in _DROP_ORDER:
        if total() > width:
            keep.remove(column)
    return keep, [widths[i] for i in keep]


def _cell(text: str, width: int, align: str) -> str:
    text = text if len(text) <= width else text[:max(width - 1, 0)] + "~"
    return f"{text:{align}{width}}"


def _table(rows: Sequence[Row], width: int) -> tuple[str, list[str]]:
    table = [list(_headers()), *(row.cells() for row in rows)]
    keep, widths = _widths(table, width)

    def line(cells: list[str]) -> str:
        return "  ".join(_cell(cells[i], w, _ALIGN[i]) for i, w in zip(keep, widths)).rstrip()

    return line(table[0]), [line(cells) for cells in table[1:]]


def _window(count: int, cursor: int, size: int) -> range:
    """The rows that fit in `size` lines and keep the cursor in view."""
    start = 0 if cursor < size else cursor - size + 1
    return range(start, min(start + size, count))


def render(state: State, width: int, height: int) -> list[Line]:
    """The frame for a terminal of `width` x `height`, every line clipped to the width."""
    if not fits(width, height):
        text = _("Terminal too small ({width}x{height}); kswap needs at least {min_width}x{min_height}",
                 width=width, height=height, min_width=MIN_WIDTH, min_height=MIN_HEIGHT)
        return [Line(text[:width], STYLE_ERROR)]
    problems = [printable(p) for p in state.problems[:_PROBLEMS_MAX]]
    header, body = _table(state.rows, width)
    shown = _window(len(body), state.cursor, height - 4 - len(problems))
    lines = [Line(_title(state), STYLE_HEADER), Line(header, STYLE_HEADER)]
    lines += [Line(body[i], state.rows[i].style, i == state.cursor) for i in shown]
    lines += [Line("")] * (height - 4 - len(problems) - len(shown))  # the message and the keys stay at the bottom
    lines += [Line(text, STYLE_ERROR) for text in problems]
    lines.append(Line(printable(state.message), STYLE_ERROR if state.message_error else STYLE_NORMAL))
    lines.append(Line(_footer(state), STYLE_HEADER))
    return [replace(line, text=line.text[:width]) for line in lines]
