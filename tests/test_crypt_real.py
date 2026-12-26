"""With the real `cryptography` installed: the envelope is plain AES-256-GCM, readable by any other implementation."""

import base64
import json

import pytest

pytest.importorskip("cryptography")
from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: E402

from kiro_swap import crypt  # noqa: E402


def test_the_envelope_is_aes_gcm_with_the_documented_fields():
    key = bytes(range(32))
    raw = json.loads(crypt.seal(key, b"hello", crypt.AAD_FILE))
    assert raw["kswapEncrypted"] == 1
    plain = AESGCM(key).decrypt(base64.b64decode(raw["nonce"]), base64.b64decode(raw["data"]), crypt.AAD_FILE)
    assert plain == b"hello"


def test_a_passphrase_export_opens_with_scrypt_and_aes_gcm_alone():
    import hashlib

    raw = json.loads(crypt.seal_with_passphrase(b"payload", "pw"))
    kdf = raw["kdf"]
    key = hashlib.scrypt(b"pw", salt=base64.b64decode(kdf["salt"]), n=kdf["n"], r=kdf["r"], p=kdf["p"], dklen=32, maxmem=2**28)
    assert AESGCM(key).decrypt(base64.b64decode(raw["nonce"]), base64.b64decode(raw["data"]), crypt.AAD_EXPORT) == b"payload"
