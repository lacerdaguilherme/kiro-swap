"""ST-001/AC-2, AC-3, AC-4: roster (sequence.json), slots by immutable id, target resolution."""

import json
import os
import stat

import pytest
from helpers_foundation import make_account, make_roster, make_rows

from kiro_swap import store as store_mod
from kiro_swap.exceptions import AmbiguousAccount, ConfigError, StoreError, ValidationError
from kiro_swap.store import Roster, Store


@pytest.fixture
def st(tmp_path):
    return Store(tmp_path / "root")


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def _write_raw(st, text):
    st.root.mkdir(parents=True, exist_ok=True)
    (st.root / "sequence.json").write_text(text)


def _valid_raw(**over):
    data = {
        "schemaVersion": 1,
        "activeAccountNumber": 1,
        "lastUpdated": "2026-12-21T10:00:00Z",
        "sequence": [1],
        "accounts": {
            "1": {
                "email": "a@example.com", "startUrl": None, "region": None, "profileArn": None,
                "id": "aaaaaaaa", "fingerprint": None, "tokenType": "odic",
                "kiroCliVersion": None, "added": "2026-12-21T10:00:00Z",
            }
        },
    }
    data.update(over)
    return json.dumps(data)


# --- AC-2: unreadable roster is an error, never "no accounts" -------------------


def test_st_001_ac_2_missing_sequence_file_is_an_empty_roster(st):
    assert st.load() == Roster()


def test_st_001_ac_2_corrupt_sequence_raises_and_is_left_untouched(st):
    _write_raw(st, "{not json")
    with pytest.raises(StoreError, match="sequence.json"):
        st.load()
    assert (st.root / "sequence.json").read_text() == "{not json"


def test_st_001_ac_2_unknown_schema_version_raises(st):
    _write_raw(st, _valid_raw(schemaVersion=2))
    with pytest.raises(StoreError, match="schemaVersion"):
        st.load()


def test_st_001_ac_2_missing_schema_version_raises(st):
    data = json.loads(_valid_raw())
    del data["schemaVersion"]
    _write_raw(st, json.dumps(data))
    with pytest.raises(StoreError):
        st.load()


def test_st_001_ac_2_non_object_sequence_file_raises(st):
    _write_raw(st, "[]")
    with pytest.raises(StoreError):
        st.load()


def test_st_001_ac_2_unreadable_sequence_path_raises(st):
    (st.root / "sequence.json").mkdir(parents=True)  # a directory where the file should be
    with pytest.raises(StoreError):
        st.load()


@pytest.mark.parametrize(
    "over",
    [
        {"sequence": [1, 2]},  # 2 has no account
        {"sequence": []},  # account 1 not in the sequence
        {"sequence": [1, 1]},  # duplicate
        {"activeAccountNumber": 7},  # active is not an account
        {"accounts": {"x": {}}, "sequence": []},  # bad key
    ],
)
def test_st_001_ac_2_inconsistent_roster_raises(st, over):
    _write_raw(st, _valid_raw(**over))
    with pytest.raises(StoreError):
        st.load()


def test_st_001_ac_2_account_missing_a_required_field_raises(st):
    data = json.loads(_valid_raw())
    del data["accounts"]["1"]["email"]
    _write_raw(st, json.dumps(data))
    with pytest.raises(StoreError, match="email"):
        st.load()


def test_st_001_ac_2_duplicate_slot_ids_raise(st):
    data = json.loads(_valid_raw())
    data["accounts"]["2"] = dict(data["accounts"]["1"])
    data["sequence"] = [1, 2]
    _write_raw(st, json.dumps(data))
    with pytest.raises(StoreError, match="id"):
        st.load()


def test_st_001_ac_2_corrupt_slot_file_raises(st):
    acct = make_account(1, "aaaaaaaa")
    st.write_slot("aaaaaaaa", make_rows())
    (st.root / "credentials" / "aaaaaaaa.json").write_text("garbage")
    with pytest.raises(StoreError):
        st.read_slot(acct)


def test_st_001_ac_2_slot_with_unknown_schema_version_raises(st):
    st.write_slot("aaaaaaaa", make_rows())
    path = st.root / "credentials" / "aaaaaaaa.json"
    data = json.loads(path.read_text())
    data["schemaVersion"] = 9
    path.write_text(json.dumps(data))
    with pytest.raises(StoreError, match="schemaVersion"):
        st.read_slot(make_account(1, "aaaaaaaa"))


def test_st_001_ac_2_missing_slot_file_raises(st):
    with pytest.raises(StoreError, match="aaaaaaaa"):
        st.read_slot(make_account(1, "aaaaaaaa"))


def test_st_001_ac_2_slot_fingerprint_mismatch_raises(st):
    rows = make_rows("client-a")
    st.write_slot("aaaaaaaa", rows)
    wrong = make_account(1, "aaaaaaaa", fingerprint="0" * 16)
    with pytest.raises(StoreError, match="fingerprint"):
        st.read_slot(wrong)


def test_st_001_ac_2_slot_fingerprint_match_or_unset_reads_fine(st):
    rows = make_rows("client-a")
    st.write_slot("aaaaaaaa", rows)
    assert st.read_slot(make_account(1, "aaaaaaaa", fingerprint=rows.fingerprint)) == rows
    assert st.read_slot(make_account(1, "aaaaaaaa", fingerprint=None)) == rows


# --- AC-2/AC-3: what is written -------------------------------------------------


def test_st_001_ac_2_save_then_load_roundtrips_every_field(st):
    a = make_account(1, "aaaaaaaa", alias="work", disabled=True, priority=7, threshold=85.5,
                     profile_arn="arn:aws:codewhisperer:us-east-1:111111111111:profile/X", fingerprint="f" * 16)
    b = make_account(3, "bbbbbbbb")
    roster = make_roster(b, a, active=3)  # sequence order [3, 1] is kept
    st.save(roster)
    assert st.load() == roster


def test_st_001_ac_2_save_writes_schema_version_timestamp_and_0600(st):
    st.save(make_roster(make_account(1, "aaaaaaaa"), active=1))
    path = st.root / "sequence.json"
    raw = json.loads(path.read_text())
    assert raw["schemaVersion"] == 1 and raw["activeAccountNumber"] == 1 and raw["lastUpdated"]
    assert raw["sequence"] == [1] and list(raw["accounts"]) == ["1"]
    assert _mode(path) == 0o600 and _mode(st.root) == 0o700


def test_st_001_ac_2_save_omits_unset_optional_keys_and_never_writes_null_for_them(st):
    st.save(make_roster(make_account(1, "aaaaaaaa")))
    entry = json.loads((st.root / "sequence.json").read_text())["accounts"]["1"]
    for key in ("alias", "disabled", "priority", "threshold"):
        assert key not in entry
    st.save(make_roster(make_account(1, "aaaaaaaa", alias="w", disabled=True, priority=5, threshold=90.0)))
    entry = json.loads((st.root / "sequence.json").read_text())["accounts"]["1"]
    assert (entry["alias"], entry["disabled"], entry["priority"], entry["threshold"]) == ("w", True, 5, 90.0)


def test_st_001_ac_2_empty_roster_saves_with_null_active(st):
    st.save(Roster())
    assert json.loads((st.root / "sequence.json").read_text())["activeAccountNumber"] is None
    assert st.load() == Roster()


# --- AC-3: slots by immutable id ------------------------------------------------


def test_st_001_ac_3_write_slot_uses_id_file_name_with_schema_and_0600(st):
    rows = make_rows()
    st.write_slot("1a2b3c4d", rows)
    path = st.root / "credentials" / "1a2b3c4d.json"
    raw = json.loads(path.read_text())
    assert raw["schemaVersion"] == 1 and raw["savedAt"] and raw["rows"] == rows.to_dict()
    assert _mode(path) == 0o600 and _mode(path.parent) == 0o700
    assert [p.name for p in path.parent.iterdir()] == ["1a2b3c4d.json"]  # no e-mail, no number, no temp


def test_st_001_ac_3_slot_roundtrips_rows(st):
    rows = make_rows()
    st.write_slot("1a2b3c4d", rows)
    assert st.read_slot(make_account(2, "1a2b3c4d")) == rows


def test_st_001_ac_3_swap_of_numbers_rewrites_only_sequence_json(st):
    a, b = make_account(1, "aaaaaaaa", "a@example.com"), make_account(2, "bbbbbbbb", "b@example.com")
    st.write_slot("aaaaaaaa", make_rows("client-a"))
    st.write_slot("bbbbbbbb", make_rows("client-b"))
    st.save(make_roster(a, b, active=1))
    cred = st.root / "credentials"
    before = {p.name: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes()) for p in cred.iterdir()}

    from dataclasses import replace
    swapped = Roster(active=2, sequence=(1, 2),
                     accounts={1: replace(b, number=1), 2: replace(a, number=2)})
    st.save(swapped)

    after = {p.name: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes()) for p in cred.iterdir()}
    assert after == before
    loaded = st.load()
    assert st.read_slot(loaded.accounts[2]) == make_rows("client-a")  # slot follows the id, not the number


def test_st_001_ac_3_new_id_is_8_hex_and_skips_ids_already_on_disk(st, monkeypatch):
    st.write_slot("aaaaaaaa", make_rows())
    answers = iter(["aaaaaaaa", "bbbbbbbb"])
    monkeypatch.setattr(store_mod.secrets, "token_hex", lambda n: next(answers))
    assert st.new_id() == "bbbbbbbb"


def test_st_001_ac_3_new_id_format(st):
    import re
    assert re.fullmatch(r"[0-9a-f]{8}", st.new_id())


def test_st_001_ac_3_write_slot_refuses_a_symlink_and_leaves_the_target(st, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    (st.root / "credentials").mkdir(parents=True)
    (st.root / "credentials" / "aaaaaaaa.json").symlink_to(victim)
    with pytest.raises(ValidationError, match="symlink"):
        st.write_slot("aaaaaaaa", make_rows())
    assert victim.read_text() == "keep"


@pytest.mark.parametrize("bad", ["../evil", "AAAAAAAA", "short", "aaaaaaaaa", "a/b", ""])
def test_st_001_ac_3_slot_id_must_be_8_lowercase_hex(st, bad):
    with pytest.raises(StoreError):
        st.write_slot(bad, make_rows())
    with pytest.raises(StoreError):
        st.read_slot(make_account(1, bad))
    with pytest.raises(StoreError):
        st.delete_slot(bad)


def test_st_001_ac_3_delete_slot_removes_the_file_and_is_idempotent(st):
    st.write_slot("aaaaaaaa", make_rows())
    st.delete_slot("aaaaaaaa")
    st.delete_slot("aaaaaaaa")
    assert not (st.root / "credentials" / "aaaaaaaa.json").exists()


def test_st_001_ac_3_next_number_is_max_plus_one_and_keeps_holes(st):
    assert st.next_number(Roster()) == 1
    roster = make_roster(make_account(1, "aaaaaaaa"), make_account(3, "bbbbbbbb"))
    assert st.next_number(roster) == 4  # the hole at 2 is not reused


def test_st_001_ac_3_removing_a_slot_does_not_renumber_the_others(st):
    roster = make_roster(make_account(1, "aaaaaaaa"), make_account(2, "bbbbbbbb"), make_account(3, "cccccccc"))
    st.save(roster)
    loaded = st.load()
    kept = {n: a for n, a in loaded.accounts.items() if n != 2}
    st.save(Roster(active=None, sequence=(1, 3), accounts=kept))
    assert sorted(st.load().accounts) == [1, 3]
    assert st.next_number(st.load()) == 4


# --- AC-4: target resolution and aliases ---------------------------------------


def _three(**kw):
    return make_roster(
        make_account(1, "aaaaaaaa", "ana@example.com", alias="ana"),
        make_account(2, "bbbbbbbb", "bob@example.com"),
        make_account(3, "cccccccc", "Cy@Example.com", **kw),
    )


def test_st_001_ac_4_resolve_by_number_alias_and_email(st):
    r = _three()
    assert st.resolve(r, "2").email == "bob@example.com"
    assert st.resolve(r, "ana").number == 1
    assert st.resolve(r, "ANA").number == 1
    assert st.resolve(r, "bob@example.com").number == 2
    assert st.resolve(r, " cy@example.COM ").number == 3


def test_st_001_ac_4_ambiguous_email_raises_and_names_the_candidates(st):
    r = make_roster(
        make_account(1, "aaaaaaaa", "dup@example.com", start_url="https://a.awsapps.com/start"),
        make_account(2, "bbbbbbbb", "dup@example.com", start_url="https://b.awsapps.com/start"),
    )
    with pytest.raises(AmbiguousAccount, match="1.*2") as info:
        st.resolve(r, "dup@example.com")
    assert isinstance(info.value, ConfigError)


@pytest.mark.parametrize("target", ["9", "nobody", "x@example.com", "", "   "])
def test_st_001_ac_4_unknown_target_raises_config_error(st, target):
    with pytest.raises(ConfigError) as info:
        st.resolve(_three(), target)
    assert not isinstance(info.value, AmbiguousAccount)


def test_st_001_ac_4_a_digits_only_target_is_a_number_never_an_alias_or_email(st):
    assert st.resolve(_three(), "02").number == 2


def test_st_001_ac_4_set_alias_normalizes_to_lower_case(st):
    r = st.set_alias(_three(), 2, "Work.Acct")
    assert r.accounts[2].alias == "work.acct"
    assert _three().accounts[2].alias is None  # the original roster is untouched


@pytest.mark.parametrize("bad", ["123", "", "has space", "-lead", "a@b"])
def test_st_001_ac_4_set_alias_rejects_numeric_empty_or_invalid(st, bad):
    with pytest.raises(ValidationError):
        st.set_alias(_three(), 2, bad)


def test_st_001_ac_4_set_alias_must_be_unique(st):
    with pytest.raises(ConfigError, match="ana"):
        st.set_alias(_three(), 2, "ANA")


def test_st_001_ac_4_set_alias_may_repeat_on_the_same_account_and_clear(st):
    r = st.set_alias(_three(), 1, "ana")
    assert r.accounts[1].alias == "ana"
    assert st.set_alias(r, 1, None).accounts[1].alias is None


def test_st_001_ac_4_set_alias_on_unknown_account_raises(st):
    with pytest.raises(ConfigError):
        st.set_alias(_three(), 9, "x")


def test_st_001_ac_4_save_rejects_a_roster_with_duplicate_aliases(st):
    r = make_roster(make_account(1, "aaaaaaaa", alias="x"), make_account(2, "bbbbbbbb", alias="x"))
    with pytest.raises(ConfigError, match="alias"):
        st.save(r)
    assert not (st.root / "sequence.json").exists()


def test_st_001_ac_4_load_rejects_duplicate_or_invalid_aliases(st):
    data = json.loads(_valid_raw())
    data["accounts"]["1"]["alias"] = "Bad Alias"
    _write_raw(st, json.dumps(data))
    with pytest.raises(StoreError, match="alias"):
        st.load()


def test_st_001_ac_4_slot_by_fingerprint_finds_the_owner_or_none(st):
    r = make_roster(make_account(1, "aaaaaaaa", fingerprint="1" * 16), make_account(2, "bbbbbbbb", fingerprint="2" * 16))
    assert st.slot_by_fingerprint(r, "2" * 16).number == 2
    assert st.slot_by_fingerprint(r, "3" * 16) is None
    assert st.slot_by_fingerprint(r, None) is None


# --- unclaimed live logins (DD-5): metadata only, capped at 5 -------------------


def test_st_001_ac_1_unclaimed_stash_is_an_0600_file_in_a_0700_dir(st):
    uid = st.stash_unclaimed(make_rows())
    path = st.root / "unclaimed" / f"{uid}.json"
    assert len(uid) == 8 and _mode(path) == 0o600 and _mode(path.parent) == 0o700


def test_st_001_ac_1_unclaimed_listing_has_metadata_and_never_a_secret(st):
    rows = make_rows("client-z")
    uid = st.stash_unclaimed(rows)
    [item] = st.list_unclaimed()
    assert item["id"] == uid and item["fingerprint"] == rows.fingerprint and item["savedAt"]
    text = json.dumps(item)
    for secret in ("FAKE-ACCESS", "FAKE-REFRESH", "FAKE-SECRET", "client-z"):
        assert secret not in text


def test_dd_5_unclaimed_keeps_at_most_five_and_drops_the_oldest(st):
    ids = [st.stash_unclaimed(make_rows(f"client-{i}")) for i in range(7)]
    left = [i["id"] for i in st.list_unclaimed()]
    assert left == ids[2:]  # oldest first; the two oldest were dropped
    assert len(list((st.root / "unclaimed").iterdir())) == 5


def test_dd_5_purge_unclaimed_removes_one_and_unknown_id_raises(st):
    uid = st.stash_unclaimed(make_rows())
    st.purge_unclaimed(uid)
    assert st.list_unclaimed() == []
    with pytest.raises(ConfigError):
        st.purge_unclaimed(uid)
    with pytest.raises(ConfigError):
        st.purge_unclaimed("../x")


# --- ST-001/AC-2: a file that is not UTF-8 text is a StoreError, never a bare UnicodeDecodeError --------------------


def test_st_001_ac_2_sequence_json_that_is_not_utf8_is_a_store_error(st):
    st.root.mkdir(parents=True)
    (st.root / "sequence.json").write_bytes(b'{"schemaVersion": 1, "x": "\xff"}')

    with pytest.raises(StoreError, match="not valid UTF-8"):
        st.load()


def test_st_001_ac_2_a_slot_file_that_is_not_utf_8_is_a_store_error(st):
    acct = make_account(1, "aaaaaaaa")
    st.write_slot(acct.id, make_rows())
    (st.root / "credentials" / "aaaaaaaa.json").write_bytes(b"\xff\xfe\x00")

    with pytest.raises(StoreError, match="not valid UTF-8"):
        st.read_slot(acct)


def test_st_001_ac_2_one_binary_file_in_unclaimed_does_not_break_listing_or_stashing(st):
    st.stash_unclaimed(make_rows("client-a"))
    (st.root / "unclaimed" / "deadbeef.json").write_bytes(b"\xff\xfe")

    listed = st.list_unclaimed()
    uid = st.stash_unclaimed(make_rows("client-b"))

    assert {"id": "deadbeef", "savedAt": None, "error": "unreadable"} in listed
    assert uid in {item["id"] for item in st.list_unclaimed()}


# --- ST-001/AC-3: the unclaimed cap is reported, not silent --------------------------------------------------------


def test_st_001_ac_3_the_sixth_unclaimed_login_reports_the_one_it_pushed_out(st):
    ids = [st.stash_unclaimed_report(make_rows(f"client-{i}")) for i in range(6)]

    assert all(report.pruned == () for report in ids[:5])
    assert ids[5].pruned == (ids[0].id,)
    kept = {item["id"] for item in st.list_unclaimed()}
    assert ids[0].id not in kept and ids[5].id in kept and len(kept) == 5


def test_st_001_ac_3_stash_unclaimed_stays_a_wrapper_that_returns_the_id(st):
    uid = st.stash_unclaimed(make_rows())

    assert isinstance(uid, str) and [item["id"] for item in st.list_unclaimed()] == [uid]


def test_st_001_ac_3_an_unreadable_unclaimed_file_is_the_first_to_go_and_is_reported(st):
    st.root.joinpath("unclaimed").mkdir(parents=True)
    (st.root / "unclaimed" / "deadbeef.json").write_bytes(b"\xff")
    for i in range(4):
        st.stash_unclaimed(make_rows(f"client-{i}"))

    report = st.stash_unclaimed_report(make_rows("client-new"))

    assert report.pruned == ("deadbeef",)


# --- ST-001/AC-3: a slot that disagrees with the roster names the repair ------------------------------------------


def test_st_001_ac_3_a_slot_whose_fingerprint_differs_from_the_roster_names_the_repair(st):
    rows = make_rows("client-new")
    acct = make_account(1, "aaaaaaaa", fingerprint="client-old")
    st.write_slot(acct.id, rows)

    with pytest.raises(StoreError) as error:
        st.read_slot(acct)

    message = str(error.value)
    assert "kswap add" in message and "kswap login 1" in message and "aaaaaaaa.json" in message
    assert "client-new" not in message and "client-old" not in message


# --- ST-001/AC-2 and AC-4: strict keys and types, no cheap crash on a huge target ----------------------------------


def _account_json(tag: str, **over):
    return {"email": f"{tag}@x", "startUrl": None, "region": None, "profileArn": None, "id": tag * 8,
            "fingerprint": None, "tokenType": "odic", "kiroCliVersion": None, "added": "t", **over}


def test_st_001_ac_2_two_account_keys_that_mean_the_same_number_are_refused():
    raw = {"schemaVersion": 1, "activeAccountNumber": None, "sequence": [1],
           "accounts": {"1": _account_json("a"), "01": _account_json("b")}}

    with pytest.raises(StoreError, match="not a plain number"):
        store_mod._roster_from_json(raw)


@pytest.mark.parametrize("over", [{"priority": 1.9}, {"priority": True}, {"alias": None}, {"alias": 5}])
def test_st_001_ac_2_alias_and_priority_must_have_the_right_json_type(over):
    with pytest.raises(StoreError):
        store_mod._account_from_json(1, _account_json("a", **over))


def test_st_001_ac_4_a_target_with_thousands_of_digits_is_a_clean_error(st):
    with pytest.raises(ConfigError, match="no account number"):
        st.resolve(Roster(), "9" * 5000)
