"""The IDE roster, its slot files and its unclaimed logins (experimental)."""

from __future__ import annotations

import json
import stat
from dataclasses import replace

import pytest
from helpers_ide import login_files, make_ide_world, write_files

from kiro_swap import idefiles
from kiro_swap.exceptions import ConfigError, StoreError
from kiro_swap.idestore import IdeAccount, IdeRoster
from kiro_swap.store import UNCLAIMED_CAP


@pytest.fixture
def w(tmp_path, monkeypatch):
    return make_ide_world(tmp_path, monkeypatch)


def _login(w, tag="a", **kwargs):
    write_files(w.cache, login_files(tag, **kwargs))
    return idefiles.read_login(w.cache).for_slot()


def _roster(*accounts, active=None):
    return IdeRoster(active, tuple(a.number for a in accounts), {a.number: a for a in accounts})


def _account(number, slot_id, **fields):
    return IdeAccount(number, slot_id, "2026-12-26T10:00:00Z", **fields)


def test_an_absent_roster_is_empty(w):
    assert w.store.load() == IdeRoster()


def test_a_roster_round_trips_0600(w):
    roster = _roster(_account(1, "aaaaaaaa", provider="Enterprise", start_url="https://x.example.invalid/", proof="p" * 16, alias="work"),
                     _account(2, "bbbbbbbb"), active=2)
    w.store.save(roster)
    assert w.store.load() == roster
    assert stat.S_IMODE((w.root / "sequence.json").stat().st_mode) == 0o600
    assert stat.S_IMODE(w.root.stat().st_mode) == 0o700


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(schemaVersion=2),
    lambda d: d.update(schemaVersion=True),
    lambda d: d.update(sequence=[1, 2]),
    lambda d: d.update(sequence="x"),
    lambda d: d.update(activeAccountNumber=9),
    lambda d: d.update(activeAccountNumber="1"),
    lambda d: d.update(accounts=[]),
    lambda d: d["accounts"].update({"01": d["accounts"]["1"]}),
    lambda d: d["accounts"]["1"].update(id="XYZ"),
    lambda d: d["accounts"]["1"].update(id=5),
    lambda d: d["accounts"]["1"].update(added=5),
    lambda d: d["accounts"]["1"].update(provider=5),
    lambda d: d["accounts"]["1"].update(alias="Bad Alias"),
    lambda d: d["accounts"]["1"].update(alias=5),
    lambda d: d["accounts"].update({"1": "x"}),
])
def test_an_unreadable_roster_is_an_error_never_an_empty_one(w, mutate):
    w.store.save(_roster(_account(1, "aaaaaaaa")))
    path = w.root / "sequence.json"
    data = json.loads(path.read_text())
    mutate(data)
    path.write_text(json.dumps(data))
    with pytest.raises(StoreError):
        w.store.load()


def test_a_roster_that_is_not_json_or_an_object_is_an_error(w):
    w.root.mkdir(parents=True)
    (w.root / "sequence.json").write_text("not json")
    with pytest.raises(StoreError):
        w.store.load()
    (w.root / "sequence.json").write_text("[]")
    with pytest.raises(StoreError):
        w.store.load()


def test_save_refuses_an_inconsistent_roster(w):
    one, two = _account(1, "aaaaaaaa", alias="x"), _account(2, "bbbbbbbb", alias="x")
    for bad in (IdeRoster(1, (1,), {1: one, 2: two}), IdeRoster(3, (1,), {1: one}),
                IdeRoster(None, (1, 1), {1: one}), IdeRoster(None, (1, 2), {1: one, 2: replace(two, id="aaaaaaaa", alias=None)}),
                IdeRoster(None, (1, 2), {1: one, 2: two}), IdeRoster(None, (1,), {1: replace(one, number=2)})):
        with pytest.raises(StoreError):
            w.store.save(bad)


def test_next_number_does_not_reuse_holes(w):
    assert w.store.next_number(IdeRoster()) == 1
    assert w.store.next_number(_roster(_account(1, "aaaaaaaa"), _account(4, "bbbbbbbb"))) == 5


def test_resolve_by_number_and_alias(w):
    roster = _roster(_account(1, "aaaaaaaa", alias="work"), _account(2, "bbbbbbbb"))
    assert w.store.resolve(roster, "2").number == 2
    assert w.store.resolve(roster, " WORK ").number == 1
    for bad in ("3", "nobody", "1" * 12):
        with pytest.raises(ConfigError):
            w.store.resolve(roster, bad)


def test_with_alias_sets_clears_and_keeps_aliases_unique(w):
    roster = _roster(_account(1, "aaaaaaaa"), _account(2, "bbbbbbbb"))
    named = w.store.with_alias(roster, 1, "Work")
    assert named.accounts[1].alias == "work"
    assert w.store.with_alias(named, 1, None).accounts[1].alias is None
    assert w.store.with_alias(named, 1, "work").accounts[1].alias == "work"
    with pytest.raises(ConfigError, match="already used"):
        w.store.with_alias(named, 2, "work")


def test_a_slot_round_trips_and_is_0600(w):
    login = _login(w)
    account = _account(1, "aaaaaaaa", proof=login.proof)
    w.store.write_slot("aaaaaaaa", login)
    assert w.store.read_slot(account).files == login.files
    assert stat.S_IMODE((w.root / "credentials" / "aaaaaaaa.json").stat().st_mode) == 0o600
    w.store.delete_slot("aaaaaaaa")
    with pytest.raises(StoreError, match="missing"):
        w.store.read_slot(account)


def test_a_slot_of_another_login_is_refused(w):
    w.store.write_slot("aaaaaaaa", _login(w, "a"))
    with pytest.raises(StoreError, match="does not hold"):
        w.store.read_slot(_account(1, "aaaaaaaa", proof=_login(w, "b").proof))


def test_an_empty_slot_is_refused(w):
    w.store.write_slot("aaaaaaaa", idefiles.IdeLogin({}))
    with pytest.raises(StoreError):
        w.store.read_slot(_account(1, "aaaaaaaa"))


@pytest.mark.parametrize("content", ["nope", "[]", '{"schemaVersion": 2, "files": {}}', '{"schemaVersion": 1, "files": []}',
                                     '{"schemaVersion": 1, "files": {"a": 5}}'])
def test_an_unreadable_slot_is_a_store_error(w, content):
    (w.root / "credentials").mkdir(parents=True)
    (w.root / "credentials" / "aaaaaaaa.json").write_text(content)
    with pytest.raises(StoreError):
        w.store.read_slot(_account(1, "aaaaaaaa"))


def test_a_slot_id_must_be_hex(w):
    for bad in ("../x", "short", 5):
        with pytest.raises(StoreError):
            w.store.write_slot(bad, idefiles.IdeLogin({}))


def test_new_id_is_free(w):
    assert len(w.store.new_id()) == 8


def test_a_slot_never_goes_through_a_symlink(w, tmp_path):
    (w.root / "credentials").mkdir(parents=True)
    target = tmp_path / "elsewhere.json"
    target.write_text("keep")
    (w.root / "credentials" / "aaaaaaaa.json").symlink_to(target)
    with pytest.raises(Exception, match="symlink"):
        w.store.write_slot("aaaaaaaa", _login(w))
    assert target.read_text() == "keep"


def test_unclaimed_logins_are_capped_and_the_pruned_ones_reported(w):
    ids = [w.store.stash_unclaimed(_login(w, f"u{n}")).id for n in range(UNCLAIMED_CAP)]
    assert w.store.unclaimed_count() == UNCLAIMED_CAP
    stash = w.store.stash_unclaimed(_login(w, "extra"))
    assert w.store.unclaimed_count() == UNCLAIMED_CAP and len(stash.pruned) == 1 and stash.pruned[0] in ids


def test_an_unreadable_unclaimed_file_counts_as_oldest(w):
    (w.root / "unclaimed").mkdir(parents=True)
    (w.root / "unclaimed" / "deadbeef.json").write_text("junk")
    (w.root / "unclaimed" / "cafecafe.json").write_text('{"savedAt": 5}')
    for n in range(UNCLAIMED_CAP):
        w.store.stash_unclaimed(_login(w, f"u{n}"))
    assert not (w.root / "unclaimed" / "deadbeef.json").exists()
