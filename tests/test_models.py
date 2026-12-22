"""Characterization of the pre-written contract (models.py): field rules and AccountRows.

models.py and exceptions.py existed before TK-002, so these tests pass on first run
(there is no red state); they pin the rules that store.py relies on.
"""

import pytest

from kiro_swap import exceptions as exc
from kiro_swap.exceptions import MixedTokenTypes, ValidationError
from kiro_swap.models import (
    AccountRows,
    TOKEN_KEYS,
    normalize_alias,
    normalize_priority,
    normalize_threshold,
)
from helpers_foundation import make_rows


@pytest.mark.parametrize("raw,want", [("Work", "work"), ("  a.b_c-d ", "a.b_c-d"), ("x1", "x1")])
def test_normalize_alias_lowercases_and_trims(raw, want):
    assert normalize_alias(raw) == want


@pytest.mark.parametrize("bad", ["", "   ", "123", "-x", "a b", "a@b", "é"])
def test_normalize_alias_rejects_invalid(bad):
    with pytest.raises(ValidationError):
        normalize_alias(bad)


def test_normalize_priority_and_threshold_bounds():
    assert normalize_priority("7") == 7
    assert normalize_threshold("85.5") == 85.5
    for bad in ("-1", "1001", "x"):
        with pytest.raises(ValidationError):
            normalize_priority(bad)
    for bad in ("39.9", "100", "x"):
        with pytest.raises(ValidationError):
            normalize_threshold(bad)


def test_account_rows_fingerprint_is_stable_16_hex_and_none_without_registration():
    rows = make_rows("client-a")
    assert rows.fingerprint == make_rows("client-a").fingerprint
    assert len(rows.fingerprint) == 16
    assert rows.fingerprint != make_rows("client-b").fingerprint
    assert AccountRows().fingerprint is None


def test_account_rows_redacted_lists_key_names_only():
    red = make_rows().redacted()
    assert "kirocli:odic:token" in red["auth_kv"] and "FAKE" not in str(red)


def test_account_rows_roundtrip_and_mixed_token_types():
    rows = make_rows()
    assert AccountRows.from_dict(rows.to_dict()) == rows
    mixed = AccountRows(auth_kv={TOKEN_KEYS["odic"]: "{}", TOKEN_KEYS["social"]: "{}"})
    with pytest.raises(MixedTokenTypes):
        mixed.token_type


def test_every_error_derives_from_kswap_error():
    names = [n for n in dir(exc) if isinstance(getattr(exc, n), type) and n != "KswapError"]
    assert names and all(issubclass(getattr(exc, n), exc.KswapError) for n in names)


# --- ST-001/AC-3: a login never reaches a log through repr/str -----------------


def _secret_rows() -> AccountRows:
    return AccountRows(
        auth_kv={TOKEN_KEYS["odic"]: '{"access_token": "SECRET-ACCESS-MARK", "refresh_token": "SECRET-REFRESH-MARK"}'},
        state={"auth.idc.start-url": "https://SECRET-STATE-MARK.example.invalid/"},
    )


def test_st_001_ac_3_account_rows_repr_and_str_show_key_names_only():
    rows = _secret_rows()
    for text in (repr(rows), str(rows), f"{rows}", f"{rows!r}", "%s" % (rows,)):
        assert "MARK" not in text
        assert TOKEN_KEYS["odic"] in text and "auth.idc.start-url" in text


def test_st_001_ac_3_containers_of_account_rows_do_not_leak_in_repr():
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class Holder:
        rows: AccountRows

    rows = _secret_rows()
    for obj in (Holder(rows), [rows], {"k": rows}, (rows, rows)):
        assert "MARK" not in repr(obj) and "MARK" not in str(obj)


def test_st_001_ac_3_account_rows_are_immutable_snapshots():
    source = {TOKEN_KEYS["odic"]: "{}"}
    rows = AccountRows(auth_kv=source, state={})
    source["kirocli:social:token"] = "{}"  # the caller's dict is not shared
    assert tuple(rows.auth_kv) == (TOKEN_KEYS["odic"],)
    with pytest.raises(TypeError):
        rows.auth_kv["x"] = "y"  # type: ignore[index]
    with pytest.raises(AttributeError):
        rows.state.clear()  # type: ignore[attr-defined]
    assert AccountRows.from_dict(rows.to_dict()) == rows
    assert rows.to_dict()["auth_kv"] == {TOKEN_KEYS["odic"]: "{}"}


# --- ST-001/AC-4: priority and threshold are strictly typed -------------------


@pytest.mark.parametrize("good,want", [(0, 0), (7, 7), ("7", 7), ("0007", 7), ("1000", 1000), (5.0, 5)])
def test_st_001_ac_4_normalize_priority_accepts_plain_integers(good, want):
    assert normalize_priority(good) == want


@pytest.mark.parametrize(
    "bad",
    [True, False, 3.9, -0.5, float("inf"), float("-inf"), float("nan"), 1e999, pytest.param(10**5000, id="huge-int"), pytest.param(-(10**5000), id="huge-negative-int"), 1001, -1,
     "1_0", "+5", "-0", " 5", "5 ", "5\n", "1 0", "٣", "３", "1e3", "3.9", "0x10", "", " ", "9" * 5000, None, [], {}, b"5"],
)
def test_st_001_ac_4_normalize_priority_refuses_everything_else_with_validation_error(bad):
    with pytest.raises(ValidationError):
        normalize_priority(bad)


@pytest.mark.parametrize("good,want", [(40, 40.0), (85.5, 85.5), ("85.5", 85.5), ("99.9", 99.9), ("040", 40.0), (50, 50.0)])
def test_st_001_ac_4_normalize_threshold_accepts_plain_numbers(good, want):
    assert normalize_threshold(good) == want


@pytest.mark.parametrize(
    "bad",
    [True, False, float("inf"), float("-inf"), float("nan"), 1e999, pytest.param(10**5000, id="huge-int"), pytest.param(-(10**5000), id="huge-negative-int"), 100, 39.9,
     "inf", "nan", "1e999", "1e2", "8_5", "+85", "-85", " 85", "85 ", "85\n", "8 5", "٨٥", "８５", "85.", ".5", "85.5.5",
     "9" * 5000, "", None, [], {}, b"85"],
)
def test_st_001_ac_4_normalize_threshold_refuses_everything_else_with_validation_error(bad):
    with pytest.raises(ValidationError):
        normalize_threshold(bad)
