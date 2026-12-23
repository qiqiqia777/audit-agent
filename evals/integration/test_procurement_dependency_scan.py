"""Long References / deep reply-chain regression, real PostgreSQL on Ubuntu."""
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


@pytest.mark.parametrize('length,all_references', [(28, True), (1100, False)])
def test_long_waiting_thread_preserves_order_and_runs_independent(config, tmp_path, monkeypatch, length, all_references):
    run_chain(config, tmp_path, monkeypatch, length, all_references)


def run_chain(config, tmp_path, monkeypatch, length, all_references, **options):
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config, **options)
    inbox = DurableInbox(config, IMAP)
    rows = thread_rows(length, all_references)
    for row in rows:
        inbox.put(Event.from_dict(json.loads(row['payload'])))
    with connect(config) as db:
        db.execute("UPDATE inbound_events SET state='retry',attempts=1,next_attempt_at=1e20 WHERE id=1")
    loads = json.loads
    calls = []
    def bounded_decode(payload, *args, **kwargs):
        calls.append(None)
        assert len(calls) <= 2 * len(rows) + 10, 'Repeated ancestor expansion'
        return loads(payload, *args, **kwargs)
    monkeypatch.setattr(json, 'loads', bounded_decode)
    with consumer(store, {'staff@example.invalid': 'design'}) as worker:
        assert worker.work_once()
        assert worker.blocked['reason'] == 'retry'
    monkeypatch.setattr(json, 'loads', loads)
    with connect(config) as db:
        assert db.execute("SELECT state,attempts FROM inbound_events WHERE id=1").fetchone() == ('retry', 1)
        assert db.execute("SELECT count(*) FROM inbound_events WHERE state='pending' AND attempts=0").fetchone()[0] == length - 1
        assert db.execute("SELECT state,attempts FROM inbound_events ORDER BY id DESC LIMIT 1").fetchone() == ('succeeded', 1)
        assert db.execute('SELECT count(*) FROM applications').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM review_jobs').fetchone()[0] == 1
        assert db.execute("SELECT inbound_key FROM applications").fetchone()[0].endswith(':mid:<independent@test>')
    # A replacement consumer cannot leapfrog the blocked parent. Once released,
    # only the root may advance on its first pass, never the later replies.
    with consumer(store, {"staff@example.invalid": "design"}) as restarted:
        assert not restarted.work_once()
        with connect(config) as db:
            db.execute("UPDATE inbound_events SET next_attempt_at=0 WHERE id=1")
        assert restarted.work_once()
    with connect(config) as db:
        assert db.execute("SELECT state,attempts FROM inbound_events WHERE id=1").fetchone() == ("succeeded", 2)
        assert db.execute("SELECT count(*) FROM inbound_events WHERE state='pending' AND attempts=0").fetchone()[0] == length - 1
        assert db.execute("SELECT count(*) FROM applications").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM review_jobs").fetchone()[0] == 2
