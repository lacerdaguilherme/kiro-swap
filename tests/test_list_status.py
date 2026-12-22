"""list and status (UC-05, UC-06): usage collection, table, --json shapes, failure isolation."""

from __future__ import annotations

import io
import json
import os
from dataclasses import replace

from helpers_list import NOW, TTL, USAGE_OUT, build
from kiro_swap import json_output, listing, printer
from kiro_swap.exceptions import KiroCliError
from kiro_swap.models import (
    SEMANTICS_UNKNOWN,
    SEMANTICS_USED,
    USAGE_OK,
    USAGE_STALE,
    USAGE_UNAVAILABLE,
    USAGE_UNKNOWN,
    Usage,
)


def run_list(s, **kw):
    return listing.list_accounts(s.store, s.roster, s.cli, s.env, s.cache, ttl_seconds=TTL, now=NOW, db=s.db, **kw)


def run_status(s, tmp_path, **kw):
    proc = tmp_path / "proc"
    proc.mkdir(exist_ok=True)
    return listing.status(s.store, s.roster, s.cli, s.env, s.cache, ttl_seconds=TTL, now=NOW, db=s.db, proc_root=proc, **kw)


def view(number, usage, *, disabled=False, priority=0, active=False):
    from helpers_foundation import make_account

    acct = make_account(number, f"{number:08x}", disabled=disabled, priority=priority)
    return listing.AccountView(account=acct, active=active, usage=usage)


def known(used, limit=100.0):
    return Usage(status=USAGE_OK, used=used, limit=limit, percent=used, semantics=SEMANTICS_USED,
                 fetched_at=NOW.isoformat(timespec="seconds"), plan="KIRO POWER", resets_on="2027-01-01")


# --- collect_usage (DD-8: only the active account is read) ----------------------------------


def test_dd_8_only_the_active_account_is_read_and_inactive_is_stale(tmp_path):
    s = build(tmp_path, count=2, live=1)
    s.cache_reading(2, fetched_at="2026-12-21T08:00:00+00:00")
    usages = listing.collect_usage(s.store, s.roster, s.cli, s.env, s.cache, ttl_seconds=TTL, refresh=True, now=NOW, db=s.db)
    assert len(s.cli_calls("chat")) == 1
    assert usages[1].used == 2310.0 and usages[1].plan == "KIRO POWER"
    assert usages[2].status == USAGE_STALE and usages[2].fetched_at == "2026-12-21T08:00:00+00:00"
    assert usages[2].used == 100.0


def test_dd_8_inactive_without_a_reading_is_unknown_and_never_calls_the_cli(tmp_path):
    s = build(tmp_path, count=3, live=2)
    usages = listing.collect_usage(s.store, s.roster, s.cli, s.env, s.cache, ttl_seconds=TTL, now=NOW, db=s.db)
    assert usages[1].status == USAGE_UNKNOWN and usages[3].status == USAGE_UNKNOWN
    assert len(s.cli_calls()) == 1  # the active account only


def test_dd_8_fresh_cache_skips_the_cli_and_refresh_ignores_it(tmp_path):
    s = build(tmp_path, count=2, live=1)
    s.cache_reading(1, used=7.0)
    cached = listing.collect_usage(s.store, s.roster, s.cli, s.env, s.cache, ttl_seconds=TTL, now=NOW, db=s.db)
    assert cached[1].used == 7.0 and s.cli_calls() == []
    forced = listing.collect_usage(s.store, s.roster, s.cli, s.env, s.cache, ttl_seconds=TTL, refresh=True, now=NOW, db=s.db)
    assert forced[1].used == 2310.0 and len(s.cli_calls("chat")) == 1


def test_dd_8_expired_cache_reads_again_and_stores_the_new_reading(tmp_path):
    s = build(tmp_path, count=1, live=1)
    s.cache_reading(1, used=7.0, fetched_at="2026-12-21T10:00:00+00:00")
    usages = listing.collect_usage(s.store, s.roster, s.cli, s.env, s.cache, ttl_seconds=TTL, now=NOW, db=s.db)
    assert usages[1].used == 2310.0
    assert s.cache.get(s.roster.accounts[1].fingerprint).used == 2310.0


def test_dd_8_the_live_login_decides_who_is_active_not_the_roster_marker(tmp_path):
    s = build(tmp_path, count=2, live=2, active=1)  # roster says 1, the database holds account 2
    result = run_list(s)
    assert result.active_number == 2
    assert [v.active for v in result.accounts] == [False, True]


def test_dd_8_a_login_no_slot_owns_marks_nobody_active_and_reads_nothing(tmp_path):
    s = build(tmp_path, count=1, live=1)
    from helpers_db import make_db, sample_rows

    make_db(s.db.with_name("other.sqlite3"), sample_rows("stranger"))
    result = listing.list_accounts(s.store, s.roster, s.cli, s.env, s.cache, ttl_seconds=TTL, now=NOW,
                                   db=s.db.with_name("other.sqlite3"))
    assert result.active_number is None and result.unmanaged is True
    assert s.cli_calls() == []


def test_dd_8_garbled_output_is_unavailable_and_does_not_overwrite_the_cache(tmp_path):
    s = build(tmp_path, count=1, live=1, chat={"stdout": "something else entirely"})
    s.cache_reading(1, used=7.0, fetched_at="2026-12-21T10:00:00+00:00")
    usages = listing.collect_usage(s.store, s.roster, s.cli, s.env, s.cache, ttl_seconds=TTL, now=NOW, db=s.db)
    assert usages[1].status == USAGE_UNAVAILABLE
    assert s.cache.get(s.roster.accounts[1].fingerprint).used == 7.0


def test_dd_8_a_cache_that_cannot_be_written_does_not_break_the_reading(tmp_path):
    s = build(tmp_path, count=1, live=1)
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    s.cache.path = blocker / "usage.json"
    usages = listing.collect_usage(s.store, s.roster, s.cli, s.env, s.cache, ttl_seconds=TTL, now=NOW, db=s.db)
    assert usages[1].used == 2310.0


def test_dd_8_list_and_status_only_read_the_store_the_database_and_hold_no_lock(tmp_path):
    s = build(tmp_path, count=2, live=1)
    before = {p: p.read_bytes() for p in s.root.rglob("*") if p.is_file() and "cache" not in p.parts}
    db_before = s.db.read_bytes()
    run_list(s)
    run_status(s, tmp_path)
    after = {p: p.read_bytes() for p in s.root.rglob("*") if p.is_file() and "cache" not in p.parts}
    assert after == before and s.db.read_bytes() == db_before
    assert not (s.root / ".lock").exists()


# --- ST-005/AC-4: one failing account does not take the command down ------------------------


def test_st_005_ac_4_failed_usage_read_marks_unavailable_and_the_rest_continues(tmp_path):
    s = build(tmp_path, count=3, live=2, chat={"rc": 1, "stderr": "boom"})
    s.cache_reading(1, used=5.0)
    result = run_list(s)
    by_number = {v.account.number: v for v in result.accounts}
    assert by_number[2].usage.status == USAGE_UNAVAILABLE
    assert by_number[1].usage.status == USAGE_STALE and by_number[1].usage.used == 5.0
    assert by_number[3].usage.status == USAGE_UNKNOWN
    assert [v.account.number for v in result.accounts] == [1, 2, 3]


def test_st_005_ac_4_a_missing_kiro_cli_does_not_crash_list(tmp_path):
    s = build(tmp_path, count=2, live=1)
    s.cli.unlink()
    result = run_list(s)
    assert result.accounts[0].usage.status == USAGE_UNAVAILABLE
    assert json_output.list_to_json(result)["accounts"][0]["usageStatus"] == USAGE_UNAVAILABLE


def test_st_005_ac_4_status_survives_whoami_and_usage_failures(tmp_path):
    s = build(tmp_path, count=1, live=1, chat={"rc": 2}, whoami={"rc": 1}, version="garbage")
    result = run_status(s, tmp_path)
    assert result.email is None and result.kiro_cli_version is None
    assert result.active.usage.status == USAGE_UNAVAILABLE and result.logged_in


def test_st_005_ac_4_usable_first_puts_credit_first_then_unknown_then_exhausted_then_disabled():
    views = [
        view(1, known(100.0)),  # exhausted
        view(2, Usage()),  # unknown
        view(3, known(10.0), disabled=True),  # credit but disabled
        view(4, known(50.0), priority=1),  # credit, lower priority
        view(5, known(20.0), priority=9),  # credit, higher priority
    ]
    ordered = [v.account.number for v in listing.order_usable_first(views)]
    assert ordered == [5, 4, 2, 1, 3]


def test_st_005_ac_4_usable_first_is_stable_for_equal_keys():
    views = [view(n, known(10.0)) for n in (1, 2, 3)] + [view(n, Usage()) for n in (4, 5)]
    assert [v.account.number for v in listing.order_usable_first(views)] == [1, 2, 3, 4, 5]
    assert [v.account.number for v in listing.order_usable_first(list(reversed(views)))] == [3, 2, 1, 5, 4]


def test_st_005_ac_4_list_usable_first_flag_reorders_and_default_is_by_number(tmp_path):
    s = build(tmp_path, count=3, live=1, acct1={"disabled": True})
    assert [v.account.number for v in run_list(s).accounts] == [1, 2, 3]
    assert [v.account.number for v in run_list(s, usable_first=True).accounts] == [2, 3, 1]


# --- ST-005/AC-1: what list and status show ---------------------------------------------------


def two_account_result(tmp_path):
    s = build(tmp_path, count=2, live=1, acct1={"alias": "work"}, acct2={"disabled": True})
    s.cache_reading(2, used=500.0, percent=50.0, fetched_at="2026-12-21T09:00:00+00:00")
    return s, run_list(s)


def test_st_005_ac_1_list_json_has_schema_version_and_the_account_fields(tmp_path):
    _, result = two_account_result(tmp_path)
    data = json_output.list_to_json(result)
    assert data["schemaVersion"] == 1 and data["activeAccountNumber"] == 1
    first, second = data["accounts"]
    assert {"number", "email", "alias", "active", "disabled", "priority", "plan", "usageStatus", "usage"} <= set(first)
    assert (first["number"], first["alias"], first["active"], first["disabled"]) == (1, "work", True, False)
    # OQ-01 settled: `used` is credits spent, so used/limit/percent are published with remaining/exhausted
    assert first["plan"] == "KIRO POWER" and first["usage"] == {
        "resetsOn": "2027-01-01", "fetchedAt": first["usage"]["fetchedAt"],
        "used": 2310.0, "limit": 10000.0, "percent": 23.1, "remaining": 7690.0, "exhausted": False}
    assert (second["usageStatus"], second["disabled"]) == ("stale", True)
    assert second["usage"]["resetsOn"] == "2027-01-01"


def test_st_005_ac_1_json_omits_remaining_and_exhausted_while_semantics_is_unknown():
    unknown = Usage(status="ok", used=30.0, limit=100.0, percent=30.0, plan="KIRO POWER", resets_on="2027-01-01",
                    fetched_at="2026-12-21T09:00:00+00:00", semantics=SEMANTICS_UNKNOWN)
    result = listing.ListResult(active_number=1, unmanaged=False, accounts=(view(1, unknown, active=True),))
    entry = json_output.list_to_json(result)["accounts"][0]
    assert "remaining" not in entry["usage"] and "exhausted" not in entry["usage"]
    assert entry["usage"]["used"] == 30.0 and "usableAt" not in entry


def test_st_005_ac_1_json_shows_remaining_exhausted_and_usable_at_once_semantics_is_known():
    result = listing.ListResult(active_number=1, unmanaged=False,
                                accounts=(view(1, known(30.0), active=True), view(2, known(100.0))))
    ok, spent = json_output.list_to_json(result)["accounts"]
    assert ok["usage"]["remaining"] == 70.0 and ok["usage"]["exhausted"] is False and "usableAt" not in ok
    assert spent["usage"]["remaining"] == 0.0 and spent["usage"]["exhausted"] is True
    assert spent["usableAt"] == "2027-01-01"


def test_st_005_ac_1_table_shows_slot_email_alias_plan_usage_reset_and_flags(tmp_path):
    _, result = two_account_result(tmp_path)
    text = printer.format_list(result, now=NOW)
    first, second = text.splitlines()[1:]
    assert first.startswith("*") and "1" in first and "user1@example.com (work)" in first
    assert "KIRO POWER" in first and "2310 / 10000" in first and "23%" in first and "2027-01-01" in first
    assert "disabled" in second and "stale 3h" in second and "500 / 1000" in second
    assert not second.startswith("*")


def test_st_005_ac_1_table_marks_unreadable_and_unread_accounts(tmp_path):
    s = build(tmp_path, count=3, live=1, chat={"rc": 1})
    s.cache_reading(2)
    lines = printer.format_list(run_list(s), now=NOW).splitlines()
    assert "unavailable" in lines[1] and "stale" in lines[2] and "no reading" in lines[3]


def test_st_005_ac_1_table_columns_line_up_whatever_the_content(tmp_path):
    s = build(tmp_path, count=2, live=1, acct2={"alias": "a-much-longer-alias-than-the-other"})
    s.cache_reading(2)
    header, *rows = printer.format_list(run_list(s), now=NOW).splitlines()
    assert len(rows) == 2
    for row in rows:
        assert row.index("KIRO POWER") == header.index("Plan")
        assert row.index("2027-01-01") == header.index("Resets")


def test_st_005_ac_1_table_has_no_escape_codes_without_color_and_some_with_it(tmp_path):
    _, result = two_account_result(tmp_path)
    assert "\x1b" not in printer.format_list(result, now=NOW)
    assert "\x1b" not in printer.format_status(run_status_for(result), now=NOW)
    assert "\x1b[" in printer.format_list(result, color=True, now=NOW)


def run_status_for(result):
    return listing.StatusResult(logged_in=True, unmanaged=False, active=result.accounts[0], email="x@example.com",
                                kiro_cli_version="3.13.0", running_pids=(), db_is_symlink=False,
                                total_accounts=len(result.accounts), db_error=None)


def test_st_005_ac_1_color_is_off_for_no_color_and_for_non_ttys():
    class Tty(io.StringIO):
        def isatty(self):
            return True

    assert printer.use_color(Tty(), {}) is True
    assert printer.use_color(Tty(), {"NO_COLOR": "1"}) is False
    assert printer.use_color(io.StringIO(), {}) is False


def test_st_005_ac_1_empty_roster_says_so():
    empty = listing.ListResult(active_number=None, unmanaged=False, accounts=())
    assert printer.format_list(empty) == "No accounts are managed yet."
    assert json_output.list_to_json(empty) == {"schemaVersion": 1, "activeAccountNumber": None, "accounts": []}


def test_st_005_ac_1_status_reports_account_email_plan_version_processes_and_symlink(tmp_path):
    s = build(tmp_path, count=2, live=2, acct2={"alias": "pessoal"})
    (tmp_path / "proc").mkdir()
    proc = tmp_path / "proc" / "4242"
    proc.mkdir()
    os.symlink(str(s.cli), proc / "exe")
    link = tmp_path / "link.sqlite3"
    link.symlink_to(s.db)
    result = listing.status(s.store, s.roster, s.cli, s.env, s.cache, ttl_seconds=TTL, now=NOW, db=link,
                            proc_root=tmp_path / "proc")
    assert (result.logged_in, result.unmanaged, result.total_accounts) == (True, False, 2)
    assert result.active.account.number == 2 and result.email == "live@example.com"
    assert result.plan == "KIRO POWER" and result.kiro_cli_version == "3.13.0"
    assert result.running_pids == (4242,) and result.db_is_symlink is True
    text = printer.format_status(result, now=NOW)
    for needle in ("user2@example.com", "pessoal", "KIRO POWER", "3.13.0", "4242", "symlink", "live@example.com"):
        assert needle in text


def test_st_005_ac_1_status_for_an_unmanaged_login_and_for_no_login(tmp_path):
    s = build(tmp_path, count=1, live=1)
    from helpers_db import make_db, sample_rows

    stranger = make_db(tmp_path / "stranger.sqlite3", sample_rows("stranger"))
    unmanaged = listing.status(s.store, s.roster, s.cli, s.env, s.cache, ttl_seconds=TTL, now=NOW, db=stranger,
                               proc_root=tmp_path)
    assert unmanaged.unmanaged and unmanaged.active is None and unmanaged.email == "live@example.com"
    assert "not managed" in printer.format_status(unmanaged)
    assert json_output.status_to_json(unmanaged)["active"] == {"email": "live@example.com", "managed": False}
    nobody = build(tmp_path / "n", count=1, live=None)
    empty = run_status(nobody, tmp_path)
    assert not empty.logged_in and empty.active is None
    assert "Not logged in" in printer.format_status(empty)
    assert json_output.status_to_json(empty)["active"] is None
    assert nobody.cli_calls("whoami") == []


def test_st_005_ac_1_status_json_for_the_managed_account(tmp_path):
    s = build(tmp_path, count=2, live=1, acct1={"alias": "work", "priority": 3})
    data = json_output.status_to_json(run_status(s, tmp_path))
    assert data["schemaVersion"] == 1 and data["totalManagedAccounts"] == 2 and data["loggedIn"] is True
    active = data["active"]
    assert (active["number"], active["email"], active["alias"], active["managed"]) == (1, "user1@example.com", "work", True)
    assert active["priority"] == 3 and active["plan"] == "KIRO POWER"
    assert active["usage"]["resetsOn"] == "2027-01-01"
    assert (active["usage"]["used"], active["usage"]["limit"]) == (2310.0, 10000.0)
    assert data["kiroCli"] == {"version": "3.13.0", "running": False, "pids": []}
    assert data["databaseIsSymlink"] is False


def test_st_005_ac_1_no_output_ever_carries_a_secret_or_a_slot_value(tmp_path):
    s = build(tmp_path, count=2, live=1)
    list_result, status_result = run_list(s), run_status(s, tmp_path)
    blob = " ".join([
        json_output.dumps(json_output.list_to_json(list_result)),
        json_output.dumps(json_output.status_to_json(status_result)),
        printer.format_list(list_result, now=NOW),
        printer.format_status(status_result, now=NOW),
    ])
    for secret in ("FAKE", "access_token", "refresh_token", "client_secret", "example.invalid"):
        assert secret not in blob


def test_st_005_ac_1_error_envelope_names_the_type_and_dumps_is_deterministic():
    assert json_output.error_envelope(KiroCliError, "no cli") == {
        "schemaVersion": 1, "error": {"type": "KiroCliError", "message": "no cli"}}
    assert json_output.error_envelope(KiroCliError("x"), "m")["error"]["type"] == "KiroCliError"
    assert json_output.error_envelope("Custom", "m")["error"]["type"] == "Custom"
    out = json_output.dumps({"b": 1, "a": "ação"})
    assert out == '{\n  "b": 1,\n  "a": "ação"\n}'
    assert out == json_output.dumps({"b": 1, "a": "ação"})


# --- the live login read ----------------------------------------------------------------------


def test_st_005_ac_1_a_missing_database_reads_as_not_logged_in_and_status_says_why(tmp_path):
    s = build(tmp_path, count=1, live=1)
    gone = tmp_path / "missing.sqlite3"
    result = listing.status(s.store, s.roster, s.cli, s.env, s.cache, ttl_seconds=TTL, now=NOW, db=gone, proc_root=tmp_path)
    assert not result.logged_in and result.active is None and result.db_error
    assert "Database:" in printer.format_status(result)
    assert s.cli_calls("chat") == []


def test_st_005_ac_1_a_login_without_fingerprint_matches_the_active_account_without_one(tmp_path):
    from helpers_db import make_db, sample_rows
    from helpers_foundation import make_account, make_roster
    from kiro_swap.store import Store

    social = sample_rows("soc", ttype="social")
    assert social.fingerprint is None
    store = Store(tmp_path / "kswap")
    mine = make_account(1, "00000001", token_type="social")
    db = make_db(tmp_path / "social.sqlite3", social)
    s = build(tmp_path / "s", count=1, live=1)
    owned = make_roster(mine, active=1)
    assert listing.read_live(store, owned, db).owner == mine
    assert listing.read_live(store, make_roster(mine, active=None), db).unmanaged
    other = make_roster(make_account(2, "00000002", fingerprint="abcd" * 4), active=2)
    assert listing.read_live(store, other, db).unmanaged
    assert s.cli_calls() == []


def test_st_005_ac_1_status_for_an_active_account_without_a_reading_says_so(tmp_path):
    s = build(tmp_path, count=1, live=1, chat={"rc": 1})
    text = printer.format_status(run_status(s, tmp_path), now=NOW)
    assert "Credits: unavailable" in text


# --- review fixes (TK-009) ---------------------------------------------------------------------


def test_st_005_ac_3_json_publishes_used_limit_and_percent_with_remaining_and_exhausted():
    result = listing.ListResult(active_number=1, unmanaged=False, accounts=(view(1, known(30.0), active=True),))
    usage = json_output.list_to_json(result)["accounts"][0]["usage"]
    assert (usage["used"], usage["limit"]) == (30.0, 100.0) and "percent" in usage
    assert usage["remaining"] == 70.0 and usage["exhausted"] is False


def test_st_005_ac_3_json_of_an_unread_account_has_no_credit_fields():
    result = listing.ListResult(active_number=1, unmanaged=False, accounts=(view(1, Usage(), active=True),))
    usage = json_output.list_to_json(result)["accounts"][0]["usage"]
    assert not {"used", "limit", "percent", "remaining", "exhausted"} & set(usage)


def test_st_005_ac_3_text_shows_the_credit_figures_without_saying_used_or_remaining(tmp_path):
    s = build(tmp_path, count=1, live=1)
    table = printer.format_list(run_list(s), now=NOW)
    status = printer.format_status(run_status(s, tmp_path), now=NOW)
    assert "2310 / 10000" in table and "23%" in table
    assert "Credits: 2310 / 10000 (23%)" in status
    for word in ("used", "remaining", "left"):
        assert word not in table.lower().split() and word not in status.lower().split()


def test_st_005_ac_2_a_reading_taken_while_another_kswap_switches_is_not_cached_under_the_old_owner(tmp_path, monkeypatch):
    from helpers_db import make_db
    from helpers_list import rows_of
    from kiro_swap import kirocli

    s = build(tmp_path, count=2, live=1)
    real = kirocli.usage_text

    def switching(cli, env, timeout=20.0):
        s.db.unlink()
        make_db(s.db, rows_of(2))  # a concurrent `kswap switch 2` lands while /usage runs
        return real(cli, env, timeout)

    monkeypatch.setattr(kirocli, "usage_text", switching)
    result = run_list(s, refresh=True)
    assert s.cache.get(s.roster.accounts[1].fingerprint) is None
    assert s.cache.get(s.roster.accounts[2].fingerprint) is None
    assert result.accounts[0].usage.status == USAGE_UNAVAILABLE


def test_st_005_ac_2_a_login_that_does_not_change_during_the_read_is_still_cached(tmp_path):
    s = build(tmp_path, count=1, live=1)
    run_list(s, refresh=True)
    assert s.cache.get(s.roster.accounts[1].fingerprint).used == 2310.0


def test_st_005_ac_1_status_json_and_text_say_why_it_is_not_logged_in(tmp_path):
    s = build(tmp_path, count=1, live=1)
    s.db.write_bytes(b"not a sqlite file" * 100)
    result = run_status(s, tmp_path)
    data = json_output.status_to_json(result)
    assert data["loggedIn"] is False and data["active"] is None
    assert isinstance(data["databaseError"], str) and 0 < len(data["databaseError"]) <= 300
    assert "\n" not in data["databaseError"]
    assert "Database:" in printer.format_status(result)


def test_st_005_ac_1_list_json_and_text_carry_the_database_error(tmp_path):
    s = build(tmp_path, count=1, live=1)
    s.db.write_bytes(b"not a sqlite file" * 100)
    result = run_list(s)
    assert result.db_error
    assert json_output.list_to_json(result)["databaseError"] == result.db_error
    assert "Warning: kiro-cli database" in printer.format_list(result, now=NOW)


def test_st_005_ac_1_no_database_error_means_no_database_error_field(tmp_path):
    s = build(tmp_path, count=1, live=1)
    assert "databaseError" not in json_output.list_to_json(run_list(s))
    assert "databaseError" not in json_output.status_to_json(run_status(s, tmp_path))
    assert "Warning" not in printer.format_list(run_list(s), now=NOW)


def test_st_005_ac_4_an_unwritable_tmpdir_makes_usage_unavailable_not_a_traceback(tmp_path, monkeypatch):
    import tempfile

    s = build(tmp_path, count=1, live=1)

    def boom(**_kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tempfile, "mkdtemp", boom)
    assert run_list(s, refresh=True).accounts[0].usage.status == USAGE_UNAVAILABLE


def _break_slot(s, number):
    from helpers_list import rows_of

    s.store.write_slot(s.roster.accounts[number].id, rows_of(90 + number))  # another login in that slot file


def test_st_005_ac_1_a_slot_that_does_not_match_the_roster_is_flagged_in_json_and_text(tmp_path):
    s = build(tmp_path, count=2, live=1)
    _break_slot(s, 2)
    result = run_list(s)
    ok, bad = json_output.list_to_json(result)["accounts"]
    assert "slotProblem" not in ok and bad["slotProblem"] == "slot-mismatch"
    text = printer.format_list(result, now=NOW)
    assert "slot-mismatch" in text.splitlines()[2]
    assert "kswap login 2" in text and "kswap add" in text
    assert "acct9" not in text and "FAKE" not in text


def test_st_005_ac_1_status_flags_a_slot_mismatch_of_the_active_account(tmp_path):
    s = build(tmp_path, count=1, live=1)
    _break_slot(s, 1)
    result = run_status(s, tmp_path)
    assert json_output.status_to_json(result)["active"]["slotProblem"] == "slot-mismatch"
    text = printer.format_status(result, now=NOW)
    assert "slot-mismatch" in text and "kswap login 1" in text


def test_st_005_ac_1_a_missing_slot_file_is_flagged_and_does_not_break_list(tmp_path):
    s = build(tmp_path, count=2, live=1)
    s.store.delete_slot(s.roster.accounts[2].id)
    result = run_list(s)
    assert [v.slot_problem for v in result.accounts] == [None, "slot-mismatch"]
