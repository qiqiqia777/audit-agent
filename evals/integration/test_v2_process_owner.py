"""Separate Python workers contend while pi is inside its first scripted call."""

from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
import json
import multiprocessing
import time
from unittest.mock import patch

import pytest

from email_agent.procurement import ProcurementStore
from email_agent.purchase import worker
from evals.integration.test_procurement_consumer import BODY, STAFF, mail
from evals.integration.test_procurement_postgres import config as config


def _store(config, root):
    return ProcurementStore(
        root / "unused.sqlite", postgres=config, model_review=True, v2_intake=True
    )


def _interrupt(config, root):
    invoke = worker.invoke
    receipts = []

    def hold(script, data, *, owner):
        receipt = invoke(script, dict(data, cut="hold_model"), owner=owner)
        receipts.append((receipt["execution"], receipt["calls"]))
        return receipt

    with patch.object(worker, "invoke", hold):
        with pytest.raises(worker.Interrupted, match="before_write"):
            worker.run_once(_store(config, root), root, cut="before_write")
    [receipt] = receipts
    return receipt


def test_process_owner_recovery(config, tmp_path):
    store = _store(config, tmp_path)
    first = store.intake(mail("<first@test>"), STAFF)
    other = tmp_path / "contender"
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        active = pool.submit(_interrupt, config, tmp_path)
        deadline = time.monotonic() + 25
        while not list(tmp_path.glob("*.blocked")):
            if active.done():
                active.result()
                pytest.fail("pi did not block")
            assert time.monotonic() < deadline
            time.sleep(0.05)
        [marker] = tmp_path.glob("*.blocked")
        try:
            second = store.intake(mail("<second@test>", BODY.replace("：5", "：8")), STAFF)
            with pytest.raises(BlockingIOError, match="already active"):
                worker.run_once(store, other)
            assert not other.exists() and not active.done()
            assert store.detail(second, "design")["model_review"]["state"] == "pending"
        finally:
            marker.with_suffix(".release").touch()
        execution, calls = active.result(timeout=40)

    assert calls > 0 and marker.name == execution + ".sqlite.blocked"
    assert worker.run_once(store, tmp_path)
    assert worker.run_once(store, other)
    assert not worker.run_once(store, other)
    with closing(store.connect()) as db:
        rows = db.execute("SELECT state,result FROM review_jobs ORDER BY id").fetchall()
    assert [r[0] for r in rows] == ["completed", "completed"]
    assert json.loads(rows[0][1])["calls"] == calls
    for ident, total in ((first, "7200.00"), (second, "11520.00")):
        detail = store.detail(ident, "design")
        assert detail["version"] == 2
        assert detail["review"]["estimated_total_cny"] == total
