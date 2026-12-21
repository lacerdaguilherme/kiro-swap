"""An e-mail with a newline (from an import file, `whoami` or the roster) must not forge a line of its own
in a prompt, a message or a warning; it is refused at the door where kswap reads it."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from helpers_cli import cli_world, run
from helpers_kiro import base_env, make_fake_kiro
from helpers_switch import make_world

from kiro_swap import accounts, kirocli, transfer
from kiro_swap.exceptions import ValidationError

FORGED = "a@b.c\nProceed? [y/N] y"


def _forge(store, number: int) -> None:
    roster = store.load()
    store.save(replace(roster, accounts={**roster.accounts, number: replace(roster.accounts[number], email=FORGED)}))


def _no_forged_line(text: str) -> bool:
    return not any(line.startswith("Proceed?") for line in text.splitlines())


def test_accounts_add_overwrite_prompt_carries_no_newline_from_an_email(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    _forge(w.store, 2)
    prompts: list[str] = []

    def decline(prompt: str) -> bool:
        prompts.append(prompt)
        return False

    with pytest.raises(accounts.Declined):
        accounts.add_account(w.store, w.cli, w.env, slot=2, confirm=decline)

    assert len(prompts) == 1 and "\n" not in prompts[0]


def test_accounts_remove_reinforced_prompt_carries_no_newline_from_an_email(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    _forge(w.store, 1)
    prompts: list[str] = []

    def decline(prompt: str) -> bool:
        prompts.append(prompt)
        return False

    with pytest.raises(accounts.Declined):
        accounts.remove_account(w.store, "1", yes=True, confirm_active=decline)

    assert prompts and all("\n" not in p for p in prompts)


def test_cli_switch_message_and_warnings_carry_no_forged_line_and_json_keeps_the_email(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    _forge(w.store, 2)

    text = run(capsys, "switch", "2")

    assert text.code == 0 and _no_forged_line(text.out) and _no_forged_line(text.err)
    w2 = cli_world(tmp_path / "again", monkeypatch)
    _forge(w2.store, 2)
    as_json = run(capsys, "switch", "2", "--json").json()
    assert as_json["to"]["email"] == FORGED and _no_forged_line(json.dumps(as_json, indent=2))  # JSON escapes the newline


def test_cli_import_refuses_an_email_with_a_newline_without_echoing_it(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    out = tmp_path / "export.json"
    transfer.export_accounts(w.store, out, kiro_db=None)
    data = json.loads(out.read_text())
    data["accounts"][0]["email"] = FORGED
    out.write_text(json.dumps(data))

    result = run(capsys, "import", str(out), "--force")

    assert result.code == 1 and "control characters" in result.err
    assert _no_forged_line(result.out) and _no_forged_line(result.err)
    with pytest.raises(ValidationError, match="control characters"):
        transfer.import_accounts(w.store, out)


def test_kirocli_whoami_email_with_a_control_character_is_not_verifiable(tmp_path):
    body = json.dumps({"accountType": "IamIdentityCenter", "email": FORGED, "region": "us-east-2"})
    cli = make_fake_kiro(tmp_path / "bin", whoami={"stdout": body + "\n"})

    who = kirocli.whoami(cli, base_env())

    assert who.email is None and who.region == "us-east-2"


def test_accounts_remove_first_prompt_carries_no_newline_from_an_email(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    _forge(w.store, 2)
    prompts: list[str] = []

    def decline(prompt: str) -> bool:
        prompts.append(prompt)
        return False

    with pytest.raises(accounts.Declined):
        accounts.remove_account(w.store, "2", confirm=decline)

    assert prompts and all("\n" not in p for p in prompts)
