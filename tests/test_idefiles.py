"""Reading the IDE login out of the SSO cache folder, its identity proof, and writing it back (experimental)."""

from __future__ import annotations

import json
import os
import shutil
import stat

import pytest
from helpers_ide import DEVICE_ID, OTHER_TOOL, login_files, make_ide_world, read_file, write_files

from kiro_swap import idefiles
from kiro_swap.exceptions import SwitchVerifyError, ValidationError


@pytest.fixture
def w(tmp_path, monkeypatch):
    return make_ide_world(tmp_path, monkeypatch)


def test_an_empty_cache_has_no_login(w):
    assert idefiles.read_login(w.cache).is_empty


def test_a_missing_cache_folder_has_no_login(tmp_path):
    assert idefiles.read_login(tmp_path / "nowhere").is_empty


def test_reads_only_the_login_files_and_the_registration_they_name(w):
    write_files(w.cache, login_files("a"))
    login = idefiles.read_login(w.cache)
    assert sorted(login.files) == ["hasha.json", "kiro-auth-token.json", "kiro-connection.json"]
    assert OTHER_TOOL not in login.files


def test_reads_both_variants(w):
    write_files(w.cache, login_files("a"))
    write_files(w.cache, login_files("b", variant="code"))
    login = idefiles.read_login(w.cache)
    assert {"kiro-auth-token.json", "kiro-auth-token-code.json", "hasha.json", "hashb.json"} <= set(login.files)
    assert login.variants == ("base", "code")


def test_summary_comes_from_the_token_and_the_connection(w):
    write_files(w.cache, login_files("a"))
    login = idefiles.read_login(w.cache)
    assert (login.provider, login.auth_method, login.region) == ("Enterprise", "IdC", "us-east-2")
    assert login.start_url == "https://a.example.invalid/start/#/"
    assert login.expires_at == "2030-01-01T00:00:00.000Z"


def test_a_token_that_is_not_json_is_refused_without_quoting_it(w):
    (w.cache / "kiro-auth-token.json").write_text("FAKE-SECRET-NOT-JSON", encoding="utf-8")
    with pytest.raises(ValidationError) as caught:
        idefiles.read_login(w.cache)
    assert "kiro-auth-token.json" in str(caught.value) and "FAKE-SECRET" not in str(caught.value)


def test_a_token_that_is_not_an_object_is_refused(w):
    (w.cache / "kiro-auth-token.json").write_text("[1]", encoding="utf-8")
    with pytest.raises(ValidationError):
        idefiles.read_login(w.cache)


def test_a_token_that_is_not_utf8_is_refused(w):
    (w.cache / "kiro-auth-token.json").write_bytes(b"\xff\xfe")
    with pytest.raises(ValidationError):
        idefiles.read_login(w.cache)


@pytest.mark.parametrize("name", ["../x", "a/b", "", ".hidden", "kiro-auth-token", "x" * 200, 5, None])
def test_a_client_hash_that_could_leave_the_folder_names_no_registration(w, name):
    files = login_files("a")
    files["kiro-auth-token.json"]["clientIdHash"] = name
    write_files(w.cache, files)
    (w.cache.parent / "x.json").write_text('{"clientId": "outside"}', encoding="utf-8")
    login = idefiles.read_login(w.cache)
    assert sorted(login.files) == ["kiro-auth-token.json", "kiro-connection.json"]
    assert login.proof is None


def test_a_client_hash_naming_a_login_file_is_not_a_registration(w):
    files = login_files("a")
    files["kiro-auth-token.json"]["clientIdHash"] = "kiro-connection"
    write_files(w.cache, files)
    assert "kiro-connection.json" in idefiles.read_login(w.cache).files
    assert idefiles.read_login(w.cache).proof is None


def test_the_proof_is_the_start_url_and_the_client_hash(w):
    write_files(w.cache, login_files("a"))
    first = idefiles.read_login(w.cache).proof
    assert first and len(first) == 16
    write_files(w.cache, login_files("a", refresh="ROTATED"))
    assert idefiles.read_login(w.cache).proof == first
    write_files(w.cache, login_files("b"))
    assert idefiles.read_login(w.cache).proof != first


def test_a_social_login_has_no_proof(w):
    write_files(w.cache, login_files("s", social=True))
    login = idefiles.read_login(w.cache)
    assert login.proof is None and login.refresh_tokens == ("FAKE-REFRESH-s",)


def test_a_login_without_start_url_has_no_proof(w):
    files = login_files("a")
    del files["kiro-connection.json"]
    write_files(w.cache, files)
    assert idefiles.read_login(w.cache).proof is None


def test_repr_shows_file_names_only(w):
    write_files(w.cache, login_files("a"))
    text = repr(idefiles.read_login(w.cache))
    assert "kiro-auth-token.json" in text and "FAKE" not in text


def test_validate_refuses_a_token_without_access_or_refresh_token(w):
    files = login_files("a")
    del files["kiro-auth-token.json"]["refreshToken"]
    write_files(w.cache, files)
    with pytest.raises(ValidationError, match="refreshToken"):
        idefiles.validate(idefiles.read_login(w.cache))


def test_validate_refuses_control_characters_in_the_summary(w):
    files = login_files("a")
    files["kiro-auth-token.json"]["provider"] = "bad\x1b[2Jname"
    write_files(w.cache, files)
    with pytest.raises(ValidationError, match="control"):
        idefiles.validate(idefiles.read_login(w.cache))


def test_validate_accepts_a_good_login(w):
    write_files(w.cache, login_files("a"))
    idefiles.validate(idefiles.read_login(w.cache))


def test_the_slot_copy_drops_the_machine_field(w):
    write_files(w.cache, login_files("a", device_id=DEVICE_ID))
    stored = idefiles.read_login(w.cache).for_slot()
    assert "amplitudeDeviceId" not in stored.files["kiro-auth-token.json"]
    assert stored.files["kiro-auth-token.json"]["refreshToken"] == "FAKE-REFRESH-a"


# --- writeback_problem ---------------------------------------------------------------------------------


def _login(w, **kwargs):
    write_files(w.cache, login_files("a", **kwargs))
    return idefiles.read_login(w.cache)


def test_write_back_is_allowed_for_a_newer_token(w):
    old = _login(w, expires="2030-01-01T00:00:00Z")
    new = _login(w, expires="2031-01-01T00:00:00Z")
    assert idefiles.writeback_problem(new, old) is None
    assert idefiles.writeback_problem(old, old) is None


def test_write_back_is_refused_for_an_older_token(w):
    old = _login(w, expires="2030-01-01T00:00:00Z")
    new = _login(w, expires="2031-01-01T00:00:00Z")
    assert "older" in idefiles.writeback_problem(old, new)


def test_write_back_is_refused_for_an_unreadable_expiry(w):
    slot = _login(w)
    live = _login(w, expires="not a date")
    assert "expiresAt" in idefiles.writeback_problem(live, slot)


def test_write_back_is_refused_when_the_variants_differ(w):
    slot = _login(w)
    write_files(w.cache, login_files("a", variant="code"))
    assert "variants" in idefiles.writeback_problem(idefiles.read_login(w.cache), slot)


def test_write_back_is_refused_when_the_registration_is_missing(w):
    slot = _login(w)
    (w.cache / "hasha.json").unlink()
    assert "registration" in idefiles.writeback_problem(idefiles.read_login(w.cache), slot)


def test_write_back_ignores_an_unreadable_slot_expiry(w):
    slot = _login(w, expires="not a date")
    live = _login(w)
    assert idefiles.writeback_problem(live, slot) is None


# --- apply ---------------------------------------------------------------------------------------------


@pytest.fixture
def backups(tmp_path):
    return tmp_path / "bk"


def _target(w, tag, **kwargs):
    """The login of `tag` as a slot would hold it (read from a scratch cache folder)."""
    scratch = w.home / f"scratch-{tag}"
    write_files(scratch, login_files(tag, **kwargs))
    return idefiles.read_login(scratch).for_slot()


def test_apply_replaces_the_login_files_and_nothing_else(w, backups):
    write_files(w.cache, login_files("a", device_id=DEVICE_ID))
    other = (w.cache / OTHER_TOOL).read_text()
    live = idefiles.read_login(w.cache)

    idefiles.apply_login(w.cache, _target(w, "b"), live, backups)

    assert read_file(w.cache, "kiro-auth-token.json")["refreshToken"] == "FAKE-REFRESH-b"
    assert read_file(w.cache, "kiro-connection.json")["startUrl"].startswith("https://b.")
    assert read_file(w.cache, "hashb.json")["clientId"] == "FAKE-CLIENT-b"
    assert (w.cache / OTHER_TOOL).read_text() == other
    assert (w.cache / "hasha.json").exists()  # the old registration is left alone


def test_apply_keeps_the_machine_device_id_of_the_live_login(w, backups):
    write_files(w.cache, login_files("a", device_id=DEVICE_ID))
    idefiles.apply_login(w.cache, _target(w, "b", device_id="other-machine"), idefiles.read_login(w.cache), backups)
    assert read_file(w.cache, "kiro-auth-token.json")["amplitudeDeviceId"] == DEVICE_ID


def test_apply_adds_no_device_id_when_the_live_login_has_none(w, backups):
    write_files(w.cache, login_files("a"))
    idefiles.apply_login(w.cache, _target(w, "b", device_id="other-machine"), idefiles.read_login(w.cache), backups)
    assert "amplitudeDeviceId" not in read_file(w.cache, "kiro-auth-token.json")


def test_apply_without_a_live_login_creates_the_files_0600_in_a_0700_folder(tmp_path, monkeypatch, backups):
    w = make_ide_world(tmp_path, monkeypatch)
    shutil.rmtree(w.cache)
    idefiles.apply_login(w.cache, _target(w, "b"), idefiles.read_login(w.cache), backups)
    for name in ("kiro-auth-token.json", "kiro-connection.json", "hashb.json"):
        assert stat.S_IMODE((w.cache / name).stat().st_mode) == 0o600
    assert stat.S_IMODE(w.cache.stat().st_mode) == 0o700


def test_apply_removes_a_variant_the_target_does_not_have(w, backups):
    write_files(w.cache, login_files("a"))
    write_files(w.cache, login_files("a2", variant="code"))
    idefiles.apply_login(w.cache, _target(w, "b"), idefiles.read_login(w.cache), backups)
    assert not (w.cache / "kiro-auth-token-code.json").exists()
    assert not (w.cache / "kiro-connection-code.json").exists()
    assert (w.cache / "hasha2.json").exists()  # a registration is never deleted


def test_apply_writes_a_variant_the_live_login_does_not_have(w, backups):
    write_files(w.cache, login_files("a"))
    target = _target(w, "b", variant="code")
    idefiles.apply_login(w.cache, target, idefiles.read_login(w.cache), backups)
    assert read_file(w.cache, "kiro-auth-token-code.json")["refreshToken"] == "FAKE-REFRESH-b"
    assert not (w.cache / "kiro-auth-token.json").exists()


def test_apply_backs_up_what_it_replaces_0600(w, backups):
    write_files(w.cache, login_files("a"))
    idefiles.apply_login(w.cache, _target(w, "b"), idefiles.read_login(w.cache), backups)
    [folder] = list(backups.iterdir())
    saved = json.loads((folder / "kiro-auth-token.json").read_text())
    assert saved["refreshToken"] == "FAKE-REFRESH-a"
    assert stat.S_IMODE((folder / "kiro-auth-token.json").stat().st_mode) == 0o600
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert not (folder / OTHER_TOOL).exists()


def test_apply_with_nothing_to_back_up_makes_no_backup(tmp_path, monkeypatch, backups):
    w = make_ide_world(tmp_path, monkeypatch)
    idefiles.apply_login(w.cache, _target(w, "b"), idefiles.read_login(w.cache), backups)
    assert not backups.exists() or list(backups.iterdir()) == []


def test_backups_are_pruned_to_the_floor(w, backups):
    for index in range(8):
        write_files(w.cache, login_files("a"))
        idefiles.apply_login(w.cache, _target(w, f"t{index}"), idefiles.read_login(w.cache), backups, keep=2)
    assert len(list(backups.iterdir())) == idefiles.BACKUP_FLOOR


def test_old_backups_expire_by_age(w, backups):
    old = backups / "20200101-000000-aaaa"
    old.mkdir(parents=True)
    (old / "kiro-auth-token.json").write_text("{}")
    write_files(w.cache, login_files("a"))
    idefiles.apply_login(w.cache, _target(w, "b"), idefiles.read_login(w.cache), backups, max_age_days=30)
    assert not old.exists() and len(list(backups.iterdir())) == 1


def test_pruning_leaves_foreign_entries_alone(w, backups):
    backups.mkdir()
    (backups / "notes.txt").write_text("keep me")
    (backups / "20200101-000000-zz").write_text("a file, not a backup folder")
    write_files(w.cache, login_files("a"))
    idefiles.apply_login(w.cache, _target(w, "b"), idefiles.read_login(w.cache), backups, max_age_days=1)
    assert (backups / "notes.txt").exists() and (backups / "20200101-000000-zz").exists()


def test_apply_refuses_a_symlinked_login_file_and_changes_nothing(w, backups):
    write_files(w.cache, login_files("a"))
    real = w.home / "real-token.json"
    real.write_text((w.cache / "kiro-auth-token.json").read_text())
    (w.cache / "kiro-auth-token.json").unlink()
    (w.cache / "kiro-auth-token.json").symlink_to(real)
    before = real.read_text()
    with pytest.raises(ValidationError, match="symlink"):
        idefiles.apply_login(w.cache, _target(w, "b"), idefiles.read_login(w.cache), backups)
    assert real.read_text() == before and not (w.cache / "hashb.json").exists()


def test_apply_refuses_a_symlinked_cache_folder(w, backups):
    real = w.home / "real-cache"
    w.cache.rename(real)
    w.cache.symlink_to(real)
    with pytest.raises(ValidationError, match="symlink"):
        idefiles.apply_login(w.cache, _target(w, "b"), idefiles.read_login(w.cache), backups)
    assert not (real / "hashb.json").exists()


def test_apply_refuses_a_dangling_symlink_where_it_would_write(w, backups):
    (w.cache / "hashb.json").symlink_to(w.home / "nowhere")
    with pytest.raises(ValidationError, match="symlink"):
        idefiles.apply_login(w.cache, _target(w, "b"), idefiles.read_login(w.cache), backups)


def test_apply_rolls_back_every_file_when_a_write_fails(w, backups, monkeypatch):
    write_files(w.cache, login_files("a"))
    before = {p.name: p.read_text() for p in w.cache.iterdir()}
    real = idefiles.atomic_write_text
    failed = []

    def failing(path, text, **kwargs):
        if path.name == "kiro-auth-token.json" and path.parent == w.cache and not failed:
            failed.append(path)  # the first write of the token fails; the roll-back write works
            raise OSError("disk full")
        return real(path, text, **kwargs)

    monkeypatch.setattr(idefiles, "atomic_write_text", failing)
    with pytest.raises(OSError, match="disk full"):
        idefiles.apply_login(w.cache, _target(w, "b"), idefiles.read_login(w.cache), backups)
    monkeypatch.setattr(idefiles, "atomic_write_text", real)

    assert {p.name: p.read_text() for p in w.cache.iterdir()} == before  # the new registration is gone, the old files are back


def test_apply_reports_a_rollback_that_could_not_finish(w, backups, monkeypatch):
    write_files(w.cache, login_files("a"))
    real = idefiles.atomic_write_text

    def failing(path, text, **kwargs):
        if path.name in ("kiro-auth-token.json", "kiro-connection.json") and path.parent == w.cache:
            raise OSError("disk full")
        return real(path, text, **kwargs)

    monkeypatch.setattr(idefiles, "atomic_write_text", failing)
    with pytest.raises(ValidationError, match="could not be put back.*kiro-connection.json"):
        idefiles.apply_login(w.cache, _target(w, "b"), idefiles.read_login(w.cache), backups)


def test_apply_rolls_back_when_the_read_back_differs(w, backups, monkeypatch):
    write_files(w.cache, login_files("a"))
    before = {p.name: p.read_text() for p in w.cache.iterdir()}
    real = idefiles.read_login

    def lying(cache):
        return idefiles.IdeLogin({**real(cache).files, "kiro-auth-token.json": {"x": 1}})

    monkeypatch.setattr(idefiles, "read_login", lying)
    with pytest.raises(SwitchVerifyError):
        idefiles.apply_login(w.cache, _target(w, "b"), real(w.cache), backups)
    monkeypatch.setattr(idefiles, "read_login", real)
    assert {p.name: p.read_text() for p in w.cache.iterdir()} == before


# --- is the IDE running --------------------------------------------------------------------------------


def _fake_proc(root, pid, exe=None, comm=None):
    folder = root / str(pid)
    folder.mkdir()
    if exe is not None:
        os.symlink(exe, folder / "exe")
    if comm is not None:
        (folder / "comm").write_text(comm + "\n")


def test_ide_pids_finds_the_kiro_process_and_not_kiro_cli(tmp_path):
    proc = tmp_path / "proc"
    proc.mkdir()
    _fake_proc(proc, 11, exe="/opt/Kiro/kiro")
    _fake_proc(proc, 12, exe="/home/u/.local/bin/kiro-cli")
    _fake_proc(proc, 13, exe="/usr/share/kiro/Kiro (deleted)")
    _fake_proc(proc, 14, comm="kiro")
    _fake_proc(proc, 15, comm="kiro-cli")
    _fake_proc(proc, 16, exe="/usr/bin/bash", comm="bash")
    _fake_proc(proc, 17)
    (proc / "self").mkdir()
    _fake_proc(proc, os.getpid(), comm="kiro")  # this very process is never counted
    assert idefiles.ide_pids(proc) == [11, 13, 14]


def test_ide_pids_is_empty_without_proc(tmp_path):
    assert idefiles.ide_pids(tmp_path / "missing") == []


def test_an_empty_login_says_nothing_about_itself():
    empty = idefiles.IdeLogin({})
    assert (empty.provider, empty.auth_method, empty.region, empty.start_url, empty.expires_at, empty.proof) == (None,) * 6
    assert empty.refresh_tokens == () and empty.variants == ()
    with pytest.raises(ValidationError, match="no IDE login"):
        idefiles.validate(empty)


def test_a_process_that_cannot_be_read_is_not_counted(tmp_path):
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "5").mkdir()
    (proc / "5" / "comm").mkdir()  # reading it fails: no name, not the IDE
    assert idefiles.ide_pids(proc) == []
