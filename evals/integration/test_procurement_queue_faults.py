"""SIGKILL fault matrix; child processes use only the fixture's owned schema."""
import subprocess
import sys

import pytest

from email_agent.procurement import ProcurementStore
from email_agent.procurement_consumer import consumer
from email_agent.procurement_ingress import DurableInbox
from email_agent.procurement_postgres import connect
from evals.integration.test_procurement_postgres import config as config
from evals.integration.test_procurement_consumer import STAFF, mail
from evals.deterministic.test_imap_poller import IMAP


@pytest.mark.parametrize('point,expected', [
    ('receive_before_commit', (0, 0, 0)),
    ('receive_after_commit', (1, 1, 0)),
    ('business_before_commit', (1, 1, 0)),
    ('business_after_commit', (1, 1, 1)),
])
def test_sigkill_commit_matrix_replay_and_recovery(config, tmp_path, point, expected):
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config)
    inbox = DurableInbox(config, IMAP)
    if point.startswith('business'):
        inbox.put(mail('<fault@test>'))
    child_script = '''
import json,os,signal,sys
from contextlib import contextmanager
from pathlib import Path
from email_agent.procurement import ProcurementStore
from email_agent.procurement_postgres import PostgresConfig
from email_agent.procurement_consumer import consumer
from email_agent import procurement_ingress
from evals.integration.test_procurement_consumer import STAFF,mail
from evals.deterministic.test_imap_poller import IMAP
d=json.loads(Path(os.environ['PROCUREMENT_PG_TEST_CONFIG']).read_text())
c=PostgresConfig(database=d['test_db'],user=d['user'],password=d['password'],host=d['host'],port=d['port'],schema=sys.argv[1])
assert c.database=='procurement_test'
s=ProcurementStore(Path(sys.argv[2]),model_review=True,postgres=c)
point=sys.argv[3]
def crash(): os.kill(os.getpid(),signal.SIGKILL)
if point.startswith('receive'):
    inbox=procurement_ingress.DurableInbox(c,IMAP)
    if point=='receive_before_commit':
        real_connect=procurement_ingress.connect
        @contextmanager
        def interrupted(config):
            with real_connect(config) as db:
                yield db
                crash()
        procurement_ingress.connect=interrupted
    inbox.put(mail('<fault@test>'))
    crash()
else:
    with consumer(s,STAFF,retry_delay=0) as w:
        if point=='business_before_commit':
            real_intake=s._intake
            def interrupted(*a,**k):
                real_intake(*a,**k)
                crash()
            s._intake=interrupted
        w.work_once()
        crash()
'''
    result = subprocess.run([sys.executable, '-c', child_script, config.schema,
                             str(tmp_path / 'child.sqlite'), point], capture_output=True, timeout=20)
    assert result.returncode == -9, result.stderr.decode(errors='replace')
    with connect(config) as db:
        counts = tuple(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                       for table in ('inbound_mail', 'inbound_events', 'applications'))
        assert counts == expected
    # No cursor success is recorded by this killed receive invocation. Replaying
    # through public durable ingestion is safe before the cursor can advance.
    event_id = inbox.put(mail('<fault@test>'))
    assert inbox.put(mail('<fault@test>')) == event_id
    with consumer(store, STAFF, retry_delay=0) as worker:
        if point != 'business_after_commit':
            assert worker.work_once()
        assert not worker.work_once()
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM applications').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM review_jobs').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM original_mail').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM conversation_index').fetchone()[0] == 1
        assert db.execute('SELECT state FROM inbound_events').fetchone()[0] == 'succeeded'
        assert db.execute('SELECT count(*) FROM notification_attempts').fetchone()[0] == 0
