"""`kswap run` refuses an account whose slot holds no login, like `switch` does (FIX-C7)."""

from __future__ import annotations

import os
from dataclasses import replace

import pytest
from helpers_run import child_calls, make_run_kiro
from helpers_switch import make_world

from kiro_swap import runs
from kiro_swap.exceptions import ConfigError
from kiro_swap.models import AccountRows


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    w.cli = make_run_kiro(w.cli_dir)
    monkeypatch.chdir(tmp_path)
    return w


def test_an_account_without_a_stored_login_is_not_run(world):
    roster = world.store.load()
    account = replace(roster.accounts[3], fingerprint=None)
    world.store.save(replace(roster, accounts={**roster.accounts, 3: account}))
    world.store.write_slot(account.id, AccountRows())

    with pytest.raises(ConfigError, match="account 3 has no stored login"):
        runs.run_account(world.store, account, ["chat"], cli=world.cli, base_env=os.environ)

    assert child_calls(world.cli_dir) == []
    assert not runs.profile_dir(account).exists()
    assert runs.holder(account) == (False, None)
