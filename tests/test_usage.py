"""usage: parse the /usage text, cache readings by fingerprint, keep used/remaining apart."""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta, timezone

import pytest

from kiro_swap import usage
from kiro_swap.models import (
    SEMANTICS_UNKNOWN,
    SEMANTICS_USED,
    USAGE_STALE,
    USAGE_UNAVAILABLE,
    USAGE_UNKNOWN,
    Usage,
)
from kiro_swap.usage import UsageCache, age_seconds, is_fresh, parse_usage_text, with_freshness

NOW = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
NOW_ISO = "2026-12-21T12:00:00+00:00"

# the only /usage output observed so far (kiro-cli 3.13.0, KA 3.2)
KNOWN = (
    "Estimated Usage | resets on 2027-01-01 | KIRO POWER\n"
    "Credits (10000.00 of 10000 covered in plan), 100.0%\n"
    "Overages: Disabled\n"
    "Your plan is managed by your organization's administrator.\n"
)
HTML_403 = (
    "<!DOCTYPE HTML PUBLIC \"-//W3C//DTD HTML 4.01 Transitional//EN\">\n<HTML><HEAD><TITLE>ERROR: The request could not "
    "be satisfied</TITLE></HEAD><BODY><H1>403 ERROR</H1><H2>The request could not be satisfied.</H2>\n"
    "Dynamic registration failed\n</BODY></HTML>\n"
)


def _reading(*, used=10.0, limit=100.0, fetched_at=NOW_ISO, semantics=SEMANTICS_USED) -> Usage:
    return Usage(status="ok", used=used, limit=limit, percent=used, plan="KIRO POWER",
                 fetched_at=fetched_at, semantics=semantics)


# ---- parse (ST-005/AC-2 input, AC-3 semantics, AC-4 failure) ----


def test_st_005_ac_2_parse_known_output_extracts_every_field():
    u = parse_usage_text(KNOWN, now=NOW_ISO)
    assert (u.used, u.limit, u.percent) == (10000.0, 10000.0, 100.0)
    assert u.plan == "KIRO POWER"
    assert u.resets_on == "2027-01-01"
    assert u.overages == "Disabled"
    assert u.fetched_at == NOW_ISO


def test_st_005_ac_2_parse_defaults_fetched_at_to_the_current_time():
    before = datetime.now(timezone.utc).replace(microsecond=0)
    u = parse_usage_text(KNOWN)
    assert before <= datetime.fromisoformat(u.fetched_at) <= datetime.now(timezone.utc)


def test_st_005_ac_2_parse_ignores_the_html_403_block_before_the_text():
    u = parse_usage_text(HTML_403 + KNOWN, now=NOW_ISO)
    assert u.limit == 10000.0 and u.plan == "KIRO POWER"


def test_st_005_ac_2_parse_tolerates_crlf_spacing_ansi_and_integers():
    text = (
        "\x1b[1mEstimated Usage\x1b[0m  |  resets on 2027-02-01  |  KIRO PRO+  \r\n"
        "Credits (  125 of 1000  covered in plan ) ,  12.5%\r\n"
        "Overages:   Enabled\r\n"
    )
    u = parse_usage_text(text, now=NOW_ISO)
    assert (u.used, u.limit, u.percent) == (125.0, 1000.0, 12.5)
    assert u.plan == "KIRO PRO+"
    assert u.resets_on == "2027-02-01"
    assert u.overages == "Enabled"


def test_st_005_ac_2_parse_keeps_credits_when_the_header_is_missing():
    u = parse_usage_text("Credits (5.00 of 50 covered in plan), 10.0%\n", now=NOW_ISO)
    assert (u.used, u.limit) == (5.0, 50.0)
    assert u.plan is None and u.resets_on is None and u.overages is None


def test_st_005_ac_3_parse_reads_the_first_number_as_credits_used():
    u = parse_usage_text(KNOWN, now=NOW_ISO)
    assert u.semantics == SEMANTICS_USED
    assert u.remaining == u.limit - u.used
    spent = parse_usage_text(KNOWN.replace(str(int(u.used)), str(int(u.limit))), now=NOW_ISO)
    assert spent.exhausted is True and spent.remaining == 0.0


def test_st_005_ac_3_remaining_is_derived_only_when_semantics_is_proven():
    proven = Usage(status="ok", used=30.0, limit=100.0, semantics=SEMANTICS_USED)
    assert proven.remaining == 70.0 and proven.exhausted is False
    assert Usage(status="ok", used=100.0, limit=100.0, semantics=SEMANTICS_USED).exhausted is True
    same_numbers_unproven = Usage(status="ok", used=30.0, limit=100.0)
    assert same_numbers_unproven.remaining is None


def test_st_005_ac_4_parse_text_without_the_fields_is_unavailable_not_an_error():
    for text in ("", "Not logged in\n", HTML_403, "Estimated Usage | resets on 2027-01-01 | KIRO POWER\n"):
        u = parse_usage_text(text, now=NOW_ISO)
        assert u.status == USAGE_UNAVAILABLE
        assert u.used is None and u.limit is None
        assert u.fetched_at == NOW_ISO


# ---- freshness (ST-005/AC-2: inactive accounts show the last reading as stale + age) ----


def test_st_005_ac_2_is_fresh_uses_the_ttl_boundary():
    u = _reading(fetched_at=(NOW - timedelta(seconds=300)).isoformat())
    assert is_fresh(u, 300, NOW) is True
    assert is_fresh(u, 299, NOW) is False


def test_st_005_ac_2_is_fresh_false_without_a_usable_timestamp():
    assert is_fresh(_reading(fetched_at=None), 300, NOW) is False
    assert is_fresh(_reading(fetched_at="yesterday"), 300, NOW) is False


def test_st_005_ac_2_is_fresh_false_for_a_future_timestamp():
    assert is_fresh(_reading(fetched_at=(NOW + timedelta(seconds=60)).isoformat()), 300, NOW) is False


def test_st_005_ac_2_naive_timestamps_are_read_as_utc():
    assert is_fresh(_reading(fetched_at="2026-12-21T11:59:00"), 300, NOW) is True


def test_st_005_ac_2_age_seconds_and_with_freshness_mark_old_readings_stale():
    old = _reading(fetched_at=(NOW - timedelta(seconds=900)).isoformat())
    assert age_seconds(old, NOW) == 900.0
    assert age_seconds(_reading(fetched_at=None), NOW) is None
    marked = with_freshness(old, 300, NOW)
    assert marked.status == USAGE_STALE and marked.used == old.used
    assert old.status == "ok"  # the input is frozen and untouched
    assert with_freshness(_reading(), 300, NOW).status == "ok"


# ---- cache (ST-005/AC-2: by fingerprint; AC-3/DD-15: exhausted is not overwritten) ----


def test_st_005_ac_2_cache_round_trips_a_reading_by_fingerprint(tmp_path):
    cache = UsageCache(tmp_path / "cache" / "usage.json")
    reading = parse_usage_text(KNOWN, now=NOW_ISO)
    cache.put("fp-aaaa", reading)
    assert cache.get("fp-aaaa") == reading
    assert cache.get("fp-bbbb") is None


def test_st_005_ac_2_cache_is_keyed_by_fingerprint_never_by_slot(tmp_path):
    path = tmp_path / "usage.json"
    UsageCache(path).put("fp-aaaa", _reading(used=1.0))
    UsageCache(path).put("fp-bbbb", _reading(used=2.0))
    stored = json.loads(path.read_text())
    assert set(stored) == {"fp-aaaa", "fp-bbbb"}
    assert UsageCache(path).get("fp-aaaa").used == 1.0
    assert UsageCache(path).get("fp-bbbb").used == 2.0


def test_st_005_ac_2_cache_files_are_private_and_written_atomically(tmp_path):
    path = tmp_path / "state" / "usage.json"
    UsageCache(path).put("fp", _reading())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert sorted(p.name for p in path.parent.iterdir()) == ["usage.json", "usage.json.lock"]  # no temp file left


def test_st_005_ac_2_cache_put_does_not_follow_a_symlink_at_the_target(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    path = tmp_path / "usage.json"
    path.symlink_to(victim)
    UsageCache(path).put("fp", _reading())
    assert victim.read_text() == "keep"
    assert not path.is_symlink() and UsageCache(path).get("fp") is not None


def test_st_005_ac_4_cache_get_survives_a_missing_or_corrupt_file(tmp_path):
    path = tmp_path / "usage.json"
    assert UsageCache(path).get("fp") is None
    path.write_text("{not json")
    assert UsageCache(path).get("fp") is None
    path.write_text(json.dumps({"fp": {"used": "not-a-number", "bogus": 1}}))
    assert UsageCache(path).get("fp") is None
    path.write_text(json.dumps(["a list"]))
    assert UsageCache(path).get("fp") is None


def test_st_005_ac_4_cache_put_recovers_from_a_corrupt_file(tmp_path):
    path = tmp_path / "usage.json"
    path.write_text("{not json")
    UsageCache(path).put("fp", _reading())
    assert UsageCache(path).get("fp") is not None


def test_st_005_ac_3_exhausted_reading_is_not_overwritten_by_an_older_one(tmp_path):
    cache = UsageCache(tmp_path / "usage.json")
    exhausted = _reading(used=100.0, limit=100.0, fetched_at="2026-12-21T12:00:00+00:00")
    older_ok = _reading(used=1.0, limit=100.0, fetched_at="2026-12-21T11:00:00+00:00")
    cache.put("fp", exhausted)
    cache.put("fp", older_ok)
    assert cache.get("fp") == exhausted


def test_st_005_ac_3_exhausted_reading_is_replaced_by_a_newer_one(tmp_path):
    cache = UsageCache(tmp_path / "usage.json")
    cache.put("fp", _reading(used=100.0, limit=100.0, fetched_at="2026-12-21T11:00:00+00:00"))
    newer = _reading(used=1.0, limit=100.0, fetched_at="2026-12-21T12:00:00+00:00")
    cache.put("fp", newer)
    assert cache.get("fp") == newer


def test_st_005_ac_3_exhausted_reading_is_not_replaced_by_an_undated_one(tmp_path):
    cache = UsageCache(tmp_path / "usage.json")
    exhausted = _reading(used=100.0, limit=100.0)
    cache.put("fp", exhausted)
    cache.put("fp", _reading(used=1.0, fetched_at=None))
    assert cache.get("fp") == exhausted


def test_st_005_ac_3_non_exhausted_reading_is_always_replaced(tmp_path):
    cache = UsageCache(tmp_path / "usage.json")
    cache.put("fp", _reading(used=1.0, fetched_at="2026-12-21T12:00:00+00:00"))
    older = _reading(used=2.0, fetched_at="2026-12-21T11:00:00+00:00")
    cache.put("fp", older)
    assert cache.get("fp") == older


def test_st_005_ac_3_readings_round_trip_unchanged_and_old_unknown_ones_stay_unknown(tmp_path):
    cache = UsageCache(tmp_path / "usage.json")
    reading = parse_usage_text(KNOWN, now=NOW_ISO)
    cache.put("fp", reading)
    assert cache.get("fp").semantics == SEMANTICS_USED
    old = Usage(status="ok", used=5.0, limit=50.0, semantics=SEMANTICS_UNKNOWN, fetched_at=NOW_ISO)
    cache.put("old", old)
    again = cache.get("old")
    assert again.semantics == SEMANTICS_UNKNOWN and again.remaining is None


# ---- review fixes (TK-008 addendum) ----


def _cache_file(tmp_path, entry):
    path = tmp_path / "c" / "usage.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"fp": entry}))
    return UsageCache(path)


def test_st_005_ac_4_a_cache_entry_with_a_non_string_timestamp_reads_as_absent(tmp_path):
    cache = _cache_file(tmp_path, {"status": "unknown", "used": 1, "limit": 2, "fetched_at": 12345})
    assert cache.get("fp") is None


def test_st_005_ac_4_is_fresh_and_age_never_raise_on_a_non_string_timestamp():
    odd = Usage(fetched_at=12345)  # type: ignore[arg-type]
    assert is_fresh(odd, 300, NOW) is False
    assert age_seconds(odd, NOW) is None


def test_st_005_ac_4_a_cache_entry_with_wrongly_typed_fields_reads_as_absent(tmp_path):
    good = {"status": "unknown", "used": 1, "limit": 2, "percent": 50.0, "plan": "P",
            "resets_on": "2027-01-01", "overages": "Disabled", "fetched_at": NOW_ISO, "semantics": "unknown"}
    assert _cache_file(tmp_path, good).get("fp") is not None
    for field, bad in (("status", 7), ("plan", ["x"]), ("resets_on", 5), ("overages", {}), ("semantics", "weird"),
                       ("used", True), ("limit", "2"), ("percent", [])):
        sub = tmp_path / field
        sub.mkdir()
        assert _cache_file(sub, {**good, field: bad}).get("fp") is None, field


def test_st_005_ac_4_cache_put_survives_a_corrupt_previous_entry(tmp_path):
    cache = _cache_file(tmp_path, {"status": "unknown", "used": 1, "limit": 2, "fetched_at": 12345})
    cache.put("fp", parse_usage_text("Credits (1 of 2 covered in plan), 50%", now=NOW_ISO))
    assert cache.get("fp") is not None


def test_st_005_ac_4_cache_created_parents_are_private(tmp_path):
    UsageCache(tmp_path / "a" / "b" / "usage.json").put("fp", _reading())
    assert stat.S_IMODE((tmp_path / "a").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "a" / "b").stat().st_mode) == 0o700


def test_st_005_ac_4_a_loose_existing_cache_dir_is_tightened(tmp_path):
    folder = tmp_path / "cache"
    folder.mkdir()
    folder.chmod(0o755)
    UsageCache(folder / "usage.json").put("fp", _reading())
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


# ---- reset_passed and used_percent (strategy, auto) ----

from datetime import datetime as _dt, timezone as _tz  # noqa: E402

from kiro_swap.usage import reset_passed, used_percent  # noqa: E402

_NOW = _dt(2026, 12, 21, 12, 0, tzinfo=_tz.utc)


def _read(used=50.0, limit=100.0, percent=None, resets_on="2027-01-01", fetched="2026-12-20T10:00:00+00:00", semantics="used"):
    return Usage(status="ok", used=used, limit=limit, percent=percent, resets_on=resets_on, fetched_at=fetched, semantics=semantics)


def test_reset_passed_needs_a_readable_date_that_has_arrived_after_the_reading():
    assert not reset_passed(_read(resets_on=None), _NOW)
    assert not reset_passed(_read(resets_on="next week"), _NOW)
    assert not reset_passed(_read(resets_on="2027-01-01"), _NOW)
    assert reset_passed(_read(resets_on="2026-12-21"), _NOW)
    assert reset_passed(_read(resets_on="2026-12-21", fetched=None), _NOW)
    assert not reset_passed(_read(resets_on="2026-12-21", fetched="2026-12-21T01:00:00+00:00"), _NOW)
    assert not reset_passed(_read(resets_on="2026-12-21", fetched="2026-12-22T01:00:00+00:00"), _NOW)


def test_used_percent_is_the_reading_percent_or_used_over_limit():
    assert used_percent(_read(percent=23.1), _NOW) == 23.1
    assert used_percent(_read(used=25.0, limit=100.0), _NOW) == 25.0
    assert used_percent(_read(used=1.0, limit=0.0), _NOW) == 100.0


def test_used_percent_is_zero_after_the_reset_and_unknown_without_a_proven_reading():
    assert used_percent(_read(percent=100.0, resets_on="2026-12-20", fetched="2026-12-01T00:00:00+00:00"), _NOW) == 0.0
    assert used_percent(_read(semantics="unknown"), _NOW) is None
    assert used_percent(Usage(), _NOW) is None


# --- the cache read-modify-write is serialized -----------------------------------------------------


def test_put_waits_for_the_cache_lock_so_two_writers_keep_both_entries(tmp_path):
    import threading

    from kiro_swap.locking import FileLock

    path = tmp_path / "cache" / "usage.json"
    cache = UsageCache(path)
    cache.put("fp-aaaa", _reading(used=1.0))
    done = threading.Event()
    with FileLock(path.with_name("usage.json.lock")):
        worker = threading.Thread(target=lambda: (cache.put("fp-bbbb", _reading(used=2.0)), done.set()))
        worker.start()
        assert not done.wait(0.3)  # the writer is held back by the lock
    worker.join(5)
    assert done.is_set()
    assert cache.get("fp-aaaa").used == 1.0 and cache.get("fp-bbbb").used == 2.0


def test_put_gives_up_quietly_when_the_lock_stays_held(tmp_path, monkeypatch):
    import kiro_swap.usage as usage_module
    from kiro_swap.locking import FileLock

    path = tmp_path / "cache" / "usage.json"
    monkeypatch.setattr(usage_module, "LOCK_TIMEOUT_SECONDS", 0.1)
    with FileLock(path.with_name("usage.json.lock")):
        UsageCache(path).put("fp", _reading())  # disposable cache: no exception
    assert UsageCache(path).get("fp") is None


@pytest.mark.parametrize("text", [
    "2031-06-01T00:00:00Z", "2031-06-01T00:00:00z", "2031-06-01T00:00:00.000000000Z", "2031-06-01T00:00:00.5Z",
    "2031-06-01T00:00:00+00:00", "2031-06-01T00:00:00.123456789+00:00", "2031-06-01T00:00:00",
])
def test_timestamps_the_aws_way_parse_on_every_supported_python(text):
    """`Z` and nanoseconds are what kiro-cli writes; Python 3.10's fromisoformat reads neither."""
    parsed = usage.parse_timestamp(text)
    assert parsed is not None and parsed.utcoffset().total_seconds() == 0 and parsed.year == 2031


@pytest.mark.parametrize("text", ["", None, "yesterday", "2031-13-01T00:00:00Z"])
def test_a_timestamp_that_is_not_one_reads_as_none(text):
    assert usage.parse_timestamp(text) is None
