"""ST-007/AC-2: export writes 0600 JSON ('-' needs --print-secrets); import validates everything
first, allowlists keys, and skips existing accounts unless --force."""

import fcntl
import io
import json
import os
import stat
from pathlib import Path

import pytest
from helpers_data import bundle, entry, make_store, write_bundle
from helpers_foundation import make_rows

from kiro_swap import transfer
from kiro_swap.exceptions import ConfigError, LockTimeout, StoreError, ValidationError
from kiro_swap.locking import FileLock
from kiro_swap.store import Store


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "root"))


@pytest.fixture
def st(tmp_path):
    return make_store(tmp_path / "root", 2, aliases={2: "work"})


@pytest.fixture
def empty(tmp_path):
    return Store(tmp_path / "root")


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def _slot_files(store):
    folder = store.root / "credentials"
    return sorted(p.name for p in folder.glob("*.json")) if folder.is_dir() else []


# --- export -----------------------------------------------------------------------


def test_st_007_ac_2_export_writes_the_envelope_with_every_account_and_its_rows(st, tmp_path):
    out = tmp_path / "out" / "export.json"
    out.parent.mkdir()
    summary = transfer.export_accounts(st, out)
    data = json.loads(out.read_text())
    assert data["schemaVersion"] == 1 and data["exportedAt"]
    first, second = data["accounts"]
    assert (first["number"], first["email"], first["fingerprint"]) == (1, "user1@example.com", make_rows("client-1").fingerprint)
    assert first["rows"] == make_rows("client-1").to_dict()
    assert second["alias"] == "work" and second["tokenType"] == "odic"
    assert "id" not in first  # the slot id is local to this machine
    assert (summary.count, summary.path, summary.warning) == (2, str(out), None)


def test_st_007_ac_2_export_file_is_mode_0600_even_over_a_looser_existing_file(st, tmp_path):
    out = tmp_path / "export.json"
    out.write_text("old")
    out.chmod(0o644)
    transfer.export_accounts(st, out)
    assert _mode(out) == 0o600
    assert json.loads(out.read_text())["schemaVersion"] == 1
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_st_007_ac_2_export_never_writes_through_a_symlink(st, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("precious")
    link = tmp_path / "export.json"
    link.symlink_to(victim)
    with pytest.raises(ValidationError, match="symlink"):
        transfer.export_accounts(st, link)
    assert victim.read_text() == "precious"


def test_st_007_ac_2_export_to_stdout_without_print_secrets_is_refused_and_prints_nothing(st):
    stream = io.StringIO()
    for dash in ("-", None):
        with pytest.raises(ValidationError, match="--print-secrets"):
            transfer.export_accounts(st, dash, stdout=stream)
    assert stream.getvalue() == ""


def test_st_007_ac_2_export_to_stdout_with_print_secrets_prints_and_returns_a_warning(st):
    stream = io.StringIO()
    summary = transfer.export_accounts(st, "-", print_secrets=True, stdout=stream)
    assert json.loads(stream.getvalue())["accounts"][0]["rows"] == make_rows("client-1").to_dict()
    assert summary.path is None and summary.count == 2
    assert "credentials" in summary.warning and "stdout" in summary.warning
    assert "FAKE-ACCESS" not in summary.warning


def test_st_007_ac_2_export_one_account_by_target(st, tmp_path):
    out = tmp_path / "one.json"
    summary = transfer.export_accounts(st, out, account="work")
    assert [a["number"] for a in json.loads(out.read_text())["accounts"]] == [2]
    assert summary.count == 1


def test_st_007_ac_2_export_unknown_target_or_no_accounts_is_an_error_and_writes_no_file(st, empty, tmp_path):
    out = tmp_path / "x.json"
    with pytest.raises(ConfigError):
        transfer.export_accounts(st, out, account="nobody")
    (st.root / "sequence.json").unlink()
    with pytest.raises(ConfigError, match="no accounts"):
        transfer.export_accounts(empty, out)
    assert not out.exists()


def test_st_007_ac_2_export_with_a_missing_slot_file_fails_before_writing_anything(st, tmp_path):
    (st.root / "credentials" / "00000002.json").unlink()
    out = tmp_path / "x.json"
    with pytest.raises(StoreError):
        transfer.export_accounts(st, out)
    assert not out.exists()


def test_st_007_ac_2_export_to_an_unwritable_path_is_a_validation_error(st, tmp_path):
    with pytest.raises(ValidationError, match="cannot write"):
        transfer.export_accounts(st, tmp_path / "no-such-dir" / "x.json")


# --- import: the happy paths ---------------------------------------------------------


def test_st_007_ac_2_export_then_import_into_a_fresh_store_restores_the_accounts(st, empty, tmp_path, monkeypatch):
    out = tmp_path / "export.json"
    transfer.export_accounts(st, out)
    for path in list(st.root.rglob("*")):
        if path.is_file():
            path.unlink()  # the "other machine" starts empty
    summary = transfer.import_accounts(empty, out)
    roster = empty.load()
    assert (summary.added, summary.updated, summary.skipped) == ((1, 2), (), ())
    assert [roster.accounts[n].email for n in roster.sequence] == ["user1@example.com", "user2@example.com"]
    assert roster.accounts[2].alias == "work"
    assert roster.accounts[1].fingerprint == make_rows("client-1").fingerprint
    assert empty.read_slot(roster.accounts[2]) == make_rows("client-2")
    assert all(_mode(empty.root / "credentials" / name) == 0o600 for name in _slot_files(empty))


def test_st_007_ac_2_import_gives_new_accounts_fresh_numbers_and_ids(st, tmp_path):
    ids_before = {a.id for a in st.load().accounts.values()}
    path = write_bundle(tmp_path / "in.json", bundle(entry(1, "client-9", email="new@example.com")))
    summary = transfer.import_accounts(st, path)
    roster = st.load()
    assert summary.added == (3,)
    assert roster.sequence == (1, 2, 3) and roster.active == 1
    assert roster.accounts[3].id not in ids_before


def test_st_007_ac_2_import_does_not_reuse_the_hole_left_by_a_removed_account(st, tmp_path):
    roster = st.load()
    from dataclasses import replace

    gone = {n: a for n, a in roster.accounts.items() if n != 1}
    st.save(replace(roster, active=2, sequence=(2,), accounts=gone))
    path = write_bundle(tmp_path / "in.json", bundle(entry(5, "client-9")))
    assert transfer.import_accounts(st, path).added == (3,)


# --- import: existing accounts ---------------------------------------------------------


def test_st_007_ac_2_import_without_force_skips_an_account_with_the_same_fingerprint(st, tmp_path):
    before = st.read_slot(st.load().accounts[1])
    changed = entry(1, "client-1")
    changed["rows"]["state"]["auth.idc.region"] = "eu-west-1"
    path = write_bundle(tmp_path / "in.json", bundle(changed))
    summary = transfer.import_accounts(st, path)
    assert (summary.added, summary.updated, summary.skipped) == ((), (), (1,))
    assert st.read_slot(st.load().accounts[1]) == before
    assert _slot_files(st) == ["00000001.json", "00000002.json"]


def test_st_007_ac_2_import_without_force_skips_an_account_with_the_same_email_and_start_url(st, tmp_path):
    other_login = entry(1, "client-77")  # same e-mail and start URL as account 1, other registration
    path = write_bundle(tmp_path / "in.json", bundle(other_login))
    summary = transfer.import_accounts(st, path)
    assert summary.skipped == (1,) and summary.added == ()
    assert len(st.load().accounts) == 2


def test_st_007_ac_2_import_with_force_overwrites_only_the_slot_and_keeps_number_and_alias(st, tmp_path):
    old = st.load().accounts[2]
    replacement = entry(2, "client-77", alias="other", priority=9)
    path = write_bundle(tmp_path / "in.json", bundle(replacement))
    summary = transfer.import_accounts(st, path, force=True)
    now = st.load().accounts[2]
    assert (summary.added, summary.updated, summary.skipped) == ((), (2,), ())
    assert (now.number, now.id, now.alias, now.priority) == (2, old.id, "work", 0)
    assert now.fingerprint == make_rows("client-77").fingerprint
    assert st.read_slot(now) == make_rows("client-77")
    assert len(st.load().accounts) == 2


# --- import: all or nothing ------------------------------------------------------------


def test_st_007_ac_2_a_bad_slot_at_the_end_of_the_file_writes_none_of_the_good_ones(empty, tmp_path):
    bad = entry(3, "client-3")
    bad["rows"]["auth_kv"]["kirocli:odic:token"] = "not json"
    path = write_bundle(tmp_path / "in.json", bundle(entry(1), entry(2), bad))
    with pytest.raises(ValidationError, match="account #3"):
        transfer.import_accounts(empty, path)
    assert not (empty.root / "sequence.json").exists()
    assert _slot_files(empty) == []


def _bad(mutator):
    data = bundle(entry(1), entry(2))
    mutator(data)
    return data


INVALID = {
    "wrong version": bundle(entry(1), schemaVersion=2),
    "bool version": bundle(entry(1), schemaVersion=True),
    "no accounts key": {"schemaVersion": 1},
    "accounts not a list": bundle(entry(1), accounts={}),
    "empty accounts": bundle(),
    "not an object": [],
    "entry not an object": bundle("x"),
    "email missing": bundle({**entry(1), "email": ""}),
    "email not text": bundle({**entry(1), "email": 5}),
    "start url not text": bundle({**entry(1), "startUrl": 5}),
    "rows missing": bundle({**entry(1), "rows": None}),
    "rows unknown group": bundle({**entry(1), "rows": {**entry(1)["rows"], "history": {}}}),
    "rows value not text": bundle({**entry(1), "rows": {"auth_kv": {"kirocli:odic:token": 5}, "state": {}}}),
    "auth_kv key off the allowlist": _bad(lambda d: d["accounts"][1]["rows"]["auth_kv"].update({"kirocli:telemetry": "{}"})),
    "state key off the allowlist": _bad(lambda d: d["accounts"][1]["rows"]["state"].update({"telemetryClientId": "x"})),
    "start url not https": _bad(lambda d: d["accounts"][1]["rows"]["state"].update({"auth.idc.start-url": "http://x.invalid"})),
    "region not a region": _bad(lambda d: d["accounts"][1]["rows"]["state"].update({"auth.idc.region": "nowhere"})),
    "fingerprint mismatch": bundle({**entry(1), "fingerprint": "0123456789abcdef"}),
    "fingerprint missing but registration present": bundle({**entry(1), "fingerprint": None}),
    "token type mismatch": bundle({**entry(1), "tokenType": "social"}),
    "no token in rows": bundle({**entry(1), "rows": {"auth_kv": {}, "state": {}}, "fingerprint": None}),
    "alias invalid": bundle({**entry(1), "alias": "Bad Alias!"}),
    "alias numeric": bundle({**entry(1), "alias": "42"}),
    "alias twice in the file": bundle(entry(1, alias="same"), entry(2, alias="same")),
    "email with a space": bundle({**entry(1), "email": "a b@c.d"}),
    "email with a no-break space": bundle({**entry(1), "email": "a\u00a0b@c.d"}),
    "email with a tab": bundle({**entry(1), "email": "a\tb@c.d"}),
    "same fingerprint twice": bundle(entry(1), entry(2, "client-1")),
    "same email and url twice": bundle(entry(1), entry(2, email="user1@example.com")),
    "priority out of range": bundle({**entry(1), "priority": 5000}),
    "threshold out of range": bundle({**entry(1), "threshold": 10}),
    "disabled not a bool": bundle({**entry(1), "disabled": "yes"}),
}


@pytest.mark.parametrize("data", INVALID.values(), ids=INVALID.keys())
def test_st_007_ac_2_import_refuses_an_invalid_file_and_writes_nothing(empty, tmp_path, data):
    path = write_bundle(tmp_path / "in.json", data)
    with pytest.raises(ValidationError):
        transfer.import_accounts(empty, path)
    assert not (empty.root / "sequence.json").exists()
    assert _slot_files(empty) == []


@pytest.mark.parametrize("email", ["o'brien@example.com", "a&b=c@example.com", "jos\u00e9@example.com", "x@y.z$(touch${IFS}/tmp/p)", "a`id`@b.c"])
def test_import_accepts_the_e_mails_that_add_accepts_and_an_export_round_trips(empty, tmp_path, email):
    """The allowlist of plain words is for shell completion only: a file kswap wrote must be one it can read."""
    path = write_bundle(tmp_path / "in.json", bundle({**entry(1), "email": email}))
    transfer.import_accounts(empty, path)
    assert [a.email for a in empty.load().accounts.values()] == [email]
    out = tmp_path / "out.json"
    transfer.export_accounts(empty, out)
    other = Store(tmp_path / "other")
    transfer.import_accounts(other, out)
    assert [a.email for a in other.load().accounts.values()] == [email]


@pytest.mark.parametrize("text", ["", "{not json", "null"])
def test_st_007_ac_2_import_refuses_a_file_that_is_not_json_or_not_an_object(empty, tmp_path, text):
    with pytest.raises(ValidationError):
        transfer.import_accounts(empty, write_bundle(tmp_path / "in.json", text))


def test_st_007_ac_2_import_of_a_missing_file_is_a_validation_error(empty, tmp_path):
    with pytest.raises(ValidationError, match="cannot read"):
        transfer.import_accounts(empty, tmp_path / "missing.json")


def test_st_007_ac_2_import_alias_taken_by_an_existing_account_aborts_before_any_write(st, tmp_path):
    path = write_bundle(tmp_path / "in.json", bundle(entry(8, "client-8"), entry(9, "client-9", alias="work")))
    with pytest.raises(ValidationError, match="work"):
        transfer.import_accounts(st, path)
    assert len(st.load().accounts) == 2
    assert _slot_files(st) == ["00000001.json", "00000002.json"]


def test_st_007_ac_2_validation_errors_name_keys_but_never_secret_values(empty, tmp_path):
    bad = entry(1)
    bad["rows"]["auth_kv"]["kirocli:odic:token"] = "FAKE-SECRET-VALUE-not-json"
    with pytest.raises(ValidationError) as err:
        transfer.import_accounts(empty, write_bundle(tmp_path / "in.json", bundle(bad)))
    assert "kirocli:odic:token" in str(err.value)
    assert "FAKE-SECRET-VALUE" not in str(err.value)


# --- import: locking --------------------------------------------------------------------


def test_st_007_ac_2_import_reads_and_writes_the_roster_while_holding_the_lock(tmp_path, monkeypatch):
    seen = []

    class Watching(Store):
        def _lock_held(self):
            fd = os.open(self.root / ".lock", os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return False
            except BlockingIOError:
                return True
            finally:
                os.close(fd)

        def load(self):
            seen.append(("load", self._lock_held()))
            return super().load()

        def save(self, roster):
            seen.append(("save", self._lock_held()))
            super().save(roster)

    store = Watching(tmp_path / "root")
    summary = transfer.import_accounts(store, write_bundle(tmp_path / "in.json", bundle(entry(1))))
    assert [op for op, _ in seen] == ["load", "save"]
    assert all(held for _, held in seen)  # both the read and the write ran under the lock
    assert len(summary.added) == 1


def test_st_007_ac_2_import_gives_up_when_another_kswap_holds_the_lock_and_writes_nothing(empty, tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, "FileLock", lambda path: FileLock(path, timeout=0.2))
    path = write_bundle(tmp_path / "in.json", bundle(entry(1)))
    with FileLock(empty.root / ".lock"):
        with pytest.raises(LockTimeout):
            transfer.import_accounts(empty, path)
    assert _slot_files(empty) == []


# --- export of the active account carries the login kiro-cli holds now -------------------


def _live_db(tmp_path, rows):
    from helpers_db import make_db

    return make_db(tmp_path / "live.sqlite3", rows)


def _exported_rows(st, tmp_path, kiro_db, *, account=None):
    out = tmp_path / "x.json"
    transfer.export_accounts(st, out, account=account, kiro_db=kiro_db)
    return {a["number"]: a["rows"] for a in json.loads(out.read_text())["accounts"]}


def test_st_007_ac_2_export_of_the_active_account_uses_the_fresher_live_login(st, tmp_path):
    fresher = make_rows("client-1", expires_at="2031-06-06T00:00:00Z")
    got = _exported_rows(st, tmp_path, _live_db(tmp_path, fresher))
    assert got[1] == fresher.to_dict()
    assert got[2] == st.read_slot(st.load().accounts[2]).to_dict()  # not the active one: its slot


def test_st_007_ac_2_export_takes_the_live_login_when_it_expires_exactly_as_the_slot(st, tmp_path):
    live = make_rows("client-1")
    live = live.__class__(auth_kv=live.auth_kv, state={**live.state, "auth.idc.region": "eu-west-1"})
    assert _exported_rows(st, tmp_path, _live_db(tmp_path, live))[1] == live.to_dict()


@pytest.mark.parametrize("live", [
    make_rows("client-1", expires_at="2020-01-01T00:00:00Z"),   # older than the slot
    make_rows("client-9", expires_at="2031-06-06T00:00:00Z"),   # another registration (not this account)
    make_rows("client-1", expires_at="not a date"),             # unreadable expiry
], ids=["older", "other account", "unreadable expiry"])
def test_st_007_ac_2_export_keeps_the_slot_when_the_live_login_is_older_or_not_this_account(st, tmp_path, live):
    got = _exported_rows(st, tmp_path, _live_db(tmp_path, live))
    assert got[1] == st.read_slot(st.load().accounts[1]).to_dict()


def test_st_007_ac_2_export_falls_back_to_the_slot_when_the_database_is_missing_or_not_a_database(st, tmp_path):
    slot = st.read_slot(st.load().accounts[1]).to_dict()
    missing = tmp_path / "nope.sqlite3"
    assert _exported_rows(st, tmp_path, missing)[1] == slot
    assert not missing.exists()  # reading never creates the database
    junk = tmp_path / "junk.sqlite3"
    junk.write_bytes(b"this is not sqlite" * 50)
    assert _exported_rows(st, tmp_path, junk)[1] == slot


def test_st_007_ac_2_export_never_writes_to_the_kiro_database(st, tmp_path):
    db = _live_db(tmp_path, make_rows("client-1", expires_at="2031-06-06T00:00:00Z"))
    before = db.read_bytes()
    _exported_rows(st, tmp_path, db)
    assert db.read_bytes() == before and sorted(p.name for p in tmp_path.glob("live*")) == ["live.sqlite3"]


def test_st_007_ac_2_export_without_a_roster_active_account_reads_only_slots(st, tmp_path):
    from dataclasses import replace

    st.save(replace(st.load(), active=None))
    fresher = make_rows("client-1", expires_at="2031-06-06T00:00:00Z")
    got = _exported_rows(st, tmp_path, _live_db(tmp_path, fresher))
    assert got[1] == st.read_slot(st.load().accounts[1]).to_dict()


# --- import: what it reads and how much ---------------------------------------------------


def test_st_007_ac_2_import_refuses_a_file_that_is_not_regular_without_reading_it(empty):
    for special in ("/dev/zero", "/dev/null"):
        with pytest.raises(ValidationError, match="not a regular file"):
            transfer.import_accounts(empty, Path(special))


def test_st_007_ac_2_import_refuses_a_fifo_without_waiting_for_a_writer(empty, tmp_path):
    fifo = tmp_path / "pipe.json"
    os.mkfifo(fifo)
    with pytest.raises(ValidationError, match="not a regular file"):
        transfer.import_accounts(empty, fifo)


def test_st_007_ac_2_import_refuses_a_file_over_the_size_cap_and_reads_no_more_than_the_cap(empty, tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, "MAX_IMPORT_BYTES", 100)
    big = tmp_path / "big.json"
    big.write_text(" " * 101 + json.dumps(bundle(entry(1))))
    with pytest.raises(ValidationError, match="larger than"):
        transfer.import_accounts(empty, big)
    fits = write_bundle(tmp_path / "fits.json", bundle(entry(1)))
    monkeypatch.setattr(transfer, "MAX_IMPORT_BYTES", fits.stat().st_size)
    assert transfer.import_accounts(empty, fits).added == (1,)  # exactly at the cap is allowed


def test_st_007_ac_2_import_of_a_directory_or_missing_file_or_binary_is_a_validation_error(empty, tmp_path):
    binary = tmp_path / "b.json"
    binary.write_bytes(b"\xff\xfe\x00")
    for target in (tmp_path, tmp_path / "missing.json", binary):
        with pytest.raises(ValidationError):
            transfer.import_accounts(empty, target)
    with pytest.raises(ValidationError, match="not valid JSON"):
        transfer.import_accounts(empty, write_bundle(tmp_path / "j.json", "{nope"))


# --- import --force keeps a copy of what it replaces ----------------------------------------


def test_st_007_ac_2_force_import_keeps_a_copy_of_the_login_it_overwrites(st, tmp_path):
    old = st.read_slot(st.load().accounts[1])
    src = write_bundle(tmp_path / "f.json", bundle(entry(1, client="new-1")))
    transfer.import_accounts(st, src, force=True)
    kept = [json.loads(p.read_text())["rows"] for p in (st.root / "unclaimed").glob("*.json")]
    assert len(kept) == 1
    assert kept[0]["auth_kv"] == dict(old.auth_kv)
    assert st.read_slot(st.load().accounts[1]).fingerprint == make_rows("new-1").fingerprint


def test_st_007_ac_2_force_import_of_the_same_login_adds_no_copy_and_a_broken_slot_does_not_stop_it(st, tmp_path):
    same = write_bundle(tmp_path / "same.json", bundle(entry(1)))
    assert transfer.import_accounts(st, same, force=True).updated == (1,)
    assert st.list_unclaimed() == []
    (st.root / "credentials" / "00000002.json").unlink()  # account 2's slot is gone: the import repairs it
    fix = write_bundle(tmp_path / "fix.json", bundle(entry(2)))
    assert transfer.import_accounts(st, fix, force=True).updated == (2,)
    assert st.list_unclaimed() == [] and st.read_slot(st.load().accounts[2]) == make_rows("client-2")


def test_st_007_ac_2_a_crash_between_forced_slot_writes_loses_no_login_and_the_same_import_repairs_it(st, tmp_path, monkeypatch):
    old = {n: st.read_slot(a) for n, a in st.load().accounts.items()}
    src = write_bundle(tmp_path / "f.json", bundle(entry(1, client="new-1"), entry(2, client="new-2")))
    real, calls = Store.write_slot, []

    def flaky(self, slot_id, rows):
        calls.append(slot_id)
        if len(calls) == 2:
            raise OSError("disk full")
        return real(self, slot_id, rows)

    monkeypatch.setattr(Store, "write_slot", flaky)
    with pytest.raises(OSError):
        transfer.import_accounts(st, src, force=True)
    monkeypatch.setattr(Store, "write_slot", real)
    kept = [json.loads(p.read_text())["rows"]["auth_kv"] for p in (st.root / "unclaimed").glob("*.json")]
    assert sorted(k["kirocli:odic:token"] for k in kept) == sorted(r.auth_kv["kirocli:odic:token"] for r in old.values())
    with pytest.raises(StoreError, match="fingerprint"):  # the documented half-way state
        st.read_slot(st.load().accounts[1])
    transfer.import_accounts(st, src, force=True)
    for acct in st.load().accounts.values():
        st.read_slot(acct)


def test_st_007_ac_2_the_repr_of_an_incoming_account_holds_no_token(tmp_path):
    items = transfer._read_file(write_bundle(tmp_path / "f.json", bundle(entry(1))))
    assert "FAKE-ACCESS" not in repr(items) and "FAKE-REFRESH" not in repr(items)
