"""Every kiro-cli child kswap starts runs in a private 0700 directory kswap makes and removes, never in
the directory kswap was started in: kiro-cli may load workspace config (hooks, MCP) from its cwd."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from helpers_kiro import base_env, calls, make_fake_kiro
from helpers_db import sample_rows
from helpers_login import login_calls, login_world

from kiro_swap import login
from kiro_swap.kirocli import kiro_cli_version, usage_text, whoami

WHOAMI = {"stdout": '{"accountType": "IamIdentityCenter", "email": "a@example.com"}\n'}


@pytest.fixture
def hostile_cwd(tmp_path, monkeypatch):
    cwd = tmp_path / "hostile-checkout"
    (cwd / ".kiro").mkdir(parents=True)
    monkeypatch.chdir(cwd)
    return cwd


def _assert_private_other_dir(call: dict, hostile: Path) -> None:
    assert Path(call["cwd"]).resolve() != hostile.resolve()
    assert call["cwd_mode"] == 0o700 and call["cwd_uid"] == os.getuid()
    assert not Path(call["cwd"]).exists()  # removed when the child ended


def test_kirocli_whoami_runs_in_a_private_directory_not_the_cwd(tmp_path, hostile_cwd):
    cli = make_fake_kiro(tmp_path / "bin", whoami=WHOAMI)

    whoami(cli, base_env())

    (call,) = calls(tmp_path / "bin")
    _assert_private_other_dir(call, hostile_cwd)


def test_kirocli_version_runs_in_a_private_directory_not_the_cwd(tmp_path, hostile_cwd):
    cli = make_fake_kiro(tmp_path / "bin", version={"stdout": "kiro-cli 3.13.0\n"})

    assert kiro_cli_version(cli, base_env()) == "3.13.0"

    (call,) = calls(tmp_path / "bin")
    _assert_private_other_dir(call, hostile_cwd)


def test_kirocli_usage_still_runs_in_a_private_directory_not_the_cwd(tmp_path, hostile_cwd):
    cli = make_fake_kiro(tmp_path / "bin", chat={"stdout": "x"})

    usage_text(cli, base_env())

    (call,) = calls(tmp_path / "bin")
    _assert_private_other_dir(call, hostile_cwd)


def test_login_runs_kiro_cli_login_in_its_private_profile_not_the_cwd(tmp_path, monkeypatch, hostile_cwd):
    w = login_world(tmp_path, monkeypatch, sample_rows("n"), who_tag="n")

    login.run_login(w.store, None, cli=w.cli, env=w.env)

    (call,) = login_calls(w)
    assert Path(call["cwd"]).resolve() == Path(call["xdg"]).resolve()
    assert Path(call["cwd"]).resolve() != hostile_cwd.resolve()
    (whoami_call,) = login_calls(w, "whoami")
    assert Path(whoami_call["cwd"]).resolve() != hostile_cwd.resolve()
