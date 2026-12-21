"""A refused write-back must not lose the live login: when the live login will be overwritten and
differs from what is written, it goes to unclaimed and the warning names the id."""

from __future__ import annotations

import json
from dataclasses import replace

from helpers_switch import make_world, rows_for

from kiro_swap import kirodb, switcher
from kiro_swap.store import UNCLAIMED_CAP


def _rotated(tag: str, **token_changes) -> "AccountRows":  # noqa: F821
    live = rows_for(tag)
    key = "kirocli:odic:token"
    token = {**json.loads(live.auth_kv[key]), "refresh_token": "NEWEST-ROTATED-REFRESH", **token_changes}
    return replace(live, auth_kv={**live.auth_kv, key: json.dumps(token)})



def test_switch_refused_write_back_keeps_the_live_login_in_unclaimed(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    live = _rotated("a")
    token = json.loads(live.auth_kv["kirocli:odic:token"])
    token["expires_at"] = 1893456000  # a shape kswap cannot parse: the write-back is refused
    live = replace(live, auth_kv={**live.auth_kv, "kirocli:odic:token": json.dumps(token)})
    kirodb.swap_account_rows(w.db, lambda cur: live)

    result = switcher.switch_to(w.store, target="2", cli=w.cli, env=w.env)

    kept = w.store.list_unclaimed()
    assert result.switched and len(kept) == 1
    assert any(kept[0]["id"] in warning and "unclaimed" in warning for warning in result.warnings)
    assert "NEWEST-ROTATED-REFRESH" in (w.root / "unclaimed" / f"{kept[0]['id']}.json").read_text()
    assert "NEWEST-ROTATED-REFRESH" not in json.dumps(result.to_dict())


def test_switch_refused_write_back_names_the_pruned_unclaimed_logins(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    for n in range(UNCLAIMED_CAP):
        w.store.stash_unclaimed(rows_for("x", expires_at=f"2031-0{n + 1}-01T00:00:00Z"))
    oldest = w.store.list_unclaimed()[0]["id"]
    live = _rotated("a", expires_at=1893456000)
    kirodb.swap_account_rows(w.db, lambda cur: live)

    result = switcher.switch_to(w.store, target="2", cli=w.cli, env=w.env)

    assert any(oldest in warning and "dropped" in warning for warning in result.warnings)


def test_switch_write_back_that_is_accepted_stashes_nothing(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    kirodb.swap_account_rows(w.db, lambda cur: rows_for("a", expires_at="2031-01-01T00:00:00Z"))

    switcher.switch_to(w.store, target="2", cli=w.cli, env=w.env)

    assert w.store.list_unclaimed() == []


def test_switch_refused_write_back_of_a_login_equal_to_the_slot_stashes_nothing(tmp_path, monkeypatch):
    w = make_world(tmp_path, monkeypatch)
    live = rows_for("a")
    token = json.loads(live.auth_kv["kirocli:odic:token"])
    del token["expires_at"]
    unreadable = replace(live, auth_kv={**live.auth_kv, "kirocli:odic:token": json.dumps(token)})
    w.store.write_slot(w.store.load().accounts[1].id, unreadable)  # the slot already holds exactly this login
    kirodb.swap_account_rows(w.db, lambda cur: unreadable)

    switcher.switch_to(w.store, target="2", cli=w.cli, env=w.env)

    assert w.store.list_unclaimed() == []
