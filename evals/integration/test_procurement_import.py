"""Offline import acceptance, executed only on Ubuntu with isolated PostgreSQL."""
import hashlib

import pytest

from evals.legacy_review import claim_fixture
from evals.integration.test_procurement_postgres import config as config


def fixture_source(tmp_path):
    from email_agent.procurement import ProcurementStore
    from email_agent.events import Event, EventType

    source = tmp_path / "legacy.sqlite"
    store = ProcurementStore(source, model_review=True)
    event = Event(EventType.EMAIL_INBOUND, "设备采购申请", {
        "subject": "设备采购申请", "message_id": "<import@example.invalid>",
        "from": "staff@example.invalid", "email_thread": "采购对象：显示器\n报价：1200.55元",
    })
    ident = store.intake(event, {"staff@example.invalid": "test"})
    with store.connect() as db:
        db.execute("UPDATE applications SET id=42 WHERE id=?", (ident,))
        db.execute("UPDATE review_jobs SET application_id=42")
        db.execute("UPDATE conversation_index SET application_id=42")
        db.execute("INSERT INTO incoming_changes(mail_key,body) VALUES ('mid:unassigned','原文')")
    return source, event


def test_import_preserves_source_and_rejects_repeat(config, tmp_path):
    from email_agent.procurement_import import import_sqlite, ImportRejected
    from email_agent.procurement import ProcurementStore
    from email_agent.procurement_postgres import connect

    source, event = fixture_source(tmp_path)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    report = import_sqlite(source, config)
    assert report["tables"]["applications"] == 1
    assert report["tables"]["review_jobs"] == 1
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    store = ProcurementStore(tmp_path / "runtime.sqlite", model_review=True, postgres=config)
    assert store.intake(event, {"staff@example.invalid": "test"}) == 42
    assert claim_fixture(store)["job"]["application_id"] == 42
    with connect(config) as db:
        assert db.execute("SELECT materials FROM applications WHERE id=42").fetchone()[0].find("1200.55") > 0
        assert db.execute("SELECT count(*) FROM review_jobs").fetchone()[0] == 1
        assert db.execute("INSERT INTO applications(inbound_key,sender,department,materials,review) "
                          "VALUES ('new','x','test','{}','{}') RETURNING id").fetchone()[0] > 42
    with pytest.raises(ImportRejected):
        import_sqlite(source, config)


def test_invalid_relationship_rolls_back_and_can_retry(config, tmp_path):
    from email_agent.procurement_import import import_sqlite, ImportRejected
    from email_agent.procurement import ProcurementStore
    from email_agent.procurement_postgres import connect

    source, _ = fixture_source(tmp_path)
    with ProcurementStore(source).connect() as db:
        db.execute("INSERT INTO outbound_aliases VALUES ('bad',99999)")
    before = source.read_bytes()
    with pytest.raises(ImportRejected):
        import_sqlite(source, config)
    assert source.read_bytes() == before
    with connect(config) as db:
        assert db.execute("SELECT count(*) FROM applications").fetchone()[0] == 0
    with ProcurementStore(source).connect() as db:
        db.execute("DELETE FROM outbound_aliases WHERE message_id='bad'")
    assert import_sqlite(source, config)["tables"]["applications"] == 1


def test_legacy_backfill_all_tables_and_retained_cursor(config, tmp_path):
    from email_agent.procurement_import import import_sqlite
    from email_agent.procurement import ProcurementStore
    from email_agent.procurement_postgres import connect

    source, _ = fixture_source(tmp_path)
    cursor = tmp_path / "imap_state.json"
    cursor.write_text('{"last_uid":123,"seen_ids":["<import@example.invalid>"]}')
    with ProcurementStore(source).connect() as db:
        db.execute("UPDATE applications SET decision='approved',notification_status='unknown'")
        db.execute("INSERT INTO revisions VALUES (42,1,'{\"amount\":\"1200.55\"}','旧纯文本审查')")
        db.execute("INSERT INTO outbound_aliases VALUES ('<alias@example.invalid>',42)")
        db.execute("INSERT INTO followups(id,application_id,version,kind,body,state,sent_at,due_at) "
                   "VALUES (19,42,1,'request','补件原文','sent',1000,1600)")
        db.execute("UPDATE incoming_changes SET applied_to=42")
        db.execute("ALTER TABLE applications DROP COLUMN category")
        db.execute("ALTER TABLE followups DROP COLUMN closed_at")
    before = source.read_bytes(), cursor.read_bytes()
    report = import_sqlite(source, config)
    assert all(report["tables"][table] == 1 for table in report["tables"])
    assert (source.read_bytes(), cursor.read_bytes()) == before
    with connect(config) as db:
        assert db.execute("SELECT review FROM revisions").fetchone()[0] == '旧纯文本审查'
        assert db.execute("SELECT state FROM notification_attempts").fetchone()[0] == 'unknown'
        assert db.execute("SELECT state,wait_seconds FROM followup_attempts").fetchone() == ('sent', 600.0)
        assert db.execute("SELECT category FROM applications").fetchone()[0] == 'equipment'
        assert db.execute("SELECT closed_at FROM followups").fetchone()[0] is None
    # Opening the migrated store repeatedly must not invent another attempt.
    for _ in range(2):
        ProcurementStore(tmp_path / 'runtime.sqlite', postgres=config)
    with connect(config) as db:
        assert db.execute("SELECT count(*) FROM notification_attempts").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM followup_attempts").fetchone()[0] == 1


@pytest.mark.parametrize('inflight', [False, True])
def test_imported_followup_resumes_once_and_uncertain_requires_verification(config, tmp_path, inflight):
    from email_agent.procurement_import import import_sqlite
    from email_agent.procurement import ProcurementStore

    source, _ = fixture_source(tmp_path)
    legacy = ProcurementStore(source)
    with legacy.connect() as db:
        db.execute("INSERT INTO followups(id,application_id,version,kind,body) "
                   "VALUES (19,42,1,'request','补件原文')")
    if inflight:
        old = legacy.claim_followup(42, 'test', 19)
    import_sqlite(source, config)
    store = ProcurementStore(tmp_path / 'runtime.sqlite', postgres=config)
    if inflight:
        with pytest.raises(ValueError):
            store.claim_followup(42, 'test', 19)
        store.verify_followup(42, 'test', 19, old['attempt_id'], 'manager', 'no',
                              'fictional server receipt confirms no delivery', 2000)
        claimed = store.claim_followup(42, 'test', 19, expected_attempt=old['attempt_id'])
    else:
        claimed = store.claim_followup(42, 'test', 19)
    store = ProcurementStore(store.path, postgres=config)
    with pytest.raises(ValueError):
        store.claim_followup(42, 'test', 19)
    store.finish_followup(19, 'sent', 2000, 60, attempt_id=claimed['attempt_id'])
    store.finish_followup(19, 'failed', 2001, 60, attempt_id=claimed['attempt_id'])
    rows = store.followups(42, 'test', 2001)
    row = next(r for r in rows if r['id'] == 19)
    assert row['state'] == 'sent'
    assert len(row['attempts']) == (2 if inflight else 1)


@pytest.mark.parametrize('inflight', [False, True])
def test_imported_notification_claim_and_recovery_once(config, tmp_path, inflight):
    from email_agent.procurement_import import import_sqlite
    from email_agent.procurement import ProcurementStore

    source, _ = fixture_source(tmp_path)
    with ProcurementStore(source).connect() as db:
        db.execute("UPDATE applications SET decision='approved',notification_status='pending'")
    legacy = ProcurementStore(source)  # existing legacy pending-attempt backfill
    attempt = legacy.detail(42, 'test')['notification_attempts'][0]['id']
    if inflight:
        legacy.claim_notification(42, 'test', 'manager', attempt)
    import_sqlite(source, config)
    store = ProcurementStore(tmp_path / 'runtime.sqlite', postgres=config)
    if inflight:
        with pytest.raises(ValueError):
            store.claim_notification(42, 'test', 'manager', attempt)
        store.verify_notification(42, 'test', 'manager', attempt, 'yes', 'fictional receipt')
    else:
        store.claim_notification(42, 'test', 'manager', attempt)
        store.finish_notification(attempt, 'sent', {'message_id': '<fictional@example.invalid>'})
    store = ProcurementStore(store.path, postgres=config)
    with pytest.raises(ValueError):
        store.claim_notification(42, 'test', 'manager', attempt)
    result = store.detail(42, 'test')
    assert result['notification_status'] == 'sent'
    assert len(result['notification_attempts']) == 1


def test_mailbox_replay_after_import_preserves_cursor_and_business(config, tmp_path, monkeypatch):
    from datetime import datetime
    from pathlib import Path
    from email_agent.procurement_import import import_sqlite
    from email_agent.procurement import ProcurementStore
    from email_agent.procurement_mailbox import ProcurementInbox
    from email_agent.sources.imap_poller import ImapPoller
    from email_agent.procurement_postgres import connect

    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / 'deterministic'))
    from test_imap_poller import FakeClient, FakeMessage, IMAP

    source, _ = fixture_source(tmp_path)
    import_sqlite(source, config)
    message = FakeMessage('123', '设备采购申请', datetime.now(),
                          '<import@example.invalid>', '原文不得被重放覆盖')
    store = ProcurementStore(tmp_path / 'runtime.sqlite', postgres=config)
    inbox = ProcurementInbox(store, {message.from_: 'test'})

    def poll():
        return ImapPoller(inbox, IMAP, tmp_path,
                          client_factory=lambda: FakeClient([message])).poll_once()

    assert poll() == 1
    cursor = (tmp_path / 'imap_state.json').read_bytes()
    assert poll() == 0
    assert (tmp_path / 'imap_state.json').read_bytes() == cursor
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM applications').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM review_jobs').fetchone()[0] == 1
        assert db.execute('SELECT body FROM original_mail').fetchone()[0] != message.text
