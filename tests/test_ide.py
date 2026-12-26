"""kswap ide: list, status, add, switch and remove, against a fake IDE cache folder (experimental)."""

from __future__ import annotations

import json
import os
from dataclasses import replace

import pytest
from helpers_ide import DEVICE_ID, OTHER_TOOL, login_files, make_ide_world, read_file, write_files

from kiro_swap import ide, idefiles
from kiro_swap.exceptions import ConfigError, EmptyLiveLogin, StoreError, ValidationError


@pytest.fixture
def w(tmp_path, monkeypatch):
    return make_ide_world(tmp_path, monkeypatch)


def _live(w, tag, **kwargs):
    """Make `tag` the live IDE login (the other login files go away, as a new sign-in would)."""
    for name in idefiles.LOGIN_FILES:
        (w.cache / name).unlink(missing_ok=True)
    write_files(w.cache, login_files(tag, **kwargs))


def _add(w, tag, **kwargs):
    alias = kwargs.pop("alias", None)
    _live(w, tag, **kwargs)
    return ide.add_login(w.store, w.cache, alias=alias)


def _refresh(w):
    return read_file(w.cache, "kiro-auth-token.json")["refreshToken"]


def _two(w, **kwargs):
    """Accounts 1 (a) and 2 (b); a is live."""
    _add(w, "a", alias="first", **kwargs)
    _add(w, "b", alias="second")
    _live(w, "a", **kwargs)
    w.store.save(replace(w.store.load(), active=1))


def _empty_proc(tmp_path):
    proc = tmp_path / "proc"
    proc.mkdir(exist_ok=True)
    return proc


# --- add -------------------------------------------------------------------------------------------------------


def test_add_saves_the_live_login_as_account_1_and_makes_it_active(w):
    account = _add(w, "a", alias="Work")
    roster = w.store.load()
    assert (account.number, account.alias, roster.active) == (1, "work", 1)
    assert (account.provider, account.auth_method, account.region) == ("Enterprise", "IdC", "us-east-2")
    assert account.start_url == "https://a.example.invalid/start/#/" and account.proof
    assert w.store.read_slot(account).files["kiro-auth-token.json"]["refreshToken"] == "FAKE-REFRESH-a"


def test_add_keeps_the_machine_id_out_of_the_slot(w):
    account = _add(w, "a", device_id=DEVICE_ID)
    assert "amplitudeDeviceId" not in w.store.read_slot(account).files["kiro-auth-token.json"]


def test_add_again_refreshes_the_account_and_keeps_its_alias(w):
    first = _add(w, "a", alias="work")
    _live(w, "a", refresh="ROTATED", expires="2031-01-01T00:00:00Z")
    again = ide.add_login(w.store, w.cache)
    assert (again.number, again.id, again.alias) == (1, first.id, "work")
    assert w.store.read_slot(again).files["kiro-auth-token.json"]["refreshToken"] == "ROTATED"
    assert len(w.store.load().accounts) == 1


def test_add_again_with_a_later_expiry_is_a_refresh_and_keeps_no_copy(w):
    """The same login renewed (same proof, later expiresAt) replaces the slot silently: the old token is superseded."""
    first = _add(w, "a", alias="work")
    _live(w, "a", refresh="ROTATED", expires="2031-01-01T00:00:00Z")
    notes: list[str] = []
    ide.add_login(w.store, w.cache, notes=notes)
    assert w.store.unclaimed_count() == 0 and notes == []
    assert w.store.read_slot(first).files["kiro-auth-token.json"]["refreshToken"] == "ROTATED"


@pytest.mark.parametrize("expires", ["2030-01-01T00:00:00Z", "2029-01-01T00:00:00Z", "garbage"])
def test_add_again_with_another_refresh_token_that_is_not_later_keeps_the_old_slot_in_unclaimed(w, expires):
    """Nothing proves a refresh (same or earlier expiry): it may be another user of the client, so the old login is kept."""
    first = _add(w, "a", alias="work")
    _live(w, "a", refresh="ROTATED", expires=expires)
    notes: list[str] = []
    ide.add_login(w.store, w.cache, notes=notes)
    [kept] = (w.root / "unclaimed").glob("*.json")
    assert "FAKE-REFRESH-a" in kept.read_text() and w.store.unclaimed_count() == 1
    assert len(notes) == 1 and kept.stem in notes[0] and "work" in notes[0]
    assert w.store.read_slot(first).files["kiro-auth-token.json"]["refreshToken"] == "ROTATED"


def test_many_refreshes_never_push_other_logins_out_of_unclaimed(w):
    _add(w, "a", alias="work")
    _live(w, "a", refresh="BOBS")  # another login over the slot, same expiry: kept
    ide.add_login(w.store, w.cache)
    [kept] = (w.root / "unclaimed").glob("*.json")
    for n in range(8):
        _live(w, "a", refresh=f"ROTATED-{n}", expires=f"203{n % 10}-06-01T00:00:00Z")
        ide.add_login(w.store, w.cache)
    assert [p.name for p in (w.root / "unclaimed").glob("*.json")] == [kept.name] and "FAKE-REFRESH-a" in kept.read_text()


def test_add_again_with_the_same_refresh_token_keeps_nothing(w):
    _add(w, "a", alias="work")
    notes: list[str] = []
    ide.add_login(w.store, w.cache, notes=notes)
    assert w.store.unclaimed_count() == 0 and notes == []


def test_add_for_another_user_of_the_same_client_is_refused_when_the_alias_names_someone_else(w):
    """Two users of one start URL share the login proof: `--alias bob` must not rename and overwrite alice."""
    alice = _add(w, "a", alias="alice")
    _live(w, "a", refresh="BOBS-REFRESH-TOKEN")
    with pytest.raises(ValidationError, match="alice"):
        ide.add_login(w.store, w.cache, alias="bob")
    assert w.store.load().accounts[1].alias == "alice"
    assert w.store.read_slot(alice).files["kiro-auth-token.json"]["refreshToken"] == "FAKE-REFRESH-a"
    assert w.store.unclaimed_count() == 0


def test_add_with_a_new_alias_for_the_same_login_still_renames(w):
    _add(w, "a", alias="work")
    assert ide.add_login(w.store, w.cache, alias="job").alias == "job"  # same refresh token: the same person


def test_add_again_can_rename(w):
    _add(w, "a", alias="work")
    assert ide.add_login(w.store, w.cache, alias="job").alias == "job"


def test_add_another_login_is_account_2(w):
    _add(w, "a")
    assert _add(w, "b").number == 2 and w.store.load().active == 2


def test_add_a_social_login_twice_with_the_same_token_is_one_account(w):
    _add(w, "s", social=True)
    assert ide.add_login(w.store, w.cache).number == 1
    _live(w, "s", social=True, refresh="OTHER")  # another token: nothing proves it is the same account
    assert ide.add_login(w.store, w.cache).number == 2


def test_add_without_a_login_is_refused(w):
    with pytest.raises(EmptyLiveLogin, match="sign in"):
        ide.add_login(w.store, w.cache)
    assert not w.root.exists()


def test_add_refuses_a_login_without_a_refresh_token(w):
    files = login_files("a")
    del files["kiro-auth-token.json"]["refreshToken"]
    write_files(w.cache, files)
    with pytest.raises(ValidationError, match="refreshToken"):
        ide.add_login(w.store, w.cache)


def test_add_refuses_a_bad_alias_or_slot_before_anything(w):
    _live(w, "a")
    with pytest.raises(ValidationError):
        ide.add_login(w.store, w.cache, alias="12")
    for slot in (0, 10000):
        with pytest.raises(ValidationError, match="slot"):
            ide.add_login(w.store, w.cache, slot=slot)
    assert w.store.load().accounts == {}


def test_add_into_a_free_slot(w):
    _live(w, "a")
    assert ide.add_login(w.store, w.cache, slot=5).number == 5


def test_add_into_an_occupied_slot_asks_and_replaces(w):
    old = _add(w, "a")
    _live(w, "b")
    asked = []
    new = ide.add_login(w.store, w.cache, slot=1, confirm=lambda q: asked.append(q) or True)
    assert new.number == 1 and new.id != old.id and "Overwrite slot 1" in asked[0]
    assert not (w.root / "credentials" / f"{old.id}.json").exists()


def test_add_into_an_occupied_slot_declined_changes_nothing(w):
    old = _add(w, "a")
    _live(w, "b")
    with pytest.raises(ide.Declined):
        ide.add_login(w.store, w.cache, slot=1, confirm=lambda q: False)
    assert w.store.load().accounts[1] == old


def test_add_into_an_occupied_slot_with_no_way_to_ask_is_an_error(w):
    _add(w, "a")
    _live(w, "b")
    with pytest.raises(ValidationError, match="no way to ask"):
        ide.add_login(w.store, w.cache, slot=1)


def test_add_with_a_slot_for_a_login_that_is_already_another_account_is_refused(w):
    _add(w, "a")
    with pytest.raises(ValidationError, match="already IDE account 1"):
        ide.add_login(w.store, w.cache, slot=3)


def test_add_notices_a_slot_that_changed_while_the_question_was_open(w):
    _add(w, "a")
    _live(w, "b")

    def meanwhile(question):
        roster = w.store.load()
        w.store.save(replace(roster, accounts={1: replace(roster.accounts[1], id=w.store.new_id())}))
        return True

    with pytest.raises(ConfigError, match="changed while waiting"):
        ide.add_login(w.store, w.cache, slot=1, confirm=meanwhile)


def test_add_notices_a_login_that_changed_while_it_was_asking(w):
    _add(w, "a")
    _live(w, "b")

    def meanwhile(question):
        _live(w, "c")
        return True

    with pytest.raises(ValidationError, match="changed while adding"):
        ide.add_login(w.store, w.cache, slot=1, confirm=meanwhile)


def test_add_puts_the_slot_back_when_the_roster_cannot_be_saved(w, monkeypatch):
    first = _add(w, "a")
    before = w.store.read_slot(first).files
    _live(w, "a", refresh="ROTATED")
    monkeypatch.setattr(type(w.store), "save", lambda self, roster: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        ide.add_login(w.store, w.cache)
    assert w.store.read_slot(first).files == before


def test_add_removes_the_new_slot_when_the_roster_cannot_be_saved(w, monkeypatch):
    _live(w, "a")
    monkeypatch.setattr(type(w.store), "save", lambda self, roster: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        ide.add_login(w.store, w.cache)
    assert not list((w.root / "credentials").glob("*.json"))


def test_add_repairs_an_account_whose_slot_is_gone(w):
    first = _add(w, "a")
    (w.root / "credentials" / f"{first.id}.json").unlink()
    assert ide.add_login(w.store, w.cache).number == 1
    assert w.store.read_slot(w.store.load().accounts[1])


# --- list and status -----------------------------------------------------------------------------------------


def test_list_marks_the_account_that_owns_the_live_login(w):
    _two(w)
    result = ide.list_accounts(w.store, w.cache)
    assert [(v.account.number, v.active) for v in result.accounts] == [(1, True), (2, False)]
    assert result.accounts[0].expires_at == "2030-01-01T00:00:00.000Z" and result.live_problem is None


def test_list_marks_a_social_account_by_its_token(w):
    _add(w, "s", social=True)
    assert ide.list_accounts(w.store, w.cache).accounts[0].active
    _live(w, "s", social=True, refresh="ROTATED")
    assert not ide.list_accounts(w.store, w.cache).accounts[0].active


def test_list_names_a_slot_that_cannot_be_read(w):
    account = _add(w, "a")
    (w.root / "credentials" / f"{account.id}.json").unlink()
    [view] = ide.list_accounts(w.store, w.cache).accounts
    assert view.problem == ide.SLOT_PROBLEM and view.expires_at is None


def test_list_survives_a_login_file_that_is_not_json(w):
    _add(w, "a")
    (w.cache / "kiro-auth-token.json").write_text("FAKE-SECRET-JUNK")
    result = ide.list_accounts(w.store, w.cache)
    assert "kiro-auth-token.json" in result.live_problem and "FAKE-SECRET" not in result.live_problem
    assert not result.accounts[0].active


def test_list_counts_unclaimed_logins(w):
    _two(w)
    w.store.stash_unclaimed(idefiles.read_login(w.cache))
    assert ide.list_accounts(w.store, w.cache).unclaimed == 1


def test_status_reports_the_live_login_its_owner_and_the_processes(w, tmp_path):
    _two(w)
    proc = _empty_proc(tmp_path)
    (proc / "77").mkdir()
    os.symlink("/opt/Kiro/kiro", proc / "77" / "exe")
    result = ide.status(w.store, w.cache, proc)
    assert result.owner.number == 1 and result.total == 2 and result.pids == (77,) and result.problem is None
    assert result.login.provider == "Enterprise"


def test_status_without_a_login_or_an_account(w, tmp_path):
    result = ide.status(w.store, w.cache, _empty_proc(tmp_path))
    assert result.login.is_empty and result.owner is None and result.total == 0 and result.pids == ()


# --- switch ----------------------------------------------------------------------------------------------------


def test_switch_replaces_the_login_and_records_the_active_account(w, tmp_path):
    _two(w)
    other = (w.cache / OTHER_TOOL).read_text()
    result = ide.switch_to(w.store, w.cache, target="second", proc_root=_empty_proc(tmp_path))
    assert (result.switched, result.reason, result.to.number, result.from_.number) == (True, "switched", 2, 1)
    assert _refresh(w) == "FAKE-REFRESH-b" and w.store.load().active == 2
    assert read_file(w.cache, "kiro-connection.json")["startUrl"].startswith("https://b.")
    assert (w.cache / OTHER_TOOL).read_text() == other
    assert list(w.store.backups_dir.iterdir())
    assert result.to_dict()["to"] == {"number": 2, "alias": "second"} and result.to_dict()["experimental"] is True


def test_switch_saves_the_renewed_live_token_in_the_leaving_slot(w, tmp_path):
    _two(w)
    write_files(w.cache, login_files("a", refresh="RENEWED", expires="2031-06-01T00:00:00Z", device_id=DEVICE_ID))
    ide.switch_to(w.store, w.cache, target="2", proc_root=_empty_proc(tmp_path))
    slot = w.store.read_slot(w.store.load().accounts[1])
    assert slot.files["kiro-auth-token.json"]["refreshToken"] == "RENEWED"
    assert "amplitudeDeviceId" not in slot.files["kiro-auth-token.json"]
    assert read_file(w.cache, "kiro-auth-token.json")["amplitudeDeviceId"] == DEVICE_ID  # the machine's id stays


def test_switch_saves_a_refreshed_live_login_without_keeping_a_copy(w, tmp_path):
    _two(w)
    write_files(w.cache, login_files("a", refresh="RENEWED", expires="2031-06-01T00:00:00Z"))
    result = ide.switch_to(w.store, w.cache, target="2", proc_root=_empty_proc(tmp_path))
    assert w.store.unclaimed_count() == 0 and result.warnings == ()


def test_switch_keeps_the_slot_it_overwrites_in_unclaimed_when_nothing_proves_a_refresh(w, tmp_path):
    _two(w)
    write_files(w.cache, login_files("a", refresh="RENEWED"))  # another refresh token, same expiry
    result = ide.switch_to(w.store, w.cache, target="2", proc_root=_empty_proc(tmp_path))
    [kept] = (w.root / "unclaimed").glob("*.json")
    assert "FAKE-REFRESH-a" in kept.read_text()
    assert any(kept.stem in warning and "first" in warning for warning in result.warnings)


def test_switch_without_a_new_refresh_token_keeps_no_copy(w, tmp_path):
    _two(w)
    result = ide.switch_to(w.store, w.cache, target="2", proc_root=_empty_proc(tmp_path))
    assert w.store.unclaimed_count() == 0 and result.warnings == ()


def test_switch_without_a_target_rotates_and_wraps(w, tmp_path):
    _two(w)
    proc = _empty_proc(tmp_path)
    assert ide.switch_to(w.store, w.cache, proc_root=proc).to.number == 2
    assert ide.switch_to(w.store, w.cache, proc_root=proc).to.number == 1


def test_switch_with_one_account_says_so(w, tmp_path):
    _add(w, "a")
    result = ide.switch_to(w.store, w.cache, proc_root=_empty_proc(tmp_path))
    assert (result.switched, result.reason) == (False, "only-one-account") and "nothing to switch" in result.message


def test_switch_rotation_skips_an_account_without_a_stored_login(w, tmp_path):
    _two(w)
    second = w.store.load().accounts[2]
    (w.root / "credentials" / f"{second.id}.json").unlink()
    result = ide.switch_to(w.store, w.cache, proc_root=_empty_proc(tmp_path))
    assert (result.switched, result.reason) == (False, "no-valid-target")


def test_switch_to_the_active_account_changes_nothing(w, tmp_path):
    _two(w)
    before = {p.name: p.read_text() for p in w.cache.iterdir()}
    result = ide.switch_to(w.store, w.cache, target="1", proc_root=_empty_proc(tmp_path))
    assert (result.switched, result.reason) == (False, "already-active")
    assert {p.name: p.read_text() for p in w.cache.iterdir()} == before and not w.store.backups_dir.exists()


def test_switch_refuses_a_live_login_that_no_account_owns(w, tmp_path):
    _two(w)
    _live(w, "stranger")
    result = ide.switch_to(w.store, w.cache, target="1", proc_root=_empty_proc(tmp_path))
    assert (result.switched, result.reason, result.to) == (False, "unmanaged-account", None)
    assert _refresh(w) == "FAKE-REFRESH-stranger" and w.store.unclaimed_count() == 0


def test_switch_force_keeps_the_unowned_login_in_unclaimed(w, tmp_path):
    _two(w)
    _live(w, "stranger")
    result = ide.switch_to(w.store, w.cache, target="1", force=True, proc_root=_empty_proc(tmp_path))
    assert result.switched and _refresh(w) == "FAKE-REFRESH-a"
    [kept] = (w.root / "unclaimed").glob("*.json")
    assert "FAKE-REFRESH-stranger" in kept.read_text() and kept.stem in result.warnings[0]
    assert "FAKE-REFRESH" not in json.dumps(result.to_dict())


def test_switch_without_a_live_login_activates_the_target_or_the_active_account(w, tmp_path):
    _two(w)
    for name in idefiles.LOGIN_FILES:
        (w.cache / name).unlink(missing_ok=True)
    proc = _empty_proc(tmp_path)
    result = ide.switch_to(w.store, w.cache, proc_root=proc)
    assert (result.switched, result.reason, result.to.number, result.from_) == (True, "activated", 1, None)
    assert _refresh(w) == "FAKE-REFRESH-a"


def test_switch_without_a_live_login_and_with_a_target(w, tmp_path):
    _two(w)
    for name in idefiles.LOGIN_FILES:
        (w.cache / name).unlink(missing_ok=True)
    assert ide.switch_to(w.store, w.cache, target="second", proc_root=_empty_proc(tmp_path)).reason == "activated"
    assert _refresh(w) == "FAKE-REFRESH-b"


def test_switch_without_a_live_login_and_no_active_account_takes_the_first(w, tmp_path):
    _two(w)
    for name in idefiles.LOGIN_FILES:
        (w.cache / name).unlink(missing_ok=True)
    roster = w.store.load()
    w.store.save(type(roster)(None, roster.sequence, roster.accounts))
    assert ide.switch_to(w.store, w.cache, proc_root=_empty_proc(tmp_path)).to.number == 1


def test_switch_keeps_a_live_login_that_cannot_be_saved_back(w, tmp_path):
    _two(w)
    write_files(w.cache, login_files("a", refresh="OLDER", expires="2020-01-01T00:00:00Z"))
    result = ide.switch_to(w.store, w.cache, target="2", proc_root=_empty_proc(tmp_path))
    assert result.switched and "older" in result.warnings[0] and "unclaimed" in result.warnings[1]
    assert w.store.read_slot(w.store.load().accounts[1]).files["kiro-auth-token.json"]["refreshToken"] == "FAKE-REFRESH-a"
    assert w.store.unclaimed_count() == 1


def test_switch_stashes_nothing_when_the_refused_live_login_equals_the_slot(w, tmp_path):
    _two(w)
    files = login_files("a")
    files["kiro-auth-token.json"]["expiresAt"] = "garbage"  # unreadable expiry: the write-back is refused
    slot = w.store.load().accounts[1]
    w.store.write_slot(slot.id, idefiles.IdeLogin(files).for_slot())
    write_files(w.cache, files)
    result = ide.switch_to(w.store, w.cache, target="2", proc_root=_empty_proc(tmp_path))
    assert result.switched and w.store.unclaimed_count() == 0


def test_switch_names_the_unclaimed_logins_it_had_to_drop(w, tmp_path):
    _two(w)
    for n in range(5):
        w.store.stash_unclaimed(idefiles.IdeLogin({"x.json": {"n": n}}))
    _live(w, "stranger")
    result = ide.switch_to(w.store, w.cache, target="1", force=True, proc_root=_empty_proc(tmp_path))
    assert any("was dropped" in warning for warning in result.warnings)


def test_switch_warns_when_the_ide_is_running(w, tmp_path):
    _two(w)
    proc = _empty_proc(tmp_path)
    for pid in range(10, 17):
        (proc / str(pid)).mkdir()
        os.symlink("/opt/Kiro/kiro", proc / str(pid) / "exe")
    result = ide.switch_to(w.store, w.cache, target="2", proc_root=proc)
    assert result.ide_running and "PID 10, 11, 12, 13, 14 and 2 more" in result.warnings[0]


def test_switch_with_no_accounts_or_an_unknown_account_is_an_error(w, tmp_path):
    with pytest.raises(ConfigError, match="ide add"):
        ide.switch_to(w.store, w.cache, proc_root=_empty_proc(tmp_path))
    _two(w)
    with pytest.raises(ConfigError):
        ide.switch_to(w.store, w.cache, target="9", proc_root=_empty_proc(tmp_path))


def test_switch_to_an_account_whose_slot_is_gone_changes_nothing(w, tmp_path):
    _two(w)
    (w.root / "credentials" / f"{w.store.load().accounts[2].id}.json").unlink()
    with pytest.raises(StoreError, match="missing"):
        ide.switch_to(w.store, w.cache, target="2", proc_root=_empty_proc(tmp_path))
    assert _refresh(w) == "FAKE-REFRESH-a"


def test_switch_that_fails_writing_puts_the_login_back(w, tmp_path, monkeypatch):
    _two(w)
    real = idefiles.atomic_write_text

    def failing(path, text, **kwargs):
        if path.name == "kiro-auth-token.json" and path.parent == w.cache and "FAKE-REFRESH-b" in text:
            raise OSError("disk full")
        return real(path, text, **kwargs)

    monkeypatch.setattr(idefiles, "atomic_write_text", failing)
    with pytest.raises(OSError):
        ide.switch_to(w.store, w.cache, target="2", proc_root=_empty_proc(tmp_path))
    assert _refresh(w) == "FAKE-REFRESH-a" and w.store.load().active == 1


def test_switch_refuses_a_symlinked_token_and_keeps_the_real_file(w, tmp_path):
    _two(w)
    real = w.home / "real.json"
    real.write_text((w.cache / "kiro-auth-token.json").read_text())
    (w.cache / "kiro-auth-token.json").unlink()
    (w.cache / "kiro-auth-token.json").symlink_to(real)
    before = real.read_text()
    with pytest.raises(ValidationError, match="symlink"):
        ide.switch_to(w.store, w.cache, target="2", proc_root=_empty_proc(tmp_path))
    assert real.read_text() == before


def test_switch_that_cannot_record_the_active_account_still_stands(w, tmp_path, monkeypatch):
    _two(w)
    real = type(w.store).save
    calls = []

    def failing(self, roster):
        calls.append(1)
        raise OSError("disk full")

    monkeypatch.setattr(type(w.store), "save", failing)
    result = ide.switch_to(w.store, w.cache, target="2", proc_root=_empty_proc(tmp_path))
    monkeypatch.setattr(type(w.store), "save", real)
    assert result.switched and "could not be recorded" in result.warnings[0] and _refresh(w) == "FAKE-REFRESH-b"


def test_switch_between_social_accounts_follows_the_token(w, tmp_path):
    _add(w, "s1", social=True)
    _add(w, "s2", social=True)
    result = ide.switch_to(w.store, w.cache, target="1", proc_root=_empty_proc(tmp_path))
    assert result.switched and result.from_.number == 2 and _refresh(w) == "FAKE-REFRESH-s1"
    assert w.store.unclaimed_count() == 0


def test_switch_between_the_variants_removes_the_files_of_the_one_that_goes(w, tmp_path):
    _add(w, "a")
    _live(w, "c", variant="code")
    ide.add_login(w.store, w.cache)
    ide.switch_to(w.store, w.cache, target="1", proc_root=_empty_proc(tmp_path))
    assert not (w.cache / "kiro-auth-token-code.json").exists() and _refresh(w) == "FAKE-REFRESH-a"


# --- remove ----------------------------------------------------------------------------------------------------


def test_remove_deletes_the_slot_and_keeps_the_other_numbers(w):
    _two(w)
    gone = ide.remove_account(w.store, w.cache, "second", yes=True)
    roster = w.store.load()
    assert gone.number == 2 and list(roster.accounts) == [1] and roster.active == 1
    assert not (w.root / "credentials" / f"{gone.id}.json").exists()


def test_remove_asks_unless_yes(w):
    _two(w)
    with pytest.raises(ValidationError, match="--yes"):
        ide.remove_account(w.store, w.cache, "2")
    with pytest.raises(ide.Declined):
        ide.remove_account(w.store, w.cache, "2", confirm=lambda q: False)
    assert ide.remove_account(w.store, w.cache, "2", confirm=lambda q: True).number == 2


def test_remove_of_the_live_login_needs_its_own_confirmation(w):
    _two(w)
    with pytest.raises(ValidationError, match="--yes does not cover"):
        ide.remove_account(w.store, w.cache, "1", yes=True)
    with pytest.raises(ide.Declined):
        ide.remove_account(w.store, w.cache, "1", yes=True, confirm_active=lambda q: False)
    gone = ide.remove_account(w.store, w.cache, "1", yes=True, confirm_active=lambda q: True)
    assert gone.number == 1 and w.store.load().active is None


def test_remove_treats_an_unreadable_live_login_as_live(w):
    _two(w)
    (w.cache / "kiro-auth-token.json").write_text("junk")
    with pytest.raises(ValidationError, match="right now"):
        ide.remove_account(w.store, w.cache, "2", yes=True)


def test_remove_notices_a_roster_that_changed_while_it_asked(w):
    _two(w)

    def meanwhile(question):
        roster = w.store.load()
        w.store.save(w.store.with_alias(roster, 2, "renamed"))
        return True

    with pytest.raises(ConfigError, match="changed while waiting"):
        ide.remove_account(w.store, w.cache, "2", confirm=meanwhile)
    assert 2 in w.store.load().accounts


def test_remove_of_an_unknown_account_is_an_error(w):
    with pytest.raises(ConfigError):
        ide.remove_account(w.store, w.cache, "2", yes=True)


def test_labels_never_show_a_token_and_are_safe_text(w):
    account = _add(w, "a")
    assert "FAKE" not in ide.label(account) and "a.example.invalid" in ide.label(account)
    assert ide.label(ide.IdeAccount(3, "aaaaaaaa", "x", alias="x")) == "IDE account 3 (x)"
    assert ide.label(ide.IdeAccount(3, "aaaaaaaa", "x")) == "IDE account 3 (no details)"
    assert ide.start_host(ide.IdeAccount(3, "aaaaaaaa", "x", start_url="http://[bad")) is None


def test_a_login_without_proof_skips_an_account_whose_slot_cannot_be_read(w):
    first = _add(w, "s1", social=True)
    (w.root / "credentials" / f"{first.id}.json").unlink()
    _add(w, "s2", social=True)
    assert ide.owner_of_live(w.store, w.store.load(), idefiles.read_login(w.cache)).number == 2
    assert ide.owner_of_live(w.store, w.store.load(), idefiles.IdeLogin({})) is None
