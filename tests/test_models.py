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
