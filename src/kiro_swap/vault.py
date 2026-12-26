"""The encryption state of a kswap data root: `encryption.json` and the files sealed under it.

Encryption is off until `kswap encryption enable` writes `encryption.json`: a random data key, itself
encrypted under a key derived (scrypt) from the passphrase. While the file exists every kswap write of a login
is sealed; a read takes whatever it finds, sealed or plain, so a half-done migration is always readable.
Without a passphrase the sealed files stay shut and the commands that need them say so (EncryptionKeyMissing).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from . import crypt, keysource
from .crypt import Cipher
from .exceptions import EncryptionError, EncryptionKeyMissing, StoreError, ValidationError, WrongPassphrase
from .fsutil import atomic_write_json, atomic_write_text, loads_json
from .i18n import N_, _

STATE_NAME = "encryption.json"
SCHEMA_VERSION = 1
KEY_HINT = N_(
    "set {env_passphrase} to the passphrase (the same one `kswap encryption enable` used) "
    "or unlock the desktop keyring that holds it"
)  # a msgid: key_hint() is the text


def key_hint() -> str:
    return _(KEY_HINT, env_passphrase=keysource.ENV_PASSPHRASE)


def state_path(root: Path) -> Path:
    return Path(root) / STATE_NAME


def read_state(root: Path) -> dict[str, Any] | None:
    """The parsed `encryption.json`; None when encryption was never enabled; StoreError when it is damaged."""
    try:
        text = state_path(root).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise StoreError(_("cannot read {state_name}: {reason}", state_name=STATE_NAME, reason=getattr(exc, "strerror", None) or _("not UTF-8 text"))) from None
    try:
        state = loads_json(text, state_path(root))
    except ValidationError as exc:
        raise StoreError(str(exc)) from None
    wrapped = state.get("wrapped") if isinstance(state, dict) else None
    if not isinstance(wrapped, dict) or state.get("schemaVersion") != SCHEMA_VERSION or not isinstance(state.get("kdf"), dict):
        raise StoreError(_("{state_name}: not an encryption state of this version", state_name=STATE_NAME))
    return state


def enabled(root: Path) -> bool:
    return read_state(root) is not None


def new_state(passphrase: str) -> tuple[dict[str, Any], Cipher]:
    """A new state (a fresh data key wrapped under `passphrase`) and the cipher for it. Writes nothing."""
    kdf = crypt.new_kdf()
    data_key = crypt.new_key()
    wrapped = crypt.seal(crypt.derive_key(passphrase, kdf), data_key, crypt.AAD_DATA_KEY)
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"schemaVersion": SCHEMA_VERSION, "created": created, "kdf": kdf, "wrapped": json.loads(wrapped)}, Cipher(data_key)


def write_state(root: Path, state: Mapping[str, Any]) -> None:
    atomic_write_json(state_path(root), dict(state))


def unlock(state: Mapping[str, Any], passphrase: keysource.Passphrase) -> Cipher:
    """The cipher of `state` under `passphrase`; WrongPassphrase (naming where the passphrase came from) if it does not fit."""
    try:
        key = crypt.derive_key(passphrase.value, state["kdf"])
        return Cipher(crypt.open_envelope(key, state["wrapped"], crypt.AAD_DATA_KEY))
    except WrongPassphrase:
        raise WrongPassphrase(_("the passphrase from {source} does not open the encrypted data; {key_hint}", source=passphrase.source, key_hint=key_hint())) from None


def cipher_for(root: Path, environ: Mapping[str, str] | None = None) -> Cipher | None:
    """None while encryption is off; else the cipher, or EncryptionKeyMissing / WrongPassphrase when the key fails."""
    state = read_state(root)
    if state is None:
        return None
    passphrase = keysource.find(environ)
    if passphrase is None:
        raise EncryptionKeyMissing(_("the stored logins are encrypted and no passphrase is available: {key_hint}", key_hint=key_hint()))
    return unlock(state, passphrase)


# --- files ---------------------------------------------------------------------------------------


def read_text(path: Path, root: Path) -> str:
    """The plain text of a file that may be sealed. OSError for an unreadable file; ValidationError if not UTF-8."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ValidationError(_("{path} is not valid UTF-8 text", path=path)) from None
    if not crypt.is_sealed(text):
        return text
    cipher = cipher_for(root)
    if cipher is None:
        again = Path(path).read_text(encoding="utf-8")  # `disable` may have opened the file and removed the state between the reads
        if not crypt.is_sealed(again):
            return again
        raise EncryptionError(_("{name} is encrypted but {state_name} is gone; restore {state_name} from a copy",
                                name=Path(path).name, state_name=STATE_NAME))
    try:
        return cipher.open(text).decode("utf-8")
    except UnicodeDecodeError:
        raise ValidationError(_("{path} does not hold UTF-8 text", path=path)) from None


def read_json(path: Path, root: Path) -> Any:
    """Parsed JSON of a file that may be sealed (same errors as fsutil.read_json, plus the encryption ones)."""
    return loads_json(read_text(path, root), path)


def write_json(path: Path, obj: Any, root: Path) -> None:
    """Atomically write `obj` as JSON, sealed when encryption is on."""
    text = json.dumps(obj, indent=2, ensure_ascii=False) + "\n"
    cipher = cipher_for(root)
    atomic_write_text(path, text if cipher is None else cipher.seal(text.encode("utf-8")))
