"""File helpers for credentials: 0700 directories, 0600 files, atomic writes,
and no writing through a symlink (NFR-S1)."""

from __future__ import annotations

import errno
import json
import os
import secrets
import stat
from pathlib import Path
from typing import Any

from .exceptions import ValidationError
from .i18n import _

DIR_MODE = 0o700
FILE_MODE = 0o600


def ensure_dir(path: Path) -> Path:
    """Create `path` and missing parents as 0700; tighten (never loosen) an existing leaf."""
    path = Path(path)
    missing = [p for p in (path, *path.parents) if not p.exists()]
    for directory in reversed(missing):
        try:
            directory.mkdir(mode=DIR_MODE)
        except FileExistsError:  # a dangling symlink or a file looks "missing" to exists()
            if not directory.is_dir():
                raise ValidationError(_("{directory} exists but is not a directory", directory=directory)) from None
            continue
        os.chmod(directory, DIR_MODE)  # mkdir's mode is masked by the umask
    if not path.is_dir():
        raise ValidationError(_("{path} exists but is not a directory", path=path))
    current = stat.S_IMODE(path.stat().st_mode)
    if current & 0o077:
        os.chmod(path, current & ~0o077)
    return path


def atomic_write_bytes(path: Path, data: bytes, *, mode: int = FILE_MODE, follow_symlink: bool = False) -> None:
    """Write `data` to `path` via a 0600 temp file in the same directory, fsync, rename.

    A symlink at `path` is refused (ValidationError) unless `follow_symlink` is True,
    in which case the link's target is replaced and the link stays.
    """
    path = Path(path)
    if path.is_symlink():
        if not follow_symlink:
            raise ValidationError(_("refusing to write through a symlink: {path}", path=path))
        path = path.resolve()
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, FILE_MODE)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), mode)  # before any content is written
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _fsync_dir(path.parent)


def atomic_write_text(path: Path, text: str, *, mode: int = FILE_MODE, follow_symlink: bool = False) -> None:
    """`atomic_write_bytes` of the UTF-8 text."""
    atomic_write_bytes(path, text.encode("utf-8"), mode=mode, follow_symlink=follow_symlink)


_NO_DIRECTORY_FSYNC = (errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP)  # some FUSE, 9p and network file systems


def _fsync_dir(directory: Path) -> None:
    """Make the rename durable. A file system that cannot fsync a directory has fsynced the file already: not an error."""
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in _NO_DIRECTORY_FSYNC:
            raise
    finally:
        os.close(fd)


def atomic_write_json(path: Path, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def read_json(path: Path) -> Any:
    """Parsed JSON; OSError for an unreadable file, ValidationError for content that is not JSON.

    The decode error is not chained or quoted: its message carries bytes of the file.
    """
    try:
        text = Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ValidationError(_("{path} is not valid UTF-8 text", path=path)) from None
    return loads_json(text, path)


def loads_json(text: str, path: Path) -> Any:
    """`json.loads(text)`; ValidationError (naming `path`) for text that is not JSON."""
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ValidationError(_("{path} is not valid JSON: {exc}", path=path, exc=exc)) from exc
    except RecursionError:  # absurdly nested input
        raise ValidationError(_("{path} is not valid JSON: nested too deeply", path=path)) from None
