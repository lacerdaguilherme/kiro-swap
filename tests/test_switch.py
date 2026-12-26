"""switcher.switch_to: the switch flow, write-back rules and no-ops (TK-006 / ST-003)."""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from helpers_db import dump, machine_dump, sample_rows
from helpers_kiro import calls
from helpers_login import relogin_rows
from helpers_switch import World, make_world, rows_for

from kiro_swap import accounts, kirodb, locking, paths, switcher
from kiro_swap.exceptions import ConfigError, EmptyLiveLogin, KiroCliError, KiroCliRunning, StoreError
from kiro_swap.kirocli import WhoAmI
from kiro_swap.locking import FileLock
from kiro_swap.models import AccountRows, Usage
from kiro_swap.store import Store


@pytest.fixture(autouse=True)
def no_real_kiro_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    """running_pids reads /proc: never let a real kiro-cli on this machine leak into a test."""
    monkeypatch.setattr(switcher, "running_pids", lambda cli: [])


def go(w: World, **kwargs):
    params = {"target": None, "force": False, "strategy": "rotate", "require_idle": False, "ttl": 300.0, "usages": {}}
    return switcher.switch_to(w.store, cli=w.cli, env=w.env, **{**params, **kwargs})


def live_rows(w: World) -> AccountRows:
    return kirodb.read_account_rows(w.db)


def slot_bytes(w: World, number: int) -> bytes:
    return (w.root / "credentials" / f"{w.store.load().accounts[number].id}.json").read_bytes()


def all_slot_bytes(w: World) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted((w.root / "credentials").glob("*.json"))}


# --- ST-003/AC-1: switch swaps and confirms ----------------------------------------


def test_st_003_ac_1_switch_replaces_live_login_with_the_slot_and_confirms(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    machine_before = machine_dump(w.db)

    result = go(w, target="2")

    assert result.switched is True
    assert result.reason == "switched"
    assert result.strategy == "direct"
    assert (result.from_.number, result.to.number) == (1, 2)
    assert live_rows(w) == sample_rows("b")
    assert machine_dump(w.db) == machine_before
    assert w.store.load().active == 2


def test_st_003_ac_1_switch_takes_a_disaster_backup_of_the_database(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)

    go(w, target="2")

    backups = list(paths.backups_dir().glob("data-*.sqlite3"))
    assert len(backups) == 1
    conn = sqlite3.connect(backups[0])
    try:
        assert conn.execute("SELECT count(*) FROM auth_kv WHERE key = 'kirocli:odic:token'").fetchone()[0] == 1
    finally:
        conn.close()


def test_st_003_ac_1_switch_by_alias_and_email_resolve_the_slot(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    w.store.save(w.store.set_alias(w.store.load(), 3, "work"))

    by_alias = go(w, target="work")
    assert by_alias.to.number == 3
    assert live_rows(w) == sample_rows("c")

    # the live login is now account 3, so the e-mail target must be owned through its fingerprint
    by_email = go(w, target="B@example.com", )
    assert by_email.to.number == 2


def test_st_003_ac_1_force_activates_the_slot_without_saving_the_live_login(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    refreshed = rows_for("a", expires_at="2031-01-01T00:00:00Z")
    kirodb.swap_account_rows(w.db, lambda live: refreshed)
    slots_before = all_slot_bytes(w)

    result = go(w, target="2", force=True)

    assert result.switched is True
    assert live_rows(w) == sample_rows("b")
    assert all_slot_bytes(w) == slots_before  # slot 1 was NOT overwritten by the refreshed live login
    assert w.store.load().active == 2


def test_st_003_ac_1_force_keeps_the_unsaved_live_login_in_unclaimed(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("x"))

    go(w, target="2", force=True)

    kept = w.store.list_unclaimed()
    assert [item["fingerprint"] for item in kept] == [sample_rows("x").fingerprint]
    assert live_rows(w) == sample_rows("b")


def test_st_003_ac_1_exception_in_write_slot_leaves_the_database_unchanged(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    kirodb.swap_account_rows(w.db, lambda live: rows_for("a", expires_at="2031-01-01T00:00:00Z"))
    before = {t: dump(w.db, t) for t in ("auth_kv", "state")}

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(w.store, "write_slot", boom)
    with pytest.raises(OSError):
        go(w, target="2")

    assert {t: dump(w.db, t) for t in ("auth_kv", "state")} == before
    assert w.store.load().active == 1


def test_st_003_ac_1_missing_target_slot_leaves_database_and_roster_unchanged(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    (w.root / "credentials" / f"{w.store.load().accounts[2].id}.json").unlink()
    before = {t: dump(w.db, t) for t in ("auth_kv", "state")}

    with pytest.raises(StoreError):
        go(w, target="2")

    assert {t: dump(w.db, t) for t in ("auth_kv", "state")} == before
    assert w.store.load().active == 1


def test_st_003_ac_1_unknown_target_is_a_config_error_before_any_write(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)

    with pytest.raises(ConfigError):
        go(w, target="9")

    assert not paths.backups_dir().exists()


def test_st_003_ac_1_no_accounts_is_a_config_error(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=(), live=sample_rows("a"), active=None, whoami_tag="a")

    with pytest.raises(ConfigError, match="No accounts"):
        go(w)


def test_st_003_ac_1_roster_is_reread_inside_the_lock(tmp_path, monkeypatch):
    """A change to the roster made after the switch started (here: while whoami runs) must survive."""
    w = make_world(tmp_path, monkeypatch)
    real = switcher.whoami
    state = {"done": False}

    def whoami_then_edit(cli, env, *args, **kwargs):
        if not state["done"]:
            state["done"] = True
            with FileLock(paths.lock_file()):
                w.store.save(w.store.set_alias(w.store.load(), 3, "changed-meanwhile"))
        return real(cli, env, *args, **kwargs)

    monkeypatch.setattr(switcher, "whoami", whoami_then_edit)

    go(w, target="2")

    roster = w.store.load()
    assert roster.accounts[3].alias == "changed-meanwhile"
    assert roster.active == 2


def test_st_003_ac_1_target_removed_while_waiting_is_refused(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    real = switcher.whoami

    def whoami_then_remove(cli, env, *args, **kwargs):
        roster = w.store.load()
        accounts = {n: a for n, a in roster.accounts.items() if n != 2}
        w.store.save(replace(roster, sequence=(1, 3), accounts=accounts))
        return real(cli, env, *args, **kwargs)

    monkeypatch.setattr(switcher, "whoami", whoami_then_remove)

    with pytest.raises(ConfigError, match="changed"):
        go(w, target="2")

    assert live_rows(w) == sample_rows("a")


def test_st_003_ac_1_best_strategy_picks_the_account_with_most_credit(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    now = datetime.now(timezone.utc).isoformat()
    usages = {
        1: Usage(status="ok", used=100, limit=1000, fetched_at=now, semantics="used"),
        2: Usage(status="ok", used=900, limit=1000, fetched_at=now, semantics="used"),
        3: Usage(status="ok", used=10, limit=1000, fetched_at=now, semantics="used"),
    }

    result = go(w, strategy="best", usages=usages)

    assert (result.switched, result.strategy, result.to.number) == (True, "best", 3)
    assert live_rows(w) == sample_rows("c")


def test_st_003_ac_1_rotate_goes_to_the_next_account(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)

    result = go(w)

    assert (result.switched, result.strategy, result.to.number) == (True, "rotate", 2)
    assert live_rows(w) == sample_rows("b")


def test_st_003_ac_1_unknown_strategy_is_refused(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)

    with pytest.raises(ConfigError, match="strategy"):
        go(w, strategy="fastest")


# --- ST-003/AC-2: write-back only with a proven owner, complete keys, same type, newer ---


def test_st_003_ac_2_live_login_is_saved_to_the_owner_slot_proven_by_fingerprint(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, whoami_tag=None)  # whoami cannot help: fingerprint alone
    refreshed = rows_for("a", expires_at="2031-06-01T00:00:00Z")
    kirodb.swap_account_rows(w.db, lambda live: refreshed)

    result = go(w, target="2")

    assert result.switched is True
    assert w.store.read_slot(w.store.load().accounts[1]) == refreshed
    assert live_rows(w) == sample_rows("b")


def test_st_003_ac_2_write_back_accepts_an_equal_expires_at(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    same_expiry_new_value = rows_for("a")
    token = json.loads(same_expiry_new_value.auth_kv["kirocli:odic:token"])
    token["access_token"] = "FAKE-ACCESS-a-rotated"
    live = replace(same_expiry_new_value, auth_kv={**same_expiry_new_value.auth_kv, "kirocli:odic:token": json.dumps(token)})
    kirodb.swap_account_rows(w.db, lambda cur: live)

    go(w, target="2")

    assert w.store.read_slot(w.store.load().accounts[1]) == live


def test_st_003_ac_2_older_expires_at_is_compared_as_a_date_not_as_text(tmp_path, monkeypatch):
    """09:00+02:00 is 07:00Z, older than the slot's 08:00Z, although the text sorts higher."""
    w = make_world(tmp_path, monkeypatch)
    w.store.write_slot(w.store.load().accounts[1].id, rows_for("a", expires_at="2030-01-01T08:00:00Z"))
    older = rows_for("a", expires_at="2030-01-01T09:00:00+02:00")
    kirodb.swap_account_rows(w.db, lambda cur: older)
    slot_before = slot_bytes(w, 1)

    result = go(w, target="2")

    assert slot_bytes(w, 1) == slot_before
    assert any("older" in warning for warning in result.warnings)
    assert live_rows(w) == sample_rows("b")  # the switch itself still happens


def test_st_003_ac_2_newer_expires_at_with_a_later_text_is_saved_across_time_zones(tmp_path, monkeypatch):
    """08:00-03:00 is 11:00Z, newer than the slot's 09:00Z although the text sorts lower."""
    w = make_world(tmp_path, monkeypatch)
    w.store.write_slot(w.store.load().accounts[1].id, rows_for("a", expires_at="2030-01-01T09:00:00Z"))
    newer = rows_for("a", expires_at="2030-01-01T08:00:00-03:00")
    kirodb.swap_account_rows(w.db, lambda cur: newer)

    go(w, target="2")

    assert w.store.read_slot(w.store.load().accounts[1]) == newer


def test_st_003_ac_2_incomplete_key_set_is_not_saved(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    token_only = replace(rows_for("a", expires_at="2031-01-01T00:00:00Z"))
    token_only = replace(token_only, auth_kv={k: v for k, v in token_only.auth_kv.items() if k.endswith(":token")})
    kirodb.swap_account_rows(w.db, lambda cur: token_only)
    slot_before = slot_bytes(w, 1)

    result = go(w, target="2")

    assert slot_bytes(w, 1) == slot_before
    assert any("incomplete" in warning for warning in result.warnings)


def test_st_003_ac_2_different_token_type_is_not_saved(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    social = AccountRows(
        auth_kv={"kirocli:social:token": json.dumps({"access_token": "FAKE", "expires_at": "2031-01-01T00:00:00Z"})},
        state=dict(sample_rows("a").state),
    )
    kirodb.swap_account_rows(w.db, lambda cur: social)
    slot_before = slot_bytes(w, 1)

    # owner proof by e-mail + start URL (whoami still says account 1): the type differs from the slot's
    result = go(w, target="2")

    assert slot_bytes(w, 1) == slot_before
    assert any("type" in warning for warning in result.warnings)


def test_st_003_ac_2_owner_proven_by_email_and_start_url_after_a_new_login_updates_the_roster(tmp_path, monkeypatch):
    """A fresh `kiro-cli login` of account 1 has a new client_id: whoami identifies the owner."""
    w = make_world(tmp_path, monkeypatch)
    relogin = sample_rows("a-relogin")
    relogin = replace(relogin, state=dict(sample_rows("a").state))
    kirodb.swap_account_rows(w.db, lambda cur: relogin)

    result = go(w, target="2")

    assert result.switched is True
    roster = w.store.load()
    assert roster.accounts[1].fingerprint == relogin.fingerprint
    assert w.store.read_slot(roster.accounts[1]) == relogin  # also proves the fingerprint check passes


def test_st_003_ac_2_no_owner_means_no_write_back_to_any_slot(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("x"), whoami_tag="x")
    slots_before = all_slot_bytes(w)

    go(w, target="2")

    assert all_slot_bytes(w) == slots_before
    assert live_rows(w) == sample_rows("x")


# --- ST-003/AC-3: unmanaged live login, empty live login -------------------------------------


def test_st_003_ac_3_unmanaged_live_login_changes_nothing(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("x"), whoami_tag="x")
    db_before = {t: dump(w.db, t) for t in ("auth_kv", "state")}
    slots_before = all_slot_bytes(w)

    result = go(w, target="2")

    assert (result.switched, result.reason) == (False, "unmanaged-account")
    assert {t: dump(w.db, t) for t in ("auth_kv", "state")} == db_before
    assert all_slot_bytes(w) == slots_before
    assert w.store.list_unclaimed() == []
    assert w.store.load().active == 1


def test_st_003_ac_3_same_email_other_start_url_is_not_the_owner(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("x"), whoami_tag="x", whoami_email="a@example.com")

    result = go(w, target="2")

    assert result.reason == "unmanaged-account"


def test_st_003_ac_3_unverifiable_identity_never_guesses_the_active_account_as_owner(tmp_path, monkeypatch):
    """whoami offline (null e-mail) and an unknown fingerprint: no proof, so no write-back and no switch."""
    w = make_world(tmp_path, monkeypatch, live=sample_rows("x"), whoami_tag="x", whoami_email=None)
    slots_before = all_slot_bytes(w)

    result = go(w, target="2")

    assert (result.switched, result.reason) == (False, "unmanaged-account")
    assert all_slot_bytes(w) == slots_before
    assert live_rows(w) == sample_rows("x")


def test_st_003_ac_3_an_e_mail_and_start_url_shared_by_two_accounts_is_not_a_proof(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("x"), whoami_tag="a")  # whoami says a@..., unknown fingerprint
    roster = w.store.load()
    twin = replace(roster.accounts[3], email="a@example.com", start_url=roster.accounts[1].start_url)
    w.store.save(replace(roster, accounts={**roster.accounts, 3: twin}))

    result = go(w, target="2")

    assert result.reason == "unmanaged-account"
    assert live_rows(w) == sample_rows("x")


def test_st_003_ac_3_no_live_login_activates_the_active_slot(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=None, active=2, whoami_tag=None)

    result = go(w)

    assert (result.switched, result.reason, result.to.number) == (True, "activated", 2)
    assert live_rows(w) == sample_rows("b")
    assert w.store.load().active == 2


def test_st_003_ac_3_no_live_login_without_active_slot_activates_the_first_of_the_sequence(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=None, active=None, whoami_tag=None)

    result = go(w)

    assert (result.switched, result.reason, result.to.number) == (True, "activated", 1)
    assert live_rows(w) == sample_rows("a")


def test_st_003_ac_3_no_live_login_with_an_explicit_target_activates_that_target(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=None, active=1, whoami_tag=None)

    result = go(w, target="3")

    assert (result.reason, result.to.number) == ("activated", 3)
    assert live_rows(w) == sample_rows("c")


def test_st_003_ac_3_no_live_login_and_nothing_to_activate_is_an_error(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=None, active=1, whoami_tag=None)
    roster = w.store.load()
    w.store.save(replace(roster, accounts={**roster.accounts, 1: replace(roster.accounts[1], fingerprint=None)}))
    w.store.write_slot(roster.accounts[1].id, AccountRows())

    with pytest.raises(EmptyLiveLogin):
        go(w)

    assert live_rows(w).is_empty


# --- ST-003/AC-5: every no-op is switched false with a reason --------------------------------


def assert_noop(result, reason: str) -> None:
    assert result.switched is False
    assert result.reason == reason
    payload = result.to_dict()
    assert (payload["switched"], payload["reason"]) == (False, reason)


def test_st_003_ac_5_already_active_is_a_noop(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    db_before = {t: dump(w.db, t) for t in ("auth_kv", "state")}

    result = go(w, target="1")

    assert_noop(result, "already-active")
    assert result.to.number == 1
    assert {t: dump(w.db, t) for t in ("auth_kv", "state")} == db_before
    assert not paths.backups_dir().exists()


def test_st_003_ac_5_already_active_with_a_stale_roster_fixes_the_roster_only(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, active=2)  # roster says 2 but the live login is account 1

    result = go(w, target="1")

    assert_noop(result, "already-active")
    assert w.store.load().active == 1


def test_st_003_ac_5_only_one_account_is_a_noop(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a",))

    assert_noop(go(w), "only-one-account")


def test_st_003_ac_5_no_valid_target_is_a_noop(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    roster = w.store.load()
    w.store.save(replace(roster, accounts={n: replace(a, disabled=True) for n, a in roster.accounts.items()}))

    result = go(w)

    assert_noop(result, "no-valid-target")
    assert live_rows(w) == sample_rows("a")


def test_st_003_ac_5_candidates_exhausted_is_a_noop(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b"))
    now = datetime.now(timezone.utc).isoformat()
    spent = Usage(status="ok", used=1000, limit=1000, fetched_at=now, semantics="used")

    result = go(w, strategy="next-available", usages={1: spent, 2: spent})

    assert_noop(result, "candidates-exhausted")
    assert live_rows(w) == sample_rows("a")


def test_st_003_ac_5_unmanaged_account_is_a_noop_with_a_reason(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("x"), whoami_tag="x")

    assert_noop(go(w, target="2"), "unmanaged-account")


def test_st_003_ac_5_to_dict_has_the_documented_json_shape(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, whoami_email=None)

    payload = go(w, target="2").to_dict()

    assert set(payload) == {"schemaVersion", "switched", "from", "to", "strategy", "reason", "message", "warnings", "kiroCliRunning"}
    assert payload["schemaVersion"] == 1
    assert payload["from"] == {"number": 1, "email": "a@example.com"}
    assert payload["to"] == {"number": 2, "email": "b@example.com"}
    assert payload["warnings"] == [] and payload["kiroCliRunning"] is False
    assert json.loads(json.dumps(payload)) == payload


# --- ST-003/AC-6: kiro-cli running ------------------------------------------------------------


def test_st_003_ac_6_running_kiro_cli_adds_a_warning_with_the_pids(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    monkeypatch.setattr(switcher, "running_pids", lambda cli: [4242, 4243])

    result = go(w, target="2")

    assert result.switched is True
    assert result.kiro_cli_running is True
    assert any("4242" in warning and "4243" in warning for warning in result.warnings)
    assert result.to_dict()["kiroCliRunning"] is True


def test_st_003_ac_6_no_running_kiro_cli_means_no_warning(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, whoami_email=None)

    result = go(w, target="2")

    assert result.kiro_cli_running is False
    assert result.warnings == ()


def test_st_003_ac_6_require_idle_refuses_before_any_write(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    monkeypatch.setattr(switcher, "running_pids", lambda cli: [4242])
    db_before = {t: dump(w.db, t) for t in ("auth_kv", "state")}
    slots_before = all_slot_bytes(w)
    sequence_before = w.store.sequence_path.read_bytes()

    with pytest.raises(KiroCliRunning, match="4242"):
        go(w, target="2", require_idle=True)

    assert {t: dump(w.db, t) for t in ("auth_kv", "state")} == db_before
    assert all_slot_bytes(w) == slots_before
    assert w.store.sequence_path.read_bytes() == sequence_before
    assert not paths.backups_dir().exists()
    assert calls(w.cli_dir) == []  # refused before even asking whoami


def test_st_003_ac_6_require_idle_passes_when_nothing_is_running(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)

    assert go(w, target="2", require_idle=True).switched is True


def test_st_003_ac_6_a_noop_also_reports_the_running_kiro_cli(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    monkeypatch.setattr(switcher, "running_pids", lambda cli: [7])

    result = go(w, target="1")

    assert (result.switched, result.kiro_cli_running) == (False, True)


# --- ST-003/AC-7: whoami outside the locks, informative only, never logout ----------------------


def _spy_lock_free(w: World, record: list[bool], real):
    def spy(cli, env, *args, **kwargs):
        try:
            with FileLock(paths.lock_file(), timeout=0.2):
                lock_free = True
        except Exception:
            lock_free = False
        conn = sqlite3.connect(w.db, timeout=0.2, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("ROLLBACK")
            db_free = True
        except sqlite3.OperationalError:
            db_free = False
        finally:
            conn.close()
        record.append(lock_free and db_free)
        return real(cli, env, *args, **kwargs)

    return spy


def test_st_003_ac_7_whoami_runs_outside_the_file_lock_and_the_transaction(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    record: list[bool] = []
    monkeypatch.setattr(switcher, "whoami", _spy_lock_free(w, record, switcher.whoami))

    result = go(w, target="2")

    assert result.switched is True
    assert len(record) == 2  # before the switch and the informative one after it
    assert all(record)  # the lock was free at both calls


def test_st_003_ac_7_null_email_means_not_verifiable_and_the_switch_still_happens(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, whoami_email=None)

    result = go(w, target="2")

    assert result.switched is True
    assert live_rows(w) == sample_rows("b")


def test_st_003_ac_7_whoami_failure_is_a_warning_not_an_error(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)

    def broken(cli, env, *args, **kwargs):
        raise KiroCliError("kiro-cli whoami timed out after 20s")

    monkeypatch.setattr(switcher, "whoami", broken)

    result = go(w, target="2")

    assert result.switched is True
    assert any("whoami" in warning for warning in result.warnings)


def test_st_003_ac_7_a_whoami_that_disagrees_after_the_switch_warns_and_never_rolls_back(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    state = {"n": 0}

    def whoami(cli, env, *args, **kwargs):
        state["n"] += 1
        email = "a@example.com" if state["n"] == 1 else "someone-else@example.com"
        return WhoAmI("IamIdentityCenter", "https://a.example.invalid/start/#/", "us-east-2", email)

    monkeypatch.setattr(switcher, "whoami", whoami)

    result = go(w, target="2")

    assert result.switched is True
    assert any("someone-else@example.com" in warning for warning in result.warnings)
    assert live_rows(w) == sample_rows("b")


def test_st_003_ac_7_kswap_never_runs_kiro_cli_logout(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)

    go(w, target="2")
    go(w, target="3")

    seen = [call["argv"] for call in calls(w.cli_dir)]
    assert seen and all(argv[0] == "whoami" for argv in seen)
    assert not any("logout" in argv for argv in seen)


# --- secrets never show up in what the switch returns ------------------------------------------------


def test_st_003_ac_1_result_and_warnings_never_contain_token_values(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    kirodb.swap_account_rows(w.db, lambda cur: rows_for("a", expires_at="2020-01-01T00:00:00Z"))  # older: warning path
    monkeypatch.setattr(switcher, "running_pids", lambda cli: [1])

    text = json.dumps(go(w, target="2").to_dict())

    assert "FAKE-ACCESS" not in text and "FAKE-REFRESH" not in text and "client_secret" not in text


# --- edge cases of the rules above -----------------------------------------------------------------


def test_st_003_ac_2_a_live_token_without_a_readable_expires_at_is_not_saved(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    live = rows_for("a")
    token = json.loads(live.auth_kv["kirocli:odic:token"])
    del token["expires_at"]
    kirodb.swap_account_rows(w.db, lambda cur: replace(live, auth_kv={**live.auth_kv, "kirocli:odic:token": json.dumps(token)}))
    slot_before = slot_bytes(w, 1)

    result = go(w, target="2")

    assert slot_bytes(w, 1) == slot_before
    assert any("expires_at" in warning for warning in result.warnings)


def test_st_003_ac_2_a_failed_roster_update_after_a_write_back_puts_the_old_slot_back(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    relogin = replace(sample_rows("a-relogin"), state=dict(sample_rows("a").state))
    kirodb.swap_account_rows(w.db, lambda cur: relogin)
    db_before = {t: dump(w.db, t) for t in ("auth_kv", "state")}

    def boom(roster):
        raise OSError("disk full")

    monkeypatch.setattr(w.store, "save", boom)
    with pytest.raises(OSError):
        go(w, target="2")

    assert w.store.read_slot(w.store.load().accounts[1]) == sample_rows("a")  # the old login, under the old fingerprint
    assert {t: dump(w.db, t) for t in ("auth_kv", "state")} == db_before


def test_st_003_ac_1_rotation_skips_an_account_whose_slot_file_is_missing(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    (w.root / "credentials" / f"{w.store.load().accounts[2].id}.json").unlink()

    result = go(w)

    assert result.to.number == 3
    assert live_rows(w) == sample_rows("c")


def test_st_003_ac_5_a_forced_switch_to_rows_already_in_place_reports_already_active(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)

    result = go(w, target="1", force=True)

    assert_noop(result, "already-active")
    assert w.store.list_unclaimed() == []


# --- ST-003/AC-3 and AC-2: the proof of the owner uses a whoami that still describes the live login ---


def _login_changes_right_after_whoami(w: World, monkeypatch, new_login: AccountRows) -> None:
    real_whoami = switcher.whoami

    def whoami_then_the_login_changes(cli, env, *args, **kwargs):
        seen = real_whoami(cli, env, *args, **kwargs)  # described the login that was live when asked
        kirodb.swap_account_rows(w.db, lambda cur: new_login)
        return seen

    monkeypatch.setattr(switcher, "whoami", whoami_then_the_login_changes)


def test_st_003_ac_3_a_whoami_that_is_stale_never_proves_the_owner_of_another_login(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    slot_a = slot_bytes(w, 1)
    foreign = rows_for("x", expires_at="2031-01-01T00:00:00.000000000Z")
    _login_changes_right_after_whoami(w, monkeypatch, foreign)

    result = go(w, target="2")

    assert slot_bytes(w, 1) == slot_a  # X's login was not written over account 1's saved login
    assert result.reason == "unmanaged-account" and result.switched is False
    assert live_rows(w) == foreign and w.store.load().accounts[1].fingerprint == sample_rows("a").fingerprint


def test_st_003_ac_3_a_stale_whoami_still_leaves_the_owner_provable_by_fingerprint(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    _login_changes_right_after_whoami(w, monkeypatch, rows_for("c"))  # account 3's own login became the live one

    result = go(w, target="2")

    assert result.switched is True and result.from_.number == 3
    assert w.store.read_slot(w.store.load().accounts[3]) == sample_rows("c")


def test_st_003_ac_2_a_token_refresh_between_whoami_and_the_lock_keeps_the_email_proof(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    relogin = relogin_rows("a")  # same account, new client_id: only e-mail + start URL can prove it
    kirodb.swap_account_rows(w.db, lambda cur: relogin)
    token_key = "kirocli:odic:token"
    newer_token = rows_for("a", expires_at="2031-01-01T00:00:00.000000000Z").auth_kv[token_key]
    refreshed = replace(relogin, auth_kv={**relogin.auth_kv, token_key: newer_token})
    _login_changes_right_after_whoami(w, monkeypatch, refreshed)

    result = go(w, target="2")

    assert result.switched is True and result.from_.number == 1
    saved = w.store.read_slot(w.store.load().accounts[1])
    assert saved == refreshed  # the refreshed token of the same login was saved back


# --- DD-3 for a login without a start URL (social / external IdP) ----------------------------------


def _social_world(tmp_path, monkeypatch) -> World:
    w = make_world(tmp_path, monkeypatch, tags=("a", "b"), live=None, whoami_tag="a")
    accounts_ = {n: replace(a, token_type="social", fingerprint=None, start_url=None) for n, a in w.store.load().accounts.items()}
    roster = replace(w.store.load(), accounts=accounts_)
    w.store.save(roster)
    for number, tag in ((1, "a"), (2, "b")):
        w.store.write_slot(accounts_[number].id, sample_rows(tag, ttype="social"))
    kirodb.swap_account_rows(w.db, lambda cur: sample_rows("a", ttype="social"))
    (w.cli_dir / "config.json").write_text(json.dumps({
        "whoami": {"stdout": json.dumps({"accountType": "Google", "email": "a@example.com"}) + "\n"},
        "version": {"stdout": "kiro-cli 3.13.0\n"},
    }))
    return w


def test_st_003_ac_2_a_social_login_without_a_start_url_is_proven_by_its_email_and_written_back(tmp_path, monkeypatch):
    w = _social_world(tmp_path, monkeypatch)
    live = sample_rows("a", ttype="social")
    token_key = "kirocli:social:token"
    refreshed = replace(live, auth_kv={token_key: live.auth_kv[token_key].replace("FAKE-ACCESS-a", "FAKE-ACCESS-a-REFRESHED")})
    kirodb.swap_account_rows(w.db, lambda cur: refreshed)

    result = go(w, target="2")

    assert result.reason != "unmanaged-account" and result.switched is True
    assert w.store.read_slot(w.store.load().accounts[1]) == refreshed


# --- ST-003/AC-1: rotate, best and next-available start from the owner of the live login --------------


@pytest.mark.parametrize("strategy", ["rotate", "best", "next-available"])
def test_st_003_ac_1_a_stale_active_does_not_decide_where_the_strategy_starts(tmp_path, monkeypatch, strategy):
    w = make_world(tmp_path, monkeypatch, live=sample_rows("b"), active=1, whoami_tag="b")  # kiro-cli holds account 2
    now = datetime.now(timezone.utc).isoformat()
    usages = {n: Usage(status="ok", used=10 * n, limit=1000, fetched_at=now, semantics="used") for n in (1, 2, 3)}

    result = go(w, strategy=strategy, usages=usages)

    assert result.switched is True and result.from_.number == 2
    assert result.to.number != 2 and live_rows(w) == sample_rows("abc"[result.to.number - 1])
    assert w.store.load().active == result.to.number


def test_st_003_ac_5_a_noop_names_the_owner_of_the_live_login_as_the_current_account(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b"), live=sample_rows("b"), active=1, whoami_tag="b")
    (w.root / "credentials" / f"{w.store.load().accounts[1].id}.json").unlink()  # nothing switchable but the live one

    result = go(w)

    assert result.switched is False and result.from_.number == 2


# --- ST-003/AC-1: --force to the account that is already live changes nothing ----------------------


def test_st_003_ac_1_force_to_the_account_that_is_already_live_never_swaps_in_an_older_token(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    fresher = rows_for("a", expires_at="2031-01-01T00:00:00.000000000Z")  # kiro-cli refreshed account 1's token
    kirodb.swap_account_rows(w.db, lambda cur: fresher)

    result = go(w, target="1", force=True)

    assert_noop(result, "already-active")
    assert live_rows(w) == fresher and w.store.list_unclaimed() == []
    assert not paths.backups_dir().exists()


# --- ST-003/AC-1: the unclaimed cap is announced -----------------------------------------------------


def test_st_003_ac_1_a_forced_switch_that_pushes_out_an_unclaimed_login_says_so(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    kirodb.swap_account_rows(w.db, lambda cur: sample_rows("x"))  # nobody owns it: --force keeps it in unclaimed
    ids = [w.store.stash_unclaimed(sample_rows(f"old{i}")) for i in range(5)]

    result = go(w, target="2", force=True)

    gone = [i for i in ids if i not in {u["id"] for u in w.store.list_unclaimed()}]
    assert len(gone) == 1
    assert f"unclaimed login {gone[0]} was dropped to keep 5" in result.warnings


# --- ST-003/AC-1: backups_keep reaches the database layer, `active` is saved after the COMMIT ------------


def test_st_003_ac_1_backups_keep_is_handed_to_the_database_swap(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    seen = {}
    real = switcher.swap_account_rows
    monkeypatch.setattr(switcher, "swap_account_rows", lambda *a, **k: (seen.update(k), real(*a, **k))[1])

    go(w, target="2", backups_keep=9)

    assert seen["backups_keep"] == 9


def test_st_003_ac_1_a_failed_save_of_active_after_the_commit_is_a_warning_and_the_switch_stands(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    real_save = Store.save

    def refuse_active(self, roster):
        if roster.active == 2:
            raise OSError("disk full")
        return real_save(self, roster)

    monkeypatch.setattr(Store, "save", refuse_active)

    result = go(w, target="2")

    assert result.switched is True and live_rows(w) == sample_rows("b")
    assert any("could not be updated" in warning and "repairs it" in warning for warning in result.warnings)
    monkeypatch.setattr(Store, "save", real_save)
    assert w.store.load().active == 1  # stale, and the next command goes by the live login's fingerprint
    assert go(w).from_.number == 2


# --- ST-003/AC-1: two kswap never switch at the same time -------------------------------------------------


def test_st_003_ac_1_the_swap_runs_while_the_kswap_file_lock_is_held(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    held = {"now": False, "at_swap": None, "at_save": []}

    class Spy(locking.FileLock):
        def __enter__(self):
            held["now"] = True
            return super().__enter__()

        def __exit__(self, *exc_info):
            held["now"] = False
            return super().__exit__(*exc_info)

    real_swap, real_save = switcher.swap_account_rows, Store.save
    monkeypatch.setattr(switcher, "FileLock", Spy)
    monkeypatch.setattr(switcher, "swap_account_rows", lambda *a, **k: (held.__setitem__("at_swap", held["now"]), real_swap(*a, **k))[1])
    monkeypatch.setattr(Store, "save", lambda self, roster: (held["at_save"].append(held["now"]), real_save(self, roster))[1])

    go(w, target="2")

    assert held["at_swap"] is True and held["at_save"] == [True]


def test_st_003_ac_1_a_second_kswap_waits_for_the_lock_and_changes_nothing_meanwhile(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    before = {t: dump(w.db, t) for t in ("auth_kv", "state")}
    monkeypatch.setattr(switcher, "FileLock", lambda path: locking.FileLock(path, timeout=0.2))

    with locking.FileLock(paths.lock_file()):
        with pytest.raises(locking.LockTimeout):
            go(w, target="2")

    assert {t: dump(w.db, t) for t in ("auth_kv", "state")} == before


# --- ST-003/AC-1: hard kills (os._exit: no finally, no except runs) at the three dangerous points -------
# Each test shows the final state of database | slot | roster.


def _kill_in_child(action) -> int:
    pid = os.fork()
    if pid == 0:
        try:
            action()
        finally:
            os._exit(0)  # the child never returns into pytest
    _, status = os.waitpid(pid, 0)
    return os.WEXITSTATUS(status)


def _state(w: World):
    roster = w.store.load()
    slots = {n: json.loads((w.root / "credentials" / f"{a.id}.json").read_text())["rows"] for n, a in roster.accounts.items()}
    return live_rows(w), slots, roster


def test_st_003_ac_1_kill_before_the_commit_leaves_database_slots_and_roster_as_they_were(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    live0, slots0, roster0 = _state(w)
    monkeypatch.setattr(kirodb, "_commit", lambda *a, **k: os._exit(9))

    assert _kill_in_child(lambda: go(w, target="2")) == 9

    monkeypatch.undo()
    monkeypatch.setattr(switcher, "running_pids", lambda cli: [])
    live1, slots1, roster1 = _state(w)  # banco = login vivo | slot 1 = login vivo | active = 1
    assert (live1, slots1, roster1.active) == (live0, slots0, roster0.active) and roster1.active == 1


def test_st_003_ac_1_kill_after_the_commit_before_active_is_saved_then_rotate_leaves_the_live_account(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    real_save = Store.save

    def die_on_active(self, roster):
        if roster.active == 2:
            os._exit(9)
        return real_save(self, roster)

    monkeypatch.setattr(Store, "save", die_on_active)
    assert _kill_in_child(lambda: go(w, target="2")) == 9
    monkeypatch.setattr(Store, "save", real_save)

    live, slots, roster = _state(w)  # banco = conta 2 | slot 1 = login antigo da conta 1 | active = 1 (velho)
    assert live == sample_rows("b") and slots[1] == sample_rows("a").to_dict() and roster.active == 1
    result = go(w)  # the interrupted command again, no target: it must leave account 2
    assert result.switched is True and result.from_.number == 2 and result.to.number == 3
    assert w.store.load().active == 3


def test_kill_between_the_write_back_and_the_roster_save_repairs_itself_on_the_next_command(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    relogin = relogin_rows("a")
    kirodb.swap_account_rows(w.db, lambda cur: relogin)
    monkeypatch.setattr(Store, "save", lambda self, roster: os._exit(9))
    assert _kill_in_child(lambda: go(w, target="2")) == 9
    monkeypatch.undo()
    monkeypatch.setenv("KSWAP_HOME", str(w.root))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))

    assert w.store.repair_pending() == [1]

    assert w.store.load().accounts[1].fingerprint == relogin.fingerprint
    assert go(w, target="2").switched is True  # no `kswap add` needed


def test_st_003_ac_2_kill_between_the_write_back_and_the_roster_save_names_the_repair_and_add_repairs_it(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    relogin = relogin_rows("a")  # same account, new client_id: the roster must follow the slot
    kirodb.swap_account_rows(w.db, lambda cur: relogin)
    real_save = Store.save
    monkeypatch.setattr(Store, "save", lambda self, roster: os._exit(9))
    assert _kill_in_child(lambda: go(w, target="2")) == 9
    monkeypatch.setattr(Store, "save", real_save)

    live, slots, roster = _state(w)  # banco = login vivo (F2) | slot 1 = F2 | roster = F1
    assert live == relogin and slots[1] == relogin.to_dict()
    assert roster.accounts[1].fingerprint != relogin.fingerprint
    with pytest.raises(StoreError, match=r"kswap add.*kswap login 1"):
        go(w, target="2")
    assert live_rows(w) == relogin  # the refusal changed nothing

    accounts.add_account(w.store, w.cli, w.env)  # the repair the message names, while logged in to that account

    assert w.store.load().accounts[1].fingerprint == relogin.fingerprint
    assert go(w, target="2").switched is True
