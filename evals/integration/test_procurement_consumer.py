"""Single consumer contract on ordinary-role real PostgreSQL."""
from contextlib import closing
import json

import pytest

from email_agent.events import Event, EventType
from email_agent.procurement import ProcurementStore
from email_agent.procurement_ingress import DurableInbox
from email_agent.procurement_postgres import connect
from evals.legacy_review import claim_fixture
from evals.integration.test_procurement_postgres import config as config
from evals.deterministic.test_imap_poller import IMAP

STAFF = {'fictional@example.invalid': 'design', 'other@example.invalid': 'sales'}
BODY = '采购对象：设计软件\n业务用途：制图\n席位数：5\n订阅期限：12个月\n报价：120\n计费周期：monthly\n费用口径：每席'


def mail(mid, body=BODY, subject='软件订阅申请', sender='fictional@example.invalid', reply=''):
    return Event(EventType.EMAIL_INBOUND, subject, {
        'message_id': mid, 'from': sender, 'subject': subject,
        'email_thread': body, 'in_reply_to': reply,
    })


def test_single_owner_serial_changes_and_receive_while_owned(config, tmp_path):
    from email_agent.procurement_consumer import consumer, ConsumerBusy
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config)
    inbox = DurableInbox(config, IMAP)
    inbox.put(mail('<first@test>'))
    with consumer(store, STAFF, retry_delay=0) as worker:
        with pytest.raises(ConsumerBusy):
            with consumer(store, STAFF, retry_delay=0):
                pytest.fail('second consumer entered')
        # A separate OS process must also be rejected by the database session lock.
        import subprocess
        import sys
        script = '''
import json,os,sys
from pathlib import Path
from email_agent.procurement_postgres import PostgresConfig
from email_agent.procurement import ProcurementStore
from email_agent.procurement_consumer import consumer,ConsumerBusy
d=json.loads(Path(os.environ['PROCUREMENT_PG_TEST_CONFIG']).read_text())
c=PostgresConfig(database=d['test_db'],user=d['user'],password=d['password'],host=d['host'],port=d['port'],schema=sys.argv[1])
s=ProcurementStore(Path(sys.argv[2]),model_review=True,postgres=c)
try:
    with consumer(s,{}):
        sys.exit(3)
except ConsumerBusy:
    sys.exit(0)
'''
        child = subprocess.run([sys.executable, '-c', script, config.schema, str(tmp_path / 'child.sqlite')],
                               capture_output=True, timeout=15)
        assert child.returncode == 0
        assert worker.work_once()
        ident = store.inbox('design')[0]['id']
        inbox.put(mail('<eight@test>', '席位数：8', reply='<first@test>'))
        inbox.put(mail('<six@test>', '席位数：6', reply='<first@test>'))
        assert worker.work_once()
        assert store.detail(ident, 'design')['materials']['seats'] == 8
        assert worker.work_once()
        assert not worker.work_once()
    with pytest.raises(ValueError):
        worker.work_once()
    result = store.detail(ident, 'design')
    assert result['materials']['seats'] == 6 and result['version'] == 3
    conversation = store.conversation(ident, 'design')['events']
    assert {e['message_id'] for e in conversation} == {'<first@test>', '<eight@test>', '<six@test>'}
    with pytest.raises(LookupError):
        store.detail(ident, 'sales')
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM review_jobs').fetchone()[0] == 3
        assert db.execute('SELECT count(*) FROM inbound_mail').fetchone()[0] == 3
        assert db.execute('SELECT state,attempts,application_id FROM inbound_events ORDER BY id').fetchall() == [('succeeded', 1, ident)] * 3
        versions = db.execute('SELECT materials FROM revisions WHERE application_id=%s ORDER BY version', (ident,)).fetchall()
        assert [json.loads(r[0])['seats'] for r in versions] == [5, 8]
        assert db.execute('SELECT count(*) FROM notification_attempts').fetchone()[0] == 0


def test_legacy_unscoped_source_requires_reconciliation(config, tmp_path):
    from email_agent.procurement_consumer import consumer
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config)
    initial = mail('<legacy@test>')
    ident = store.intake(initial, STAFF)
    DurableInbox(config, IMAP).put(initial)
    with consumer(store, STAFF, retry_delay=0) as worker:
        with pytest.raises(ValueError, match='Legacy mail source'):
            worker.work_once()
    assert store.detail(ident, 'design')['version'] == 1
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM applications').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM review_jobs').fetchone()[0] == 1


def test_business_failure_completion_atomic_retry(config, tmp_path):
    from email_agent.procurement_consumer import consumer
    from psycopg.errors import CheckViolation
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config)
    DurableInbox(config, IMAP).put(mail('<first@test>'))
    with connect(config) as db:
        db.execute("ALTER TABLE inbound_events ADD CONSTRAINT inject_end_failure CHECK (state <> 'succeeded')")
    with consumer(store, STAFF, retry_delay=0) as worker:
        with pytest.raises(CheckViolation):
            worker.work_once()
        with connect(config) as db:
            assert db.execute('SELECT count(*) FROM applications').fetchone()[0] == 0
            assert db.execute('SELECT count(*) FROM review_jobs').fetchone()[0] == 0
            assert db.execute('SELECT count(*) FROM original_mail').fetchone()[0] == 0
            assert db.execute('SELECT count(*) FROM conversation_index').fetchone()[0] == 0
            db.execute('ALTER TABLE inbound_events DROP CONSTRAINT inject_end_failure')
        assert worker.work_once()
        assert not worker.work_once()
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM applications').fetchone()[0] == 1
        assert db.execute('SELECT version FROM applications').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM review_jobs').fetchone()[0] == 1


def test_ambiguity_and_foreign_reply_do_not_update(config, tmp_path):
    from email_agent.procurement_consumer import consumer
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config)
    inbox = DurableInbox(config, IMAP)
    for mid in ['<first@test>', '<second@test>']:
        inbox.put(mail(mid))
    inbox.put(mail('<ambiguous@test>', '席位数：8', '补充'))
    with consumer(store, STAFF, retry_delay=0) as worker:
        while worker.work_once():
            pass
    assert [store.detail(r['id'], 'design')['materials']['seats'] for r in store.inbox('design')] == [5, 5]
    assert len(store.pending_changes('design')) == 1
    ident = store.inbox('design')[0]['id']
    inbox.put(mail('<foreign@test>', '席位数：9', f'申请 #{ident}', sender='other@example.invalid'))
    with consumer(store, STAFF, retry_delay=0) as worker:
        assert worker.work_once()
    assert store.detail(ident, 'design')['materials']['seats'] == 5
    with closing(store.connect()) as db:
        assert db.execute('SELECT count(*) FROM notification_attempts').fetchone()[0] == 0


def test_receive_during_business_transaction_and_old_result(config, tmp_path, monkeypatch):
    from email_agent.procurement_consumer import consumer, ConsumerBusy
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config)
    inbox = DurableInbox(config, IMAP)
    inbox.put(mail('<first@test>'))
    enqueue = store._enqueue_review
    called = []
    with consumer(store, STAFF, retry_delay=0) as worker:
        def receive_inside_transaction(db, ident):
            if not called:
                called.append(True)
                with pytest.raises(ConsumerBusy):
                    worker.work_once()
                inbox.put(mail('<eight@test>', '席位数：8', reply='<first@test>'))
                with connect(config) as independent:
                    assert independent.execute('SELECT count(*) FROM inbound_events').fetchone()[0] == 2
                    assert independent.execute('SELECT count(*) FROM applications').fetchone()[0] == 0
            return enqueue(db, ident)
        monkeypatch.setattr(store, '_enqueue_review', receive_inside_transaction)
        assert worker.work_once()
        old = claim_fixture(store)
        assert worker.work_once()
        store.finish_review(old['job'], {'materials': old['snapshot']['materials'],
                                        'review': old['snapshot']['review']}, claim=old['marker'])
    ident = store.inbox('design')[0]['id']
    assert store.detail(ident, 'design')['materials']['seats'] == 8
    with closing(store.connect()) as db:
        assert db.execute('SELECT state FROM review_jobs WHERE id=?', (old['job']['id'],)).fetchone()[0] == 'superseded'
        assert db.execute('SELECT count(*) FROM followup_attempts').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM notification_attempts').fetchone()[0] == 0


def test_supplement_failure_rolls_back_version_revisions_jobs(config, tmp_path):
    from email_agent.procurement_consumer import consumer
    from psycopg.errors import CheckViolation
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config)
    inbox = DurableInbox(config, IMAP)
    inbox.put(mail('<first@test>'))
    with consumer(store, STAFF, retry_delay=0) as worker:
        assert worker.work_once()
        ident = store.inbox('design')[0]['id']
        inbox.put(mail('<eight@test>', '席位数：8', reply='<first@test>'))
        with connect(config) as db:
            db.execute("ALTER TABLE inbound_events ADD CONSTRAINT inject_end_failure CHECK (id=1 OR state <> 'succeeded')")
        with pytest.raises(CheckViolation):
            worker.work_once()
        assert store.detail(ident, 'design')['version'] == 1
        assert store.detail(ident, 'design')['materials']['seats'] == 5
        with connect(config) as db:
            assert db.execute('SELECT count(*) FROM revisions').fetchone()[0] == 0
            assert db.execute('SELECT count(*) FROM review_jobs').fetchone()[0] == 1
            assert db.execute('SELECT count(*) FROM incoming_changes').fetchone()[0] == 0
            db.execute('ALTER TABLE inbound_events DROP CONSTRAINT inject_end_failure')
        assert worker.work_once()
        assert not worker.work_once()
    result = store.detail(ident, 'design')
    assert result['version'] == 2 and result['materials']['seats'] == 8
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM revisions').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM review_jobs').fetchone()[0] == 2


def test_prepared_old_followup_cannot_be_claimed_after_consumer_update(config, tmp_path):
    from email_agent.procurement_consumer import consumer
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=False, postgres=config)
    inbox = DurableInbox(config, IMAP)
    inbox.put(mail('<first@test>', '采购对象：软件\n席位数：5'))
    with consumer(store, STAFF, retry_delay=0) as worker:
        assert worker.work_once()
        ident = store.inbox('design')[0]['id']
        draft = store.followups(ident, 'design', 100)[0]
        inbox.put(mail('<eight@test>', '席位数：8', reply='<first@test>'))
        assert worker.work_once()
        with pytest.raises(ValueError):
            store.claim_followup(ident, 'design', draft['id'])
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM followup_attempts').fetchone()[0] == 0
