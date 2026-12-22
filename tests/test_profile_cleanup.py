"""purge and remove leave no profile behind (FIX-S4/C1, S5/C2): the profiles hold copies of the logins."""

from __future__ import annotations

import os

import pytest
from helpers_run import make_run_kiro
from helpers_switch import make_world

from kiro_swap import accounts, maintenance, paths, pathmap, runs
from kiro_swap.exceptions import StoreError, ValidationError


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    w.cli = make_run_kiro(w.cli_dir)
    monkeypatch.chdir(tmp_path)
    return w


def account(world, number):
    return world.store.load().accounts[number]


def ran(world, number):
    runs.run_account(world.store, account(world, number), ["chat"], cli=world.cli, base_env=os.environ)


def test_purge_removes_the_profiles_and_the_directory_maps(world, tmp_path):
    ran(world, 2)
    pathmap.add(str(tmp_path), account(world, 2))
    assert paths.profiles_dir().is_dir() and paths.maps_file().is_file()

    summary = maintenance.purge_all(world.store, yes=True, confirm=None)

    assert {"profiles", "maps.json"} <= set(summary.removed)
    assert not paths.profiles_dir().exists() and not paths.maps_file().exists()
    assert not any("data.sqlite3" in str(p) for p in world.root.rglob("*"))


def test_purge_leaves_the_real_kiro_cli_runtime_alone(world, tmp_path):
    runtime = tmp_path / "xdg" / "kiro-cli" / "runtime"
    runtime.mkdir()
    (runtime / "keep.txt").write_text("keep")
    ran(world, 2)
    profile_runtime = runs.profile_dir(account(world, 2)) / "xdg" / "kiro-cli" / "runtime"
    assert profile_runtime.is_symlink()

    maintenance.purge_all(world.store, yes=True, confirm=None)

    assert (runtime / "keep.txt").read_text() == "keep" and world.db.is_file()


def test_purge_is_refused_while_a_run_is_in_progress(world):
    ran(world, 2)

    with runs.RunLock(account(world, 2)):
        with pytest.raises(ValidationError, match="in progress"):
            maintenance.purge_all(world.store, yes=True, confirm=None)

    assert paths.profiles_dir().is_dir() and world.store.load().accounts


def test_purge_does_not_ask_when_a_run_is_in_progress(world):
    asked = []
    with runs.RunLock(account(world, 2)):
        with pytest.raises(ValidationError, match="in progress"):
            maintenance.purge_all(world.store, yes=False, confirm=lambda message: asked.append(message) or True)

    assert asked == []


def test_a_run_that_starts_after_the_first_look_stops_the_purge(world, monkeypatch):
    ran(world, 2)
    lock = runs.RunLock(account(world, 2))
    real = maintenance._present
    looks = []

    def present(root):
        found = real(root)
        looks.append(found)
        if len(looks) == 2:
            lock.__enter__()  # the run begins after the first look, before the removal
        return found

    monkeypatch.setattr(maintenance, "_present", present)
    try:
        with pytest.raises(ValidationError, match="in progress"):
            maintenance.purge_all(world.store, yes=True, confirm=None)
    finally:
        lock.__exit__()

    assert paths.profiles_dir().is_dir()


# ---- remove ----


def test_remove_with_a_corrupt_maps_file_still_deletes_the_profile_and_says_so(world):
    ran(world, 2)
    target = account(world, 2)
    paths.maps_file().write_text("{ not json")

    with pytest.raises(StoreError, match="removed.*maps.json"):
        accounts.remove_account(world.store, "2", yes=True, confirm_active=lambda m: True)

    assert 2 not in world.store.load().accounts
    assert not runs.profile_dir(target).exists()


def test_a_profile_that_cannot_be_deleted_is_reported_not_hidden(world, monkeypatch):
    ran(world, 2)

    def failing(path, onexc=None, **kwargs):
        onexc(os.unlink, str(path), PermissionError(13, "Permission denied"))

    monkeypatch.setattr(runs.shutil, "rmtree", failing)

    with pytest.raises(StoreError, match="profile"):
        accounts.remove_account(world.store, "2", yes=True, confirm_active=lambda m: True)

    assert 2 not in world.store.load().accounts


def test_remove_cleans_the_profile_and_the_maps_of_the_account(world, tmp_path):
    ran(world, 2)
    pathmap.add(str(tmp_path), account(world, 2))
    target = account(world, 2)

    accounts.remove_account(world.store, "2", yes=True, confirm_active=lambda m: True)

    assert not runs.profile_dir(target).exists() and pathmap.load() == {}
