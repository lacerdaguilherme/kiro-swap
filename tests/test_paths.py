"""ST-001/AC-1: where kswap and kiro-cli keep their files (env is read on every call)."""

from pathlib import Path

from kiro_swap import paths


def _clear(monkeypatch):
    for var in ("KSWAP_HOME", "XDG_DATA_HOME"):
        monkeypatch.delenv(var, raising=False)


def test_st_001_ac_1_data_root_prefers_kswap_home(monkeypatch, tmp_path):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "kh"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert paths.data_root() == tmp_path / "kh"


def test_st_001_ac_1_data_root_uses_absolute_xdg_data_home(monkeypatch, tmp_path):
    _clear(monkeypatch)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert paths.data_root() == tmp_path / "xdg" / "kiro-swap"


def test_st_001_ac_1_data_root_ignores_relative_xdg_data_home(monkeypatch, tmp_path):
    _clear(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", "relative/dir")
    assert paths.data_root() == tmp_path / ".local" / "share" / "kiro-swap"


def test_st_001_ac_1_data_root_defaults_under_home(monkeypatch, tmp_path):
    _clear(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert paths.data_root() == tmp_path / ".local" / "share" / "kiro-swap"


def test_st_001_ac_1_paths_follow_environment_changes(monkeypatch, tmp_path):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "a"))
    first = paths.data_root()
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "b"))
    assert (first, paths.data_root()) == (tmp_path / "a", tmp_path / "b")


def test_st_001_ac_1_kiro_data_dir_and_files_follow_xdg(monkeypatch, tmp_path):
    _clear(monkeypatch)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert paths.kiro_data_dir() == tmp_path / "kiro-cli"
    assert paths.kiro_db() == tmp_path / "kiro-cli" / "data.sqlite3"


def test_st_001_ac_1_kiro_data_dir_defaults_under_home(monkeypatch, tmp_path):
    _clear(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert paths.kiro_data_dir() == tmp_path / ".local" / "share" / "kiro-cli"


def test_st_001_ac_1_kswap_layout_lives_under_data_root(monkeypatch, tmp_path):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path))
    expected = {
        paths.sequence_file: "sequence.json",
        paths.credentials_dir: "credentials",
        paths.backups_dir: "backups",
        paths.scratch_dir: "scratch",
        paths.cache_dir: "cache",
        paths.settings_file: "settings.json",
        paths.lock_file: ".lock",
    }
    for fn, name in expected.items():
        assert fn() == Path(tmp_path) / name, fn.__name__


def test_st_001_ac_1_relative_kswap_home_is_made_absolute(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KSWAP_HOME", "rel/dir")
    assert paths.data_root() == tmp_path / "rel" / "dir"
    assert paths.credentials_dir().is_absolute()


def test_st_001_ac_1_kiro_refresh_lock_is_not_part_of_the_api():
    assert not hasattr(paths, "kiro_refresh_lock")
