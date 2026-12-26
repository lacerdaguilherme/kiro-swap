"""Where files live. Every function reads the environment on each call, so tests
can point HOME, XDG_DATA_HOME and KSWAP_HOME at a temporary directory.

kiro-cli keeps its database in `<data dir>/kiro-cli/data.sqlite3` with the XDG
data dir (observed on kiro-cli 3.13.0).
"""

from __future__ import annotations

import os
from pathlib import Path

from .exceptions import ConfigError
from .i18n import _


def home() -> Path:
    """The home folder; a clear error where there is none (no HOME and no passwd entry, as under `docker run --user 1234`)."""
    try:
        return Path.home()
    except (RuntimeError, KeyError):
        raise ConfigError(_("cannot find your home folder; set HOME (or KSWAP_HOME and XDG_DATA_HOME)")) from None


def _xdg_data_home() -> Path:
    """$XDG_DATA_HOME when set to an absolute path (the XDG spec), else ~/.local/share.

    That kiro-cli also ignores a relative value is [to be measured]; the measured case is an absolute one.
    """
    raw = os.environ.get("XDG_DATA_HOME", "")
    if raw and os.path.isabs(raw):
        return Path(raw)
    return home() / ".local" / "share"


def data_root() -> Path:
    """kswap's own directory: $KSWAP_HOME, else <xdg data>/kiro-swap."""
    raw = os.environ.get("KSWAP_HOME", "")
    if raw:
        return Path(raw).expanduser().absolute()  # a relative root would follow the cwd
    return _xdg_data_home() / "kiro-swap"


def kiro_data_dir() -> Path:
    return _xdg_data_home() / "kiro-cli"


def kiro_db() -> Path:
    return kiro_data_dir() / "data.sqlite3"


def sequence_file() -> Path:
    return data_root() / "sequence.json"


def credentials_dir() -> Path:
    return data_root() / "credentials"


def backups_dir() -> Path:
    return data_root() / "backups"


def scratch_dir() -> Path:
    return data_root() / "scratch"


def cache_dir() -> Path:
    return data_root() / "cache"


def settings_file() -> Path:
    return data_root() / "settings.json"


def lock_file() -> Path:
    return data_root() / ".lock"


def profiles_dir() -> Path:
    """Per-account kiro-cli profiles of `kswap run` (and their run locks)."""
    return data_root() / "profiles"


def maps_file() -> Path:
    return data_root() / "maps.json"


def ide_root() -> Path:
    """kswap's own folder for the Kiro IDE accounts (experimental): roster, slots, unclaimed logins, backups."""
    return data_root() / "ide"


def ide_cache_dir() -> Path:
    """Where the Kiro IDE keeps its login: the AWS SSO cache folder, which other AWS tools share."""
    return home() / ".aws" / "sso" / "cache"
