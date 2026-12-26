"""Fixtures shared by the encryption tests."""

from __future__ import annotations

import importlib.util

import pytest
from helpers_crypto import install_fake_aesgcm

from kiro_swap import crypt, i18n, keysource

PASSPHRASE = "correct horse battery staple (fake)"


@pytest.fixture
def crypto(monkeypatch):
    """Encryption ready to use in a test: a cheap scrypt, no real keyring, the passphrase in KSWAP_PASSPHRASE.

    The real `cryptography` is used when installed, else the fake from helpers_crypto."""
    if importlib.util.find_spec("cryptography") is None:
        install_fake_aesgcm(monkeypatch)
    monkeypatch.setattr(crypt, "SCRYPT_N", 2**4)
    monkeypatch.setattr(keysource, "keyring_tool", lambda: None)
    monkeypatch.setenv(keysource.ENV_PASSPHRASE, PASSPHRASE)
    return PASSPHRASE


@pytest.fixture(autouse=True)
def _no_ambient_passphrase(monkeypatch):
    """No test sees the developer's own KSWAP_PASSPHRASE or keyring."""
    monkeypatch.delenv(keysource.ENV_PASSPHRASE, raising=False)
    monkeypatch.setattr(keysource, "keyring_tool", lambda: None)
    keysource._remembered.clear()


@pytest.fixture(autouse=True)
def _english_unless_a_test_asks(monkeypatch):
    """The messages the tests read are the English msgids, whatever language the developer's shell speaks."""
    monkeypatch.setenv(i18n.ENV_LANG, "en")
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(name, raising=False)
    i18n.use(i18n.ENGLISH)
    yield
    i18n.use(i18n.ENGLISH)
