"""import --force reports the unclaimed copies it made and dropped; export never carries another
fingerprint-less login under the active account's name."""

from __future__ import annotations

import json
from dataclasses import replace

from helpers_switch import account_for, make_world, rows_for

from kiro_swap import cli, kirodb, transfer
from kiro_swap.models import AccountRows
from kiro_swap.store import UNCLAIMED_CAP

ARN = "arn:aws:codewhisperer:us-east-1:000000000000:profile/SHARED"


def _forced_import_world(tmp_path, monkeypatch, tags):
    w = make_world(tmp_path, monkeypatch, tags=tags)
    out = tmp_path / "export.json"
    transfer.export_accounts(w.store, out, kiro_db=None)
    roster = w.store.load()
    for n, tag in enumerate(tags, start=1):  # each slot got a newer token on this machine meanwhile
        w.store.write_slot(roster.accounts[n].id, rows_for(tag, expires_at="2031-06-01T00:00:00Z"))
    return w, out


def test_transfer_forced_import_beyond_the_cap_reports_the_pruned_ids(tmp_path, monkeypatch):
    w, out = _forced_import_world(tmp_path, monkeypatch, tuple("abcdefg"))

    summary = transfer.import_accounts(w.store, out, force=True)

    on_disk = {row["id"] for row in w.store.list_unclaimed()}
    assert len(summary.updated) == 7 and len(summary.pruned) == 2
    assert set(summary.kept) == on_disk and len(summary.kept) == UNCLAIMED_CAP
    assert not set(summary.pruned) & on_disk


def test_transfer_forced_import_within_the_cap_prunes_nothing(tmp_path, monkeypatch):
    w, out = _forced_import_world(tmp_path, monkeypatch, ("a", "b"))

    summary = transfer.import_accounts(w.store, out, force=True)

    assert summary.pruned == () and len(summary.kept) == 2


def test_transfer_forced_import_of_older_unclaimed_logins_names_the_ones_it_evicted(tmp_path, monkeypatch):
    w, out = _forced_import_world(tmp_path, monkeypatch, ("a", "b"))
    for n in range(UNCLAIMED_CAP):
        w.store.stash_unclaimed(rows_for("x", expires_at=f"2029-0{n + 1}-01T00:00:00Z"))
    oldest = [row["id"] for row in w.store.list_unclaimed()][:2]

    summary = transfer.import_accounts(w.store, out, force=True)

    assert list(summary.pruned) == oldest


def test_cli_import_force_warns_on_stderr_about_each_dropped_login(tmp_path, monkeypatch, capsys):
    w, out = _forced_import_world(tmp_path, monkeypatch, tuple("abcdefg"))
    monkeypatch.setenv("KSWAP_HOME", str(w.root))

    assert cli.main(["import", str(out), "--force"]) == 0

    err = capsys.readouterr().err
    assert err.count("was dropped") == 2 and "kept under `kswap unclaimed`" in err


def test_cli_import_without_force_does_not_claim_a_copy_was_kept(tmp_path, monkeypatch, capsys):
    w, out = _forced_import_world(tmp_path, monkeypatch, ("a", "b"))
    monkeypatch.setenv("KSWAP_HOME", str(w.root))

    assert cli.main(["import", str(out)]) == 0

    assert "kept under" not in capsys.readouterr().err


def _social(tag: str, expires: str) -> AccountRows:
    token = {"access_token": f"FAKE-ACCESS-{tag}", "refresh_token": f"FAKE-REFRESH-{tag}", "expires_at": expires}
    return AccountRows(auth_kv={"kirocli:social:token": json.dumps(token)},
                       state={"api.codewhisperer.profile": json.dumps({"arn": ARN})})


def _social_world(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b"), live=None)
    roster = w.store.load()
    acct = replace(account_for(1, "a", roster.accounts[1].id), start_url=None, region=None, fingerprint=None, token_type="social")
    w.store.write_slot(acct.id, _social("a", "2030-01-01T00:00:00.000000000Z"))
    w.store.save(replace(roster, accounts={**roster.accounts, 1: acct}, active=1))
    return w


def test_transfer_export_does_not_carry_another_social_login_as_the_active_account(tmp_path, monkeypatch):
    w = _social_world(tmp_path, monkeypatch)
    kirodb.swap_account_rows(w.db, lambda live: _social("z", "2031-01-01T00:00:00.000000000Z"))
    out = tmp_path / "x.json"

    transfer.export_accounts(w.store, out, account="1", kiro_db=w.db)

    exported = json.loads(out.read_text())["accounts"][0]["rows"]["auth_kv"]["kirocli:social:token"]
    assert "FAKE-REFRESH-a" in exported and "FAKE-REFRESH-z" not in exported


def test_transfer_export_still_takes_the_fresher_live_login_of_an_idc_account(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch, tags=("a", "b"), live=None)
    kirodb.swap_account_rows(w.db, lambda live: rows_for("a", expires_at="2031-06-01T00:00:00Z"))
    out = tmp_path / "x.json"

    transfer.export_accounts(w.store, out, account="1", kiro_db=w.db)

    assert "2031-06-01" in out.read_text()
