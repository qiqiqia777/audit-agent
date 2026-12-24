"""Run with python -m pytest from each isolated source tree on Ubuntu."""

import os
from pathlib import Path

from evals.integration.test_procurement_postgres import config as config


def test_next_day_scope(config, tmp_path, monkeypatch):
    version = os.getenv("PROCUREMENT_SCOPE_VERSION", "v2")
    assert version in {"v1", "v2"}
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "probes"))
    from procurement_compare import Replay, open_test_store

    current = version == "v2"
    store = open_test_store(config.schema, current, tmp_path)
    result = Replay(store, current, tmp_path).sample("scope")
    assert result["reply_delay_seconds"] >= 86400
    assert result["basis"] == ("all_seats" if current else None)
    assert result["totals"] == [None, None]
    assert result["confirmed_deliveries"] == 1
    assert result["simulated_deliveries"] == ["补件"]
    assert not result["unexpected_actions"]
    print(version, result["reply_delay_seconds"], result["basis"], result["calls"])
