"""Data shared by every module: account rows, accounts, usage, and field rules.

The key names and shapes were observed on kiro-cli 3.13.0 and, for the keys, 3.14.0 (nothing here depends on a version). Values are never interpreted here except the two documented
below (the OIDC client_id for the fingerprint, and the token's expires_at).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping

from .exceptions import MixedTokenTypes, ValidationError
from .i18n import _

# --- the closed set of rows that belong to an account (DD-12) -----------------

AUTH_KV_PREFIX = "kirocli:"

# token type -> auth_kv key (kirocli:odic is the real spelling, not "oidc")
TOKEN_KEYS: Mapping[str, str] = {
    "odic": "kirocli:odic:token",
    "social": "kirocli:social:token",
    "external-idp": "kirocli:external-idp:token",
}
REGISTRATION_KEY = "kirocli:odic:device-registration"
AUTH_KV_ACCOUNT_KEYS: tuple[str, ...] = (*TOKEN_KEYS.values(), REGISTRATION_KEY)

# auth_kv keys with the prefix that are NOT account data and never snapshotted
AUTH_KV_MACHINE_KEYS: tuple[str, ...] = ("kirocli:auth:last-forced-refresh-at",)

STATE_ACCOUNT_KEYS: tuple[str, ...] = (
    "auth.idc.start-url",
    "auth.idc.region",
    "api.codewhisperer.profile",
    "api.selectedCustomization",
)

FINGERPRINT_LEN = 16


@dataclass(frozen=True, repr=False)
class AccountRows:
    """The login rows of one account: auth_kv and state, key -> text value.

    Read-only snapshot: both mappings are copied into read-only views on construction.
    repr/str show key names only, so a login never reaches a log, an f-string or an assert diff.
    """

    auth_kv: Mapping[str, str] = field(default_factory=dict)
    state: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "auth_kv", MappingProxyType(dict(self.auth_kv)))
        object.__setattr__(self, "state", MappingProxyType(dict(self.state)))

    def __repr__(self) -> str:
        return f"AccountRows(auth_kv={sorted(self.auth_kv)}, state={sorted(self.state)})"

    @property
    def is_empty(self) -> bool:
        return not self.auth_kv and not self.state

    def token_types(self) -> tuple[str, ...]:
        """Token types present, in TOKEN_KEYS order."""
        return tuple(t for t, k in TOKEN_KEYS.items() if k in self.auth_kv)

    @property
    def token_type(self) -> str | None:
        """The single token type, None if there is no token; mixed types raise."""
        types = self.token_types()
        if len(types) > 1:
            raise MixedTokenTypes(_("more than one token type in the database: {items}", items=', '.join(types)))
        return types[0] if types else None

    @property
    def fingerprint(self) -> str | None:
        """sha256(client_id)[:16] of the OIDC registration; None when there is none."""
        raw = self.auth_kv.get(REGISTRATION_KEY)
        if raw is None:
            return None
        try:
            client_id = json.loads(raw)["client_id"]
        except (ValueError, KeyError, TypeError):
            return None
        if not isinstance(client_id, str) or not client_id:
            return None
        return hashlib.sha256(client_id.encode()).hexdigest()[:FINGERPRINT_LEN]

    @property
    def expires_at(self) -> str | None:
        """The token's expires_at (ISO 8601 text), None if absent or unreadable."""
        try:
            ttype = self.token_type
        except MixedTokenTypes:
            return None
        if ttype is None:
            return None
        try:
            value = json.loads(self.auth_kv[TOKEN_KEYS[ttype]]).get("expires_at")
        except (ValueError, AttributeError):
            return None
        return value if isinstance(value, str) else None

    def redacted(self) -> dict[str, list[str]]:
        """Key names only, safe for logs: never a value."""
        return {"auth_kv": sorted(self.auth_kv), "state": sorted(self.state)}

    def to_dict(self) -> dict[str, dict[str, str]]:
        return {"auth_kv": dict(self.auth_kv), "state": dict(self.state)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Mapping[str, str]]) -> "AccountRows":
        return cls(auth_kv=dict(data.get("auth_kv", {})), state=dict(data.get("state", {})))


@dataclass(frozen=True)
class Account:
    """One entry of the roster (sequence.json). `id` names the slot file."""

    number: int
    id: str
    email: str
    start_url: str | None
    region: str | None
    profile_arn: str | None
    fingerprint: str | None
    token_type: str
    kiro_cli_version: str | None
    added: str
    alias: str | None = None
    disabled: bool = False
    priority: int = 0
    threshold: float | None = None


USAGE_OK = "ok"
USAGE_STALE = "stale"
USAGE_UNKNOWN = "unknown"
USAGE_UNAVAILABLE = "unavailable"

# Whether `used` is credits spent or credits left is OQ-01 and unproven.
SEMANTICS_USED = "used"
SEMANTICS_UNKNOWN = "unknown"


@dataclass(frozen=True)
class Usage:
    """Credits of one account as read from kiro-cli (/usage)."""

    status: str = USAGE_UNKNOWN
    used: float | None = None
    limit: float | None = None
    percent: float | None = None
    plan: str | None = None
    resets_on: str | None = None
    overages: str | None = None
    fetched_at: str | None = None
    semantics: str = SEMANTICS_UNKNOWN

    @property
    def remaining(self) -> float | None:
        """Credits left; None until the meaning of `used` is proven (OQ-01)."""
        if self.semantics != SEMANTICS_USED or self.used is None or self.limit is None:
            return None
        return max(self.limit - self.used, 0.0)

    @property
    def exhausted(self) -> bool | None:
        rem = self.remaining
        return None if rem is None else rem <= 0.0


# --- field rules (same as the cswap) ------------------------------------------

_ALIAS_RE = re.compile(r"^[a-z0-9_.-]+$")
PRIORITY_MAX = 1000
THRESHOLD_MIN = 40.0
THRESHOLD_MAX = 99.9


def normalize_alias(value: str) -> str:
    """Lower-case, non-empty, [a-z0-9_.-], not purely numeric, not starting with '-'."""
    alias = value.strip().lower()
    if not alias:
        raise ValidationError(_("alias must not be empty"))
    if not _ALIAS_RE.fullmatch(alias):
        raise ValidationError(_("alias may only contain letters, digits, '.', '_' and '-'"))
    if alias.isdigit():
        raise ValidationError(_("alias must not be purely numeric (it would look like a slot)"))
    if alias.startswith("-"):
        raise ValidationError(_("alias must not start with '-'"))
    return alias


_PRIORITY_RE = re.compile(r"[0-9]+")
_DECIMAL_RE = re.compile(r"[0-9]+(\.[0-9]+)?")
_MAX_NUMBER_TEXT = 32  # int() refuses 4300+ digits with ValueError; nothing valid is this long


def normalize_priority(value: int | float | str) -> int:
    """An integer 0..PRIORITY_MAX from an int, an integral float or ASCII digits; never a bool."""
    if isinstance(value, str) and len(value) <= _MAX_NUMBER_TEXT and _PRIORITY_RE.fullmatch(value):
        tier: int | float = int(value)
    elif isinstance(value, (int, float)) and not isinstance(value, bool) and (isinstance(value, int) or value.is_integer()):
        tier = value
    else:
        raise ValidationError(_("priority must be an integer 0-{priority_max}", priority_max=PRIORITY_MAX))
    if not 0 <= tier <= PRIORITY_MAX:
        raise ValidationError(_("priority must be between 0 and {priority_max}", priority_max=PRIORITY_MAX))
    return int(tier)


def normalize_threshold(value: int | float | str) -> float:
    """A finite percentage THRESHOLD_MIN..THRESHOLD_MAX from a number or ASCII decimal text; never a bool."""
    if isinstance(value, str) and len(value) <= _MAX_NUMBER_TEXT and _DECIMAL_RE.fullmatch(value):
        pct = float(value)
    elif isinstance(value, (int, float)) and not isinstance(value, bool) and -1e6 < value < 1e6:
        pct = float(value)  # the bounds also drop inf, nan and ints too big for a float
    else:
        raise ValidationError(_("threshold must be a number"))
    if not THRESHOLD_MIN <= pct <= THRESHOLD_MAX:
        raise ValidationError(_("threshold must be between {threshold_min:g} and {threshold_max:g}",
                                threshold_min=THRESHOLD_MIN, threshold_max=THRESHOLD_MAX))
    return pct
