"""The primitives of the optional encryption at rest: AES-256-GCM with a scrypt-derived key.

`cryptography` (extra `kiro-swap[encryption]`) is imported only when something is sealed or opened; scrypt is
the standard library's hashlib.scrypt. A sealed file is one line of JSON,

    {"kswapEncrypted": 1, "nonce": "<base64>", "data": "<base64 of ciphertext + tag>"}

and a sealed export carries its own key derivation too (`"kdf": {"name", "n", "r", "p", "salt"}`), so it opens on
any machine with the passphrase. Nothing here logs or returns a secret in a message.
"""

from __future__ import annotations

import base64
import binascii
import functools
import hashlib
import json
import secrets
from typing import Any

from .exceptions import EncryptionError, EncryptionUnavailable, WrongPassphrase
from .i18n import N_, _

MARKER = "kswapEncrypted"
FORMAT_VERSION = 1
KEY_BYTES = 32
NONCE_BYTES = 12
SALT_BYTES = 16
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**17, 8, 1  # new seals: ~128 MiB and ~0.4 s (the OWASP baseline); tests lower them
MAX_N, MAX_R, MAX_P = 2**18, 8, 4  # what a file may ask for (256 MiB at most; older files have 2**15, new ones 2**17): a hostile export must not exhaust memory
AAD_FILE = b"kiro-swap file v1"
AAD_DATA_KEY = b"kiro-swap data key v1"
AAD_EXPORT = b"kiro-swap export v1"
INSTALL_HINT = N_("install the extra: pipx install 'kiro-swap[encryption]' (or uv tool install 'kiro-swap[encryption]')")  # a msgid


def _aesgcm(key: bytes):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise EncryptionUnavailable(_("encryption needs the `cryptography` package, which is not installed; {install_hint}", install_hint=_(INSTALL_HINT))) from None
    return AESGCM(key)


def require_backend() -> None:
    """EncryptionUnavailable (with the install command) unless the AES-GCM backend can be imported."""
    _aesgcm(bytes(KEY_BYTES))


def new_key() -> bytes:
    return secrets.token_bytes(KEY_BYTES)


def new_kdf() -> dict[str, Any]:
    """The key derivation parameters for a new passphrase: a fresh salt."""
    return {"name": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P, "salt": _b64(secrets.token_bytes(SALT_BYTES))}


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(value: Any, what: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError, TypeError):
        raise EncryptionError(_("damaged encrypted data: {what} is not base64", what=what)) from None


def _check_kdf(kdf: Any) -> tuple[bytes, int, int, int]:
    if not isinstance(kdf, dict) or kdf.get("name") != "scrypt":
        raise EncryptionError(_("damaged encrypted data: unknown key derivation"))
    n, r, p = kdf.get("n"), kdf.get("r"), kdf.get("p")
    ints = all(isinstance(v, int) and not isinstance(v, bool) for v in (n, r, p))
    if not ints or not (2 <= n <= MAX_N and n & (n - 1) == 0 and 1 <= r <= MAX_R and 1 <= p <= MAX_P):
        raise EncryptionError(_("damaged encrypted data: key derivation parameters out of range"))
    return _unb64(kdf.get("salt"), "salt"), n, r, p


@functools.lru_cache(maxsize=8)
def _scrypt(passphrase: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    try:
        return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=KEY_BYTES, maxmem=130 * n * r + 2**20)
    except (AttributeError, ValueError) as exc:  # no scrypt in this Python's OpenSSL, or parameters it refuses
        raise EncryptionError(_("this Python cannot derive the key (scrypt): {exc}", exc=exc)) from None


def derive_key(passphrase: str, kdf: dict[str, Any]) -> bytes:
    """The 32-byte key of `passphrase` under `kdf` (`new_kdf()` or the dict stored with the data)."""
    salt, n, r, p = _check_kdf(kdf)
    return _scrypt(passphrase, salt, n, r, p)


# --- sealing --------------------------------------------------------------------------------


def seal(key: bytes, data: bytes, aad: bytes, extra: dict[str, Any] | None = None) -> str:
    """One line of JSON holding `data` encrypted under `key`; `extra` fields are added to the envelope."""
    nonce = secrets.token_bytes(NONCE_BYTES)
    body = _aesgcm(key).encrypt(nonce, data, aad)
    return json.dumps({MARKER: FORMAT_VERSION, **(extra or {}), "nonce": _b64(nonce), "data": _b64(body)}) + "\n"


def envelope(text: str) -> dict[str, Any] | None:
    """The parsed envelope when `text` is one, else None (plain text of any kind)."""
    if MARKER not in text:
        return None
    try:
        raw = json.loads(text)
    except ValueError:
        return None
    return raw if isinstance(raw, dict) and MARKER in raw else None


def is_sealed(text: str) -> bool:
    return envelope(text) is not None


def open_envelope(key: bytes, raw: dict[str, Any], aad: bytes) -> bytes:
    """The plaintext of a parsed envelope; WrongPassphrase when the key or the data are not right."""
    if raw.get(MARKER) != FORMAT_VERSION:
        raise EncryptionError(_("unsupported encrypted format {raw!r} (this kswap reads {format_version})",
                                raw=raw.get(MARKER), format_version=FORMAT_VERSION))
    nonce, body = _unb64(raw.get("nonce"), "nonce"), _unb64(raw.get("data"), "data")
    if len(nonce) != NONCE_BYTES:
        raise EncryptionError(_("damaged encrypted data: bad nonce"))
    aead = _aesgcm(key)
    try:
        return aead.decrypt(nonce, body, aad)
    except Exception:  # InvalidTag is the expected one; whatever it is, the data did not open and carries no detail
        raise WrongPassphrase(_("cannot decrypt: the passphrase is wrong or the data is damaged")) from None


def open_text(key: bytes, text: str, aad: bytes) -> bytes:
    raw = envelope(text)
    if raw is None:
        raise EncryptionError(_("the data is not encrypted by kswap"))
    return open_envelope(key, raw, aad)


class Cipher:
    """The data key of a store: seals and opens its files."""

    def __init__(self, key: bytes) -> None:
        self._key = key

    def seal(self, data: bytes) -> str:
        return seal(self._key, data, AAD_FILE)

    def open(self, text: str) -> bytes:
        return open_text(self._key, text, AAD_FILE)

    def __repr__(self) -> str:
        return "Cipher()"


# --- a passphrase on its own (the export file) -------------------------------------------------------


def seal_with_passphrase(data: bytes, passphrase: str) -> str:
    kdf = new_kdf()
    return seal(derive_key(passphrase, kdf), data, AAD_EXPORT, {"kdf": kdf})


def open_with_passphrase(text: str, passphrase: str) -> bytes:
    raw = envelope(text)
    if raw is None:
        raise EncryptionError(_("the data is not encrypted by kswap"))
    return open_envelope(derive_key(passphrase, raw.get("kdf")), raw, AAD_EXPORT)
