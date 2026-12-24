"""Same Ubuntu-only queue drain probe for V1 and V2, without model or SMTP."""

import inspect
import json

import pytest

from email_agent.events import Event
from email_agent.procurement import ProcurementStore
from email_agent.procurement_consumer import consumer
from email_agent.procurement_ingress import DurableInbox
from email_agent.procurement_postgres import connect
from evals.deterministic.test_imap_poller import IMAP
from evals.deterministic.test_procurement_dependency_scan import thread_rows
from evals.integration.test_procurement_postgres import config as config


@pytest.mark.parametrize("length,all_references", [(28, True), (1100, False)])
def test_chain_drain(config, tmp_path, monkeypatch, length, all_references):
    options = {"v2_intake": True} if "v2_intake" in inspect.signature(ProcurementStore).parameters else {}
    store = ProcurementStore(tmp_path / "business.sqlite", model_review=True, postgres=config, **options)
    inbox = DurableInbox(config, IMAP)
    rows = thread_rows(length, all_references)
    for row in rows:
        inbox.put(Event.from_dict(json.loads(row["payload"])))
    with connect(config) as db:
        db.execute("UPDATE inbound_events SET state='retry',attempts=1,next_attempt_at=1e20 WHERE id=1")

    seen = []
    intake = store._intake

    def record(db, event, staff, source_key):
        seen.append(event.metadata["message_id"])
        return intake(db, event, staff, source_key=source_key)

    monkeypatch.setattr(store, "_intake", record)
    staff = {"staff@example.invalid": "design"}
    with consumer(store, staff) as worker:
        assert worker.work_once()
        assert seen == ["<independent@test>"]
        assert not worker.work_once()
    with connect(config) as db:
        db.execute("UPDATE inbound_events SET next_attempt_at=0 WHERE id=1")
    for batch in (range(length // 2), range(length // 2, length)):
        with consumer(store, staff) as worker:
            for i in batch:
                assert worker.work_once()
                assert seen[-1] == f"<thread-{i}@test>"
    with consumer(store, staff) as worker:
        assert not worker.work_once()
    assert len(seen) == length + 1
    with connect(config) as db:
        events = db.execute("SELECT state,attempts,application_id FROM inbound_events ORDER BY id").fetchall()
        root = events[0][2]
        other = events[-1][2]
        assert root and other and root != other
        assert events == [("succeeded", 2, root)] + [("succeeded", 1, root)] * (length - 1) + [
            ("succeeded", 1, other)
        ]
        assert db.execute("SELECT count(*) FROM applications").fetchone() == (2,)
