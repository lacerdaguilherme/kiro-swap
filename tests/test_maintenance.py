"""ST-007/AC-3 (unclaimed, purge) and ST-007/AC-4 (upgrade)."""

import subprocess
from pathlib import Path

import pytest
from helpers_data import fake_tool, make_store, tool_calls
from helpers_foundation import make_rows

from kiro_swap import maintenance
from kiro_swap.exceptions import ConfigError, LockTimeout, ValidationError
from kiro_swap.locking import FileLock
from kiro_swap.store import Store

PURGED = ("sequence.json", "maps.json", "profiles", "credentials", "unclaimed", "pending", "backups", "cache", "scratch", "settings.json", "ide", "encryption.json")


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "root"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))


@pytest.fixture
def kiro_db(tmp_path):
    db = tmp_path / "xdg" / "kiro-cli" / "data.sqlite3"
    db.parent.mkdir(parents=True)
    db.write_text("THE LIVE LOGIN")
    return db


@pytest.fixture
def full(tmp_path):
    """A store with every kswap-owned path present, plus a stranger file."""
    st = make_store(tmp_path / "root", 2)
    st.stash_unclaimed(make_rows("orphan"))
    for name in ("backups", "cache", "scratch", "pending", "ide"):
        (st.root / name).mkdir()
        (st.root / name / "f.bin").write_text("x")
    (st.root / "settings.json").write_text("{}")
    (st.root / "maps.json").write_text("{}")
    (st.root / "encryption.json").write_text("{}")
    (st.root / "profiles" / "00000001" / "xdg").mkdir(parents=True)
    (st.root / "profiles" / "00000001.lock").write_text("")
    (st.root / "notes.txt").write_text("not ours")
    return st


# --- unclaimed (UC-12) ------------------------------------------------------------------


def test_st_007_ac_3_unclaimed_list_shows_metadata_only(tmp_path):
    st = Store(tmp_path / "root")
    uid = st.stash_unclaimed(make_rows("orphan"))
    listed = maintenance.unclaimed_list(st)
    assert [u["id"] for u in listed] == [uid]
    assert listed[0]["fingerprint"] == make_rows("orphan").fingerprint
    assert listed[0]["tokenTypes"] == ["odic"]
    assert "FAKE-ACCESS" not in str(listed) and "FAKE-REFRESH" not in str(listed)


def test_st_007_ac_3_unclaimed_list_is_empty_without_any_stash(tmp_path):
    assert maintenance.unclaimed_list(Store(tmp_path / "root")) == []


def test_st_007_ac_3_unclaimed_purge_deletes_only_the_named_login(tmp_path):
    st = Store(tmp_path / "root")
    keep, drop = st.stash_unclaimed(make_rows("a")), st.stash_unclaimed(make_rows("b"))
    maintenance.unclaimed_purge(st, drop)
    assert [u["id"] for u in maintenance.unclaimed_list(st)] == [keep]


@pytest.mark.parametrize("uid", ["deadbeef", "../sequence", ""])
def test_st_007_ac_3_unclaimed_purge_of_an_unknown_id_is_a_config_error(st_with_stash, uid):
    with pytest.raises(ConfigError, match="no unclaimed login"):
        maintenance.unclaimed_purge(st_with_stash, uid)
    assert len(maintenance.unclaimed_list(st_with_stash)) == 1
    assert (st_with_stash.root / "sequence.json").exists()


@pytest.fixture
def st_with_stash(tmp_path):
    st = make_store(tmp_path / "root", 1)
    st.stash_unclaimed(make_rows("orphan"))
    return st


# --- purge (UC-11) -----------------------------------------------------------------------


def test_st_007_ac_3_purge_with_yes_removes_only_kswap_data_and_never_the_kiro_login(full, kiro_db):
    summary = maintenance.purge_all(full, yes=True, confirm=None)
    assert set(summary.removed) == set(PURGED)
    assert summary.declined is False
    assert sorted(p.name for p in full.root.iterdir()) == [".lock", "notes.txt"]
    assert kiro_db.read_text() == "THE LIVE LOGIN"


def test_st_007_ac_3_purge_without_yes_and_without_a_way_to_ask_is_refused(full):
    with pytest.raises(ValidationError, match="--yes"):
        maintenance.purge_all(full, yes=False, confirm=None)
    assert (full.root / "sequence.json").exists() and (full.root / "credentials").is_dir()


def test_st_007_ac_3_the_purge_list_is_exactly_the_kswap_owned_paths_relative_to_its_root():
    assert sorted(maintenance.PURGE_TARGETS) == sorted(PURGED)
    assert all("/" not in name and not name.startswith(".") for name in maintenance.PURGE_TARGETS)


def test_st_007_ac_3_purge_asks_first_listing_what_goes_and_what_stays(full):
    asked = []
    maintenance.purge_all(full, yes=False, confirm=lambda message: asked.append(message) or True)
    assert len(asked) == 1
    for name in PURGED:
        assert name in asked[0]
    assert "kiro-cli" in asked[0] and "[y/N]" in asked[0]
    assert not (full.root / "credentials").exists()


def test_st_007_ac_3_purge_answered_no_removes_nothing(full):
    summary = maintenance.purge_all(full, yes=False, confirm=lambda _m: False)
    assert (summary.removed, summary.declined) == ((), True)
    assert (full.root / "sequence.json").exists() and (full.root / "backups" / "f.bin").exists()


def test_st_007_ac_3_purge_with_yes_does_not_ask(full):
    def never(_message):
        raise AssertionError("must not ask")

    assert maintenance.purge_all(full, yes=True, confirm=never).removed


def test_st_007_ac_3_purge_with_nothing_to_remove_neither_asks_nor_creates_the_directory(tmp_path):
    st = Store(tmp_path / "root")

    def never(_message):
        raise AssertionError("must not ask")

    summary = maintenance.purge_all(st, yes=False, confirm=never)
    assert (summary.removed, summary.declined) == ((), False)
    assert not (tmp_path / "root").exists()


def test_st_007_ac_3_purge_removes_a_symlink_but_never_what_it_points_to(full, tmp_path, kiro_db):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.txt").write_text("keep")
    precious = tmp_path / "precious.json"
    precious.write_text("precious")
    for name in ("credentials", "backups"):
        for child in (full.root / name).iterdir():
            child.unlink()
        (full.root / name).rmdir()
        (full.root / name).symlink_to(elsewhere)
    (full.root / "settings.json").unlink()
    (full.root / "settings.json").symlink_to(precious)
    (full.root / "cache" / "db-link").symlink_to(kiro_db)  # a link to the login inside a purged folder
    maintenance.purge_all(full, yes=True, confirm=None)
    assert (elsewhere / "keep.txt").read_text() == "keep"
    assert precious.read_text() == "precious"
    assert kiro_db.read_text() == "THE LIVE LOGIN"
    assert not (full.root / "credentials").is_symlink() and not (full.root / "settings.json").is_symlink()


def test_st_007_ac_3_purge_refuses_when_the_kiro_database_lives_inside_a_folder_it_would_delete(full, tmp_path, monkeypatch):
    inside = full.root / "backups"
    monkeypatch.setenv("XDG_DATA_HOME", str(inside))
    db = inside / "kiro-cli" / "data.sqlite3"
    db.parent.mkdir()
    db.write_text("THE LIVE LOGIN")
    with pytest.raises(ValidationError, match="kiro-cli"):
        maintenance.purge_all(full, yes=True, confirm=None)
    assert db.read_text() == "THE LIVE LOGIN" and (full.root / "sequence.json").exists()


def test_st_007_ac_3_a_target_that_cannot_be_removed_is_reported_and_the_others_still_go(full, monkeypatch):
    real = maintenance._remove

    def flaky(target):
        if target.name == "unclaimed":
            raise PermissionError(13, "Permission denied", str(target / "inner"))
        real(target)

    monkeypatch.setattr(maintenance, "_remove", flaky)
    with pytest.raises(ValidationError) as caught:
        maintenance.purge_all(full, yes=True, confirm=None)
    message = str(caught.value)
    assert "removed: " in message and "sequence.json" in message and "backups" in message
    assert "could not remove: unclaimed (Permission denied)" in message
    assert sorted(p.name for p in full.root.iterdir()) == [".lock", "notes.txt", "unclaimed"]


def test_st_007_ac_3_purge_waits_for_the_lock_and_gives_up_without_deleting(full, monkeypatch):
    monkeypatch.setattr(maintenance, "FileLock", lambda path: FileLock(path, timeout=0.2))
    with FileLock(full.root / ".lock"):
        with pytest.raises(LockTimeout):
            maintenance.purge_all(full, yes=True, confirm=None)
    assert (full.root / "sequence.json").exists()


# --- upgrade (UC-11) ------------------------------------------------------------------------


def _env(bin_dir: Path) -> dict[str, str]:
    return {"PATH": str(bin_dir), "HOME": "/nonexistent-home"}


def test_st_007_ac_4_uv_tool_install_is_detected_and_upgrades_the_kiro_swap_package(tmp_path):
    bin_dir = tmp_path / "bin"
    fake_tool(bin_dir, "uv", stdout="kiro-swap v0.1.0\n- kswap\n- kiro-swap\n")
    assert maintenance.upgrade_command(_env(bin_dir)) == [str(bin_dir / "uv"), "tool", "upgrade", "kiro-swap"]
    assert tool_calls(bin_dir, "uv") == [["tool", "list"]]  # detection only lists; it never upgrades


def test_st_007_ac_4_pipx_install_is_detected_when_uv_does_not_own_the_package(tmp_path):
    bin_dir = tmp_path / "bin"
    fake_tool(bin_dir, "uv", stdout="ruff v0.5.0\n")
    fake_tool(bin_dir, "pipx", stdout="kiro-swap 0.1.0\n")
    assert maintenance.upgrade_command(_env(bin_dir)) == [str(bin_dir / "pipx"), "upgrade", "kiro-swap"]
    assert tool_calls(bin_dir, "pipx") == [["list", "--short"]]


def test_st_007_ac_4_a_similarly_named_package_is_not_kiro_swap(tmp_path):
    bin_dir = tmp_path / "bin"
    fake_tool(bin_dir, "uv", stdout="kiro-swap-extras v1\nnot-kiro-swap v2\n")
    assert maintenance.upgrade_command(_env(bin_dir)) is None


def test_st_007_ac_4_no_uv_and_no_pipx_means_no_command_and_run_upgrade_explains_what_to_do(tmp_path):
    bin_dir = tmp_path / "empty"
    bin_dir.mkdir()
    assert maintenance.upgrade_command(_env(bin_dir)) is None
    with pytest.raises(ConfigError, match="uv tool upgrade kiro-swap") as err:
        maintenance.run_upgrade(_env(bin_dir))
    assert "pipx upgrade kiro-swap" in str(err.value)


def test_st_007_ac_4_a_failing_or_missing_probe_counts_as_not_installed_that_way(tmp_path):
    bin_dir = tmp_path / "bin"
    fake_tool(bin_dir, "uv", stdout="kiro-swap v1\n", rc=1)

    def boom(*_a, **_k):
        raise subprocess.TimeoutExpired("uv", 30)

    assert maintenance.upgrade_command(_env(bin_dir)) is None
    assert maintenance.upgrade_command(_env(bin_dir), runner=boom) is None


def test_st_007_ac_4_run_upgrade_runs_the_detected_command_and_returns_its_exit_code(tmp_path):
    bin_dir = tmp_path / "bin"
    fake_tool(bin_dir, "uv", stdout="kiro-swap v0.1.0\n")
    seen = []

    def runner(cmd, **kwargs):
        seen.append((list(cmd), kwargs.get("env")))
        out = "kiro-swap v0.1.0\n" if cmd[1:3] == ["tool", "list"] else ""
        return subprocess.CompletedProcess(cmd, 7 if "upgrade" in cmd else 0, out, "")

    env = _env(bin_dir)
    assert maintenance.run_upgrade(env, runner=runner) == 7
    uv = str(bin_dir / "uv")
    assert [c for c, _ in seen] == [[uv, "tool", "list"], [uv, "tool", "upgrade", "kiro-swap"]]
    assert all(e == env for _, e in seen)


def test_st_007_ac_4_run_upgrade_really_invokes_only_the_fake_tool(tmp_path):
    bin_dir = tmp_path / "bin"
    fake_tool(bin_dir, "pipx", stdout="kiro-swap 0.1.0\n")
    assert maintenance.run_upgrade(_env(bin_dir)) == 0
    assert tool_calls(bin_dir, "pipx") == [["list", "--short"], ["upgrade", "kiro-swap"]]


# --- purge refuses a data root that is not the current user's -------------------------------------------


def test_purge_refuses_a_root_owned_by_another_user(full, kiro_db, monkeypatch):
    monkeypatch.setattr(maintenance.os, "getuid", lambda: full.root.stat().st_uid + 1)

    with pytest.raises(ValidationError, match="not owned by you"):
        maintenance.purge_all(full, yes=True, confirm=None)

    assert (full.root / "sequence.json").exists() and (full.root / "notes.txt").exists()


def test_purge_of_a_root_that_does_not_exist_is_still_a_noop(tmp_path, kiro_db):
    assert maintenance.purge_all(Store(tmp_path / "never-made"), yes=True, confirm=None).removed == ()
