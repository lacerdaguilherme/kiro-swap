"""ST-007/AC-1: config list/get/set/unset/path with a closed key set, typed values, atomic 0600 writes."""

import json
import os
import stat

import pytest

from kiro_swap import settings
from kiro_swap.exceptions import ConfigError


@pytest.fixture
def cfg(tmp_path):
    return tmp_path / "home" / "settings.json"


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def _stored(path):
    return json.loads(path.read_text())["settings"]


# --- defaults and reading ---------------------------------------------------------


def test_st_007_ac_1_missing_file_gives_defaults_and_nothing_is_set(cfg):
    loaded = settings.load(cfg)
    assert loaded.value("usage.cacheSeconds") == 300
    assert loaded.value("strategy.default") == "rotate"
    assert loaded.value("backups.keep") == 5
    assert loaded.value("autoswitch.threshold") == 99
    assert set(settings.KEYS) == {"usage.cacheSeconds", "strategy.default", "backups.keep", "backups.mode", "backups.maxAgeDays",
                                  "autoswitch.threshold", "ui.language"}  # only keys something reads
    assert loaded.value("backups.mode") == "full" and loaded.value("backups.maxAgeDays") == 0
    assert not any(settings.get(cfg, item.key).is_set for item in settings.list_settings(cfg))
    assert not cfg.exists()


def test_st_007_ac_1_invalid_json_is_an_error_never_silent_defaults(cfg):
    cfg.parent.mkdir(parents=True)
    cfg.write_text("{not json")
    with pytest.raises(ConfigError, match="settings.json"):
        settings.load(cfg)
    with pytest.raises(ConfigError):
        settings.set_value(cfg, "usage.cacheSeconds", "10")
    assert cfg.read_text() == "{not json"


@pytest.mark.parametrize(
    "raw",
    [
        "[]",
        '{"schemaVersion": 2, "settings": {}}',
        '{"settings": {}}',
        '{"schemaVersion": 1, "settings": []}',
        '{"schemaVersion": 1, "settings": {"usage.cacheSeconds": 999999}}',
        '{"schemaVersion": 1, "settings": {"strategy.default": "yes"}}',
    ],
)
def test_st_007_ac_1_a_file_with_the_wrong_shape_or_a_bad_value_is_an_error(cfg, raw):
    cfg.parent.mkdir(parents=True)
    cfg.write_text(raw)
    with pytest.raises(ConfigError):
        settings.load(cfg)


def test_st_007_ac_1_unreadable_path_is_a_config_error(cfg):
    cfg.mkdir(parents=True)  # a directory where the file should be
    with pytest.raises(ConfigError):
        settings.load(cfg)


def test_st_007_ac_1_config_path_is_the_settings_file_under_kswap_home(monkeypatch, tmp_path):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "kh"))
    assert settings.config_path() == tmp_path / "kh" / "settings.json"


# --- set: type and range ----------------------------------------------------------


def test_st_007_ac_1_set_writes_a_typed_value_atomically_with_mode_0600(cfg):
    item = settings.set_value(cfg, "usage.cacheSeconds", "60")
    assert (item.key, item.value, item.is_set) == ("usage.cacheSeconds", 60, True)
    assert _stored(cfg) == {"usage.cacheSeconds": 60}
    assert json.loads(cfg.read_text())["schemaVersion"] == 1
    assert _mode(cfg) == 0o600
    assert _mode(cfg.parent) == 0o700
    assert [p.name for p in cfg.parent.iterdir()] == ["settings.json"]  # no temp file left


@pytest.mark.parametrize("raw", ["-1", "86401", "abc", "", "30.5", "true", "1e3"])
def test_st_007_ac_1_set_refuses_an_int_outside_range_or_of_the_wrong_type(cfg, raw):
    settings.set_value(cfg, "usage.cacheSeconds", "60")
    before = cfg.read_text()
    with pytest.raises(ConfigError, match="usage.cacheSeconds"):
        settings.set_value(cfg, "usage.cacheSeconds", raw)
    assert cfg.read_text() == before


@pytest.mark.parametrize("raw", ["0", "86400"])
def test_st_007_ac_1_set_accepts_the_range_limits(cfg, raw):
    assert settings.set_value(cfg, "usage.cacheSeconds", raw).value == int(raw)


@pytest.mark.parametrize("raw", ["4", "101"])
def test_st_007_ac_1_backups_keep_never_goes_below_the_backup_floor(cfg, raw):
    with pytest.raises(ConfigError, match="backups.keep"):
        settings.set_value(cfg, "backups.keep", raw)


def test_st_007_ac_1_set_checks_a_choice_key(cfg):
    assert settings.set_value(cfg, "strategy.default", "best").value == "best"
    with pytest.raises(ConfigError, match="strategy.default"):
        settings.set_value(cfg, "strategy.default", "maybe")
    assert _stored(cfg) == {"strategy.default": "best"}


@pytest.mark.parametrize("key", ["updates.check", "usage.cachSecondse", "ui.orgTag"])
def test_st_007_ac_1_dropped_keys_are_unknown_and_an_old_file_keeps_them_untouched(cfg, key):
    with pytest.raises(ConfigError, match="unknown setting"):
        settings.set_value(cfg, key, "dark")
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"schemaVersion": 1, "settings": {key: "dark"}}))
    assert [u["key"] for u in settings.to_json(cfg)["unrecognized"]] == [key]
    settings.set_value(cfg, "usage.cacheSeconds", "30")
    assert _stored(cfg) == {key: "dark", "usage.cacheSeconds": 30}


def test_st_007_ac_1_binary_settings_file_is_a_config_error(tmp_path):
    cfg = tmp_path / "settings.json"
    cfg.write_bytes(b"\xff\xfe\x00garbage")
    with pytest.raises(ConfigError, match="UTF-8"):
        settings.load(cfg)


def test_st_007_ac_1_an_absurdly_long_integer_is_a_config_error_with_the_range(tmp_path):
    with pytest.raises(ConfigError, match="usage.cacheSeconds: must be an integer from 0 to 86400"):
        settings.set_value(tmp_path / "s.json", "usage.cacheSeconds", "9" * 5000)


def test_st_007_ac_1_set_checks_choices_and_lists_the_allowed_ones(cfg):
    assert settings.set_value(cfg, "strategy.default", "next-available").value == "next-available"
    with pytest.raises(ConfigError, match="rotate, best, next-available"):
        settings.set_value(cfg, "strategy.default", "worst")
    assert _stored(cfg) == {"strategy.default": "next-available"}


# --- unknown keys -----------------------------------------------------------------


def test_st_007_ac_1_unknown_key_is_refused_with_a_close_suggestion(cfg):
    with pytest.raises(ConfigError, match=r"did you mean 'usage\.cacheSeconds'\?"):
        settings.set_value(cfg, "usage.cachSeconds", "10")
    assert not cfg.exists()


def test_st_007_ac_1_unknown_key_without_a_close_match_names_no_suggestion(cfg):
    with pytest.raises(ConfigError) as err:
        settings.set_value(cfg, "zzzz.qqqq", "1")
    assert "unknown setting" in str(err.value)
    assert "did you mean" not in str(err.value)


def test_st_007_ac_1_get_and_unset_also_refuse_unknown_keys(cfg):
    with pytest.raises(ConfigError, match=r"did you mean 'usage\.cacheSeconds'\?"):
        settings.get(cfg, "usage.cachSeconds")
    with pytest.raises(ConfigError, match=r"did you mean 'usage\.cacheSeconds'\?"):
        settings.unset(cfg, "usage.cachSeconds")


def test_st_007_ac_1_keys_unknown_to_this_version_are_kept_and_reported(cfg):
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"schemaVersion": 1, "settings": {"usage.cachSeconds": 5, "future.key": 1}}))
    settings.set_value(cfg, "strategy.default", "best")
    assert _stored(cfg) == {"usage.cachSeconds": 5, "future.key": 1, "strategy.default": "best"}
    unrecognized = {u["key"]: u["suggestion"] for u in settings.to_json(cfg)["unrecognized"]}
    assert unrecognized == {"usage.cachSeconds": "usage.cacheSeconds", "future.key": None}


# --- unset and reading back -------------------------------------------------------


def test_st_007_ac_1_unset_returns_to_the_default_and_is_idempotent(cfg):
    settings.set_value(cfg, "usage.cacheSeconds", "60")
    item = settings.unset(cfg, "usage.cacheSeconds")
    assert (item.value, item.is_set) == (300, False)
    assert _stored(cfg) == {}
    assert settings.unset(cfg, "usage.cacheSeconds").is_set is False


def test_st_007_ac_1_unset_without_a_file_writes_nothing(cfg):
    assert settings.unset(cfg, "strategy.default").value == "rotate"
    assert not cfg.exists()


def test_st_007_ac_1_get_and_list_report_value_and_is_set(cfg):
    settings.set_value(cfg, "strategy.default", "best")
    got = settings.get(cfg, "strategy.default")
    assert (got.key, got.value, got.is_set) == ("strategy.default", "best", True)
    listed = {i.key: (i.value, i.is_set) for i in settings.list_settings(cfg)}
    assert listed["strategy.default"] == ("best", True)
    assert listed["usage.cacheSeconds"] == (300, False)
    assert set(listed) == set(settings.KEYS)


def test_st_007_ac_1_to_json_matches_the_cswap_shape(cfg):
    settings.set_value(cfg, "usage.cacheSeconds", "15")
    listing = settings.to_json(cfg)
    assert listing["schemaVersion"] == 1
    assert listing["path"] == str(cfg)
    assert {"key": "usage.cacheSeconds", "value": 15, "isSet": True} in listing["settings"]
    assert listing["unrecognized"] == []
    assert settings.to_json(cfg, "usage.cacheSeconds") == {
        "schemaVersion": 1, "key": "usage.cacheSeconds", "value": 15, "isSet": True,
    }


# --- writing safely ---------------------------------------------------------------


def test_st_007_ac_1_set_writes_through_a_symlinked_settings_file_and_keeps_the_link(tmp_path):
    target = tmp_path / "dotfiles" / "kswap-settings.json"
    target.parent.mkdir()
    target.write_text(json.dumps({"schemaVersion": 1, "settings": {"strategy.default": "best"}}))
    link = tmp_path / "home" / "settings.json"
    link.parent.mkdir()
    link.symlink_to(target)
    settings.set_value(link, "usage.cacheSeconds", "30")
    assert link.is_symlink()
    assert _stored(target) == {"strategy.default": "best", "usage.cacheSeconds": 30}


def test_st_007_ac_1_a_failed_write_is_a_config_error_and_keeps_the_old_file(cfg, monkeypatch):
    settings.set_value(cfg, "usage.cacheSeconds", "60")
    before = cfg.read_text()

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(settings, "atomic_write_text", boom)
    with pytest.raises(ConfigError, match="disk full"):
        settings.set_value(cfg, "usage.cacheSeconds", "10")
    assert cfg.read_text() == before
