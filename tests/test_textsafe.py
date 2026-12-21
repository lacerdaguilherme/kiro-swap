"""Text that came from outside (an import file, `whoami`, a file name in unclaimed/) reaches the terminal
without control characters; --json keeps the original value (JSON escapes it)."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from helpers_cli import cli_world, run
from helpers_list import NOW, build
from helpers_switch import rows_for

from kiro_swap import listing, printer, textsafe

FORGED = "evil@example.com\x1b[2K\x1b[1A\x1b[1;32m*  9  admin@example.com\x1b]0;pwned\x07\x9b31m\x7f\r"


@pytest.mark.parametrize("raw", ["\x1b[2K", "\x1b]0;title\x07", "\x1b]8;;http://x\x1b\\", "\x9b31m", "\x07", "\x7f", "\r", "\x00", "a\nb", "a\u202eb", "a\u2028b"])
def test_textsafe_printable_removes_every_control_character(raw):
    cleaned = textsafe.printable(raw)
    assert cleaned.isprintable() and "\x1b" not in cleaned and "\n" not in cleaned


def test_textsafe_printable_keeps_ordinary_text_accents_and_emoji():
    assert textsafe.printable("joão.silva+tag@example.com (trabalho) \U0001f600") == "joão.silva+tag@example.com (trabalho) \U0001f600"


def test_textsafe_printable_can_keep_newlines_for_multi_line_messages():
    assert textsafe.printable("a\x1b[0m\nb\tc", keep_newlines=True) == "a?[0m\nb?c"


def _forged_scenario(tmp_path):
    s = build(tmp_path, count=2, live=1)
    roster = replace(s.roster, accounts={**s.roster.accounts, 1: replace(s.roster.accounts[1], email=FORGED)})
    s.store.save(roster)
    return s, roster


def test_printer_list_never_prints_the_control_characters_of_an_email(tmp_path):
    s, roster = _forged_scenario(tmp_path)
    result = listing.list_accounts(s.store, roster, s.cli, s.env, s.cache, ttl_seconds=300.0, now=NOW, db=s.db)

    text = printer.format_list(result, now=NOW)

    assert "\x1b" not in text and "\x9b" not in text and "\x07" not in text and "\r" not in text
    assert len(text.splitlines()) == 1 + 2  # the header and the two accounts: the forged text added no row


def test_printer_list_with_color_has_only_its_own_escape_codes(tmp_path):
    s, roster = _forged_scenario(tmp_path)
    result = listing.list_accounts(s.store, roster, s.cli, s.env, s.cache, ttl_seconds=300.0, now=NOW, db=s.db)

    text = printer.format_list(result, color=True, now=NOW)

    assert set(text.split("\x1b")[1:]) and all(part.startswith(("[1;32m", "[0m", "[2m", "[31m")) for part in text.split("\x1b")[1:])


def test_printer_status_never_prints_the_control_characters_of_whoami_or_the_email(tmp_path):
    s, roster = _forged_scenario(tmp_path)
    proc = tmp_path / "proc"
    proc.mkdir()
    result = listing.status(s.store, roster, s.cli, s.env, s.cache, ttl_seconds=300.0, now=NOW, db=s.db, proc_root=proc)
    result = replace(result, email=FORGED)

    text = printer.format_status(result, now=NOW)

    assert "\x1b" not in text and "\x07" not in text and "\x9b" not in text


def test_cli_unclaimed_never_prints_the_control_characters_of_a_file_name(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    w.store.stash_unclaimed(rows_for("x"))
    (w.root / "unclaimed" / "\x1b]0;pwned\x07.json").write_text((next((w.root / "unclaimed").glob("*.json"))).read_text())

    out = run(capsys, "unclaimed")

    assert out.code == 0 and "\x1b" not in out.out and "\x07" not in out.out


def test_cli_alias_listing_and_labels_never_print_the_control_characters_of_an_email(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    roster = w.store.load()
    w.store.save(replace(roster, accounts={**roster.accounts, 1: replace(roster.accounts[1], email=FORGED)}))

    listed, disabled = run(capsys, "alias"), run(capsys, "disable", "1")

    for out in (listed, disabled):
        assert out.code == 0 and "\x1b" not in out.out and "\x07" not in out.out and "\x9b" not in out.out


def test_cli_warnings_and_errors_never_print_the_control_characters(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    roster = w.store.load()
    w.store.save(replace(roster, accounts={**roster.accounts, 1: replace(roster.accounts[1], email=FORGED)}))

    out = run(capsys, "remove", "1", "--yes")  # not a terminal: the reinforced question names the email

    assert out.code == 1 and "\x1b" not in out.err and "\x07" not in out.err and "\x9b" not in out.err


def test_cli_json_keeps_the_original_text_of_the_email(tmp_path, monkeypatch, capsys):
    w = cli_world(tmp_path, monkeypatch)
    roster = w.store.load()
    w.store.save(replace(roster, accounts={**roster.accounts, 1: replace(roster.accounts[1], email=FORGED)}))

    out = run(capsys, "list", "--json")

    assert out.code == 0 and "\x1b" not in out.out  # JSON escapes it
    assert json.loads(out.out)["accounts"][0]["email"] == FORGED
