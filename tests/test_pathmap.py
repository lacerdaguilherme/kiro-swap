"""pathmap: which account `kswap run` uses in which directory."""

from __future__ import annotations

import json
import os

import pytest
from helpers_switch import make_world

from kiro_swap import paths, pathmap
from kiro_swap.exceptions import StoreError, ValidationError


@pytest.fixture
def world(tmp_path, monkeypatch):
    return make_world(tmp_path, monkeypatch)


def account(world, number):
    return world.store.load().accounts[number]


def test_no_file_means_no_mappings(world):
    assert pathmap.load() == {}


def test_add_stores_the_normalized_directory_by_account_id(world, tmp_path):
    (tmp_path / "proj").mkdir()
    link = tmp_path / "link"
    os.symlink(tmp_path / "proj", link)

    directory = pathmap.add(str(link), account(world, 2))

    assert directory == str((tmp_path / "proj").resolve())
    assert json.loads(paths.maps_file().read_text()) == {"schemaVersion": 1, "maps": {directory: account(world, 2).id}}
    assert oct(paths.maps_file().stat().st_mode & 0o777) == "0o600"


def test_add_refuses_a_path_that_is_not_a_directory(world, tmp_path):
    (tmp_path / "file").write_text("x")

    for bad in (str(tmp_path / "missing"), str(tmp_path / "file")):
        with pytest.raises(ValidationError, match="not a directory"):
            pathmap.add(bad, account(world, 1))
    assert not paths.maps_file().exists()


def test_a_directory_can_be_mapped_again_to_another_account(world, tmp_path):
    pathmap.add(str(tmp_path), account(world, 1))
    pathmap.add(str(tmp_path), account(world, 3))

    assert pathmap.load() == {str(tmp_path.resolve()): account(world, 3).id}


def test_resolve_takes_the_nearest_mapped_ancestor(world, tmp_path):
    outer, inner = tmp_path / "outer", tmp_path / "outer" / "inner"
    inner.mkdir(parents=True)
    pathmap.add(str(outer), account(world, 1))
    pathmap.add(str(inner), account(world, 2))
    maps = pathmap.load()

    assert pathmap.resolve(str(inner / "deep"), maps) == (str(inner), account(world, 2).id)
    assert pathmap.resolve(str(outer / "other"), maps) == (str(outer), account(world, 1).id)
    assert pathmap.resolve(str(tmp_path / "elsewhere"), maps) is None
    assert pathmap.resolve(str(inner), {}) is None


def test_remove_drops_one_mapping_and_says_when_there_was_none(world, tmp_path):
    pathmap.add(str(tmp_path), account(world, 1))

    assert pathmap.remove(str(tmp_path)) == str(tmp_path.resolve())
    assert pathmap.remove(str(tmp_path)) is None
    assert pathmap.load() == {}


def test_forget_account_drops_only_its_mappings(world, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    pathmap.add(str(tmp_path / "a"), account(world, 1))
    pathmap.add(str(tmp_path / "b"), account(world, 2))

    pathmap.forget_account(account(world, 1))
    pathmap.forget_account(account(world, 3))  # nothing to forget: nothing is written

    assert list(pathmap.load().values()) == [account(world, 2).id]


def test_account_by_id(world):
    roster = world.store.load()
    assert pathmap.account_by_id(roster, account(world, 2).id) == account(world, 2)
    assert pathmap.account_by_id(roster, "ffffffff") is None


@pytest.mark.parametrize("content", ["not json", "[]", '{"schemaVersion": 2, "maps": {}}', '{"schemaVersion": 1, "maps": {"/x": 3}}',
                                     '{"schemaVersion": 1, "maps": []}'])
def test_a_damaged_maps_file_is_a_store_error(world, content):
    paths.maps_file().write_text(content)

    with pytest.raises(StoreError):
        pathmap.load()
