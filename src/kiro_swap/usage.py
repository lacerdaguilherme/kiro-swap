"""Credits of an account: parse kiro-cli's /usage text and cache the readings.

The only /usage format seen so far (observed on kiro-cli 3.13.0) is:

    Estimated Usage | resets on 2027-01-01 | KIRO POWER
    Credits (10000.00 of 10000 covered in plan), 100.0%
    Overages: Disabled

The first number is credits USED (OQ-01 settled on 2026-12-21 with three real accounts, kiro-cli
3.13.0): an account reading 10000.00 of 10000 got `UsageLimitReachedError` (exit 1) on
`kiro-cli chat`, one reading 0.00 of 10000 answered (exit 0). Every parsed reading therefore
carries `semantics=SEMANTICS_USED`; readings cached before that stay `unknown` until refreshed.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, fields, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .exceptions import LockTimeout
from .fsutil import atomic_write_json, ensure_dir
from .kirocli import strip_ansi
from .locking import FileLock
from .models import (
    SEMANTICS_UNKNOWN,
    SEMANTICS_USED,
    USAGE_STALE,
    USAGE_UNAVAILABLE,
    USAGE_UNKNOWN,
    Usage,
)

_NUM = r"(\d+(?:\.\d+)?)"
_RESETS_RE = re.compile(r"resets on\s+(\d{4}-\d{2}-\d{2})")
_PLAN_RE = re.compile(r"\|\s*(KIRO[ \w+]*?)\s*$")
_CREDITS_RE = re.compile(rf"Credits\s*\(\s*{_NUM}\s+of\s+{_NUM}\s+covered in plan\s*\)\s*,\s*{_NUM}\s*%")
_OVERAGES_RE = re.compile(r"Overages:\s*(\w+)")
_HEADER_RE = re.compile(r"^\s*Estimated Usage\b.*$", re.MULTILINE)

LOCK_TIMEOUT_SECONDS = 5.0  # a writer waits this long for another one; the cache is disposable, so it then gives up

_FIELD_NAMES = {f.name for f in fields(Usage)}
_NUMBER_FIELDS = ("used", "limit", "percent")
_TEXT_FIELDS = ("status", "plan", "resets_on", "overages", "fetched_at")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_usage_text(text: str, now: str | None = None) -> Usage:
    """Usage from /usage text; no credits line means `USAGE_UNAVAILABLE`, never an exception."""
    fetched_at = now or _now_iso()
    clean = strip_ansi(text).replace("\r", "")
    credits = _CREDITS_RE.search(clean)
    if credits is None:
        return Usage(status=USAGE_UNAVAILABLE, fetched_at=fetched_at)
    header = _HEADER_RE.search(clean)
    header_line = header.group(0) if header else ""
    resets = _RESETS_RE.search(header_line)
    plan = _PLAN_RE.search(header_line)
    overages = _OVERAGES_RE.search(clean)
    used, limit, percent = (float(g) for g in credits.groups())
    return Usage(
        status=USAGE_UNKNOWN,
        used=used,
        limit=limit,
        percent=percent,
        plan=plan.group(1) if plan else None,
        resets_on=resets.group(1) if resets else None,
        overages=overages.group(1) if overages else None,
        fetched_at=fetched_at,
        semantics=SEMANTICS_USED,
    )


def _portable_iso(text: str) -> str:
    """`text` in the shape every supported Python's fromisoformat reads: `+00:00` for a `Z`, six fraction digits.

    3.10 reads neither a `Z` nor nanoseconds (kiro-cli writes both); 3.12 does not read a lowercase `z`."""
    text = text.strip()
    if text[-1:] in ("z", "Z"):
        text = text[:-1] + "+00:00"
    return re.sub(r"\.(\d+)", lambda found: "." + found.group(1)[:6].ljust(6, "0"), text, count=1)


def parse_timestamp(value: str | None) -> datetime | None:
    """ISO 8601 text to an aware datetime (naive is read as UTC); None when unreadable."""
    if not value or not isinstance(value, str):  # not text: an edited or corrupt cache entry
        return None
    try:
        parsed = datetime.fromisoformat(_portable_iso(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def age_seconds(usage: Usage, now: datetime) -> float | None:
    fetched = parse_timestamp(usage.fetched_at)
    return None if fetched is None else (_utc(now) - fetched).total_seconds()


def is_fresh(usage: Usage, ttl_seconds: float, now: datetime) -> bool:
    """Read no more than `ttl_seconds` ago. No or future timestamp is not fresh."""
    age = age_seconds(usage, now)
    return age is not None and 0 <= age <= ttl_seconds


def reset_passed(usage: Usage, now: datetime) -> bool:
    """True when the reading's `resets_on` date has arrived (UTC) after the reading was taken: the credit
    counter went back to zero since. False without a readable date, or for a reading made on or after it."""
    if not usage.resets_on:
        return False
    try:
        day = date.fromisoformat(usage.resets_on)
    except ValueError:
        return False
    fetched = parse_timestamp(usage.fetched_at)
    if fetched is not None and fetched.astimezone(timezone.utc).date() >= day:
        return False
    return _utc(now).date() >= day


def used_percent(usage: Usage, now: datetime) -> float | None:
    """Percent of the plan's credit used as of `now`: 0 once `resets_on` has passed, else the reading's
    own percent (or used/limit); None when the reading says nothing about credits."""
    if usage.semantics != SEMANTICS_USED or usage.used is None or usage.limit is None:
        return None
    if reset_passed(usage, now):
        return 0.0
    if usage.percent is not None:
        return usage.percent
    return 100.0 if usage.limit <= 0 else usage.used / usage.limit * 100.0


def with_freshness(usage: Usage, ttl_seconds: float, now: datetime) -> Usage:
    """The same reading marked `stale` when it is older than the TTL."""
    return usage if is_fresh(usage, ttl_seconds, now) else replace(usage, status=USAGE_STALE)


def reading_from_dict(raw: Any) -> Usage | None:
    """A cache entry as Usage, or None when any field has the wrong type (the cache is disposable)."""
    if not isinstance(raw, dict):
        return None
    usage = Usage(**{k: v for k, v in raw.items() if k in _FIELD_NAMES})
    for name in _NUMBER_FIELDS:
        value = getattr(usage, name)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
            return None
    for name in _TEXT_FIELDS:
        value = getattr(usage, name)
        if value is not None and not isinstance(value, str):
            return None
    if not isinstance(usage.status, str) or usage.semantics not in (SEMANTICS_UNKNOWN, SEMANTICS_USED):
        return None
    return usage


class UsageCache:
    """Readings by account fingerprint (never by slot number) in one 0600 JSON file.

    The cache is disposable: an unreadable file reads as empty and is replaced on the next put. A put is a
    read-modify-write, so it runs under its own lock file (`usage.json.lock`, not kswap's main lock: a
    switch holds that one while it reads credits); a writer that cannot get it in time gives up quietly.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def get(self, fingerprint: str) -> Usage | None:
        return reading_from_dict(self._load().get(fingerprint))

    def put(self, fingerprint: str, usage: Usage) -> None:
        try:
            with FileLock(self.path.with_name(self.path.name + ".lock"), timeout=LOCK_TIMEOUT_SECONDS):
                self._put(fingerprint, usage)
        except LockTimeout:
            pass

    def _put(self, fingerprint: str, usage: Usage) -> None:
        data = self._load()
        previous = reading_from_dict(data.get(fingerprint))
        if previous is not None and _keeps_previous(previous, usage):
            return
        data[fingerprint] = asdict(usage)
        self._write(data)

    def _write(self, data: dict[str, Any]) -> None:
        ensure_dir(self.path.parent)
        if self.path.is_symlink():  # disposable cache: drop the link (never its target), then write
            self.path.unlink()
        atomic_write_json(self.path, data)


def _keeps_previous(previous: Usage, new: Usage) -> bool:
    """An 'exhausted' reading stays unless the new one is provably not older (DD-15)."""
    if previous.exhausted is not True:
        return False
    old, fresh = parse_timestamp(previous.fetched_at), parse_timestamp(new.fetched_at)
    return fresh is None or (old is not None and fresh < old)
