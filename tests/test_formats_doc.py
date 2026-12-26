"""docs/formats.md names every field the code writes, so the document cannot drift from the code."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from helpers_data import make_store
from helpers_switch import make_world

from kiro_swap import autoswitch, json_output, listing, transfer
from kiro_swap.models import Usage
from kiro_swap.switcher import SwitchResult
from kiro_swap.usage import UsageCache

DOC = (Path(__file__).resolve().parent.parent / "docs" / "formats.md").read_text()


def _missing(keys) -> list[str]:
    return sorted(k for k in keys if f"`{k}`" not in DOC and f'"{k}"' not in DOC)


def test_the_export_fields_are_documented(tmp_path, monkeypatch):
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "root"))
    store = make_store(tmp_path / "root", 1, aliases={1: "work"})
    roster = store.load()
    from dataclasses import replace

    store.save(replace(roster, accounts={1: replace(roster.accounts[1], disabled=True, priority=5, threshold=90.0)}))
    cache = UsageCache(tmp_path / "root" / "cache" / "usage.json")
    cache.put(store.load().accounts[1].fingerprint, Usage(status="ok", used=1.0, limit=2.0, percent=50.0, plan="P", resets_on="2027-01-01",
                                                           overages="Disabled", fetched_at="2026-12-26T00:00:00+00:00", semantics="used"))
    out = tmp_path / "x.json"
    transfer.export_accounts(store, out, full=True, cache=cache)
    data = json.loads(out.read_text())
    keys = {*data, *data["accounts"][0], *data["accounts"][0]["usage"], *data["accounts"][0]["rows"]}
    assert _missing(keys) == []


def test_the_json_documents_are_documented(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    result = listing.list_accounts(w.store, w.store.load(), w.cli, w.env, UsageCache(tmp_path / "u.json"), ttl_seconds=300)
    document = json_output.list_to_json(result)
    keys = {*document, *document["accounts"][0], *document["accounts"][0]["usage"]}
    switch = SwitchResult(True, None, None, "best", "switched", "m").to_dict()
    outcome = autoswitch.Outcome("none", "below-threshold", "m", "2026-12-26T00:00:00+00:00").to_dict()
    keys |= {*switch, *outcome, *json_output.error_envelope("X", "m"), *json_output.error_envelope("X", "m")["error"]}
    assert _missing(keys) == []


@pytest.mark.parametrize("word", ["usableAt", "slotProblem", "activeUnverified", "databaseError", "threshold", "whoamiEmail", "databaseIsSymlink"])
def test_the_optional_fields_are_documented(word):
    assert word in DOC


def test_the_ide_json_documents_are_documented(tmp_path, monkeypatch):
    from helpers_ide import login_files, make_ide_world, write_files

    from kiro_swap import ide, ideprint

    w = make_ide_world(tmp_path, monkeypatch)
    write_files(w.cache, login_files("a"))
    ide.add_login(w.store, w.cache, alias="work")
    listed = ideprint.list_to_json(ide.list_accounts(w.store, w.cache))
    status = ideprint.status_to_json(ide.status(w.store, w.cache, tmp_path / "proc"))
    switch = ide.IdeSwitchResult(False, None, None, "already-active", "m").to_dict()
    keys = {*listed, *listed["accounts"][0], *status, *status["login"], *status["ide"], *switch, "slotProblem", "liveProblem", "loginProblem"}
    assert _missing(keys) == []
