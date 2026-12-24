"""Fictional IMAP, real V2 consumer and isolated Ubuntu PostgreSQL."""
from datetime import datetime
from unittest.mock import patch

import pytest

from email_agent.procurement import ProcurementStore
from email_agent.procurement_consumer import consumer
from email_agent.procurement_ingress import DurableInbox
from email_agent.sources import imap_poller
from evals.deterministic.test_imap_poller import IMAP, FakeClient, FakeMessage
from evals.integration.test_procurement_postgres import config as config


@pytest.mark.parametrize("consume_first", [False, True])
def test_v2_cursor_loss(config, tmp_path, consume_first):
    from email_agent.procurement_postgres import connect

    now = datetime.now()
    msg = FakeMessage("7", "软件订阅申请", now, "<poll7@test>", "申请采购设计软件，年费7200元。")
    msg.from_ = "staff@example.invalid"
    client = FakeClient([msg])

    def poll():
        return imap_poller.ImapPoller(
            DurableInbox(config, IMAP), IMAP, tmp_path,
            startup_time=now, client_factory=lambda: client,
        )

    def consume():
        store = ProcurementStore(tmp_path / "unused.sqlite", model_review=True,
                                 postgres=config, v2_intake=True)
        with consumer(store, {msg.from_: "design"}) as worker:
            return worker.work_once()

    with patch.object(imap_poller, "_save_state", side_effect=OSError("cursor fault")):
        with pytest.raises(OSError, match="cursor fault"):
            poll().poll_once()
    assert not poll()._state_path.exists()
    with connect(config) as db:
        assert db.execute("SELECT state, attempts FROM inbound_events").fetchall() == [("pending", 0)]
    if consume_first:
        assert consume()
    assert poll().poll_once() == 1
    assert imap_poller._load_state(poll()._state_path)["last_uid"] == 7
    assert poll().poll_once() == 0
    assert not any(client.fetch_mark_seen)
    if not consume_first:
        assert consume()
    assert not consume()
    with connect(config) as db:
        assert db.execute("SELECT count(*) FROM inbound_mail").fetchone() == (1,)
        [(app, sender, dept)] = db.execute("SELECT id,sender,department FROM applications").fetchall()
        assert (sender, dept) == (msg.from_, "design")
        assert db.execute("SELECT application_id,state,attempts FROM inbound_events").fetchall() == [
            (app, "succeeded", 1)
        ]
        assert db.execute("SELECT application_id,version FROM review_jobs").fetchall() == [(app, 1)]
