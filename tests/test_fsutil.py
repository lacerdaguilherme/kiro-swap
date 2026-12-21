"""ST-001/AC-1: 0700 directories, 0600 files, atomic write, no symlink on credentials."""

import json
import os
import stat

import pytest

from kiro_swap import fsutil
from kiro_swap.exceptions import ValidationError


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_st_001_ac_1_ensure_dir_creates_nested_dirs_0700(tmp_path):
    old = os.umask(0)
    try:
        target = fsutil.ensure_dir(tmp_path / "a" / "b" / "c")
    finally:
        os.umask(old)
    assert target == tmp_path / "a" / "b" / "c"
    assert [_mode(tmp_path / "a"), _mode(tmp_path / "a" / "b"), _mode(target)] == [0o700] * 3


def test_st_001_ac_1_ensure_dir_tightens_a_loose_existing_dir(tmp_path):
    d = tmp_path / "loose"
    d.mkdir(mode=0o755)
    os.chmod(d, 0o755)
    fsutil.ensure_dir(d)
    assert _mode(d) == 0o700


def test_st_001_ac_1_ensure_dir_never_loosens_a_stricter_dir(tmp_path):
    d = tmp_path / "strict"
    d.mkdir()
    os.chmod(d, 0o500)
    try:
        fsutil.ensure_dir(d)
        assert _mode(d) == 0o500
    finally:
        os.chmod(d, 0o700)


def test_st_001_ac_1_atomic_write_creates_file_0600_even_with_umask_zero(tmp_path):
    target = tmp_path / "secret.txt"
    old = os.umask(0)
    try:
        fsutil.atomic_write_text(target, "hello")
    finally:
        os.umask(old)
    assert target.read_text() == "hello"
    assert _mode(target) == 0o600


def test_st_001_ac_1_atomic_write_temp_file_is_0600_before_the_rename(tmp_path, monkeypatch):
    seen = {}
    real_replace = os.replace

    def spy(src, dst):
        seen["mode"] = _mode(src)
        seen["same_dir"] = os.path.dirname(src) == os.path.dirname(dst)
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    fsutil.atomic_write_text(tmp_path / "f", "x")
    assert seen["mode"] == 0o600  # read from the temp file's real stat at rename time
    assert seen["same_dir"] is True


def test_st_001_ac_1_atomic_write_opens_the_temp_file_with_mode_0600(tmp_path, monkeypatch):
    modes = []
    real_open = os.open

    def spy(path, flags, mode=0o777, **kw):
        modes.append(mode)
        return real_open(path, flags, mode, **kw)

    monkeypatch.setattr(os, "open", spy)
    fsutil.atomic_write_text(tmp_path / "f", "x")
    assert modes[0] == 0o600  # the temp file is never created wider, whatever the umask


def test_st_001_ac_1_atomic_write_honours_a_custom_mode(tmp_path):
    fsutil.atomic_write_text(tmp_path / "f", "x", mode=0o640)
    assert _mode(tmp_path / "f") == 0o640


def test_st_001_ac_1_atomic_write_replaces_content_and_leaves_no_temp(tmp_path):
    target = tmp_path / "f"
    fsutil.atomic_write_text(target, "one")
    fsutil.atomic_write_text(target, "two")
    assert target.read_text() == "two"
    assert [p.name for p in tmp_path.iterdir()] == ["f"]


def test_st_001_ac_1_atomic_write_failure_keeps_old_content_and_cleans_temp(tmp_path, monkeypatch):
    target = tmp_path / "f"
    fsutil.atomic_write_text(target, "old")

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        fsutil.atomic_write_text(target, "new")
    assert target.read_text() == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["f"]


def test_st_001_ac_1_atomic_write_refuses_symlink_destination(tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("keep")
    link = tmp_path / "cred.json"
    link.symlink_to(victim)
    with pytest.raises(ValidationError, match="symlink"):
        fsutil.atomic_write_text(link, "stolen")
    assert victim.read_text() == "keep"
    assert link.is_symlink()


def test_st_001_ac_1_atomic_write_refuses_dangling_symlink_destination(tmp_path):
    link = tmp_path / "cred.json"
    link.symlink_to(tmp_path / "nowhere")
    with pytest.raises(ValidationError):
        fsutil.atomic_write_text(link, "x")
    assert not (tmp_path / "nowhere").exists()


def test_st_001_ac_1_atomic_write_can_follow_a_symlink_when_asked(tmp_path):
    real = tmp_path / "real"
    real.write_text("old")
    link = tmp_path / "link"
    link.symlink_to(real)
    fsutil.atomic_write_text(link, "new", follow_symlink=True)
    assert link.is_symlink() and real.read_text() == "new"


def test_st_001_ac_1_atomic_write_json_roundtrips_through_read_json(tmp_path):
    target = tmp_path / "d.json"
    fsutil.atomic_write_json(target, {"a": [1, 2], "b": "é"})
    assert fsutil.read_json(target) == {"a": [1, 2], "b": "é"}
    assert _mode(target) == 0o600


def test_st_001_ac_1_read_json_rejects_invalid_json(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(ValidationError, match="bad.json"):
        fsutil.read_json(bad)


def test_st_001_ac_1_read_json_missing_file_raises_oserror(tmp_path):
    with pytest.raises(FileNotFoundError):
        fsutil.read_json(tmp_path / "missing.json")


def test_st_001_ac_2_read_json_invalid_utf8_is_a_validation_error(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_bytes(b'{"a": "\xff\xfe-SECRET-BYTES"}')
    with pytest.raises(ValidationError, match="bad.json") as info:
        fsutil.read_json(bad)
    assert "SECRET" not in str(info.value) and "0xff" not in str(info.value)


def test_st_001_ac_2_read_json_too_deeply_nested_is_a_validation_error(tmp_path):
    deep = tmp_path / "deep.json"
    deep.write_text("[" * 100000)
    with pytest.raises(ValidationError, match="deep.json"):
        fsutil.read_json(deep)


def test_st_001_ac_1_ensure_dir_refuses_a_dangling_symlink_leaf(tmp_path):
    link = tmp_path / "creds"
    link.symlink_to(tmp_path / "nowhere")
    with pytest.raises(ValidationError, match="not a directory"):
        fsutil.ensure_dir(link)
    assert not (tmp_path / "nowhere").exists()


def test_st_001_ac_1_ensure_dir_refuses_a_file_in_the_way(tmp_path):
    (tmp_path / "creds").write_text("x")
    os.chmod(tmp_path / "creds", 0o644)
    with pytest.raises(ValidationError, match="not a directory"):
        fsutil.ensure_dir(tmp_path / "creds")
    assert _mode(tmp_path / "creds") == 0o644  # never chmod a file


def test_st_001_ac_1_ensure_dir_refuses_a_dangling_symlink_parent(tmp_path):
    link = tmp_path / "root"
    link.symlink_to(tmp_path / "nowhere")
    with pytest.raises(ValidationError, match="not a directory"):
        fsutil.ensure_dir(link / "credentials")


def test_st_001_ac_1_atomic_write_fsyncs_the_file_and_its_directory(tmp_path, monkeypatch):
    synced = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(stat.S_ISDIR(os.fstat(fd).st_mode)), real(fd))[1])
    fsutil.atomic_write_text(tmp_path / "f", "data")
    assert sorted(synced) == [False, True]  # the temp file, then the directory entry


def test_st_001_ac_1_atomic_write_follow_symlink_with_dangling_link_creates_the_target(tmp_path):
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "target")
    fsutil.atomic_write_text(link, "new", follow_symlink=True)
    assert link.is_symlink() and (tmp_path / "target").read_text() == "new"
