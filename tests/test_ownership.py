"""ownership: the one DD-3 rule that switch, add and login share (TK-006, TK-007, TK-012)."""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path

from helpers_db import sample_rows
from helpers_foundation import make_account, make_roster
from helpers_login import relogin_rows

from kiro_swap import accounts, login, ownership, switcher


def _roster():
    a = make_account(1, "aaaaaaaa", "a@example.com", fingerprint="fp-a")
    b = make_account(2, "bbbbbbbb", "b@example.com", fingerprint="fp-b", start_url="https://b.example/start")
    return make_roster(a, b, active=1), a, b


def test_st_003_ac_2_the_fingerprint_proves_the_owner_before_any_email():
    roster, a, b = _roster()

    owner = ownership.find_owner(roster, fingerprint="fp-b", email="a@example.com", start_url=a.start_url)

    assert owner == b


def test_st_003_ac_2_email_and_start_url_prove_the_owner_in_any_case():
    roster, a, _ = _roster()

    assert ownership.find_owner(roster, fingerprint="new", email="A@Example.COM", start_url=a.start_url) == a


def test_st_003_ac_3_the_same_email_with_another_start_url_or_no_email_proves_nothing():
    roster, a, _ = _roster()

    assert ownership.find_owner(roster, fingerprint="new", email=a.email, start_url="https://other/start") is None
    assert ownership.find_owner(roster, fingerprint="new", email=None, start_url=a.start_url) is None
    assert ownership.find_owner(roster, fingerprint="new", email="", start_url=a.start_url) is None


def test_st_003_ac_3_two_accounts_with_the_same_email_and_start_url_prove_nothing():
    roster, a, b = _roster()
    twin = replace(b, email=a.email, start_url=a.start_url)
    roster = replace(roster, accounts={1: a, 2: twin})

    assert ownership.find_owner(roster, fingerprint="new", email=a.email, start_url=a.start_url) is None
    assert [x.number for x in ownership.email_matches(roster, email=a.email, start_url=a.start_url)] == [1, 2]


def test_st_003_ac_3_an_account_without_a_fingerprint_is_never_matched_by_a_missing_one():
    a = make_account(1, "aaaaaaaa", "a@example.com", fingerprint=None)
    roster = make_roster(a)

    assert ownership.find_owner(roster, fingerprint=None, email=None, start_url=None) is None
    assert not ownership.same_account(a, fingerprint=None, email="other@example.com", start_url=a.start_url)


def test_st_003_ac_3_a_login_without_a_start_url_is_matched_by_email_when_the_account_has_none_either():
    a = make_account(1, "aaaaaaaa", "a@example.com", fingerprint=None, start_url=None, token_type="social")

    assert ownership.same_account(a, fingerprint=None, email="a@example.com", start_url=None)
    assert not ownership.same_account(a, fingerprint=None, email="a@example.com", start_url="https://x/start")


def test_st_003_ac_3_the_live_identity_survives_a_refresh_and_changes_with_another_login():
    rows = sample_rows("a")
    refreshed = replace(rows, auth_kv={k: v.replace("FAKE-ACCESS-a", "FAKE-ACCESS-NEW") for k, v in rows.auth_kv.items()})

    assert ownership.live_identity(rows) == ownership.live_identity(refreshed)
    assert ownership.live_identity(rows) != ownership.live_identity(sample_rows("b"))
    assert ownership.live_identity(rows) != ownership.live_identity(relogin_rows("a"))
    assert ownership.live_identity(rows)[2] == "https://a.example.invalid/start/#/"


def test_st_003_ac_3_the_live_owner_is_found_by_fingerprint_only():
    roster, a, _ = _roster()
    live = replace(sample_rows("a"))
    roster = replace(roster, accounts={**roster.accounts, 1: replace(a, fingerprint=live.fingerprint)})

    assert ownership.owner_of_live(roster, live).number == 1
    assert ownership.owner_of_live(roster, sample_rows("zzz")) is None


def _imported_names(module, source_module: str) -> list[str]:
    tree = ast.parse(Path(module.__file__).read_text())
    return [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module == source_module
        for alias in node.names
    ]


def test_st_008_ac_1_login_imports_only_public_names_from_accounts():
    names = _imported_names(login, "accounts")
    assert names and not [n for n in names if n.startswith("_")]


def test_st_003_ac_3_switcher_accounts_and_login_use_the_shared_rule_not_a_copy():
    assert "find_owner" in _imported_names(switcher, "ownership")
    assert "find_owner" in _imported_names(accounts, "ownership")
    assert "same_account" in _imported_names(login, "ownership")
    assert "find_existing" in _imported_names(login, "accounts")


def test_st_003_ac_3_state_text_and_profile_arn_read_what_kiro_cli_wrote_and_give_none_for_junk():
    rows = sample_rows("a")
    assert ownership.state_text(rows, ownership.START_URL_KEY) == "https://a.example.invalid/start/#/"
    assert ownership.profile_arn(rows).endswith("profile/a")
    junk = replace(rows, state={ownership.START_URL_KEY: '"not closed', ownership.PROFILE_KEY: "{not json"})
    assert ownership.state_text(junk, ownership.START_URL_KEY) is None
    assert ownership.state_text(junk, ownership.REGION_KEY) is None
    assert ownership.profile_arn(junk) is None
