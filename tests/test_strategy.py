"""strategy: rotate, best, next-available. Pure functions over accounts and readings."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from kiro_swap.models import SEMANTICS_UNKNOWN, SEMANTICS_USED, Account, Usage
from kiro_swap.strategy import Choice, best, next_available, rotate

NOW = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
TTL = 300.0


def acct(number: int, *, disabled: bool = False, priority: int = 0) -> Account:
    return Account(number=number, id=f"id{number}", email=f"u{number}@example.com", start_url=None,
                   region=None, profile_arn=None, fingerprint=f"fp{number}", token_type="odic",
                   kiro_cli_version=None, added="2026-12-01T00:00:00", disabled=disabled, priority=priority)


def reading(used: float, limit: float = 100.0, *, age: float = 10.0, semantics: str = SEMANTICS_USED) -> Usage:
    return Usage(status="ok", used=used, limit=limit, semantics=semantics,
                 fetched_at=(NOW - timedelta(seconds=age)).isoformat())


def has(*numbers: int):
    return lambda a: a.number in numbers


ALL = has(1, 2, 3, 4, 5)


def pick(choice: Choice) -> int | None:
    return None if choice.account is None else choice.account.number


# ---- rotate (ST-003/AC-4) ----


def test_st_003_ac_4_rotate_goes_to_the_next_number():
    c = rotate([acct(1), acct(2), acct(3)], 1, has_credential=ALL)
    assert (pick(c), c.reason) == (2, "switched")


def test_st_003_ac_4_rotate_wraps_around_circularly():
    assert pick(rotate([acct(1), acct(2), acct(3)], 3, has_credential=ALL)) == 1


def test_st_003_ac_4_rotate_orders_by_number_not_by_list_position():
    assert pick(rotate([acct(3), acct(1), acct(2)], 1, has_credential=ALL)) == 2


def test_st_003_ac_4_rotate_skips_disabled_accounts():
    assert pick(rotate([acct(1), acct(2, disabled=True), acct(3)], 1, has_credential=ALL)) == 3


def test_st_003_ac_4_rotate_skips_slots_without_credential():
    assert pick(rotate([acct(1), acct(2), acct(3)], 1, has_credential=has(1, 3))) == 3


def test_st_003_ac_4_rotate_without_an_active_account_starts_at_the_lowest_eligible():
    c = rotate([acct(2), acct(1), acct(3)], None, has_credential=ALL)
    assert (pick(c), c.reason) == (1, "switched")


def test_st_003_ac_4_rotate_with_an_active_number_missing_from_the_roster_still_moves_on():
    assert pick(rotate([acct(1), acct(3)], 2, has_credential=ALL)) == 3


def test_st_003_ac_4_rotate_one_account_is_only_one_account():
    for accounts in ([], [acct(1)]):
        c = rotate(accounts, 1, has_credential=ALL)
        assert (c.account, c.reason) == (None, "only-one-account")


def test_st_003_ac_4_rotate_all_other_slots_ineligible_leaves_the_active_one():
    c = rotate([acct(1), acct(2, disabled=True), acct(3)], 1, has_credential=has(1, 2))
    assert (pick(c), c.reason) == (1, "already-active")


def test_st_003_ac_4_rotate_only_the_active_one_is_eligible_is_already_active():
    c = rotate([acct(1), acct(2, disabled=True)], 1, has_credential=ALL)
    assert (pick(c), c.reason) == (1, "already-active")


def test_st_003_ac_4_rotate_nobody_eligible_at_all_is_no_valid_target():
    c = rotate([acct(1, disabled=True), acct(2, disabled=True)], 1, has_credential=ALL)
    assert (c.account, c.reason) == (None, "no-valid-target")
    c = rotate([acct(1), acct(2)], 1, has_credential=has())
    assert (c.account, c.reason) == (None, "no-valid-target")


# ---- best (ST-003/AC-4) ----


def run_best(accounts, active, usages, has_credential=ALL, ttl=TTL):
    return best(accounts, active, usages, has_credential=has_credential, now=NOW, ttl_seconds=ttl)


def test_st_003_ac_4_best_prefers_higher_remaining():
    usages = {1: reading(50), 2: reading(10), 3: reading(80)}  # remaining 50, 90, 20
    c = run_best([acct(1), acct(2), acct(3)], 1, usages)
    assert (pick(c), c.reason) == (2, "switched")


def test_st_003_ac_4_best_ties_go_to_the_higher_priority():
    usages = {1: reading(50), 2: reading(20), 3: reading(20)}
    c = run_best([acct(1), acct(2, priority=1), acct(3, priority=5)], 1, usages)
    assert pick(c) == 3


def test_st_003_ac_4_best_remaining_beats_priority():
    usages = {1: reading(50), 2: reading(20), 3: reading(40)}
    assert pick(run_best([acct(1), acct(2, priority=0), acct(3, priority=9)], 1, usages)) == 2


def test_st_003_ac_4_best_priority_ties_go_to_the_lowest_number():
    usages = {1: reading(90), 2: reading(20), 3: reading(20)}
    assert pick(run_best([acct(3, priority=2), acct(2, priority=2), acct(1)], 1, usages)) == 2


def test_st_003_ac_4_best_active_already_the_best_is_a_no_op():
    usages = {1: reading(10), 2: reading(50)}
    c = run_best([acct(1), acct(2)], 1, usages)
    assert (pick(c), c.reason) == (1, "already-active")


def test_st_003_ac_4_best_ignores_readings_older_than_the_ttl():
    usages = {1: reading(50), 2: reading(0, age=TTL + 1), 3: reading(40)}
    assert pick(run_best([acct(1), acct(2), acct(3)], 1, usages)) == 3


def test_st_003_ac_4_best_accepts_a_reading_exactly_at_the_ttl():
    usages = {1: reading(50), 2: reading(0, age=TTL)}
    assert pick(run_best([acct(1), acct(2)], 1, usages)) == 2


def test_st_003_ac_4_best_account_without_a_reading_is_not_eligible():
    c = run_best([acct(1), acct(2)], 1, {1: reading(50)})
    assert (pick(c), c.reason) == (1, "already-active")


def test_st_003_ac_4_best_unknown_semantics_gives_no_remaining_so_nobody_is_eligible():
    usages = {1: reading(50, semantics=SEMANTICS_UNKNOWN), 2: reading(10, semantics=SEMANTICS_UNKNOWN)}
    c = run_best([acct(1), acct(2)], 1, usages)
    assert (c.account, c.reason) == (None, "no-valid-target")


def test_st_003_ac_4_best_skips_disabled_and_slots_without_credential():
    usages = {1: reading(50), 2: reading(0), 3: reading(10), 4: reading(20)}
    accounts = [acct(1), acct(2, disabled=True), acct(3), acct(4)]
    assert pick(run_best(accounts, 1, usages, has_credential=has(1, 2, 4))) == 4


def test_st_003_ac_4_best_all_exhausted_is_candidates_exhausted():
    usages = {1: reading(100), 2: reading(100)}
    c = run_best([acct(1), acct(2)], 1, usages)
    assert (c.account, c.reason) == (None, "candidates-exhausted")


def test_st_003_ac_4_best_never_picks_an_exhausted_account_over_a_good_one():
    usages = {1: reading(100), 2: reading(100), 3: reading(95)}
    assert pick(run_best([acct(1), acct(2), acct(3)], 1, usages)) == 3


def test_st_003_ac_4_best_nothing_readable_is_no_valid_target():
    c = run_best([acct(1), acct(2)], 1, {})
    assert (c.account, c.reason) == (None, "no-valid-target")


def test_st_003_ac_4_best_one_account_is_only_one_account():
    c = run_best([acct(1)], 1, {1: reading(10)})
    assert (c.account, c.reason) == (None, "only-one-account")


def test_st_003_ac_4_best_works_without_an_active_account():
    assert pick(run_best([acct(1), acct(2)], None, {1: reading(50), 2: reading(10)})) == 2


# ---- next_available (ST-003/AC-4) ----


def run_next(accounts, active, usages, has_credential=ALL):
    return next_available(accounts, active, usages, has_credential=has_credential, now=NOW, ttl_seconds=TTL)


def test_st_003_ac_4_next_available_skips_exhausted_accounts():
    usages = {1: reading(10), 2: reading(100), 3: reading(10)}
    c = run_next([acct(1), acct(2), acct(3)], 1, usages)
    assert (pick(c), c.reason) == (3, "switched")


def test_st_003_ac_4_next_available_keeps_rotation_order_not_the_best_one():
    usages = {1: reading(10), 2: reading(90), 3: reading(0)}
    assert pick(run_next([acct(1), acct(2), acct(3)], 1, usages)) == 2


def test_st_003_ac_4_next_available_does_not_skip_accounts_with_unknown_state():
    usages = {1: reading(10), 2: reading(100, semantics=SEMANTICS_UNKNOWN)}
    assert pick(run_next([acct(1), acct(2)], 1, usages)) == 2
    assert pick(run_next([acct(1), acct(2)], 1, {1: reading(10)})) == 2


def test_st_003_ac_4_next_available_ignores_a_stale_exhausted_reading():
    usages = {1: reading(10), 2: reading(100, age=TTL + 1)}
    assert pick(run_next([acct(1), acct(2)], 1, usages)) == 2


def test_st_003_ac_4_next_available_still_skips_disabled_and_no_credential():
    usages = {1: reading(10)}
    accounts = [acct(1), acct(2, disabled=True), acct(3), acct(4)]
    assert pick(run_next(accounts, 1, usages, has_credential=has(1, 2, 4))) == 4


def test_st_003_ac_4_next_available_all_others_exhausted_is_already_active():
    usages = {1: reading(10), 2: reading(100), 3: reading(100)}
    c = run_next([acct(1), acct(2), acct(3)], 1, usages)
    assert (pick(c), c.reason) == (1, "already-active")


def test_st_003_ac_4_next_available_everything_exhausted_is_candidates_exhausted():
    usages = {1: reading(100), 2: reading(100)}
    c = run_next([acct(1), acct(2)], 1, usages)
    assert (c.account, c.reason) == (None, "candidates-exhausted")


def test_st_003_ac_4_next_available_one_account_and_nobody_eligible():
    assert run_next([acct(1)], 1, {}).reason == "only-one-account"
    c = run_next([acct(1, disabled=True), acct(2, disabled=True)], 1, {})
    assert (c.account, c.reason) == (None, "no-valid-target")
