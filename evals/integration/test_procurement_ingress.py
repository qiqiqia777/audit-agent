"""Real PostgreSQL ingress and fake IMAP; run only in Ubuntu task checkout."""
from datetime import datetime
from dataclasses import replace

import pytest

from evals.integration.test_procurement_postgres import config as config
from evals.deterministic.test_imap_poller import FakeClient, FakeMessage, IMAP
from email_agent.events import Event, EventType
from email_agent.sources.imap_poller import ImapPoller, _load_state


def event(mid='<fictional@test>', body='fictional body'):
    return Event(EventType.EMAIL_INBOUND, 'fictional subject', {
        'message_id': mid, 'uid': '1', 'uidvalidity': '1', 'from': 'fictional@example.invalid', 'email_thread': body,
    })


def test_persist_restart_scope_conflict_and_no_business(config):
    from email_agent.procurement_ingress import DurableInbox, IngressConflict
    from email_agent.procurement_postgres import connect
    inbox = DurableInbox(config, IMAP)
    first = inbox.put(event())
    assert DurableInbox(config, IMAP).put(event()) == first
    assert inbox.put(event('')) != first
    assert inbox.put(event('')) == inbox.put(event(''))
    assert DurableInbox(config, replace(IMAP, folder='Other')).put(event()) != first
    assert DurableInbox(config, replace(IMAP, user='other@test')).put(event()) != first
    with pytest.raises(IngressConflict):
        inbox.put(event(body='conflicting body'))
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM inbound_mail').fetchone()[0] == 4
        assert db.execute('SELECT count(*) FROM inbound_events').fetchone()[0] == 4
        assert db.execute('SELECT count(*) FROM applications').fetchone()[0] == 0
        rows = db.execute('SELECT application_id,state,attempts FROM inbound_events ORDER BY id').fetchall()
        assert rows == [(None, 'pending', 0)] * 4


def test_imap_commit_failure_replay_and_cursor(config, tmp_path, monkeypatch):
    from email_agent.procurement_ingress import DurableInbox
    from email_agent.procurement_postgres import connect
    from email_agent.sources import imap_poller
    inbox = DurableInbox(config, IMAP)
    now = datetime.now()
    messages = [FakeMessage('1', 'subject', now, '<one@test>', 'body')]
    def poll():
        return ImapPoller(inbox, IMAP, tmp_path, startup_time=now,
                          client_factory=lambda: FakeClient(messages))
    # Actual server-side failure between mail insert and event insert rolls back both.
    with connect(config) as db:
        db.execute("ALTER TABLE inbound_events ADD CONSTRAINT inject_fail CHECK (state <> 'pending')")
    from psycopg.errors import CheckViolation
    with pytest.raises(CheckViolation):
        poll().poll_once()
    assert _load_state(poll()._state_path) is None
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM inbound_mail').fetchone()[0] == 0
        db.execute('ALTER TABLE inbound_events DROP CONSTRAINT inject_fail')
    real_save = imap_poller._save_state
    monkeypatch.setattr(imap_poller, '_save_state', lambda *a: (_ for _ in ()).throw(OSError('cursor fault')))
    with pytest.raises(OSError):
        poll().poll_once()
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM inbound_events').fetchone()[0] == 1
    monkeypatch.setattr(imap_poller, '_save_state', real_save)
    assert poll().poll_once() == 1
    assert _load_state(poll()._state_path)['last_uid'] == 1

    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM inbound_events').fetchone()[0] == 1
    # A new UID with conflicting Message-ID must reach durable dedup, not seen_ids.
    messages.append(FakeMessage('2', 'subject', now, '<one@test>', 'different'))
    from email_agent.procurement_ingress import IngressConflict
    with pytest.raises(IngressConflict):
        poll().poll_once()
    assert _load_state(poll()._state_path)['last_uid'] == 1


def test_old_first_mail_order_and_v2_upgrade(config, tmp_path):
    from email_agent.procurement_ingress import DurableInbox
    from email_agent.procurement_postgres import connect, initialize
    inbox = DurableInbox(config, IMAP)
    with connect(config) as db:
        db.execute('DROP TABLE inbound_resolutions, inbound_events, inbound_mail')
        db.execute('UPDATE procurement_schema_version SET version=2')
        db.execute("INSERT INTO original_mail VALUES ('legacy', 'legacy body')")
    assert initialize(config) == 4
    now = datetime.now()
    messages = [FakeMessage('2', 'second', datetime(2020, 1, 1), '', 'two'),
                FakeMessage('1', 'first', datetime(2020, 1, 2), '', 'one')]
    poller = ImapPoller(inbox, IMAP, tmp_path, startup_time=now,
                        client_factory=lambda: FakeClient(messages))
    assert poller.poll_once() == 2
    with connect(config) as db:
        assert db.execute("SELECT body FROM original_mail WHERE mail_key='legacy'").fetchone()[0] == 'legacy body'
        import json
        rows = db.execute('SELECT m.payload FROM inbound_events e JOIN inbound_mail m USING(source_key) ORDER BY e.id').fetchall()
        assert [json.loads(r[0])['metadata']['uid'] for r in rows] == ['1', '2']


def test_cursor_belongs_to_database_destination(config, tmp_path):
    from email_agent.procurement_ingress import DurableInbox
    from email_agent.procurement_postgres import connect
    from psycopg import sql
    other = replace(config, schema=config.schema + '_new')
    now = datetime.now()
    message = FakeMessage('1', 'subject', now, '<one@test>', 'body')
    def poll(cfg):
        return ImapPoller(DurableInbox(cfg, IMAP), IMAP, tmp_path,
                          client_factory=lambda: FakeClient([message]))
    try:
        assert poll(config).poll_once() == 1
        assert poll(other).poll_once() == 1
        with connect(other) as db:
            assert db.execute('SELECT count(*) FROM inbound_events').fetchone()[0] == 1
    finally:
        with connect(other) as db:
            db.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(other.schema)))


def test_no_mid_identity_and_epoch_reset(config, tmp_path):
    from email_agent.procurement_ingress import DurableInbox, IngressConflict
    from email_agent.procurement_postgres import connect
    inbox = DurableInbox(config, IMAP)
    now = datetime.now()
    messages = [FakeMessage('1', 'same', now, '', 'same'), FakeMessage('2', 'same', now, '', 'same')]
    client = FakeClient(messages)
    def poll():
        return ImapPoller(inbox, IMAP, tmp_path, client_factory=lambda: client)
    assert poll().poll_once() == 2
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM inbound_events').fetchone()[0] == 2
    changed = event('', 'changed')
    with pytest.raises(IngressConflict):
        inbox.put(changed)
    client.epoch = 2
    client.messages = [FakeMessage('1', 'new epoch', now, '', 'new')]
    assert poll().poll_once() == 1
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM inbound_events').fetchone()[0] == 3
