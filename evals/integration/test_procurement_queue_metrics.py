"""Queue observation and fixed serial workload on real PostgreSQL."""
import json
import time
from contextlib import closing

from email_agent.procurement import ProcurementStore
from email_agent.procurement_consumer import consumer
from email_agent.procurement_ingress import DurableInbox
from email_agent.procurement_postgres import connect
from evals.integration.test_procurement_postgres import config as config
from evals.integration.test_procurement_consumer import STAFF, BODY, mail
from evals.deterministic.test_imap_poller import IMAP


def test_queue_metrics_empty_backlog_wait_and_retries(config, tmp_path):
    from email_agent.procurement_queue_metrics import queue_metrics
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config)
    assert queue_metrics(config)['unfinished'] == 0
    inbox = DurableInbox(config, IMAP)
    first = inbox.put(mail('<first@test>'))
    second = inbox.put(mail('<second@test>'))
    with connect(config) as db:
        db.execute("UPDATE inbound_events SET received_at=to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - interval '10 seconds','YYYY-MM-DD HH24:MI:SS')")
    before = queue_metrics(config)
    assert before['unfinished'] == 2 and before['oldest_unfinished_age_seconds'] >= 10
    assert before['attempts'] == 0 and before['retries'] == 0
    with consumer(store, STAFF) as worker:
        assert worker.work_once()
    with connect(config) as db:
        db.execute("UPDATE inbound_events SET state='retry',attempts=2,next_attempt_at=1e20 WHERE event_id=%s", (second,))
    after = queue_metrics(config)
    assert after['states'] == {'pending': 0, 'processing': 0, 'succeeded': 1, 'retry': 1, 'manual': 0}
    assert after['unfinished'] == 1 and after['attempts'] == 3 and after['retries'] == 1
    done = next(e for e in after['events'] if e['event_id'] == first)
    assert done['wait_seconds'] >= 10 and done['completed_at'] >= done['first_attempt_at']
    assert done['age_seconds'] is None
    assert after['events_returned'] == 2 and not after['events_truncated']
    assert queue_metrics(config, limit=1)['events_truncated']


def test_v4_upgrade_keeps_historical_timing_unknown_and_flags_clock(config, tmp_path):
    from email_agent.procurement_queue_metrics import queue_metrics
    from email_agent.procurement_postgres import initialize
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config)
    event = DurableInbox(config, IMAP).put(mail('<legacy@test>'))
    with consumer(store, STAFF) as worker:
        assert worker.work_once()
    with connect(config) as db:
        db.execute('ALTER TABLE inbound_events DROP COLUMN first_attempt_at, DROP COLUMN completed_at')
        db.execute('UPDATE procurement_schema_version SET version=4')
    assert initialize(config) == 5
    assert initialize(config) == 5
    old = queue_metrics(config)['events'][0]
    assert old['wait_seconds'] is None and old['completed_at'] is None
    # A migrated retry has already attempted before timing existed. Its next
    # claim must not fabricate the first attempt or historical wait duration.
    with connect(config) as db:
        db.execute("UPDATE inbound_events SET state='retry',next_attempt_at=0 WHERE event_id=%s", (event,))
    assert queue_metrics(config)['events'][0]['wait_seconds'] is None
    with consumer(store, STAFF, retry_delay=0) as worker:
        assert worker.work_once()
    retried = queue_metrics(config)['events'][0]
    assert retried['first_attempt_at'] is None and retried['wait_seconds'] is None
    with connect(config) as db:
        db.execute("UPDATE inbound_events SET state='pending',received_at='2099-01-01 00:00:00' WHERE event_id=%s", (event,))
    clock = queue_metrics(config)
    assert clock['clock_anomalies'] == 1
    assert clock['oldest_unfinished_age_seconds'] == 0


def test_fixed_serial_backlog_recovery_and_delayed_model(config, tmp_path):
    from email_agent.procurement_queue_metrics import queue_metrics
    from email_agent.procurement_worker import work_once
    from email_agent.procurement_consumer import ConsumerBusy
    from evals.helpers import ScriptedClient, response, tool_block, text_block
    store = ProcurementStore(tmp_path / 'business.sqlite', model_review=True, postgres=config)
    inbox = DurableInbox(config, IMAP)
    # Four requests, each 5 -> 8 -> 6. No concurrent business workers.
    for i in range(4):
        root = f'<load-{i}@test>'
        inbox.put(mail(root))
        inbox.put(mail(f'<load-{i}-8@test>', '席位数：8', reply=root))
        inbox.put(mail(f'<load-{i}-6@test>', '席位数：6', reply=root))
    start = queue_metrics(config)
    assert start['unfinished'] == 12
    with consumer(store, STAFF, retry_delay=0) as worker:
        # Inject one durable business failure, then recover after operator fix.
        with connect(config) as db:
            db.execute("ALTER TABLE inbound_events ADD CONSTRAINT fixed_fault CHECK(id<>1 OR state<>'succeeded')")
        from psycopg.errors import CheckViolation
        import pytest
        with pytest.raises(CheckViolation):
            worker.work_once()
        failed = queue_metrics(config)
        assert failed['retries'] == 0 and failed['states']['retry'] == 1
        with connect(config) as db:
            db.execute('ALTER TABLE inbound_events DROP CONSTRAINT fixed_fault')
        count = 0
        while worker.work_once():
            count += 1
        assert count == 12
        with pytest.raises(ConsumerBusy):
            with consumer(store, STAFF):
                pytest.fail('second business owner entered')
    applications = store.inbox('design')
    assert len(applications) == 4
    for row in applications:
        detail = store.detail(row['id'], 'design')
        assert detail['materials']['seats'] == 6 and detail['version'] == 3
        assert len(store.conversation(row['id'], 'design')['events']) == 3
    final = queue_metrics(config)
    assert final['unfinished'] == 0 and final['attempts'] == 13 and final['retries'] == 1
    assert final['states']['succeeded'] == 12
    assert all(e['wait_seconds'] is not None for e in final['events'])
    # Simulated model delay: callback runs outside the business transaction.
    # Independent ingress commits while a serial review invocation is delayed.
    observed = []
    class DelayedClient(ScriptedClient):
        def _create(self, **kwargs):
            if not observed:
                with closing(store.connect()) as db:
                    assert db.execute('SELECT count(*) FROM applications').fetchone()[0] == 4
                time.sleep(0.05)
                inbox.put(mail('<during-model@test>', BODY))
                observed.append(queue_metrics(config)['unfinished'])
            return super()._create(**kwargs)
    materials = {'item': '设计软件', 'purpose': '制图', 'seats': 6, 'months': 12,
                 'amount': '120', 'billing_period': 'monthly', 'price_basis': 'per_seat'}
    evidence = {key: BODY for key in materials} | {'seats': '席位数：6'}
    client = DelayedClient([
        response([tool_block('read_request', {}, 'r'), tool_block('read_policy', {}, 'p'),
                  tool_block('search_cases', {}, 'c')], 'tool_use'),
        response([tool_block('submit_review', {'materials': materials, 'evidence': evidence,
                  'clause_ids': ['SW-1', 'SW-2'], 'case_ids': [], 'summary': '虚构延迟审查'}, 's')], 'tool_use'),
        response([text_block('完成')]),
    ])
    # Superseded intermediate jobs are skipped before the current review.
    for _ in range(12):
        assert work_once(store, client, 'scripted')
        if observed:
            break
    assert observed == [1]
    with consumer(store, STAFF) as worker:
        assert worker.work_once()
    print('FIXED_LOAD_METRICS ' + json.dumps({'events': 12, 'requests': 4, 'start': start,
                                           'after_failure': failed, 'drained': final}, sort_keys=True))
    assert any(store.detail(r['id'], 'design')['model_review']['state'] == 'completed' for r in applications)
