"""Accounts in use by `kswap run` (FIX-S1/C4, C3, C5, C6): leaving a running account is refused as well,
a refused switch writes nothing, strategies skip busy accounts, and an exhausted account ignores the cooldown."""

from __future__ import annotations

import pytest
from helpers_auto import Clock, fingerprint_of, live_fingerprint, make_context, reading, seed, set_live_usage
from helpers_switch import make_world, rows_for

from kiro_swap import runs, switcher
from kiro_swap.autoswitch import Options, run_tick
from kiro_swap.exceptions import AccountBusy


@pytest.fixture
def world(tmp_path, monkeypatch):
    return make_world(tmp_path, monkeypatch)


def account(world, number):
    return world.store.load().accounts[number]


def switch(world, **kwargs):
    return switcher.switch_to(world.store, cli=world.cli, env=world.env, **kwargs)


# ---- leaving the account that a run is using (live mode) ----


def test_switching_away_from_the_live_account_of_a_run_is_refused(world):
    with runs.RunLock(account(world, 1)):
        with pytest.raises(AccountBusy, match="account 1"):
            switch(world, target="2")

    assert live_fingerprint(world) == fingerprint_of("a")


def test_forcing_a_switch_away_from_a_running_live_account_is_refused(world):
    with runs.RunLock(account(world, 1)):
        with pytest.raises(AccountBusy, match="account 1"):
            switch(world, target="2", force=True)

    assert live_fingerprint(world) == fingerprint_of("a") and world.store.list_unclaimed() == []


def test_a_strategy_switch_away_from_a_running_live_account_is_refused(world):
    with runs.RunLock(account(world, 1)):
        with pytest.raises(AccountBusy):
            switch(world, strategy="best")

    assert live_fingerprint(world) == fingerprint_of("a")


def test_switching_to_the_account_that_is_live_and_running_is_still_a_no_op(world):
    with runs.RunLock(account(world, 1)):
        result = switch(world, target="1")

    assert (result.switched, result.reason) == (False, "already-active")


# ---- a refused switch writes nothing (C3) ----


def test_a_switch_to_a_busy_account_leaves_no_unclaimed_login(world):
    with runs.RunLock(account(world, 2)):
        for _ in range(2):
            with pytest.raises(AccountBusy):
                switch(world, target="2", force=True)

    assert world.store.list_unclaimed() == []


def test_a_switch_to_a_busy_account_does_not_write_the_owner_slot(world):
    from kiro_swap import kirodb

    refreshed = rows_for("a", expires_at="2031-06-01T00:00:00.000000000Z")
    kirodb.swap_account_rows(world.db, lambda live: refreshed)
    before = world.store.read_slot(account(world, 1))

    with runs.RunLock(account(world, 2)):
        with pytest.raises(AccountBusy):
            switch(world, target="2")

    assert world.store.read_slot(account(world, 1)) == before


# ---- strategies skip busy accounts (C5) ----


@pytest.mark.parametrize("strategy", ["rotate", "best", "next-available"])
def test_a_strategy_switch_goes_around_an_account_with_a_run(world, strategy):
    with runs.RunLock(account(world, 2)):
        result = switch(world, strategy=strategy)

    assert result.switched and result.to.number == 3


def test_a_strategy_switch_with_every_other_account_busy_has_nowhere_to_go(world):
    with runs.RunLock(account(world, 2)), runs.RunLock(account(world, 3)):
        result = switch(world)

    assert (result.switched, result.reason) == (False, "already-active")
    assert live_fingerprint(world) == fingerprint_of("a")


# ---- auto: the active account is in use (S1/C4), the cooldown (C6) ----


def test_auto_does_not_leave_a_running_active_account(world, tmp_path):
    set_live_usage(world, 9950)
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {2: reading(100), 3: reading(200)})

    with runs.RunLock(account(world, 1)):
        out = run_tick(ctx, Options())
        dry = run_tick(ctx, Options(dry_run=True))

    assert (out.action, out.reason, out.exit_code) == ("blocked", "account-busy", 3)
    assert (dry.action, dry.reason) == ("blocked", "account-busy")
    assert live_fingerprint(world) == fingerprint_of("a")


def test_auto_below_the_limit_ignores_a_run_on_the_active_account(world, tmp_path):
    set_live_usage(world, 1000)

    with runs.RunLock(account(world, 1)):
        out = run_tick(make_context(world, tmp_path), Options())

    assert (out.action, out.reason) == ("none", "below-threshold")


def test_an_exhausted_active_account_does_not_wait_for_the_cooldown(world, tmp_path):
    set_live_usage(world, 9950)
    clock = Clock()
    ctx = make_context(world, tmp_path, clock=clock)
    seed(world, ctx.cache, {2: reading(100), 3: reading(5000)})
    assert run_tick(ctx, Options(cooldown=300)).action == "switched"
    set_live_usage(world, 10000)  # account 2 is now out of credit
    clock.advance(120)

    out = run_tick(ctx, Options(cooldown=300))

    assert (out.action, out.reason) == ("switched", "exhausted") and out.to.number == 3


def test_an_account_over_its_limit_but_not_exhausted_still_waits_for_the_cooldown(world, tmp_path):
    set_live_usage(world, 9950)
    clock = Clock()
    ctx = make_context(world, tmp_path, clock=clock)
    seed(world, ctx.cache, {2: reading(100), 3: reading(200)})
    run_tick(ctx, Options(cooldown=300))
    set_live_usage(world, 9950)
    clock.advance(120)

    assert run_tick(ctx, Options(cooldown=300)).reason == "cooldown"
