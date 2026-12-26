"""A stand-in for `cryptography`'s AESGCM, so the suite runs where the optional extra is not installed.

It is NOT secure and exists only for tests: a SHA-256 keystream plus an HMAC tag. When the real package is
importable the `crypto` fixture uses it, and `test_crypt_real.py` pins its interoperability.
"""

from __future__ import annotations

import hashlib
import hmac
import sys
import types


class FakeAESGCM:
    def __init__(self, key: bytes) -> None:
        if len(key) not in (16, 24, 32):
            raise ValueError("bad key size")
        self.key = key

    def _stream(self, nonce: bytes, size: int) -> bytes:
        out, counter = b"", 0
        while len(out) < size:
            out += hashlib.sha256(self.key + nonce + counter.to_bytes(4, "big")).digest()
            counter += 1
        return out[:size]

    def _tag(self, nonce: bytes, body: bytes, aad: bytes) -> bytes:
        return hmac.new(self.key, nonce + aad + b"|" + body, hashlib.sha256).digest()[:16]

    def encrypt(self, nonce: bytes, data: bytes, aad: bytes | None) -> bytes:
        body = bytes(a ^ b for a, b in zip(data, self._stream(nonce, len(data))))
        return body + self._tag(nonce, body, aad or b"")

    def decrypt(self, nonce: bytes, data: bytes, aad: bytes | None) -> bytes:
        body, tag = data[:-16], data[-16:]
        if len(data) < 16 or not hmac.compare_digest(tag, self._tag(nonce, body, aad or b"")):
            raise ValueError("InvalidTag")
        return bytes(a ^ b for a, b in zip(body, self._stream(nonce, len(body))))


def install_fake_aesgcm(monkeypatch) -> None:
    """Make `from cryptography.hazmat.primitives.ciphers.aead import AESGCM` give the fake."""
    for name in ("cryptography", "cryptography.hazmat", "cryptography.hazmat.primitives", "cryptography.hazmat.primitives.ciphers"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    aead = types.ModuleType("cryptography.hazmat.primitives.ciphers.aead")
    aead.AESGCM = FakeAESGCM
    monkeypatch.setitem(sys.modules, aead.__name__, aead)


def remove_cryptography(monkeypatch) -> None:
    """Make `import cryptography...` fail, whether or not the package is installed."""
    for name in list(sys.modules):
        if name == "cryptography" or name.startswith("cryptography."):
            monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "cryptography", None)  # a None entry makes the import raise ImportError
