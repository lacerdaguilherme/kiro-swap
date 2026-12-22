"""A login without a registration (social, external-idp) cannot be matched to an account by
fingerprint: list/status mark the roster-active account `unverified` instead of claiming it is live."""

from __future__ import annotations

import json
from dataclasses import replace

from helpers_list import NOW, TTL, build
from kiro_swap import json_output, kirodb, listing, printer
from kiro_swap.models import AccountRows


def _social(tag: str) -> AccountRows:
    token = {"access_token": f"FAKE-ACCESS-{tag}", "refresh_token": f"FAKE-REFRESH-{tag}", "expires_at": "2030-01-01T00:00:00Z"}
    return AccountRows(auth_kv={"kirocli:social:token": json.dumps(token)})


def _social_scenario(tmp_path):
    s = build(tmp_path, count=2, live=1)
    acct = replace(s.roster.accounts[1], fingerprint=None, token_type="social", start_url=None)
    roster = replace(s.roster, accounts={**s.roster.accounts, 1: acct}, active=1)
    s.store.write_slot(acct.id, _social("a"))
    s.store.save(roster)
    kirodb.swap_account_rows(s.db, lambda live: _social("z"))  # someone else's social login is live
    return s, roster


def _list(s, roster):
    return listing.list_accounts(s.store, roster, s.cli, s.env, s.cache, ttl_seconds=TTL, now=NOW, db=s.db)


def test_list_social_active_by_roster_marker_is_marked_unverified(tmp_path):
    s, roster = _social_scenario(tmp_path)

    result = _list(s, roster)

    first = result.accounts[0]
    assert first.active and first.unverified and not result.accounts[1].unverified
    assert "unverified" in printer.format_list(result, now=NOW)
    assert json_output.list_to_json(result)["accounts"][0]["activeUnverified"] is True


def test_list_idc_active_by_fingerprint_is_not_unverified(tmp_path):
    s = build(tmp_path, count=2, live=1)

    result = _list(s, s.roster)

    assert result.accounts[0].active and not result.accounts[0].unverified
    assert "activeUnverified" not in json_output.list_to_json(result)["accounts"][0]
    assert "unverified" not in printer.format_list(result, now=NOW)


def test_status_social_active_by_roster_marker_says_it_is_unverified(tmp_path):
    s, roster = _social_scenario(tmp_path)
    proc = tmp_path / "proc"
    proc.mkdir()

    result = listing.status(s.store, roster, s.cli, s.env, s.cache, ttl_seconds=TTL, now=NOW, db=s.db, proc_root=proc)

    assert "unverified" in printer.format_status(result, now=NOW)
    assert json_output.status_to_json(result)["active"]["activeUnverified"] is True
