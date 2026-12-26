"""Where kswap runs: any Linux, glibc or musl, x86_64 or arm64, a minimal distribution, a locale that is not UTF-8.

Nothing here touches a real login: every path is a temporary directory and kiro-cli is never run.
"""

from __future__ import annotations

import errno
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from helpers_cli import cli_world, run

from kiro_swap import cli, fsutil, idefiles, kirocli, paths, runs

SRC = Path(__file__).resolve().parent.parent / "src"


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    """The least an environment has: PATH, a throw-away HOME and the source; the caller adds the rest."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONPATH": str(SRC), "HOME": str(tmp_path / "home"),
           "KSWAP_KIRO_CLI": "/nonexistent/kiro-cli"}
    env.update(extra)
    return env


def _kswap(tmp_path: Path, *argv: str, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "kiro_swap", *argv], env=_env(tmp_path, **env), capture_output=True, timeout=60, cwd=tmp_path)


# --- a locale that is not UTF-8 ----------------------------------------------------------------------------


@pytest.mark.parametrize("locale", [
    {"LC_ALL": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"},
    {"LANG": "POSIX", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"},
    {"PYTHONIOENCODING": "ascii"},
    {"PYTHONIOENCODING": "latin-1"},
    {},  # no locale variable at all
], ids=["C", "POSIX", "ascii", "latin-1", "none"])
@pytest.mark.parametrize("language", ["en", "pt_BR"])
def test_no_locale_makes_the_output_fail_with_a_unicode_error(tmp_path, locale, language):
    for argv in (["help"], ["switch", "nobody"], ["config", "list"], ["list", "--force"]):
        got = _kswap(tmp_path, *argv, KSWAP_LANG=language, **locale)
        assert b"Traceback" not in got.stderr and b"UnicodeEncodeError" not in got.stderr, (argv, got.stderr)
        assert got.returncode in (0, 1, 2), (argv, got.stderr)


def test_in_the_c_locale_an_accent_becomes_a_question_mark_and_the_text_stays_readable(tmp_path):
    got = _kswap(tmp_path, "list", "--force", KSWAP_LANG="pt_BR", PYTHONIOENCODING="ascii")
    assert got.returncode == 2 and b"s? vale para" in got.stderr and b"Tente 'kswap help'" in got.stderr


def test_in_a_utf8_locale_the_accents_are_kept(tmp_path):
    got = _kswap(tmp_path, "list", "--force", KSWAP_LANG="pt_BR", PYTHONIOENCODING="utf-8")
    assert "só vale para".encode() in got.stderr


@pytest.mark.parametrize("env, expected", [
    ({"LC_ALL": "C", "LANG": "pt_BR.UTF-8"}, "error"), ({"LANG": "pt_BR.UTF-8"}, "erro"), ({"LC_ALL": "pt_BR", "LANG": "C"}, "erro"),
    ({"LANG": "POSIX"}, "error"), ({}, "error"), ({"LC_MESSAGES": "pt_PT.UTF-8"}, "erro"),
])
def test_the_locale_variables_pick_the_language_of_a_real_process(tmp_path, env, expected):
    got = _kswap(tmp_path, "switch", "nobody", PYTHONIOENCODING="utf-8", **env)
    assert got.stderr.startswith(f"kswap: {expected}:".encode())


# --- no XDG variable, no HOME, a home that cannot be written -----------------------------------------------


def test_without_any_xdg_variable_the_data_lives_under_the_home(tmp_path):
    got = _kswap(tmp_path, "config", "path")
    assert got.returncode == 0 and got.stdout.decode().strip() == str(tmp_path / "home" / ".local" / "share" / "kiro-swap" / "settings.json")


def test_a_relative_xdg_data_home_is_ignored(tmp_path):
    got = _kswap(tmp_path, "config", "path", XDG_DATA_HOME="relative/dir")
    assert got.stdout.decode().startswith(str(tmp_path / "home" / ".local" / "share"))


def test_no_home_at_all_is_one_clear_line_not_a_traceback(monkeypatch, capsys):
    """No HOME and no passwd entry for the user (a container run with `--user 1234`): Path.home() raises."""
    for name in ("HOME", "XDG_DATA_HOME", "KSWAP_HOME"):
        monkeypatch.delenv(name, raising=False)

    def no_home():
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "home", staticmethod(no_home))
    got = run(capsys, "config", "path")
    assert got.code == 1 and got.out == ""
    assert got.err == "kswap: error: cannot find your home folder; set HOME (or KSWAP_HOME and XDG_DATA_HOME)\n"


def test_a_database_error_message_is_short_even_without_a_home(monkeypatch):
    from kiro_swap import listing

    monkeypatch.setattr(Path, "home", staticmethod(lambda: (_ for _ in ()).throw(RuntimeError("no home"))))
    assert listing._short_error(OSError("unable to open database file")) == "unable to open database file"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_a_data_folder_that_cannot_be_written_is_one_clear_line(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    try:
        got = _kswap(tmp_path, "config", "set", "backups.keep", "7", HOME=str(locked))
    finally:
        locked.chmod(0o700)
    assert got.returncode == 1 and got.stderr.startswith(b"kswap: error: Permission denied: ") and b"Traceback" not in got.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_reading_commands_still_work_when_the_home_cannot_be_written(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    try:
        listing = _kswap(tmp_path, "config", "list", HOME=str(locked))
        unclaimed = _kswap(tmp_path, "unclaimed", HOME=str(locked))
    finally:
        locked.chmod(0o700)
    assert listing.returncode == 0 and b"ui.language = auto" in listing.stdout
    assert unclaimed.returncode == 0 and unclaimed.stdout == b"No unclaimed logins.\n"


# --- a file system that cannot do everything ---------------------------------------------------------------


@pytest.mark.parametrize("code", [errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP])
def test_a_file_system_that_cannot_fsync_a_directory_does_not_stop_a_write(tmp_path, monkeypatch, code):
    """Some FUSE, 9p and network file systems answer EINVAL to fsync on a directory: the data was fsynced already."""
    real = os.fsync

    def fsync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(code, os.strerror(code))
        return real(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    target = tmp_path / "file.json"
    fsutil.atomic_write_text(target, "{}\n")
    assert target.read_text() == "{}\n"


def test_any_other_fsync_error_on_a_directory_is_still_an_error(tmp_path, monkeypatch):
    def fsync(fd):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(os, "fsync", fsync)
    with pytest.raises(OSError, match="Input/output error"):
        fsutil.atomic_write_text(tmp_path / "file.json", "{}\n")


@pytest.mark.parametrize("failing", ["link", "symlink"])
def test_a_file_system_without_hard_or_symbolic_links_only_loses_the_shortcut(tmp_path, monkeypatch, failing):
    """`run` shares kiro-cli's runtime by links; where they are refused kiro-cli unpacks its own copy."""
    real = tmp_path / "real"
    (real / "runtime").mkdir(parents=True)
    (real / "run").mkdir()
    (real / "run" / "chat-cli-3.13.0").write_text("binary")
    profile = tmp_path / "profile"
    profile.mkdir()

    def refuse(*args, **kwargs):
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, failing, refuse)
    runs._share_runtime(profile, real)

    shared = {"link": (profile / "runtime").is_symlink() and not (profile / "run" / "chat-cli-3.13.0").exists(),
              "symlink": not (profile / "runtime").exists() and (profile / "run" / "chat-cli-3.13.0").is_file()}
    assert shared[failing]


# --- no /proc ----------------------------------------------------------------------------------------------


def test_without_a_readable_proc_no_process_is_found_and_nothing_fails(tmp_path):
    missing = tmp_path / "no-proc"
    assert kirocli.running_pids(tmp_path / "kiro-cli", proc_root=missing) == []
    assert idefiles.ide_pids(proc_root=missing) == []
    unreadable = tmp_path / "proc"
    (unreadable / "123").mkdir(parents=True)  # a process directory with no exe, no comm, no stat
    assert kirocli.running_pids(tmp_path / "kiro-cli", proc_root=unreadable) == []
    assert idefiles.ide_pids(proc_root=unreadable) == []


def test_the_start_time_of_a_process_is_none_without_proc(monkeypatch):
    from kiro_swap import login

    def refuse(self, *args, **kwargs):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(Path, "read_text", refuse)
    assert login._start_time(os.getpid()) is None


def test_the_status_command_works_without_proc(tmp_path, monkeypatch, capsys):
    from kiro_swap import listing

    cli_world(tmp_path, monkeypatch)
    real = listing.status
    monkeypatch.setattr(listing, "status", lambda *a, **k: real(*a, **{**k, "proc_root": tmp_path / "no-proc"}))
    got = run(capsys, "status")
    assert got.code == 0 and "not running" in got.out
