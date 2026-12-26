"""upgrade looks for uv/pipx only in absolute PATH entries (never the current directory) and runs the
absolute path it found, as kirocli.locate_kiro_cli does."""

from __future__ import annotations

import os
import subprocess

import pytest
from helpers_data import fake_tool, tool_calls

from kiro_swap import maintenance
from kiro_swap.exceptions import ConfigError

LISTING = "kiro-swap v0.1.0\n"


@pytest.fixture
def hostile_cwd(tmp_path, monkeypatch):
    """A directory holding a fake `uv` and `pipx` that report kiro-swap as installed; it is the cwd."""
    cwd = tmp_path / "hostile-repo"
    fake_tool(cwd, "uv", stdout=LISTING)
    fake_tool(cwd, "pipx", stdout=LISTING)
    fake_tool(cwd / "relative" / "bin", "uv", stdout=LISTING)
    monkeypatch.chdir(cwd)
    return cwd


@pytest.mark.parametrize("front", [".", "", "relative/bin"])
def test_maintenance_upgrade_ignores_relative_and_empty_path_entries(tmp_path, hostile_cwd, front):
    safe = tmp_path / "empty"
    safe.mkdir()
    env = {"PATH": os.pathsep.join([front, str(safe)])}

    with pytest.raises(ConfigError):
        maintenance.run_upgrade(env)

    assert tool_calls(hostile_cwd, "uv") == [] and tool_calls(hostile_cwd, "pipx") == []
    assert tool_calls(hostile_cwd / "relative" / "bin", "uv") == []


def test_maintenance_upgrade_runs_the_absolute_tool_even_when_the_cwd_has_one_first(tmp_path, hostile_cwd):
    real = tmp_path / "real"
    fake_tool(real, "uv", stdout=LISTING)
    env = {"PATH": os.pathsep.join([".", str(real)])}

    assert maintenance.upgrade_command(env) == [str(real / "uv"), "tool", "upgrade", "kiro-swap"]
    assert maintenance.run_upgrade(env) == 0

    assert tool_calls(hostile_cwd, "uv") == []
    assert tool_calls(real, "uv") == [["tool", "list"], ["tool", "list"], ["tool", "upgrade", "kiro-swap"]]


def test_the_upgrade_tool_never_sees_the_kswap_passphrase(tmp_path):
    seen = {}

    def runner(command, env=None, **_kw):
        seen.update(env or {})  # every call: `tool list` and `tool upgrade`
        return subprocess.CompletedProcess(command, 0, stdout="kiro-swap v1\n", stderr="")

    real = tmp_path / "real"
    fake_tool(real, "uv", stdout=LISTING)
    maintenance.run_upgrade({"PATH": str(real), "KSWAP_PASSPHRASE": "correct horse battery"}, runner)
    assert seen["PATH"] == str(real) and "KSWAP_PASSPHRASE" not in seen
