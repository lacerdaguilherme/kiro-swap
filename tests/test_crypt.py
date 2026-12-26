import json

import pytest
from helpers_crypto import remove_cryptography

from kiro_swap import crypt
from kiro_swap.exceptions import EncryptionError, EncryptionUnavailable, WrongPassphrase


def test_a_sealed_text_opens_with_the_same_key(crypto):
    key = crypt.new_key()
    text = crypt.seal(key, b"secret bytes", b"aad")
    assert "secret bytes" not in text and text.endswith("\n")
    assert crypt.open_text(key, text, b"aad") == b"secret bytes"
    assert crypt.is_sealed(text) and not crypt.is_sealed('{"a": 1}')


def test_each_seal_uses_a_new_nonce(crypto):
    key = crypt.new_key()
    assert crypt.seal(key, b"x", b"a") != crypt.seal(key, b"x", b"a")


def test_another_key_or_context_does_not_open_it(crypto):
    text = crypt.seal(crypt.new_key(), b"x", b"a")
    with pytest.raises(WrongPassphrase):
        crypt.open_text(crypt.new_key(), text, b"a")
    key = crypt.new_key()
    with pytest.raises(WrongPassphrase):
        crypt.open_text(key, crypt.seal(key, b"x", b"a"), b"other")


def test_a_changed_byte_is_refused(crypto):
    key = crypt.new_key()
    raw = json.loads(crypt.seal(key, b"hello world", b"a"))
    raw["data"] = raw["data"][:-4] + ("AAAA" if not raw["data"].endswith("AAAA") else "BBBB")
    with pytest.raises(WrongPassphrase):
        crypt.open_envelope(key, raw, b"a")


@pytest.mark.parametrize("patch", [{"nonce": "!!"}, {"data": 5}, {"nonce": "AAAA"}, {"kswapEncrypted": 9}])
def test_a_damaged_envelope_is_an_encryption_error(crypto, patch):
    key = crypt.new_key()
    raw = {**json.loads(crypt.seal(key, b"x", b"a")), **patch}
    with pytest.raises(EncryptionError):
        crypt.open_envelope(key, raw, b"a")


def test_plain_text_is_not_an_envelope(crypto):
    assert crypt.envelope("not json {kswapEncrypted") is None
    assert crypt.envelope('{"other": 1}') is None
    with pytest.raises(EncryptionError):
        crypt.open_text(crypt.new_key(), "plain", b"a")


def test_a_passphrase_seals_with_its_own_kdf(crypto):
    text = crypt.seal_with_passphrase(b"payload", "pw")
    assert crypt.open_with_passphrase(text, "pw") == b"payload"
    with pytest.raises(WrongPassphrase):
        crypt.open_with_passphrase(text, "other")
    with pytest.raises(EncryptionError):
        crypt.open_with_passphrase("plain", "pw")


@pytest.mark.parametrize("kdf", [None, {"name": "md5"}, {"name": "scrypt", "n": 3, "r": 8, "p": 1, "salt": "AAAA"},
                                 {"name": "scrypt", "n": 2**30, "r": 8, "p": 1, "salt": "AAAA"},
                                 {"name": "scrypt", "n": 16, "r": "8", "p": 1, "salt": "AAAA"},
                                 {"name": "scrypt", "n": 16, "r": 8, "p": 1, "salt": "***"}])
def test_hostile_kdf_parameters_are_refused_before_any_work(crypto, kdf):
    with pytest.raises(EncryptionError):
        crypt.derive_key("pw", kdf)


def test_a_scrypt_that_the_python_lacks_is_an_encryption_error(crypto, monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError("memory limit exceeded")

    monkeypatch.setattr(crypt.hashlib, "scrypt", broken)
    with pytest.raises(EncryptionError, match="scrypt"):
        crypt.derive_key("pw-unique-for-cache", crypt.new_kdf())


def test_without_the_extra_the_error_says_how_to_install_it(monkeypatch):
    remove_cryptography(monkeypatch)
    with pytest.raises(EncryptionUnavailable, match=r"kiro-swap\[encryption\]"):
        crypt.require_backend()
    with pytest.raises(EncryptionUnavailable):
        crypt.seal(bytes(32), b"x", b"a")


def test_the_cipher_does_not_show_its_key(crypto):
    assert repr(crypt.Cipher(b"k" * 32)) == "Cipher()"
    cipher = crypt.Cipher(crypt.new_key())
    assert cipher.open(cipher.seal(b"abc")) == b"abc"


def test_the_scrypt_cost_of_a_new_seal_is_2_to_the_17_and_a_file_may_ask_for_up_to_2_to_the_18(monkeypatch):
    """A hostile export is derived before the passphrase is checked: 2**18 is 256 MiB, the most it may cost."""
    monkeypatch.undo()
    from kiro_swap import crypt as fresh

    assert fresh.SCRYPT_N == 2**17 and fresh.MAX_N == 2**18
    assert fresh.new_kdf()["n"] == 2**17
    salt = "AAAAAAAAAAAAAAAAAAAAAA=="
    assert fresh._check_kdf({"name": "scrypt", "n": 2**18, "r": 8, "p": 1, "salt": salt})[1] == 2**18  # read, not derived
    with pytest.raises(EncryptionError):
        fresh._check_kdf({"name": "scrypt", "n": 2**19, "r": 8, "p": 1, "salt": salt})
