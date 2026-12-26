"""settings.json: a closed set of typed keys with defaults (UC-10, FR-09).

The file is `{"schemaVersion": 1, "settings": {"<key>": <value>}}` and holds only the
keys the user set; everything else reads as its default. A file that is not valid
JSON or has a bad value is a ConfigError, never silent defaults. Keys this version
does not know are kept when the file is rewritten and reported by `to_json`.
"""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from . import paths
from .exceptions import ConfigError
from .fsutil import atomic_write_text, ensure_dir
from .i18n import _

SCHEMA_VERSION = 1
_INT_RE = re.compile(r"-?[0-9]+")
MAX_INT_TEXT = 12  # longest digit string a key can need (hi is 86400); bounds int() against huge input


@dataclass(frozen=True)
class Key:
    """One setting: `kind` is int or choice; `lo`/`hi` bound an int."""

    kind: str
    default: Any
    lo: int | None = None
    hi: int | None = None
    choices: tuple[str, ...] = ()

    def describe(self) -> str:
        if self.kind == "int":
            return _("an integer from {lo} to {hi}", lo=self.lo, hi=self.hi)
        return _("one of {choices}", choices=", ".join(self.choices))


# Only keys something reads. autoswitch.threshold: autoswitch.resolve_threshold (percent of credit used, the
# default of accounts without their own `threshold`). usage.cacheSeconds: cli._ttl;
# strategy.default: cli._strategy. backups.keep starts at 5 because kirodb never prunes below
# that many backups; ui.language (auto, en or pt_BR) is read by cli.main before anything is printed; backups.mode ("full": the whole database, "accounts": only the account rows) and
# backups.maxAgeDays (0: never expire) are read with backups.keep by `backup_options`.
KEYS: Mapping[str, Key] = {
    "usage.cacheSeconds": Key("int", 300, lo=0, hi=86400),
    "strategy.default": Key("choice", "rotate", choices=("rotate", "best", "next-available")),
    "backups.keep": Key("int", 5, lo=5, hi=100),
    "backups.mode": Key("choice", "full", choices=("full", "accounts")),
    "backups.maxAgeDays": Key("int", 0, lo=0, hi=3650),
    "autoswitch.threshold": Key("int", 99, lo=40, hi=99),
    "ui.language": Key("choice", "auto", choices=("auto", "en", "pt_BR")),
}


@dataclass(frozen=True)
class Item:
    key: str
    value: Any
    is_set: bool


@dataclass(frozen=True)
class Settings:
    """What the file holds: `values` for known keys, `unknown` for the rest."""

    values: Mapping[str, Any] = field(default_factory=dict)
    unknown: Mapping[str, Any] = field(default_factory=dict)

    def value(self, key: str) -> Any:
        """The value set by the user, else the default."""
        return self.values.get(key, _spec(key).default)

    def is_set(self, key: str) -> bool:
        return key in self.values


def config_path() -> Path:
    return paths.settings_file()


def _spec(key: str) -> Key:
    spec = KEYS.get(key)
    if spec is None:
        near = difflib.get_close_matches(key, KEYS, n=1)
        known = ", ".join(KEYS)
        if near:
            raise ConfigError(_("unknown setting {key!r} (did you mean {near!r}?); known: {known}", key=key, near=near[0], known=known))
        raise ConfigError(_("unknown setting {key!r}; known: {known}", key=key, known=known))
    return spec


def _check(key: str, value: Any) -> Any:
    """`value` already typed (from JSON or `_parse`): the same value if it fits, else ConfigError."""
    spec = _spec(key)
    if spec.kind == "int":
        if isinstance(value, bool) or not isinstance(value, int) or not spec.lo <= value <= spec.hi:
            raise ConfigError(_("{key}: must be {describe}", key=key, describe=spec.describe()))
    elif value not in spec.choices:
        raise ConfigError(_("{key}: must be {describe}", key=key, describe=spec.describe()))
    return value


def checked(key: str, value: Any) -> Any:
    """`value` (already typed, e.g. from a JSON file) when it fits `key`; ConfigError otherwise."""
    return _check(key, value)


def _parse(key: str, raw: str) -> Any:
    """Text from the command line to the key's type, then range-checked."""
    spec = _spec(key)
    text = raw.strip()
    if spec.kind == "int":
        value: Any = int(text) if _INT_RE.fullmatch(text) and len(text) <= MAX_INT_TEXT else None
    else:
        value = text
    return _check(key, value)


def load(path: Path | None = None) -> Settings:
    """The settings in `path` (default: config_path()); an absent file means all defaults."""
    path = Path(path) if path is not None else config_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Settings()
    except OSError as exc:
        raise ConfigError(_("cannot read {path}: {exc}", path=path, exc=exc)) from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(_("{path} is not valid UTF-8 text (is it corrupted?)", path=path)) from exc
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ConfigError(_("{path} is not valid JSON: {exc}", path=path, exc=exc)) from exc
    if not isinstance(raw, dict) or raw.get("schemaVersion") != SCHEMA_VERSION or isinstance(raw.get("schemaVersion"), bool):
        raise ConfigError(_("{path}: expected an object with schemaVersion {schema_version}", path=path, schema_version=SCHEMA_VERSION))
    stored = raw.get("settings")
    if not isinstance(stored, dict):
        raise ConfigError(_("{path}: 'settings' must be an object", path=path))
    known = {k: _check(k, v) for k, v in stored.items() if k in KEYS}
    return Settings(values=known, unknown={k: v for k, v in stored.items() if k not in KEYS})


def _save(path: Path, current: Settings) -> None:
    body = {"schemaVersion": SCHEMA_VERSION, "settings": {**current.unknown, **current.values}}
    try:
        ensure_dir(path.parent)
        # settings.json may be a symlink into a dotfiles repo: the only file kswap writes through one.
        atomic_write_text(path, json.dumps(body, indent=2, ensure_ascii=False) + "\n", follow_symlink=True)
    except OSError as exc:
        raise ConfigError(_("cannot write {path}: {exc}", path=path, exc=exc)) from exc


def _item(current: Settings, key: str) -> Item:
    return Item(key, current.value(key), current.is_set(key))


def list_settings(path: Path | None = None) -> list[Item]:
    current = load(path)
    return [_item(current, key) for key in KEYS]


def get(path: Path | None, key: str) -> Item:
    _spec(key)
    return _item(load(path), key)


def set_value(path: Path | None, key: str, raw: str) -> Item:
    """Convert and validate `raw`, then write it; nothing is written when it is refused."""
    path = Path(path) if path is not None else config_path()
    value = _parse(key, raw)
    current = load(path)
    updated = Settings(values={**current.values, key: value}, unknown=current.unknown)
    _save(path, updated)
    return _item(updated, key)


def unset(path: Path | None, key: str) -> Item:
    """Back to the default; a key that was not set changes nothing (and writes nothing)."""
    path = Path(path) if path is not None else config_path()
    _spec(key)
    current = load(path)
    if not current.is_set(key):
        return _item(current, key)
    updated = Settings(values={k: v for k, v in current.values.items() if k != key}, unknown=current.unknown)
    _save(path, updated)
    return _item(updated, key)


def backup_options() -> dict[str, Any]:
    """The backup settings as the keyword arguments `switch_to` and `swap_account_rows` take."""
    current = load()
    return {"backups_keep": current.value("backups.keep"), "backups_mode": current.value("backups.mode"),
            "backups_max_age_days": current.value("backups.maxAgeDays")}


def to_json(path: Path | None = None, key: str | None = None) -> dict[str, Any]:
    """`config list --json` (all keys) or `config get KEY --json`; schemaVersion 1, fields only grow."""
    path = Path(path) if path is not None else config_path()
    if key is not None:
        item = get(path, key)
        return {"schemaVersion": SCHEMA_VERSION, "key": item.key, "value": item.value, "isSet": item.is_set}
    current = load(path)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "path": str(path),
        "settings": [{"key": i.key, "value": i.value, "isSet": i.is_set} for i in (_item(current, k) for k in KEYS)],
        "unrecognized": [
            {"key": k, "suggestion": (difflib.get_close_matches(k, KEYS, n=1) or [None])[0]} for k in current.unknown
        ],
    }
