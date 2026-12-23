"""Lose the actual test session while a scripted Node call remains in flight."""

import multiprocessing
import os
import sys
import time
from unittest.mock import patch

import pytest

from email_agent.durable import bridge
from email_agent.purchase import worker
from evals.integration.test_procurement_consumer import STAFF, mail
from evals.integration.test_procurement_postgres import config as config
from evals.integration.test_v2_process_owner import _store


def _lose(config, root, crash, lost, resume):
    if crash == "alarm":
        bridge._HARD_LIMIT = 5
    check = bridge.check_owner

    def disconnect(owner):
        if list(root.glob("*.blocked")):
            owner.close()
            lost.set()
            if crash:
                os._exit(23)
            assert resume.wait(25)
        check(owner)

    with patch.object(bridge, "check_owner", disconnect):
        with pytest.raises(bridge.Interrupted, match="ModelOwnerLost"):
            worker.run_once(_store(config, root), root, cut="hold_model")


@pytest.mark.skipif(sys.platform != "linux", reason="Linux abstract socket")
@pytest.mark.parametrize("crash", [False, True, "alarm"])
def test_session_loss(config, tmp_path, crash):
    store = _store(config, tmp_path)
    ident = store.intake(mail("<lost@test>"), STAFF)
    ctx = multiprocessing.get_context("spawn")
    lost, resume = ctx.Event(), ctx.Event()
    proc = ctx.Process(target=_lose, args=(config, tmp_path, crash, lost, resume))
    proc.start()
    try:
        assert lost.wait(20)
        if crash:
            proc.join(5)
            assert proc.exitcode == 23
        other = tmp_path / "other"
        # Local rejection specifically means the challenger obtained the PG lock.
        with pytest.raises(BlockingIOError, match="active locally"):
            worker.run_once(store, other)
        assert not other.exists()
        assert store.detail(ident, "design")["version"] == 1
    finally:
        resume.set()
        if crash is True:
            for marker in tmp_path.glob("*.blocked"):
                marker.with_suffix(".release").touch()
        proc.join(10)
        if proc.is_alive():
            proc.kill()
            proc.join()
    assert proc.exitcode == (23 if crash else 0)
    deadline = time.monotonic() + 10
    while True:
        try:
            assert worker.run_once(store, tmp_path)
            break
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)
    assert not worker.run_once(store, tmp_path)
    detail = store.detail(ident, "design")
    assert detail["version"] == 2
    assert detail["review"]["estimated_total_cny"] == "7200.00"
