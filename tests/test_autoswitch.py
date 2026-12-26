"""autoswitch: one tick of `kswap auto` (FR-13, UC-14). Fake kiro-cli, temporary KSWAP_HOME and database."""

from __future__ import annotations

import os
import signal
import threading
import time
from dataclasses import replace

import pytest
from helpers_auto import (
    Clock, fingerprint_of, live_fingerprint, make_context, reading, seed, set_live_usage, state, with_threshold,
)
from helpers_switch import make_world

from kiro_swap import autoswitch, switcher
from kiro_swap.autoswitch import Options, run_loop, run_tick
from kiro_swap.exceptions import ValidationError


@pytest.fixture
def world(tmp_path, monkeypatch):
    return make_world(tmp_path, monkeypatch)


def tick(world, tmp_path, opts: Options | None = None, **context):
    return run_tick(make_context(world, tmp_path, **context), opts or Options())


# ---- when to leave ----


def test_below_the_limit_nothing_happens(world, tmp_path):
    set_live_usage(world, 9000)  # 90% used, limit 99

    out = tick(world, tmp_path)

    assert (out.action, out.reason, out.exit_code) == ("none", "below-threshold", 2)
    assert (out.used_percent, out.threshold) == (90.0, 99.0)
    assert live_fingerprint(world) == fingerprint_of("a")
    assert not (tmp_path / "auto-state.json").exists()


def test_at_the_limit_it_switches_to_the_account_with_most_credit(world, tmp_path):
    set_live_usage(world, 9900)  # exactly 99%
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {2: reading(5000), 3: reading(1000)})

    out = run_tick(ctx, Options())

    assert (out.action, out.reason, out.exit_code, out.to.number, out.from_.number) == ("switched", "over-threshold", 0, 3, 1)
    assert live_fingerprint(world) == fingerprint_of("c")
    assert state(tmp_path / "auto-state.json")["to"] == 3


def test_an_exhausted_account_is_left_even_with_a_high_limit(world, tmp_path):
    set_live_usage(world, 10000)
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {2: reading(5000)})

    out = run_tick(ctx, Options(threshold=99.9))

    assert (out.action, out.reason, out.to.number) == ("switched", "exhausted", 2)


def test_old_readings_of_the_other_accounts_are_still_used(world, tmp_path):
    set_live_usage(world, 9950)
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {2: reading(9000, age_days=40), 3: reading(2000, age_days=40)})

    assert run_tick(ctx, Options()).to.number == 3


def test_it_reads_the_active_credit_again_even_when_the_cache_is_fresh(world, tmp_path):
    set_live_usage(world, 9950)
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {1: replace(reading(100), fetched_at=ctx.clock().isoformat()), 2: reading(10)})

    out = run_tick(ctx, Options())

    assert out.used_percent == 99.5 and out.action == "switched"  # the cached 1% was ignored


# ---- precedence: flag > account > config ----


def test_the_config_default_applies_without_an_account_limit_or_flag(world, tmp_path):
    set_live_usage(world, 8000)
    assert tick(world, tmp_path, default_threshold=90.0).action == "none"
    assert tick(world, tmp_path, default_threshold=80.0).action == "switched"


def test_the_account_limit_beats_the_config(world, tmp_path):
    set_live_usage(world, 8000)
    with_threshold(world, 1, 75.0)

    out = tick(world, tmp_path, default_threshold=99.0)

    assert (out.action, out.threshold) == ("switched", 75.0)


def test_the_flag_beats_the_account_limit_and_the_config(world, tmp_path):
    set_live_usage(world, 8000)
    with_threshold(world, 1, 75.0)

    assert tick(world, tmp_path, Options(threshold=85.0), default_threshold=50.0).action == "none"
    assert tick(world, tmp_path, Options(threshold=70.0), default_threshold=99.0).action == "switched"


def test_resolve_threshold_order():
    account = replace(_acct(), threshold=60.0)
    assert autoswitch.resolve_threshold(account, 70.0, 99.0) == 70.0
    assert autoswitch.resolve_threshold(account, None, 99.0) == 60.0
    assert autoswitch.resolve_threshold(replace(account, threshold=None), None, 99.0) == 99.0


def _acct():
    from helpers_switch import account_for

    return account_for(1, "a", "00000001")


# ---- candidates ----


def test_a_candidate_over_its_own_limit_does_not_qualify(world, tmp_path):
    set_live_usage(world, 9950)
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {2: reading(9000), 3: reading(9500)})
    with_threshold(world, 2, 85.0)  # 90% used, over its own 85
    with_threshold(world, 3, 97.0)  # 95%, under its own 97

    out = run_tick(ctx, Options())

    assert out.to.number == 3


def test_the_flag_limit_applies_to_the_candidates_too(world, tmp_path):
    set_live_usage(world, 9000)
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {2: reading(8500), 3: reading(8100)})

    out = run_tick(ctx, Options(threshold=80.0))

    assert (out.action, out.reason) == ("blocked", "no-valid-target")


def test_an_account_whose_reset_date_has_passed_qualifies_again(world, tmp_path):
    set_live_usage(world, 9950)
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {2: reading(10000, resets="2026-12-15", age_days=20), 3: reading(10000, resets="2027-01-01")})

    assert run_tick(ctx, Options()).to.number == 2


def test_nobody_to_go_to_is_blocked_with_exit_three(world, tmp_path):
    set_live_usage(world, 9950)
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {2: reading(10000), 3: reading(10000)})

    out = run_tick(ctx, Options())

    assert (out.action, out.reason, out.exit_code) == ("blocked", "no-valid-target", 3)
    assert live_fingerprint(world) == fingerprint_of("a")


def test_disabled_accounts_are_never_chosen(world, tmp_path):
    from kiro_swap import accounts

    set_live_usage(world, 9950)
    accounts.set_disabled(world.store, "2", True)
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {2: reading(0), 3: reading(5000)})

    assert run_tick(ctx, Options()).to.number == 3


def test_next_available_takes_the_next_account_not_the_best_one(world, tmp_path):
    set_live_usage(world, 9950)
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {2: reading(5000), 3: reading(100)})

    out = run_tick(ctx, Options(strategy="next-available"))

    assert (out.to.number, out.strategy) == (2, "next-available")


# ---- dry run and cooldown ----


def test_dry_run_says_what_it_would_do_and_changes_nothing(world, tmp_path):
    set_live_usage(world, 9950)
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {2: reading(100)})

    out = run_tick(ctx, Options(dry_run=True))

    assert (out.action, out.exit_code, out.to.number, out.dry_run) == ("would-switch", 0, 2, True)
    assert "dry run" in out.message
    assert live_fingerprint(world) == fingerprint_of("a") and not (tmp_path / "auto-state.json").exists()


def test_after_a_switch_the_cooldown_blocks_the_next_one(world, tmp_path):
    set_live_usage(world, 9950)
    clock = Clock()
    ctx = make_context(world, tmp_path, clock=clock)
    seed(world, ctx.cache, {2: reading(100), 3: reading(200)})
    assert run_tick(ctx, Options(cooldown=300)).action == "switched"
    clock.advance(100)

    again = run_tick(ctx, Options(cooldown=300))

    assert (again.action, again.reason, again.exit_code) == ("blocked", "cooldown", 3)
    assert "200s to go" in again.message


def test_the_cooldown_ends_and_zero_disables_it(world, tmp_path):
    set_live_usage(world, 9950)
    clock = Clock()
    ctx = make_context(world, tmp_path, clock=clock)
    seed(world, ctx.cache, {2: reading(100), 3: reading(200)})
    run_tick(ctx, Options(cooldown=300))
    set_live_usage(world, 9950)  # account 2 (live now) answers 99.5% too
    clock.advance(10)
    assert run_tick(ctx, Options(cooldown=0)).reason != "cooldown"
    clock.advance(400)
    assert run_tick(ctx, Options(cooldown=300)).reason != "cooldown"


def test_a_cooldown_record_from_the_future_or_unreadable_is_ignored(world, tmp_path):
    set_live_usage(world, 9950)
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {2: reading(100)})
    (tmp_path / "auto-state.json").write_text('{"lastSwitchAt": "2030-01-01T00:00:00+00:00"}')
    assert run_tick(ctx, Options()).action == "switched"
    (tmp_path / "auto-state.json").write_text("not json")
    set_live_usage(world, 9950)
    assert run_tick(ctx, Options()).reason != "cooldown"
    (tmp_path / "auto-state.json").write_text("[1]")
    assert autoswitch._last_switch(ctx) is None


def test_a_cooldown_record_that_cannot_be_written_does_not_undo_the_switch(world, tmp_path):
    set_live_usage(world, 9950)
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a directory")
    ctx = replace(make_context(world, tmp_path), state_path=blocker / "state.json")
    seed(world, ctx.cache, {2: reading(100)})

    assert run_tick(ctx, Options()).action == "switched"


# ---- errors ----


def test_a_failing_usage_read_is_an_error_and_changes_nothing(world, tmp_path):
    set_live_usage(world, None, rc=1)

    out = tick(world, tmp_path)

    assert (out.action, out.reason, out.exit_code) == ("error", "usage-unavailable", 1)
    assert live_fingerprint(world) == fingerprint_of("a")


def test_no_live_login_is_an_error(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=None)

    out = tick(w, tmp_path)

    assert (out.action, out.reason, out.exit_code) == ("error", "no-live-login", 1)


def test_an_unmanaged_live_login_is_an_error(tmp_path, monkeypatch):
    from helpers_db import sample_rows

    w = make_world(tmp_path, monkeypatch, live=sample_rows("stranger"))

    out = tick(w, tmp_path)

    assert (out.action, out.reason, out.exit_code) == ("error", "unmanaged-account", 1)


def test_no_accounts_is_an_error(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=(), live=None, whoami_tag=None)

    out = tick(w, tmp_path)

    assert (out.action, out.reason) == ("error", "no-accounts")


def test_a_kswap_error_during_the_switch_is_an_error_outcome_not_an_exception(world, tmp_path, monkeypatch):
    set_live_usage(world, 9950)
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {2: reading(100)})

    def boom(*a, **k):
        raise OSError("disk on fire")

    monkeypatch.setattr(switcher, "switch_to", boom)

    out = run_tick(ctx, Options())

    assert (out.action, out.reason, out.exit_code) == ("error", "failed", 1) and "disk on fire" in out.message


@pytest.mark.parametrize("reason, action", [("already-active", "none"), ("unmanaged-account", "blocked")])
def test_a_switch_that_did_not_happen_is_reported_by_its_reason(world, tmp_path, monkeypatch, reason, action):
    set_live_usage(world, 9950)
    ctx = make_context(world, tmp_path)
    seed(world, ctx.cache, {2: reading(100)})
    monkeypatch.setattr(switcher, "switch_to", lambda *a, **k: switcher.SwitchResult(False, None, None, "direct", reason, "m", ("w",)))

    out = run_tick(ctx, Options())

    assert (out.action, out.reason, out.warnings) == (action, reason, ("w",))
    assert not (tmp_path / "auto-state.json").exists()


# ---- options ----


def make(**overrides):
    base = dict(threshold=None, cooldown=None, interval=None, strategy_name=None, dry_run=False, default_strategy="rotate")
    return autoswitch.options_from(**{**base, **overrides})


def test_options_defaults_and_the_strategy_setting():
    opts = make()
    assert (opts.threshold, opts.cooldown, opts.interval, opts.strategy, opts.dry_run) == (None, 300.0, 60.0, "best", False)
    assert make(default_strategy="next-available").strategy == "next-available"
    assert make(default_strategy="next-available", strategy_name="best").strategy == "best"


def test_options_parse_the_flag_text():
    opts = make(threshold="85.5", cooldown="0", interval="2.5", dry_run=True)
    assert (opts.threshold, opts.cooldown, opts.interval, opts.dry_run) == (85.5, 0.0, 2.5, True)


@pytest.mark.parametrize("override", [
    {"threshold": "20"}, {"threshold": "100"}, {"threshold": "x"}, {"cooldown": "-1"}, {"cooldown": "nan"},
    {"cooldown": "soon"}, {"interval": "0"}, {"interval": "0.5"}, {"interval": "1e99"},
])
def test_options_refuse_bad_values(override):
    with pytest.raises(ValidationError):
        make(**override)


# ---- the loop ----


def test_the_loop_ticks_until_stopped_and_says_it_stopped(world, tmp_path):
    set_live_usage(world, 100)
    ctx = make_context(world, tmp_path)
    stop = threading.Event()
    seen = []

    def emit(outcome):
        seen.append(outcome.action)
        if len(seen) == 3:
            stop.set()

    assert run_loop(ctx, Options(interval=1.0), emit, stop=stop) == 0
    assert seen == ["none", "none", "none", "stopped"]


def test_the_loop_survives_a_failing_tick(world, tmp_path):
    ctx = make_context(world, tmp_path)
    set_live_usage(world, None, rc=1)
    stop = threading.Event()
    seen = []

    def emit(outcome):
        seen.append(outcome.action)
        if len(seen) == 1:
            set_live_usage(world, 100)  # kiro-cli answers again
        if len(seen) == 2:
            stop.set()

    run_loop(ctx, Options(interval=1.0), emit, stop=stop)

    assert seen == ["error", "none", "stopped"]


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_the_loop_stops_cleanly_on_a_signal_and_restores_the_handlers(world, tmp_path, sig):
    set_live_usage(world, 100)
    ctx = make_context(world, tmp_path)
    before = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
    seen = []

    def emit(outcome):
        seen.append(outcome.action)
        if len(seen) == 1:  # the signal comes while the loop sleeps its 30 s interval
            threading.Timer(0.2, os.kill, (os.getpid(), sig)).start()

    started = time.monotonic()
    assert run_loop(ctx, Options(interval=30.0), emit) == 0
    assert time.monotonic() - started < 10  # the wait was cut short
    assert seen == ["none", "stopped"]
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before


def test_the_loop_in_a_worker_thread_leaves_the_signals_alone(world, tmp_path):
    set_live_usage(world, 100)
    ctx = make_context(world, tmp_path)
    stop = threading.Event()
    before = signal.getsignal(signal.SIGTERM)
    seen = []
    worker = threading.Thread(target=run_loop, args=(ctx, Options(interval=1.0), lambda o: (seen.append(o.action), stop.set())),
                              kwargs={"stop": stop})
    worker.start()
    worker.join(10)

    assert not worker.is_alive() and seen == ["none", "stopped"] and signal.getsignal(signal.SIGTERM) == before


def test_the_backup_settings_reach_the_switch_of_auto(world, tmp_path):
    import sqlite3

    set_live_usage(world, 9900)
    ctx = replace(make_context(world, tmp_path), backups_mode="accounts")
    seed(world, ctx.cache, {2: reading(5000), 3: reading(1000)})

    assert run_tick(ctx, Options()).action == "switched"

    (backup,) = (world.root / "backups").iterdir()
    conn = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
    try:
        assert {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")} == {"auth_kv", "state"}
    finally:
        conn.close()


def test_a_message_that_starts_with_the_account_keeps_the_case_of_its_e_mail(world, tmp_path, monkeypatch):
    """The first letter is made a capital; the rest of "account 1 (User@Example.com)" is not lowercased."""
    monkeypatch.setattr(autoswitch, "_label", lambda account: f"account {account.number} (User@Example.com)")
    set_live_usage(world, 9000)

    out = tick(world, tmp_path)

    assert out.message.startswith("Account 1 (User@Example.com): 90% used")
