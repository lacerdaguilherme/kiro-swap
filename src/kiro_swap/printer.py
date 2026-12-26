"""Plain-text output of list and status. Data only: it goes to stdout and carries no secrets.

Colors are used only on a TTY and never when NO_COLOR is set. Column widths come from the
content, so a row never shifts another.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Mapping, TextIO

from .listing import SLOT_MISMATCH, AccountView, ListResult, StatusResult
from .models import USAGE_STALE, USAGE_UNAVAILABLE, Usage
from .textsafe import printable
from .usage import age_seconds

_HEADERS = ("", "#", "Account", "Plan", "Credits", "%", "Resets", "Notes")
_ALIGN = "<><<><<<"  # per column: < left, > right
_RESET = "\x1b[0m"
_BOLD_GREEN, _RED, _DIM = "\x1b[1;32m", "\x1b[31m", "\x1b[2m"
_EMPTY = "-"
_NO_ACCOUNTS = "No accounts are managed yet."


def use_color(stream: TextIO, env: Mapping[str, str]) -> bool:
    """Color only on a TTY, and never when NO_COLOR is set to anything."""
    return bool(stream.isatty()) and not env.get("NO_COLOR")


def _age(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "?"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    return f"{hours}h" if hours < 48 else f"{hours // 24}d"


def _number(value: float | None) -> str:
    return _EMPTY if value is None else f"{value:g}"


def credits_text(usage: Usage) -> str:
    return _EMPTY if usage.used is None else f"{_number(usage.used)} / {_number(usage.limit)}"


def percent_text(usage: Usage) -> str:
    return _EMPTY if usage.percent is None else f"{usage.percent:.0f}%"


def notes_text(view: AccountView, now: datetime) -> str:
    usage, notes = view.usage, []
    if view.account.disabled:
        notes.append("disabled")
    if view.slot_problem:
        notes.append(view.slot_problem)
    if view.unverified:
        notes.append("unverified")
    if usage.exhausted:
        notes.append("exhausted")
    if usage.status == USAGE_STALE:
        notes.append(f"stale {_age(age_seconds(usage, now))}")
    elif usage.status == USAGE_UNAVAILABLE:
        notes.append("unavailable")
    elif usage.used is None:
        notes.append("no reading")
    return ", ".join(notes)


def account_label(view: AccountView) -> str:
    acct = view.account
    return printable(f"{acct.email} ({acct.alias})" if acct.alias else acct.email)


def _row(view: AccountView, now: datetime) -> list[str]:
    usage = view.usage
    return ["*" if view.active else "", str(view.account.number), account_label(view), printable(usage.plan or _EMPTY),
            credits_text(usage), percent_text(usage), printable(usage.resets_on or _EMPTY), notes_text(view, now)]


def _paint(line: str, view: AccountView) -> str:
    if view.active:
        return f"{_BOLD_GREEN}{line}{_RESET}"
    if view.usage.exhausted or view.usage.status == USAGE_UNAVAILABLE:
        return f"{_RED}{line}{_RESET}"
    return f"{_DIM}{line}{_RESET}" if view.account.disabled else line


def _slot_warning(view: AccountView) -> str:
    n = view.account.number
    return (f"Warning: account {n} ({printable(view.account.email)}): {SLOT_MISMATCH}: its saved login is missing or is not "
            f"this account's; run `kswap login {n}` (or `kswap add` while it is the live login) to repair it")


def _warnings(db_error: str | None, views: tuple[AccountView, ...]) -> list[str]:
    lines = [f"Warning: kiro-cli database: {printable(db_error)}"] if db_error else []
    return lines + [_slot_warning(v) for v in views if v.slot_problem]


def format_list(result: ListResult, *, color: bool = False, now: datetime | None = None) -> str:
    """The account table (marker, slot, account, plan, credits, percent, reset date, notes), then warnings."""
    warnings = _warnings(result.db_error, result.accounts)
    if not result.accounts:
        return "\n".join([_NO_ACCOUNTS, *warnings])
    now = now or datetime.now(timezone.utc)
    rows = [_row(v, now) for v in result.accounts]
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(_HEADERS)]

    def line(cells: list[str]) -> str:
        return "  ".join(f"{c:{a}{w}}" for c, a, w in zip(cells, _ALIGN, widths)).rstrip()

    body = [_paint(line(r), v) if color else line(r) for r, v in zip(rows, result.accounts)]
    return "\n".join([line(list(_HEADERS)), *body, *warnings])


def _status_account(result: StatusResult, now: datetime) -> list[str]:
    view = result.active
    acct, usage = view.account, view.usage
    lines = [f"Active: {acct.number} {account_label(view)}" + (" (disabled)" if acct.disabled else "")]
    if view.slot_problem:
        lines.append(_slot_warning(view))
    if view.unverified:
        lines.append("Warning: unverified: this login has no fingerprint, so it is assumed to be the roster's active account")
    if result.plan:
        lines.append(f"Plan: {printable(result.plan)}")
    if usage.used is not None:
        lines.append(f"Credits: {credits_text(usage)} ({percent_text(usage)}), resets {printable(usage.resets_on or _EMPTY)}")
    else:
        lines.append(f"Credits: {notes_text(view, now)}")
    return lines


def format_status(result: StatusResult, *, color: bool = False, now: datetime | None = None) -> str:
    """The live login, its managed account and credits, kiro-cli and database facts."""
    now = now or datetime.now(timezone.utc)
    if result.active is not None:
        lines = _status_account(result, now)
    elif result.unmanaged:
        lines = ["Active login is not managed by kswap (not managed)"]
    else:
        lines = ["Not logged in"]
    if result.email:
        lines.append(f"kiro-cli whoami: {printable(result.email)}")
    lines.append(f"Managed accounts: {result.total_accounts}")
    version = printable(result.kiro_cli_version or "unknown")
    running = f"running (pids {', '.join(map(str, result.running_pids))})" if result.running_pids else "not running"
    lines.append(f"kiro-cli: {version}, {running}")
    if result.db_is_symlink:
        lines.append("Database: symlink (switching is refused)")
    if result.db_error:
        lines.append(f"Database: {printable(result.db_error)}")
    text = "\n".join(lines)
    if color and result.active is not None:
        return text.replace(lines[0], f"{_BOLD_GREEN}{lines[0]}{_RESET}", 1)
    return text
