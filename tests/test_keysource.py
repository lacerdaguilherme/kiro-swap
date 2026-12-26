import subprocess
import sys

import pytest
from helpers_data import fake_tool, tool_calls

from kiro_swap import keysource
from kiro_swap.exceptions import EncryptionError


def _use(monkeypatch, tool):
    monkeypatch.setattr(keysource, "keyring_tool", lambda: str(tool))


def test_the_environment_wins_over_the_keyring(monkeypatch, tmp_path):
    _use(monkeypatch, fake_tool(tmp_path, "secret-tool", stdout="from-keyring\n"))
    found = keysource.find({"KSWAP_PASSPHRASE": "from-env"})
    assert (found.value, found.source) == ("from-env", "env")
    assert tool_calls(tmp_path, "secret-tool") == []


def test_the_keyring_is_read_when_the_environment_has_nothing(monkeypatch, tmp_path):
    _use(monkeypatch, fake_tool(tmp_path, "secret-tool", stdout="from-keyring\n"))
    found = keysource.find({"KSWAP_PASSPHRASE": ""})
    assert (found.value, found.source) == ("from-keyring", "keyring")
    assert tool_calls(tmp_path, "secret-tool") == [["lookup", "service", "kiro-swap", "account", "default"]]


def test_the_default_environment_is_the_real_one(monkeypatch):
    monkeypatch.setenv("KSWAP_PASSPHRASE", "x")
    assert keysource.find().value == "x"


def test_nothing_anywhere_is_none(monkeypatch):
    assert keysource.find({}) is None


@pytest.mark.parametrize("rc,out", [(1, ""), (0, "\n")])
def test_a_keyring_without_the_entry_is_none(monkeypatch, tmp_path, rc, out):
    _use(monkeypatch, fake_tool(tmp_path, "secret-tool", stdout=out, rc=rc))
    assert keysource.find({}) is None


def test_a_tool_that_cannot_run_is_none(monkeypatch, tmp_path):
    monkeypatch.setattr(keysource, "keyring_tool", lambda: str(tmp_path / "missing"))
    assert keysource.keyring_lookup() is None

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("secret-tool", 1)

    monkeypatch.setattr(keysource.subprocess, "run", slow)
    assert keysource.keyring_lookup() is None


def test_the_secret_is_stored_through_stdin_never_argv(monkeypatch, tmp_path):
    stdin_log = tmp_path / "stdin.txt"
    exe = tmp_path / "secret-tool"
    exe.write_text(f"#!{sys.executable}\nimport sys\nopen({str(stdin_log)!r}, 'a').write(sys.argv[1] + '|' + sys.stdin.read())\n")
    exe.chmod(0o755)
    _use(monkeypatch, exe)
    keysource.keyring_store("the-secret")
    assert stdin_log.read_text() == "store|the-secret"
    assert "the-secret" not in " ".join(sys.argv)


def test_storing_without_a_tool_or_with_a_refusal_is_an_error(monkeypatch, tmp_path):
    with pytest.raises(EncryptionError, match="KSWAP_PASSPHRASE"):
        keysource.keyring_store("x")
    _use(monkeypatch, fake_tool(tmp_path, "secret-tool", rc=1))
    with pytest.raises(EncryptionError, match="keyring"):
        keysource.keyring_store("x")


def test_a_created_passphrase_must_read_back(monkeypatch):
    kept = {}
    monkeypatch.setattr(keysource, "keyring_store", lambda secret: kept.update(v=secret))
    monkeypatch.setattr(keysource, "keyring_lookup", lambda: kept.get("v"))
    made = keysource.create_in_keyring()
    assert made.value == kept["v"] and made.source == "keyring" and len(made.value) >= 40
    assert made.value not in repr(made)
    monkeypatch.setattr(keysource, "keyring_lookup", lambda: "something else")
    with pytest.raises(EncryptionError, match="did not return"):
        keysource.create_in_keyring()


def test_the_keyring_tool_is_looked_up_on_the_path(monkeypatch):
    monkeypatch.undo()
    from kiro_swap import keysource as fresh

    monkeypatch.setattr(fresh.shutil, "which", lambda name: "/usr/bin/" + name)
    assert fresh.keyring_tool() == "/usr/bin/secret-tool"
