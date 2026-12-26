"""kirocli: find the real kiro-cli, whoami, running PIDs, /usage text, child env."""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path

import pytest

from helpers_kiro import base_env, calls, make_fake_kiro
from kiro_swap.exceptions import KiroCliError
from kiro_swap.kirocli import (
    WhoAmI,
    clean_env,
    kiro_cli_version,
    locate_kiro_cli,
    running_pids,
    usage_text,
    whoami,
)

WHOAMI_JSON = (
    '{\n  "accountType": "IamIdentityCenter",\n'
    '  "startUrl": "https://example.awsapps.com/start/#/",\n'
    '  "region": "us-east-2",\n  "email": "dev@example.com"\n}\n'
    "\nProfile:\nKiroProfile-us-east-1\narn:aws:codewhisperer:us-east-1:000000000000:profile/ABC\n"
)


def _shim(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    exe = directory / "kiro-cli"
    exe.write_text('#!/bin/sh\nexec node "/x/.kswap/dist/shimRunner.js" "$@"\n')
    exe.chmod(0o755)
    return exe


# ---- locate_kiro_cli (ST-003/AC-7: whoami/usage always hit the real binary) ----


def test_st_003_ac_7_locate_prefers_kswap_kiro_cli_override(tmp_path):
    fake = make_fake_kiro(tmp_path / "fake")
    other = make_fake_kiro(tmp_path / "bin")
    env = {**base_env(str(other.parent)), "KSWAP_KIRO_CLI": str(fake)}
    assert locate_kiro_cli(env) == fake


def test_st_003_ac_7_locate_override_must_be_executable(tmp_path):
    plain = tmp_path / "kiro-cli"
    plain.write_text("x")
    plain.chmod(0o644)
    with pytest.raises(KiroCliError):
        locate_kiro_cli({**base_env(), "KSWAP_KIRO_CLI": str(plain)})
    with pytest.raises(KiroCliError):
        locate_kiro_cli({**base_env(), "KSWAP_KIRO_CLI": str(tmp_path / "missing")})


def test_st_003_ac_7_locate_skips_kswap_bin_directory(tmp_path):
    shim = _shim(tmp_path / "home" / ".kswap" / "bin")
    real = make_fake_kiro(tmp_path / "real")
    env = base_env(f"{shim.parent}{os.pathsep}{real.parent}")
    assert locate_kiro_cli(env) == real


def test_st_003_ac_7_locate_skips_shim_outside_kswap_bin(tmp_path):
    shim = _shim(tmp_path / "elsewhere")
    real = make_fake_kiro(tmp_path / "real")
    env = base_env(f"{shim.parent}{os.pathsep}{real.parent}")
    assert locate_kiro_cli(env) == real


def test_st_003_ac_7_locate_skips_symlink_into_kswap_bin(tmp_path):
    shim = _shim(tmp_path / "home" / ".kswap" / "bin")
    link_dir = tmp_path / "links"
    link_dir.mkdir()
    (link_dir / "kiro-cli").symlink_to(shim)
    real = make_fake_kiro(tmp_path / "real")
    env = base_env(f"{link_dir}{os.pathsep}{real.parent}")
    assert locate_kiro_cli(env) == real


def test_st_003_ac_7_locate_raises_when_only_the_shim_exists(tmp_path):
    shim = _shim(tmp_path / "home" / ".kswap" / "bin")
    with pytest.raises(KiroCliError):
        locate_kiro_cli(base_env(str(shim.parent)))


def test_st_003_ac_7_locate_raises_when_nothing_found(tmp_path):
    with pytest.raises(KiroCliError):
        locate_kiro_cli(base_env(str(tmp_path)))


# ---- clean_env (DD-13) ----


def test_st_003_ac_7_clean_env_drops_kiro_variables_and_sets_no_color():
    base = {
        "PATH": "/usr/bin",
        "HOME": "/h",
        "KIRO_API_KEY": "secret",
        "KIRO_HOME": "/k",
        "KIRO_DATA_DIR": "/d",
        "KIRO_DAEMON_DIR": "/dd",
        "KIRO_SESSION_ID": "s",
        "KIRO_NO_AUTO_UPDATE": "1",
    }
    env = clean_env(base)
    assert env["PATH"] == "/usr/bin" and env["HOME"] == "/h"
    assert env["KIRO_NO_AUTO_UPDATE"] == "1"
    assert env["NO_COLOR"] == "1"
    for name in ("KIRO_API_KEY", "KIRO_HOME", "KIRO_DATA_DIR", "KIRO_DAEMON_DIR", "KIRO_SESSION_ID"):
        assert name not in env
    assert "KIRO_API_KEY" in base  # the input is not mutated


def test_clean_env_never_hands_the_kswap_passphrase_to_kiro_cli():
    base = {"PATH": "/usr/bin", "KSWAP_PASSPHRASE": "correct horse battery"}
    assert "KSWAP_PASSPHRASE" not in clean_env(base)
    assert base["KSWAP_PASSPHRASE"]  # the input is not mutated


def test_st_003_ac_7_clean_env_sets_xdg_data_home_only_when_asked(tmp_path):
    assert "XDG_DATA_HOME" not in clean_env({"PATH": "/x"})
    assert clean_env({"XDG_DATA_HOME": "/old"}, xdg_data_home=tmp_path)["XDG_DATA_HOME"] == str(tmp_path)


# ---- whoami (ST-003/AC-7: informative only, null e-mail = not verifiable) ----


def test_st_003_ac_7_whoami_parses_json_followed_by_profile_lines(tmp_path):
    cli = make_fake_kiro(tmp_path, whoami={"stdout": WHOAMI_JSON})
    who = whoami(cli, base_env())
    assert who == WhoAmI("IamIdentityCenter", "https://example.awsapps.com/start/#/", "us-east-2", "dev@example.com")
    assert who.logged_in is True
    assert calls(tmp_path)[0]["argv"] == ["whoami", "-f", "json"]


def test_st_003_ac_7_whoami_null_email_is_not_an_error(tmp_path):
    out = '{"accountType": "IamIdentityCenter", "startUrl": "u", "region": "r", "email": null}\nProfile:\nx\n'
    cli = make_fake_kiro(tmp_path, whoami={"stdout": out})
    who = whoami(cli, base_env())
    assert who.email is None
    assert who.logged_in is True


def test_st_003_ac_7_whoami_not_logged_in(tmp_path):
    cli = make_fake_kiro(tmp_path, whoami={"stdout": "Not logged in\n"})
    who = whoami(cli, base_env())
    assert who == WhoAmI(None, None, None, None)
    assert who.logged_in is False


def test_st_003_ac_7_whoami_ignores_ansi_around_the_json(tmp_path):
    cli = make_fake_kiro(tmp_path, whoami={"stdout": "\x1b[0m" + WHOAMI_JSON})
    assert whoami(cli, base_env()).email == "dev@example.com"


def test_st_003_ac_7_whoami_unparseable_output_is_an_error(tmp_path):
    cli = make_fake_kiro(tmp_path, whoami={"stdout": "{not json\n"})
    with pytest.raises(KiroCliError):
        whoami(cli, base_env())
    cli2 = make_fake_kiro(tmp_path / "b", whoami={"stdout": "something else entirely\n"})
    with pytest.raises(KiroCliError):
        whoami(cli2, base_env())


def test_st_003_ac_7_whoami_nonzero_exit_without_json_is_an_error(tmp_path):
    cli = make_fake_kiro(tmp_path, whoami={"stderr": "boom\n", "rc": 3})
    with pytest.raises(KiroCliError):
        whoami(cli, base_env())


def test_st_003_ac_7_whoami_timeout_is_an_error(tmp_path):
    cli = make_fake_kiro(tmp_path, whoami={"stdout": WHOAMI_JSON, "sleep": 5})
    with pytest.raises(KiroCliError):
        whoami(cli, base_env(), timeout=0.3)


def test_st_003_ac_7_whoami_missing_binary_is_an_error(tmp_path):
    with pytest.raises(KiroCliError):
        whoami(tmp_path / "does-not-exist", base_env())


def test_st_003_ac_7_never_calls_logout(tmp_path):
    cli = make_fake_kiro(
        tmp_path,
        whoami={"stdout": WHOAMI_JSON},
        chat={"stdout": "x"},
        version={"stdout": "kiro-cli 3.13.0\n"},
    )
    whoami(cli, base_env())
    usage_text(cli, base_env())
    kiro_cli_version(cli, base_env())
    assert all("logout" not in c["argv"] for c in calls(tmp_path))


# ---- version ----


def test_st_003_ac_7_version_extracts_number(tmp_path):
    cli = make_fake_kiro(tmp_path, version={"stdout": "kiro-cli 3.13.0\n"})
    assert kiro_cli_version(cli, base_env()) == "3.13.0"
    assert calls(tmp_path)[0]["argv"] == ["--version"]


def test_st_003_ac_7_version_is_none_when_it_cannot_be_read(tmp_path):
    cli = make_fake_kiro(tmp_path, version={"stdout": "garbage\n"})
    assert kiro_cli_version(cli, base_env()) is None
    assert kiro_cli_version(tmp_path / "missing", base_env()) is None
    slow = make_fake_kiro(tmp_path / "s", version={"stdout": "kiro-cli 3.13.0", "sleep": 5})
    assert kiro_cli_version(slow, base_env(), timeout=0.3) is None


# ---- running_pids (ST-003/AC-6) ----


def _proc(root: Path, pid: int, exe: str | None) -> None:
    d = root / str(pid)
    d.mkdir(parents=True)
    if exe is not None:
        (d / "exe").symlink_to(exe)


def test_st_003_ac_6_running_pids_matches_the_real_binary(tmp_path):
    cli = make_fake_kiro(tmp_path / "bin")
    proc = tmp_path / "proc"
    _proc(proc, 100, str(cli.resolve()))
    _proc(proc, 101, "/usr/bin/bash")
    (proc / "self").mkdir()  # non-numeric entries are ignored
    assert running_pids(cli, proc) == [100]


def test_st_003_ac_6_running_pids_matches_chat_cli_under_kiro_cli_run(tmp_path):
    cli = make_fake_kiro(tmp_path / "bin")
    proc = tmp_path / "proc"
    _proc(proc, 200, "/home/u/.local/share/kiro-cli/run/chat-cli-3.13.0/chat-cli-linux")
    _proc(proc, 201, "/home/u/other/chat-cli-linux")  # not under kiro-cli/run
    _proc(proc, 202, "/home/u/.local/share/kiro-cli/run/bun")  # not chat-cli
    assert running_pids(cli, proc) == [200]


def test_st_003_ac_6_running_pids_excludes_only_self_and_vanished(tmp_path):
    cli = make_fake_kiro(tmp_path / "bin")
    proc = tmp_path / "proc"
    for pid in (os.getpid(), 300, 301):
        _proc(proc, pid, str(cli.resolve()))
    _proc(proc, 302, None)  # exe unreadable, as for a process that exited or is not ours
    assert running_pids(cli, proc) == [300, 301]


def test_st_003_ac_6_running_pids_reports_a_kiro_cli_that_is_our_parent(tmp_path):
    cli = make_fake_kiro(tmp_path / "bin")
    proc = tmp_path / "proc"
    _proc(proc, os.getppid(), str(cli.resolve()))  # `bash -c 'kswap switch'` exec-optimized under kiro-cli
    assert running_pids(cli, proc) == [os.getppid()]


def test_st_003_ac_6_running_pids_missing_proc_root_is_empty(tmp_path):
    cli = make_fake_kiro(tmp_path / "bin")
    assert running_pids(cli, tmp_path / "nope") == []


def test_st_003_ac_6_running_pids_is_sorted(tmp_path):
    cli = make_fake_kiro(tmp_path / "bin")
    proc = tmp_path / "proc"
    for pid in (900, 5, 40):
        _proc(proc, pid, str(cli.resolve()))
    assert running_pids(cli, proc) == [5, 40, 900]


# ---- usage_text (ST-005/AC-2 input) ----


def test_st_005_ac_2_usage_text_runs_chat_no_interactive_and_strips_ansi(tmp_path):
    cli = make_fake_kiro(tmp_path, chat={"stdout": "\x1b[1mEstimated Usage\x1b[0m\n", "stderr": "warn\n"})
    text = usage_text(cli, base_env())
    assert calls(tmp_path)[0]["argv"] == ["chat", "--no-interactive", "/usage", "--v2"]
    assert "\x1b" not in text
    assert "Estimated Usage" in text and "warn" in text


def _cwd_of(tmp_path):
    return Path(calls(tmp_path)[0]["cwd"])


def test_st_005_ac_2_usage_text_cwd_is_a_private_dir_not_the_shared_tmp(tmp_path):
    # a planted .kiro/ in a shared /tmp would be loaded by `chat` as workspace config
    cli = make_fake_kiro(tmp_path, chat={"stdout": "x"})
    usage_text(cli, base_env())
    call = calls(tmp_path)[0]
    cwd = Path(call["cwd"]).resolve()
    assert cwd != Path(tempfile.gettempdir()).resolve()
    assert cwd.name.startswith("kswap-kiro-")
    assert call["cwd_mode"] == 0o700
    assert call["cwd_uid"] == os.getuid()


def test_st_005_ac_2_usage_text_does_not_reuse_a_preexisting_directory(tmp_path):
    cli = make_fake_kiro(tmp_path, chat={"stdout": "x"})
    usage_text(cli, base_env())
    usage_text(cli, base_env())
    first, second = (Path(c["cwd"]) for c in calls(tmp_path))
    assert first != second


def test_st_005_ac_2_usage_text_removes_its_dir_afterwards(tmp_path):
    cli = make_fake_kiro(tmp_path, chat={"stdout": "x"})
    usage_text(cli, base_env())
    assert not _cwd_of(tmp_path).exists()


def test_st_005_ac_2_usage_text_removes_its_dir_when_the_child_fails(tmp_path):
    cli = make_fake_kiro(tmp_path, chat={"stdout": "x", "rc": 1})
    with pytest.raises(KiroCliError):
        usage_text(cli, base_env())
    assert not _cwd_of(tmp_path).exists()


def test_st_005_ac_2_usage_text_removes_its_dir_on_timeout(tmp_path):
    cli = make_fake_kiro(tmp_path, chat={"stdout": "x", "sleep": 5})
    with pytest.raises(KiroCliError):
        usage_text(cli, base_env(), timeout=0.3)
    assert not _cwd_of(tmp_path).exists()


def test_st_005_ac_2_usage_text_removes_its_dir_when_the_binary_is_missing(tmp_path, monkeypatch):
    made = []
    real = tempfile.mkdtemp
    monkeypatch.setattr(tempfile, "mkdtemp", lambda **kw: made.append(real(**kw)) or made[-1])
    with pytest.raises(KiroCliError):
        usage_text(tmp_path / "missing", base_env())
    assert made and not Path(made[0]).exists()


def test_st_005_ac_2_usage_text_nonzero_exit_is_an_error(tmp_path):
    cli = make_fake_kiro(tmp_path, chat={"stdout": "partial", "rc": 1})
    with pytest.raises(KiroCliError):
        usage_text(cli, base_env())


def test_st_005_ac_2_usage_text_timeout_is_an_error(tmp_path):
    cli = make_fake_kiro(tmp_path, chat={"stdout": "x", "sleep": 5})
    with pytest.raises(KiroCliError):
        usage_text(cli, base_env(), timeout=0.3)


def test_st_005_ac_2_usage_text_passes_the_given_env_through(tmp_path):
    cli = make_fake_kiro(tmp_path, chat={"stdout": "x"})
    env = clean_env({**base_env(), "KIRO_API_KEY": "k"}, xdg_data_home=tmp_path / "xdg")
    usage_text(cli, env)
    call = calls(tmp_path)[0]
    assert call["has_api_key"] is False
    assert call["xdg"] == str(tmp_path / "xdg")
    assert call["no_color"] == "1"


def test_st_003_ac_7_locate_skips_kswap_bin_even_for_a_non_shim_binary(tmp_path):
    inside = make_fake_kiro(tmp_path / "home" / ".kswap" / "bin")  # content is not shim-like
    real = make_fake_kiro(tmp_path / "real")
    env = base_env(f"{inside.parent}{os.pathsep}{real.parent}")
    assert locate_kiro_cli(env) == real


def test_st_003_ac_7_locate_ignores_empty_path_entries(tmp_path, monkeypatch):
    local = make_fake_kiro(tmp_path / "cwd")  # an empty PATH entry means the cwd: never trusted
    real = make_fake_kiro(tmp_path / "real")
    monkeypatch.chdir(local.parent)
    assert locate_kiro_cli(base_env(f"{os.pathsep}{real.parent}")) == real


def test_st_003_ac_7_locate_skips_a_symlink_into_kswap_bin_even_for_a_non_shim_binary(tmp_path):
    inside = make_fake_kiro(tmp_path / "home" / ".kswap" / "bin")
    link_dir = tmp_path / "links"
    link_dir.mkdir()
    (link_dir / "kiro-cli").symlink_to(inside)
    real = make_fake_kiro(tmp_path / "real")
    assert locate_kiro_cli(base_env(f"{link_dir}{os.pathsep}{real.parent}")) == real


# ---- review fixes (TK-004 addendum) ----


def test_st_003_ac_7_locate_never_trusts_a_relative_path_entry(tmp_path, monkeypatch):
    make_fake_kiro(tmp_path / "rel")
    real = make_fake_kiro(tmp_path / "real")
    monkeypatch.chdir(tmp_path)
    found = locate_kiro_cli(base_env(f"rel{os.pathsep}{real.parent}"))
    assert found == real and found.is_absolute()
    with pytest.raises(KiroCliError):
        locate_kiro_cli(base_env("rel"))


def test_st_003_ac_7_locate_resolves_a_relative_override_to_an_absolute_path(tmp_path, monkeypatch):
    make_fake_kiro(tmp_path / "rel", chat={"stdout": "ok"})
    monkeypatch.chdir(tmp_path)
    cli = locate_kiro_cli({**base_env(), "KSWAP_KIRO_CLI": "rel/kiro-cli"})
    assert cli.is_absolute()
    assert usage_text(cli, base_env()) == "ok"  # the child runs in another cwd


def test_st_003_ac_7_clean_env_drops_a_relative_or_empty_xdg_data_home(monkeypatch):
    assert "XDG_DATA_HOME" not in clean_env({"XDG_DATA_HOME": "relative/dir"})
    assert "XDG_DATA_HOME" not in clean_env({"XDG_DATA_HOME": ""})
    assert clean_env({"XDG_DATA_HOME": "/abs/dir"})["XDG_DATA_HOME"] == "/abs/dir"


def test_st_003_ac_7_a_dir_named_kswap_binaries_is_not_the_shim_dir(tmp_path):
    real = make_fake_kiro(tmp_path / "x" / ".kswap" / "binaries")
    assert locate_kiro_cli(base_env(str(real.parent))) == real


def test_st_003_ac_7_clean_env_drops_kiro_test_db_path():
    # [to be measured] whether KIRO_TEST_DB_PATH moves the database: dropped so the child cannot read another login
    assert "KIRO_TEST_DB_PATH" not in clean_env({"KIRO_TEST_DB_PATH": "/x"})


def test_st_005_ac_4_usage_text_turns_a_mkdtemp_failure_into_a_kiro_cli_error(tmp_path, monkeypatch):
    cli = make_fake_kiro(tmp_path / "bin", chat={"stdout": "x"})

    def boom(**_kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tempfile, "mkdtemp", boom)
    with pytest.raises(KiroCliError):
        usage_text(cli, base_env())
    assert calls(tmp_path / "bin") == []
