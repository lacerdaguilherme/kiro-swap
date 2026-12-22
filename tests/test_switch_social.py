"""Logins without a registration (social, external-idp) have no fingerprint: the identity read before
`whoami` must still tell two such logins apart (it carries a hash of the whole token row)."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from helpers_switch import account_for, make_world

from kiro_swap import accounts, kirodb, ownership, switcher
from kiro_swap.exceptions import ValidationError
from kiro_swap.kirocli import WhoAmI
from kiro_swap.models import AccountRows

ARN = "arn:aws:codewhisperer:us-east-1:000000000000:profile/SHARED"


def social(tag: str, expires: str = "2030-01-01T00:00:00.000000000Z") -> AccountRows:
    token = {"access_token": f"FAKE-ACCESS-{tag}", "refresh_token": f"FAKE-REFRESH-{tag}", "expires_at": expires}
    return AccountRows(
        auth_kv={"kirocli:social:token": json.dumps(token)},
        state={"api.codewhisperer.profile": json.dumps({"arn": ARN})},
    )


def world_with_social_a(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b"), live=None)
    roster = w.store.load()
    acct = replace(account_for(1, "a", roster.accounts[1].id), start_url=None, region=None, fingerprint=None,
                   token_type="social", profile_arn=ARN)
    w.store.write_slot(acct.id, social("a"))
    w.store.save(replace(roster, accounts={**roster.accounts, 1: acct}))
    kirodb.swap_account_rows(w.db, lambda live: social("a"))
    return w, acct


def test_ownership_social_identity_differs_between_two_logins_and_after_a_refresh():
    a, z = social("a"), social("z")
    assert ownership.live_identity(a) == ownership.live_identity(social("a"))
    assert ownership.live_identity(a) != ownership.live_identity(z)
    assert ownership.live_identity(a) != ownership.live_identity(social("a", "2031-01-01T00:00:00.000000000Z"))


def test_ownership_social_identity_never_holds_a_token_value():
    assert not any("FAKE-" in str(part) for part in ownership.live_identity(social("a")))


def test_switch_social_login_replaced_during_whoami_is_not_written_into_the_slot(tmp_path, monkeypatch):
    w, acct = world_with_social_a(tmp_path, monkeypatch)

    def fake_whoami(cli, env, timeout=20.0):
        kirodb.swap_account_rows(w.db, lambda live: social("z"))  # whoami described A, then Z logged in
        return WhoAmI("Social", None, None, "a@example.com")

    monkeypatch.setattr(switcher, "whoami", fake_whoami)
    result = switcher.switch_to(w.store, target="2", cli=w.cli, env=w.env)
    assert result.reason == switcher.REASON_UNMANAGED and not result.switched
    assert "FAKE-REFRESH-a" in w.store.read_slot(acct).auth_kv["kirocli:social:token"]


def test_add_social_login_replaced_during_whoami_is_refused(tmp_path, monkeypatch):
    w, acct = world_with_social_a(tmp_path, monkeypatch)

    def fake_whoami(cli, env, timeout=20.0):
        kirodb.swap_account_rows(w.db, lambda live: social("z"))
        return WhoAmI("Social", None, None, "a@example.com")

    monkeypatch.setattr(accounts, "whoami", fake_whoami)
    with pytest.raises(ValidationError, match="live login changed"):
        accounts.add_account(w.store, w.cli, w.env)
    assert "FAKE-REFRESH-a" in w.store.read_slot(acct).auth_kv["kirocli:social:token"]
