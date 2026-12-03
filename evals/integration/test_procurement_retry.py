"""Retry and dependency contract, ordinary-role PostgreSQL on Ubuntu."""
import pytest
from psycopg.errors import CheckViolation

from email_agent.procurement import ProcurementStore
from email_agent.procurement_consumer import consumer
from email_agent.procurement_ingress import DurableInbox
from email_agent.procurement_postgres import connect
from evals.integration.test_procurement_postgres import config as config
from evals.integration.test_procurement_consumer import STAFF, BODY, mail
from evals.deterministic.test_imap_poller import IMAP


def test_retry_backoff_dependency_and_manual_reason(config, tmp_path):
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config)
    inbox = DurableInbox(config, IMAP)
    inbox.put(mail('<root@test>'))
    with consumer(store, STAFF) as worker:
        assert worker.work_once()
    ident = store.inbox('design')[0]['id']
    failed = inbox.put(mail('<eight@test>', '席位数：8', reply='<root@test>'))
    inbox.put(mail('<six@test>', '席位数：6', reply='<root@test>'))
    inbox.put(mail('<independent@test>', BODY))
    with connect(config) as db:
        db.execute("ALTER TABLE inbound_events ADD CONSTRAINT fail_eight CHECK (id<>2 OR state<>'succeeded')")
    with consumer(store, STAFF, max_attempts=2, retry_delay=60) as worker:
        with pytest.raises(CheckViolation):
            worker.work_once()
        # Other explicit new request can proceed; same-request six cannot.
        assert worker.work_once()
        assert not worker.work_once()
        assert store.detail(ident, 'design')['materials']['seats'] == 5
        with connect(config) as db:
            assert db.execute('SELECT state,attempts FROM inbound_events WHERE event_id=%s', (failed,)).fetchone() == ('retry', 1)
            db.execute('UPDATE inbound_events SET next_attempt_at=0 WHERE event_id=%s', (failed,))
        with pytest.raises(CheckViolation):
            worker.work_once()
        with connect(config) as db:
            assert db.execute('SELECT state FROM inbound_events WHERE event_id=%s', (failed,)).fetchone()[0] == 'manual'
            db.execute('ALTER TABLE inbound_events DROP CONSTRAINT fail_eight')
        with pytest.raises(ValueError):
            worker.retry_manual(failed, 'operator', '')
        worker.retry_manual(failed, 'operator', 'Removed fictional injected constraint')
        assert worker.work_once()
        assert worker.work_once()
        assert not worker.work_once()
    assert store.detail(ident, 'design')['materials']['seats'] == 6
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM inbound_resolutions').fetchone()[0] == 1


def test_unknown_early_dependency_blocks_later_events(config, tmp_path):
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config)
    inbox = DurableInbox(config, IMAP)
    event = inbox.put(mail('<unknown@test>', '补充内容', '补充', reply='<missing@test>'))
    inbox.put(mail('<independent@test>'))
    with connect(config) as db:
        db.execute("UPDATE inbound_events SET state='retry',attempts=1,next_attempt_at=1e20 WHERE event_id=%s", (event,))
    with consumer(store, STAFF) as worker:
        assert not worker.work_once()
        assert worker.blocked['event_id'] == event
        assert worker.blocked['reason'] == 'unknown_dependency'


def test_orphan_processing_recovers_only_after_owner_exit(config, tmp_path):
    import os
    import subprocess
    import sys
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config)
    event = DurableInbox(config, IMAP).put(mail('<crash@test>'))
    # The child exits after the short claim commits, inside business processing.
    script = '''
import json,os,sys
from pathlib import Path
from email_agent.procurement import ProcurementStore
from email_agent.procurement_postgres import PostgresConfig
from email_agent.procurement_consumer import consumer
d=json.loads(Path(os.environ['PROCUREMENT_PG_TEST_CONFIG']).read_text())
c=PostgresConfig(database=d['test_db'],user=d['user'],password=d['password'],host=d['host'],port=d['port'],schema=sys.argv[1])
s=ProcurementStore(Path(sys.argv[2]),model_review=True,postgres=c)
with consumer(s,{'fictional@example.invalid':'design'}) as w:
    s._intake=lambda *a,**k: os._exit(17)
    w.work_once()
'''
    result = subprocess.run([sys.executable, '-c', script, config.schema, str(tmp_path / 'child.sqlite')],
                            env=os.environ, capture_output=True, timeout=15)
    assert result.returncode == 17
    with connect(config) as db:
        assert db.execute('SELECT state,attempts FROM inbound_events WHERE event_id=%s', (event,)).fetchone() == ('processing', 1)
        assert db.execute('SELECT count(*) FROM applications').fetchone()[0] == 0
    with consumer(store, STAFF, retry_delay=0) as worker:
        assert worker.work_once()
        assert not worker.work_once()
    with connect(config) as db:
        assert db.execute('SELECT state,attempts FROM inbound_events WHERE event_id=%s', (event,)).fetchone() == ('succeeded', 2)
        assert db.execute('SELECT count(*) FROM review_jobs').fetchone()[0] == 1


def test_changed_attempt_rolls_back_stale_business(config, tmp_path, monkeypatch):
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config)
    event = DurableInbox(config, IMAP).put(mail('<stale@test>'))
    intake = store._intake
    def stale(db, *args, **kwargs):
        ident = intake(db, *args, **kwargs)
        db.execute('UPDATE inbound_events SET attempts=attempts+1 WHERE event_id=?', (event,))
        return ident
    monkeypatch.setattr(store, '_intake', stale)
    with consumer(store, STAFF, retry_delay=0) as worker:
        with pytest.raises(ValueError, match='attempt changed'):
            worker.work_once()
        with connect(config) as db:
            assert db.execute('SELECT count(*) FROM applications').fetchone()[0] == 0
            assert db.execute('SELECT count(*) FROM review_jobs').fetchone()[0] == 0
            assert db.execute('SELECT state,attempts FROM inbound_events').fetchone() == ('retry', 1)
        monkeypatch.setattr(store, '_intake', intake)
        assert worker.work_once()
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM review_jobs').fetchone()[0] == 1


def test_upgrade_v3_preserves_pending_mail_and_is_repeatable(config):
    from email_agent.procurement_postgres import initialize
    initialize(config)
    event = DurableInbox(config, IMAP).put(mail('<upgrade@test>'))
    with connect(config) as db:
        db.execute('DROP TABLE inbound_resolutions')
        db.execute('ALTER TABLE inbound_events DROP COLUMN first_attempt_at, DROP COLUMN completed_at')
        db.execute('UPDATE procurement_schema_version SET version=3')
    assert initialize(config) == 5
    assert initialize(config) == 5
    with connect(config) as db:
        assert db.execute('SELECT event_id,state,attempts FROM inbound_events').fetchone() == (event, 'pending', 0)


@pytest.mark.parametrize('bad_references', [None, []])
def test_malformed_dependency_exhausts_retry_instead_of_wedging_scheduler(config, tmp_path, bad_references):
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config)
    inbox = DurableInbox(config, IMAP)
    event = mail('<malformed@test>')
    event.metadata['references'] = bad_references
    event_id = inbox.put(event)
    inbox.put(mail('<later@test>'))
    with consumer(store, STAFF, max_attempts=2, retry_delay=0) as worker:
        for _ in range(2):
            with pytest.raises(TypeError):
                worker.work_once()
        assert not worker.work_once()
        assert worker.blocked['reason'] == 'unknown_dependency'
    with connect(config) as db:
        assert db.execute('SELECT state,attempts,error FROM inbound_events WHERE event_id=%s', (event_id,)).fetchone() == ('manual', 2, 'TypeError')
        assert db.execute('SELECT count(*) FROM applications').fetchone()[0] == 0
