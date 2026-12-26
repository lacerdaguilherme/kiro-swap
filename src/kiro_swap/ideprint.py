"""Text and `--json` output of `kswap ide list` and `kswap ide status` (experimental). Data only: no token, ever.

The JSON documents carry `schemaVersion: 1` and `experimental: true`; fields only grow (docs/formats.md).
"""

from __future__ import annotations

from typing import Any

from . import paths
from .i18n import _
from .ide import IdeList, IdeStatus, IdeView, start_host, url_host
from .textsafe import printable

SCHEMA_VERSION = 1
_BOLD_GREEN, _DIM, _RESET = "\x1b[1;32m", "\x1b[2m", "\x1b[0m"
_EMPTY = "-"


def _headers() -> tuple[str, ...]:
    return ("", "#", _("Alias"), _("Provider"), _("Start URL"), _("Region"), _("Expires"), _("Notes"))


def _text(value: str | None) -> str:
    return printable(value) if value else _EMPTY


def _row(view: IdeView) -> list[str]:
    account = view.account
    return ["*" if view.active else "", str(account.number), _text(account.alias), _text(account.provider),
            _text(start_host(account)), _text(account.region), _text(view.expires_at), _text(view.problem) if view.problem else ""]


def _footer(result: IdeList) -> list[str]:
    lines = [_("Warning: the IDE login cannot be read: {problem}", problem=printable(result.live_problem))] if result.live_problem else []
    if result.unclaimed:
        lines.append(_("{count} unclaimed IDE login(s) kept under {folder} (never overwritten; the files are slot files)",
                       count=result.unclaimed, folder=paths.ide_root() / "unclaimed"))
    return lines


def format_list(result: IdeList, *, color: bool = False) -> str:
    """The account table (marker, number, alias, provider, start URL host, region, expiry, notes), then warnings."""
    if not result.accounts:
        return "\n".join([_("No IDE accounts are managed yet. Sign in to the Kiro IDE, then run `kswap ide add`."), *_footer(result)])
    rows = [_row(v) for v in result.accounts]
    headers = _headers()
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]

    def line(cells: list[str]) -> str:
        return "  ".join(f"{c:<{w}}" for c, w in zip(cells, widths)).rstrip()

    body = []
    for cells, view in zip(rows, result.accounts):
        text = line(cells)
        body.append(f"{_BOLD_GREEN}{text}{_RESET}" if color and view.active else text)
    return "\n".join([line(list(headers)), *body, *_footer(result)])


def _login_line(status: IdeStatus) -> str:
    login = status.login
    parts = [login.provider, login.auth_method, login.region and _("region {region}", region=login.region),
             login.start_url and _("start URL host {host}", host=url_host(login.start_url)),
             _("files: {files}", files=", ".join(login.variants))]
    return _("Live login: {details}", details=printable(", ".join(p for p in parts if p)))


def format_status(status: IdeStatus, *, color: bool = False) -> str:
    """The live IDE login, the account that owns it and whether the IDE runs."""
    lines = [_("Kiro IDE (experimental)")]
    if status.problem:
        lines.append(_("Warning: the IDE login cannot be read: {problem}", problem=printable(status.problem)))
    elif status.login.is_empty:
        lines.append(_("Not logged in (no IDE login in {folder})", folder=paths.ide_cache_dir()))
    else:
        lines.append(_login_line(status))
        lines.append(_("Expires: {when}", when=_text(status.login.expires_at)))
        if status.owner is not None:
            owner = status.owner
            if owner.alias:
                active = _("Active: IDE account {number} ({alias})", number=owner.number, alias=printable(owner.alias))
            else:
                active = _("Active: IDE account {number}", number=owner.number)
            lines.append(f"{_BOLD_GREEN}{active}{_RESET}" if color else active)
        else:
            lines.append(_("The live IDE login is not managed by kswap (run `kswap ide add` to save it)"))
    lines.append(_("Managed IDE accounts: {count}", count=status.total))
    if status.pids:
        pids = ", ".join(map(str, status.pids[:5])) + (", ..." if len(status.pids) > 5 else "")
        lines.append(_("Kiro IDE: running (PIDs {pids})", pids=pids))
    else:
        lines.append(_("Kiro IDE: not running"))
    if status.unclaimed:
        lines.append(_("Unclaimed IDE logins: {count} (under {folder})", count=status.unclaimed, folder=paths.ide_root() / "unclaimed"))
    return "\n".join(lines)


# --- JSON ------------------------------------------------------------------------------------------------------


def _account_json(view: IdeView) -> dict[str, Any]:
    account = view.account
    out: dict[str, Any] = {"number": account.number, "alias": account.alias, "active": view.active, "provider": account.provider,
                           "authMethod": account.auth_method, "region": account.region, "startUrl": account.start_url,
                           "expiresAt": view.expires_at}
    if view.problem is not None:
        out["slotProblem"] = view.problem
    return out


def list_to_json(result: IdeList) -> dict[str, Any]:
    active = next((v.account.number for v in result.accounts if v.active), None)
    out: dict[str, Any] = {"schemaVersion": SCHEMA_VERSION, "experimental": True, "activeAccountNumber": active,
                           "accounts": [_account_json(v) for v in result.accounts], "unclaimed": result.unclaimed}
    if result.live_problem:
        out["liveProblem"] = result.live_problem
    return out


def status_to_json(status: IdeStatus) -> dict[str, Any]:
    login = status.login
    present = login is not None and not login.is_empty
    out: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION, "experimental": True, "loggedIn": present,
        "login": {"provider": login.provider, "authMethod": login.auth_method, "region": login.region,
                  "startUrl": login.start_url, "expiresAt": login.expires_at, "variants": list(login.variants),
                  "provable": login.proof is not None} if present else None,
        "managed": status.owner is not None,
        "active": None if status.owner is None else {"number": status.owner.number, "alias": status.owner.alias},
        "totalManagedAccounts": status.total,
        "ide": {"running": bool(status.pids), "pids": list(status.pids)},
        "unclaimed": status.unclaimed,
    }
    if status.problem:
        out["loginProblem"] = status.problem
    return out
