"""`export --full` (settings, credit readings, active number) and `import -` (stdin)."""

from __future__ import annotations

import io
import json
import os
import sys

import pytest
from helpers_data import bundle, entry, make_store, write_bundle
from helpers_foundation import make_rows

from kiro_swap import cli, settings, transfer
from kiro_swap.exceptions import ConfigError, ValidationError
from kiro_swap.models import Usage
from kiro_swap.store import Store
from kiro_swap.usage import UsageCache


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "root"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("KSWAP_ALLOW_ROOT", "1")


def _reading(used: float, at: str) -> Usage:
    return Usage(status="ok", used=used, limit=100.0, percent=used, plan="KIRO POWER", resets_on="2027-01-01", fetched_at=at, semantics="used")


def _store_with_reading(tmp_path, count=2):
    st = make_store(tmp_path / "root", count)
    cache = UsageCache(tmp_path / "root" / "cache" / "usage.json")
    cache.put(st.load().accounts[1].fingerprint, _reading(10.0, "2026-12-20T10:00:00+00:00"))
    return st, cache


# --- export --full -------------------------------------------------------------------------------------


def test_slim_export_has_none_of_the_full_fields(tmp_path):
    st, cache = _store_with_reading(tmp_path)
    out = tmp_path / "slim.json"

    transfer.export_accounts(st, out, cache=cache)

    data = json.loads(out.read_text())
    assert not {"full", "settings", "activeAccountNumber"} & set(data)
    assert all("usage" not in a for a in data["accounts"])


def test_full_export_carries_settings_readings_and_the_active_number(tmp_path):
    st, cache = _store_with_reading(tmp_path)
    settings.set_value(None, "strategy.default", "best")
    out = tmp_path / "full.json"

    transfer.export_accounts(st, out, full=True, cache=cache)

    data = json.loads(out.read_text())
    assert data["full"] is True and data["activeAccountNumber"] == 1
    assert data["settings"] == {"strategy.default": "best"}  # only what the user set
    first, second = data["accounts"]
    assert first["usage"]["used"] == 10.0 and first["usage"]["fetchedAt"] == "2026-12-20T10:00:00+00:00"
    assert "usage" not in second  # no reading cached for it
    assert first["usage"]["resetsOn"] == "2027-01-01" and "resets_on" not in first["usage"]


def test_full_export_without_a_cache_has_no_readings(tmp_path):
    st = make_store(tmp_path / "root", 1)
    out = tmp_path / "full.json"

    transfer.export_accounts(st, out, full=True)

    assert "usage" not in json.loads(out.read_text())["accounts"][0]


# --- import of a full export -------------------------------------------------------------------------------


def test_import_adopts_settings_the_user_has_not_set_and_newer_readings(tmp_path):
    src_store, src_cache = _store_with_reading(tmp_path / "a")
    settings.set_value(None, "strategy.default", "best")
    settings.set_value(None, "usage.cacheSeconds", "60")
    out = tmp_path / "full.json"
    transfer.export_accounts(src_store, out, full=True, cache=src_cache)

    dst_root = tmp_path / "b" / "root"
    os.environ["KSWAP_HOME"] = str(dst_root)
    dst = Store(dst_root)
    dst_cache = UsageCache(dst_root / "cache" / "usage.json")
    settings.set_value(None, "usage.cacheSeconds", "999")  # already set here: kept

    summary = transfer.import_accounts(dst, out, cache=dst_cache, with_settings=True)

    assert summary.settings == ("strategy.default",) and summary.readings == 1
    assert settings.get(None, "strategy.default").value == "best"
    assert settings.get(None, "usage.cacheSeconds").value == 999
    fingerprint = dst.load().accounts[1].fingerprint
    assert dst_cache.get(fingerprint).used == 10.0


def test_import_force_overwrites_the_settings_that_are_set_here(tmp_path):
    src_store, src_cache = _store_with_reading(tmp_path / "a")
    settings.set_value(None, "usage.cacheSeconds", "60")
    out = tmp_path / "full.json"
    transfer.export_accounts(src_store, out, full=True, cache=src_cache)
    os.environ["KSWAP_HOME"] = str(tmp_path / "b" / "root")
    settings.set_value(None, "usage.cacheSeconds", "999")

    summary = transfer.import_accounts(Store(tmp_path / "b" / "root"), out, force=True, with_settings=True)

    assert summary.settings == ("usage.cacheSeconds",) and settings.get(None, "usage.cacheSeconds").value == 60


def test_import_leaves_the_settings_alone_without_with_settings_and_says_what_it_did_not_apply(tmp_path):
    src_store, src_cache = _store_with_reading(tmp_path / "a")
    settings.set_value(None, "strategy.default", "best")
    out = tmp_path / "full.json"
    transfer.export_accounts(src_store, out, full=True, cache=src_cache)
    os.environ["KSWAP_HOME"] = str(tmp_path / "b" / "root")

    summary = transfer.import_accounts(Store(tmp_path / "b" / "root"), out)

    assert summary.settings == () and summary.not_applied == ("strategy.default",)
    assert not settings.get(None, "strategy.default").is_set


def test_the_backup_settings_of_a_file_are_never_applied_not_even_with_with_settings(tmp_path):
    st = make_store(tmp_path / "root", 1)
    file_settings = {"backups.maxAgeDays": 1, "backups.mode": "accounts", "backups.keep": 5, "strategy.default": "best"}
    src = write_bundle(tmp_path / "in.json", bundle(entry(5, client="client-5"), settings=file_settings))

    summary = transfer.import_accounts(st, src, force=True, with_settings=True)

    assert summary.settings == ("strategy.default",)
    assert set(summary.not_applied) == {"backups.maxAgeDays", "backups.mode", "backups.keep"}
    assert settings.backup_options()["backups_mode"] == "full" and settings.backup_options()["backups_max_age_days"] == 0


def test_a_settings_file_that_cannot_be_read_refuses_the_import_before_anything_is_written(tmp_path):
    st = make_store(tmp_path / "root", 1)
    settings.config_path().parent.mkdir(parents=True, exist_ok=True)
    settings.config_path().write_text("{broken")
    src = write_bundle(tmp_path / "in.json", bundle(entry(5, client="client-5"), settings={"strategy.default": "best"}))

    with pytest.raises(ConfigError):
        transfer.import_accounts(st, src, with_settings=True)

    assert list(st.load().accounts) == [1]  # no account was written


def test_a_settings_file_that_cannot_be_written_is_a_warning_after_the_accounts_are_in(tmp_path, monkeypatch):
    st = make_store(tmp_path / "root", 1)
    src = write_bundle(tmp_path / "in.json", bundle(entry(5, client="client-5"), settings={"strategy.default": "best"}))
    monkeypatch.setattr(settings, "set_value", lambda *a: (_ for _ in ()).throw(OSError(13, "Permission denied")))

    summary = transfer.import_accounts(st, src, with_settings=True)

    assert list(st.load().accounts) == [1, 2] and summary.settings == ()
    assert len(summary.warnings) == 1 and "strategy.default" in summary.warnings[0] and "Permission denied" in summary.warnings[0]


def test_an_older_reading_does_not_replace_a_newer_local_one(tmp_path):
    src_store, src_cache = _store_with_reading(tmp_path / "a")
    out = tmp_path / "full.json"
    transfer.export_accounts(src_store, out, full=True, cache=src_cache)
    os.environ["KSWAP_HOME"] = str(tmp_path / "b" / "root")
    dst = Store(tmp_path / "b" / "root")
    dst_cache = UsageCache(tmp_path / "b" / "root" / "cache" / "usage.json")
    transfer.import_accounts(dst, out)  # the accounts first, no cache: nothing adopted
    fingerprint = dst.load().accounts[1].fingerprint
    dst_cache.put(fingerprint, _reading(50.0, "2026-12-25T10:00:00+00:00"))

    summary = transfer.import_accounts(dst, out, cache=dst_cache)

    assert summary.readings == 0 and dst_cache.get(fingerprint).used == 50.0


@pytest.mark.parametrize("bad", [
    {"settings": []},
    {"settings": {"usage.cacheSeconds": "soon"}},
    {"settings": {"usage.cacheSeconds": 10 ** 9}},
])
def test_a_bad_settings_block_refuses_the_whole_import(tmp_path, bad):
    st = make_store(tmp_path / "root", 1)
    src = write_bundle(tmp_path / "in.json", bundle(entry(5, client="client-5"), **bad))

    with pytest.raises(ValidationError, match="settings"):
        transfer.import_accounts(st, src)

    assert list(st.load().accounts) == [1]


def test_a_settings_key_this_version_does_not_know_is_ignored(tmp_path):
    st = make_store(tmp_path / "root", 1)
    src = write_bundle(tmp_path / "in.json", bundle(entry(5, client="client-5"), settings={"future.key": 1}))

    assert transfer.import_accounts(st, src).settings == ()


def test_a_bad_usage_block_refuses_the_whole_import(tmp_path):
    st = make_store(tmp_path / "root", 1)
    src = write_bundle(tmp_path / "in.json", bundle(entry(5, client="client-5", usage={"used": "lots"})))

    with pytest.raises(ValidationError, match="usage"):
        transfer.import_accounts(st, src)


def test_a_reading_without_a_timestamp_is_taken_only_when_none_is_cached(tmp_path):
    st = make_store(tmp_path / "root", 1)
    cache = UsageCache(tmp_path / "root" / "cache" / "usage.json")
    undated = entry(5, client="client-5", usage={"used": 1.0, "limit": 10.0, "percent": 10.0, "semantics": "used"})
    src = write_bundle(tmp_path / "in.json", bundle(undated))

    assert transfer.import_accounts(st, src, cache=cache).readings == 1
    assert transfer.import_accounts(st, src, cache=cache).readings == 0  # now one is cached, and this one has no date


# --- import - (stdin) -------------------------------------------------------------------------------------------


def test_read_stdin_returns_the_text(tmp_path):
    assert transfer.read_stdin(io.StringIO('{"a": 1}')) == '{"a": 1}'


def test_read_stdin_refuses_a_terminal():
    class Tty(io.StringIO):
        def isatty(self):
            return True

    with pytest.raises(ValidationError, match="pipe the file"):
        transfer.read_stdin(Tty())


def test_read_stdin_refuses_too_much_input(monkeypatch):
    monkeypatch.setattr(transfer, "MAX_IMPORT_BYTES", 10)
    with pytest.raises(ValidationError, match="larger than"):
        transfer.read_stdin(io.StringIO("x" * 11))


def test_read_stdin_turns_a_decode_error_into_a_validation_error():
    class Bad(io.StringIO):
        def read(self, size=-1):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")

    with pytest.raises(ValidationError, match="standard input"):
        transfer.read_stdin(Bad())


def test_import_accepts_the_text_directly(tmp_path):
    st = make_store(tmp_path / "root", 1)
    text = json.dumps(bundle(entry(5, client="client-5")))

    summary = transfer.import_accounts(st, None, text=text)

    assert summary.added == (2,)


def test_a_broken_text_is_named_as_the_input(tmp_path):
    st = make_store(tmp_path / "root", 1)
    with pytest.raises(ValidationError, match="the input is not valid JSON"):
        transfer.import_accounts(st, None, text="{nope")


# --- the command line -------------------------------------------------------------------------------------------


def test_cli_export_full_then_import_from_stdin(tmp_path, monkeypatch, capsys):
    st, cache = _store_with_reading(tmp_path / "a")
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "a" / "root"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "a" / "xdg"))
    assert cli.main(["export", "-", "--print-secrets", "--full"]) == 0
    document = capsys.readouterr().out
    assert json.loads(document)["full"] is True

    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "b" / "root"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(document))
    assert cli.main(["import", "-"]) == 0

    out = capsys.readouterr().out
    assert "added [1, 2]" in out and "credit readings adopted 1" in out


def test_cli_import_dash_on_a_terminal_is_an_error(tmp_path, monkeypatch, capsys):
    class Tty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr(sys, "stdin", Tty())
    assert cli.main(["import", "-"]) == 1
    assert "pipe the file" in capsys.readouterr().err


def test_full_flag_belongs_to_export_only(capsys):
    assert cli.main(["list", "--full"]) == 2
    assert "--full only applies to 'export'" in capsys.readouterr().err


def test_the_command_says_which_settings_it_left_alone_and_with_settings_applies_them(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("KSWAP_ALLOW_ROOT", "1")
    src_store, src_cache = _store_with_reading(tmp_path / "a")
    settings.set_value(None, "strategy.default", "best")
    out = tmp_path / "full.json"
    transfer.export_accounts(src_store, out, full=True, cache=src_cache)
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "b" / "root"))

    assert cli.main(["import", str(out)]) == 0
    err = capsys.readouterr().err
    assert "not applied" in err and "strategy.default" in err and "--with-settings" in err
    assert not settings.get(None, "strategy.default").is_set

    assert cli.main(["import", str(out), "--force", "--with-settings"]) == 0
    assert settings.get(None, "strategy.default").value == "best"
    assert cli.main(["list", "--with-settings"]) == 2
    assert "--with-settings only applies" in capsys.readouterr().err


def test_a_setting_that_cannot_be_written_is_a_warning_on_the_command_line(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("KSWAP_ALLOW_ROOT", "1")
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "b" / "root"))
    src = write_bundle(tmp_path / "in.json", bundle(entry(5, client="client-5"), settings={"strategy.default": "best"}))
    monkeypatch.setattr(settings, "set_value", lambda *a: (_ for _ in ()).throw(ConfigError("read-only")))

    assert cli.main(["import", str(src), "--with-settings"]) == 0

    assert "strategy.default was not applied" in capsys.readouterr().err
