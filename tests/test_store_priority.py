"""The roster reads `priority` by the same rule as models.normalize_priority (an integral float is fine)."""

from __future__ import annotations

import json

import pytest
from helpers_switch import make_world

from kiro_swap.exceptions import StoreError


def _with_priority(tmp_path, monkeypatch, value):
    w = make_world(tmp_path, monkeypatch)
    path = w.root / "sequence.json"
    data = json.loads(path.read_text())
    data["accounts"]["1"]["priority"] = value
    path.write_text(json.dumps(data))
    return w


def test_store_roster_accepts_an_integral_float_priority(tmp_path, monkeypatch):
    w = _with_priority(tmp_path, monkeypatch, 1.0)
    assert w.store.load().accounts[1].priority == 1


@pytest.mark.parametrize("bad", [1.5, "5", True, None, [1], 1001, -1])
def test_store_roster_still_rejects_a_priority_that_is_not_a_whole_number_in_range(tmp_path, monkeypatch, bad):
    w = _with_priority(tmp_path, monkeypatch, bad)
    with pytest.raises(StoreError, match="priority"):
        w.store.load()
