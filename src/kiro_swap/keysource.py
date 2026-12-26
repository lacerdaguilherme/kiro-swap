"""Where the passphrase of the optional encryption at rest comes from.

Never from the command line (an argv is visible to every process of the machine): first the
environment variable KSWAP_PASSPHRASE, then the desktop keyring through `secret-tool` (libsecret),
when that tool exists and a session bus answers. The secret goes to `secret-tool` on its standard input.
"""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
from dataclasses import dataclass
from typing import Mapping

from .exceptions import EncryptionError
from .i18n import _

ENV_PASSPHRASE = "KSWAP_PASSPHRASE"
KEYRING_ATTRIBUTES = ("service", "kiro-swap", "account", "default")
KEYRING_LABEL = "kiro-swap encryption passphrase"
KEYRING_TIMEOUT = 20  # seconds: a locked keyring may wait for the user to unlock it
SOURCE_ENV, SOURCE_KEYRING = "env", "keyring"


@dataclass(frozen=True)
class Passphrase:
    value: str
    source: str  # SOURCE_ENV or SOURCE_KEYRING

    def __repr__(self) -> str:  # never print the secret
        return f"Passphrase(source={self.source!r})"


def keyring_tool() -> str | None:
    """The `secret-tool` executable, or None on a machine without libsecret's tools."""
    return shutil.which("secret-tool")


def _run(tool: str, args: list[str], stdin: str | None) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run([tool, *args], input=stdin, capture_output=True, text=True, timeout=KEYRING_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def keyring_lookup() -> str | None:
    """The passphrase kept in the keyring; None when there is none, no tool or no keyring service."""
    tool = keyring_tool()
    result = _run(tool, ["lookup", *KEYRING_ATTRIBUTES], None) if tool else None
    if result is None or result.returncode != 0:
        return None
    return result.stdout.rstrip("\n") or None


def keyring_store(secret: str) -> None:
    """Keep `secret` in the keyring (EncryptionError when that is not possible)."""
    tool = keyring_tool()
    if tool is None:
        raise EncryptionError(_("no keyring tool: install libsecret's `secret-tool` or set KSWAP_PASSPHRASE"))
    result = _run(tool, ["store", f"--label={KEYRING_LABEL}", *KEYRING_ATTRIBUTES], secret)
    if result is None or result.returncode != 0:
        raise EncryptionError(_("the desktop keyring did not accept the passphrase (is a keyring unlocked?); set "
                                "KSWAP_PASSPHRASE instead"))


def find(environ: Mapping[str, str] | None = None) -> Passphrase | None:
    """The passphrase from KSWAP_PASSPHRASE, else from the keyring; None when neither has one."""
    env = os.environ if environ is None else environ
    if env.get(ENV_PASSPHRASE):
        return Passphrase(env[ENV_PASSPHRASE], SOURCE_ENV)
    stored = keyring_lookup()
    return Passphrase(stored, SOURCE_KEYRING) if stored else None


def create_in_keyring() -> Passphrase:
    """A new random passphrase kept in the keyring and read back; EncryptionError if it did not stick."""
    secret = secrets.token_urlsafe(32)
    keyring_store(secret)
    if keyring_lookup() != secret:
        raise EncryptionError(_("the keyring did not return the passphrase it was given; set KSWAP_PASSPHRASE instead"))
    return Passphrase(secret, SOURCE_KEYRING)
