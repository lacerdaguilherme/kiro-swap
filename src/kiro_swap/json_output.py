"""The `--json` documents of list and status (schemaVersion 1) and the error envelope.

From the first release on, fields only grow: never rename or remove one. `used` is credits spent
(OQ-01 settled with real accounts); `limit` is the plan's credits and `percent` is used/limit as
kiro-cli reports it. `remaining` and `exhausted` appear only for a reading whose meaning is
proven. No value of a slot or token is ever emitted.
"""

from __future__ import annotations

import json
from typing import Any

from .listing import AccountView, ListResult, StatusResult
from .models import Usage

SCHEMA_VERSION = 1


def _usage_json(usage: Usage) -> dict[str, Any]:
    out: dict[str, Any] = {
        "resetsOn": usage.resets_on,
        "fetchedAt": usage.fetched_at,
    }
    if usage.used is not None:
        out["used"] = usage.used
        out["limit"] = usage.limit
        out["percent"] = usage.percent
    if usage.remaining is not None:
        out["remaining"] = usage.remaining
        out["exhausted"] = usage.exhausted
    return out


def _account_json(view: AccountView) -> dict[str, Any]:
    acct = view.account
    out: dict[str, Any] = {
        "number": acct.number,
        "email": acct.email,
        "alias": acct.alias,
        "active": view.active,
        "disabled": acct.disabled,
        "priority": acct.priority,
        "plan": view.usage.plan,
        "usageStatus": view.usage.status,
        "usage": _usage_json(view.usage),
    }
    if acct.threshold is not None:
        out["threshold"] = acct.threshold
    if view.usable_at is not None:
        out["usableAt"] = view.usable_at
    if view.slot_problem is not None:
        out["slotProblem"] = view.slot_problem
    if view.unverified:
        out["activeUnverified"] = True
    return out


def list_to_json(result: ListResult) -> dict[str, Any]:
    out: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "activeAccountNumber": result.active_number,
        "accounts": [_account_json(v) for v in result.accounts],
    }
    if result.db_error:
        out["databaseError"] = result.db_error
    return out


def _active_json(result: StatusResult) -> dict[str, Any] | None:
    if result.active is not None:
        return {**_account_json(result.active), "managed": True, "whoamiEmail": result.email}
    if result.unmanaged:
        return {"email": result.email, "managed": False}
    return None


def status_to_json(result: StatusResult) -> dict[str, Any]:
    out: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "loggedIn": result.logged_in,
        "active": _active_json(result),
        "totalManagedAccounts": result.total_accounts,
        "kiroCli": {
            "version": result.kiro_cli_version,
            "running": bool(result.running_pids),
            "pids": list(result.running_pids),
        },
        "databaseIsSymlink": result.db_is_symlink,
    }
    if result.db_error:
        out["databaseError"] = result.db_error
    return out


def error_envelope(error: BaseException | type | str, message: str) -> dict[str, Any]:
    """`{"schemaVersion":1,"error":{"type","message"}}`; type is the exception class name."""
    if isinstance(error, str):
        name = error
    elif isinstance(error, type):
        name = error.__name__
    else:
        name = type(error).__name__
    return {"schemaVersion": SCHEMA_VERSION, "error": {"type": name, "message": message}}


def dumps(obj: Any) -> str:
    """Deterministic text: insertion order kept, 2-space indent, non-ASCII left readable."""
    return json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=False)


def dumps_line(obj: Any) -> str:
    """One JSON object on one line (for streams such as `auto --json`)."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=False)
