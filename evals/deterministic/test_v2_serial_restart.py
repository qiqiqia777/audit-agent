"""Two workers, independent directories and one interrupted pi review."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import shutil
from threading import Event, Lock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from email_agent.durable import bridge
from email_agent.procurement import ProcurementStore
from email_agent.purchase import worker
from evals.integration.test_procurement_consumer import BODY, STAFF, mail


def exercise_restart(tmp_path, monkeypatch, config=None):
    if not shutil.which("node"):
        pytest.skip("requires Node")
    store = ProcurementStore(
        tmp_path / "db.sqlite", model_review=True, postgres=config, v2_intake=True
    )
    first = store.intake(mail("<a@test>"), STAFF)
    invoke = worker.invoke
    receipts = []
    entered, release = Event(), Event()

    def blocked(script, data, *, owner):
        assert owner is not None
        if len(receipts) < 2:
            assert not entered.is_set(), "second worker entered pi"
            entered.set()
            assert release.wait(20)
        result = invoke(script, data, owner=owner)
        receipts.append((result["execution"], result["attempts"], result["calls"]))
        return result

    monkeypatch.setattr(worker, "invoke", blocked)
    home = tmp_path / "primary"
    other = tmp_path / "secondary"
    with ThreadPoolExecutor(max_workers=1) as pool:
        for cut in ("before_write", ""):
            entered.clear()
            release.clear()
            job = pool.submit(worker.run_once, store, home, cut=cut)
            try:
                if not entered.wait(10):
                    job.result()
                    pytest.fail("worker never reached pi")
                if cut:
                    second = store.intake(mail("<b@test>", BODY.replace("：5", "：8")), STAFF)
                with pytest.raises(BlockingIOError, match="already active"):
                    worker.run_once(store, other)
                assert not other.exists()
                assert store.detail(second, "design")["model_review"]["state"] == "pending"
            finally:
                release.set()
            if cut:
                with pytest.raises(worker.Interrupted, match=cut):
                    job.result()
            else:
                assert job.result()
    assert len(receipts) == 2 and receipts[0] == receipts[1] and receipts[0][2] > 0
    assert worker.run_once(store, other)
    assert receipts[2][0] != receipts[0][0]
    assert not worker.run_once(store, home)
    for ident, total in ((first, "7200.00"), (second, "11520.00")):
        detail = store.detail(ident, "design")
        assert detail["version"] == 2
        assert detail["review"]["estimated_total_cny"] == total


def test_serial_restart(tmp_path, monkeypatch):
    lock = Lock()
    cfg = SimpleNamespace(schema="offline")

    @contextmanager
    def connect(config):
        assert config is cfg
        held = False

        def execute(sql, params=None):
            nonlocal held
            if sql == "SELECT 1":
                return
            assert "pg_try_advisory_lock" in sql and params == ("model:offline",)
            held = lock.acquire(blocking=False)
            cursor = Mock()
            cursor.fetchone.return_value = (held,)
            return cursor

        try:
            yield Mock(execute=execute)
        finally:
            if held:
                lock.release()

    monkeypatch.setattr(bridge, "connect", connect)
    monkeypatch.setattr(worker, "model_owner", lambda _: bridge.model_owner(cfg))
    exercise_restart(tmp_path, monkeypatch)


def test_review_loop_waits_for_intake_but_does_not_swallow_job_errors(tmp_path, monkeypatch):
    """Simulate a busy database lock, its release, then an unrelated I/O failure."""
    from contextlib import nullcontext
    import sys

    from email_agent.config import AppConfig

    cfg = SimpleNamespace(database="procurement_test", schema="busy")
    store = SimpleNamespace(postgres=cfg)
    session = Mock()
    session.execute.return_value.fetchone.side_effect = [(False,), (True,)]
    monkeypatch.setattr(bridge, "connect", lambda _: nullcontext(session))
    monkeypatch.setattr(sys, "argv", ["worker", "--env-file", "unused", "--offline"])
    monkeypatch.setattr(AppConfig, "from_env", lambda _: SimpleNamespace(data_dir=tmp_path))
    monkeypatch.setattr(worker, "open_store", lambda *args, **kwargs: store)
    monkeypatch.setattr(worker, "reconcile", lambda *_: False)
    sleep = Mock()
    monkeypatch.setattr(worker, "time", SimpleNamespace(sleep=sleep))
    claim = Mock(side_effect=BlockingIOError("unexpected job failure"))
    monkeypatch.setattr(worker, "claim", claim)
    with pytest.raises(BlockingIOError, match="unexpected job failure"):
        worker.main()
    sleep.assert_called_once_with(1)
    claim.assert_called_once_with(store, None)


@pytest.mark.parametrize("marker", [None, '{"executor":"pi"}'])
def test_legacy_running_behind_pending_blocks_claim(tmp_path, marker):
    from contextlib import closing

    store = ProcurementStore(tmp_path / "queue.sqlite", model_review=True, v2_intake=True)
    store.intake(mail("<first@test>"), STAFF)
    second = store.intake(mail("<second@test>", BODY.replace("5", "8")), STAFF)
    query = "SELECT id, state, result FROM review_jobs ORDER BY id"
    with closing(store.connect()) as db, db:
        db.execute("UPDATE review_jobs SET state='running',result=? WHERE application_id=?",
                   (marker, second))
        before = [tuple(row) for row in db.execute(query)]
        assert [row[1] for row in before] == ["pending", "running"]
    with pytest.raises(RuntimeError, match="legacy review"):
        worker.claim(store)
    with closing(store.connect()) as db:
        assert [tuple(row) for row in db.execute(query)] == before
