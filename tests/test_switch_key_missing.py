"""A strategy switch with encryption on and no passphrase says so, instead of "no other account has a stored login"."""

import pytest
from helpers_switch import make_world

from kiro_swap import encryption, switcher
from kiro_swap.exceptions import EncryptionKeyMissing, WrongPassphrase


@pytest.mark.parametrize("strategy", ["rotate", "best"])
def test_no_passphrase_is_reported_as_such(crypto, tmp_path, monkeypatch, strategy):
    w = make_world(tmp_path, monkeypatch)
    encryption.enable(w.root)
    monkeypatch.delenv("KSWAP_PASSPHRASE")
    with pytest.raises(EncryptionKeyMissing):
        switcher.switch_to(w.store, cli=w.cli, env=w.env, target=None, strategy=strategy, usages={})


def test_a_wrong_passphrase_is_reported_as_such(crypto, tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    encryption.enable(w.root)
    monkeypatch.setenv("KSWAP_PASSPHRASE", "another passphrase entirely")
    with pytest.raises(WrongPassphrase):
        switcher.switch_to(w.store, cli=w.cli, env=w.env, target=None, strategy="rotate", usages={})


def test_a_damaged_slot_is_still_just_not_switchable(crypto, tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    encryption.enable(w.root)
    account = w.store.load().accounts[2]
    (w.root / "credentials" / f"{account.id}.json").write_text("{broken")
    assert not switcher.has_login(w.store, account)
