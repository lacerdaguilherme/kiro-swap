"""strategy: rotate, best, next-available. Pure functions over accounts and readings."""

from __future__ import annotations

from dataclasses import replace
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


def test_st_003_ac_4_best_a_stale_reading_that_was_not_exhausted_still_counts():
    usages = {1: reading(50), 2: reading(0, age=TTL + 1), 3: reading(40)}  # remaining 50, 100 (old), 60
    assert pick(run_best([acct(1), acct(2), acct(3)], 1, usages)) == 2


def test_st_003_ac_4_best_a_very_old_reading_counts_with_its_known_remaining():
    usages = {1: reading(50), 2: reading(70, age=30 * 86400)}
    assert pick(run_best([acct(1), acct(2)], 1, usages)) == 1  # 50 left beats the old 30


def test_st_003_ac_4_best_account_without_a_reading_is_the_last_resort():
    c = run_best([acct(1), acct(2)], 1, {1: reading(50)})
    assert (pick(c), c.reason) == (1, "already-active")  # a known remaining wins over an unknown one
    c = run_best([acct(1), acct(2)], 1, {1: reading(100)})
    assert (pick(c), c.reason) == (2, "switched")  # the only way out of an exhausted account


def test_st_003_ac_4_best_unknown_semantics_gives_no_remaining_so_all_are_last_resort():
    usages = {1: reading(50, semantics=SEMANTICS_UNKNOWN), 2: reading(10, semantics=SEMANTICS_UNKNOWN)}
    c = run_best([acct(1), acct(2)], 1, usages)
    assert (pick(c), c.reason) == (2, "switched")


def test_st_003_ac_4_best_last_resort_goes_by_priority_then_by_rotation_order():
    accounts = [acct(1), acct(2), acct(3, priority=4), acct(4)]
    assert pick(run_best(accounts, 1, {1: reading(100)})) == 3
    assert pick(run_best([acct(1), acct(2), acct(3)], 2, {2: reading(100)})) == 3


def test_bug_best_stays_exhausted_while_resets_on_is_in_the_future_whatever_the_age():
    old = reading(100, age=40 * 86400)
    usages = {1: reading(50), 2: replace(old, resets_on="2027-01-01"), 3: reading(95)}
    assert pick(run_best([acct(1), acct(2), acct(3)], 1, usages)) == 1  # 2 is out; 1 has 50, 3 has 5


def test_bug_best_an_exhausted_account_is_back_once_resets_on_has_passed():
    gone = replace(reading(100, age=20 * 86400), resets_on="2026-12-15")
    c = run_best([acct(1), acct(2)], 1, {1: reading(90), 2: gone})
    assert (pick(c), c.reason) == (2, "switched")  # 2 counts with the plan's whole limit (100)


def test_bug_best_resets_on_today_counts_as_passed_but_not_for_a_reading_made_that_day():
    today = replace(reading(100, age=3 * 86400), resets_on="2026-12-21")
    assert pick(run_best([acct(1), acct(2)], 1, {1: reading(90), 2: today})) == 2
    same_day = replace(reading(100, age=60), resets_on="2026-12-21")
    assert pick(run_best([acct(1), acct(2)], 1, {1: reading(90), 2: same_day})) == 1


def test_bug_best_exhausted_without_a_reset_date_is_trusted_only_while_fresh():
    assert run_best([acct(1), acct(2)], 1, {1: reading(100), 2: reading(100)}).reason == "candidates-exhausted"
    stale = {1: reading(100), 2: reading(100, age=TTL + 1)}
    assert pick(run_best([acct(1), acct(2)], 1, stale)) == 2


def test_bug_best_an_unreadable_reset_date_does_not_revive_an_exhausted_account():
    bad = replace(reading(100), resets_on="soon")
    assert run_best([acct(1), acct(2)], 1, {1: reading(100), 2: bad}).reason == "candidates-exhausted"


def test_best_exclude_removes_candidates_even_the_best_one():
    usages = {1: reading(50), 2: reading(10), 3: reading(40)}
    c = best([acct(1), acct(2), acct(3)], 1, usages, has_credential=ALL, now=NOW, ttl_seconds=TTL, exclude={1, 2})
    assert pick(c) == 3
    c = best([acct(1), acct(2)], 1, usages, has_credential=ALL, now=NOW, ttl_seconds=TTL, exclude={1, 2})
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


def test_st_003_ac_4_best_nothing_read_at_all_falls_back_to_the_next_account():
    c = run_best([acct(1), acct(2)], 1, {})
    assert (pick(c), c.reason) == (2, "switched")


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


def test_bug_next_available_keeps_an_exhausted_account_out_until_resets_on_passes():
    out = replace(reading(100, age=9 * 86400), resets_on="2027-01-01")
    assert pick(run_next([acct(1), acct(2), acct(3)], 1, {1: reading(10), 2: out, 3: reading(10)})) == 3
    back = replace(out, resets_on="2026-12-20")
    assert pick(run_next([acct(1), acct(2), acct(3)], 1, {1: reading(10), 2: back, 3: reading(10)})) == 2


def test_bug_next_available_a_stale_reading_with_credit_is_still_a_candidate_before_unread_ones():
    usages = {1: reading(10), 3: reading(10, age=5 * 86400)}  # 2 was never read
    assert pick(run_next([acct(1), acct(2), acct(3)], 1, usages)) == 3
    assert pick(run_next([acct(1), acct(2), acct(3)], 1, {1: reading(10)})) == 2


def test_next_available_exclude_skips_the_listed_accounts():
    c = next_available([acct(1), acct(2), acct(3)], 1, {}, has_credential=ALL, now=NOW, ttl_seconds=TTL, exclude={1, 2})
    assert pick(c) == 3
    c = next_available([acct(1), acct(2)], 1, {}, has_credential=ALL, now=NOW, ttl_seconds=TTL, exclude={1, 2})
    assert c.reason == "no-valid-target"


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
