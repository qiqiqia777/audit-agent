"""Isolated cutover rehearsal; existing public APIs, no runtime switch."""
import hashlib
import sqlite3
from contextlib import closing

import pytest

from evals.integration.test_procurement_postgres import config as config
from evals.integration.test_procurement_import import fixture_source


def test_cutover_failure_restore_and_postwrite_recovery(config, tmp_path):
    from email_agent.procurement import ProcurementStore
    from email_agent.procurement_import import import_sqlite, ImportRejected
    from email_agent.procurement_postgres import connect, SchemaVersionError
    from email_agent.events import Event, EventType

    source, event = fixture_source(tmp_path)
    cursor = tmp_path / 'imap_state.json'
    cursor.write_text('{"last_uid":123}')
    cursor_before = cursor.read_bytes()
    backup = tmp_path / 'backup.sqlite'
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as src:
        with closing(sqlite3.connect(backup)) as dst:
            src.backup(dst)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    backup_before = hashlib.sha256(backup.read_bytes()).hexdigest()
    imported = import_sqlite(backup, config)
    assert imported['tables']['applications'] == 1
    # Inject failed readiness before enabling writers. Restore into a new file;
    # retained source/backup are never overwritten.
    with connect(config) as db:
        db.execute('UPDATE procurement_schema_version SET version=99')
    with pytest.raises(SchemaVersionError):
        ProcurementStore(tmp_path / 'runtime.sqlite', model_review=True, postgres=config)
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM applications').fetchone()[0] == 1
        db.execute('UPDATE procurement_schema_version SET version=1')
    restored = tmp_path / 'restored.sqlite'
    with closing(sqlite3.connect(backup.as_uri() + '?mode=ro', uri=True)) as src:
        with closing(sqlite3.connect(restored)) as dst:
            src.backup(dst)
    old = ProcurementStore(restored, model_review=True)
    assert old.intake(event, {'staff@example.invalid': 'test'}) == 42
    assert old.detail(42, 'test')['id'] == 42
    # Successful isolated switch: same runtime directory and retained cursor.
    pg = ProcurementStore(tmp_path / 'runtime.sqlite', model_review=True, postgres=config)
    assert pg.intake(event, {'staff@example.invalid': 'test'}) == 42
    new_event = Event(EventType.EMAIL_INBOUND, '设备采购申请', {
        'subject': '设备采购申请', 'message_id': '<post-cutover@example.invalid>',
        'from': 'staff@example.invalid', 'email_thread': '采购对象：显示器\n报价：900元',
    })
    new_id = pg.intake(new_event, {'staff@example.invalid': 'test'})
    assert new_id > 42
    # After a committed new write, stale SQLite is demonstrably incomplete.
    with old.connect() as db:
        assert db.execute('SELECT count(*) FROM applications').fetchone()[0] == 1
    with connect(config) as db:
        assert db.execute('SELECT count(*) FROM applications').fetchone()[0] == 2
    with pytest.raises(ImportRejected):
        import_sqlite(backup, config)
    # Recovery is forward on PG; don't pretend a reverse migration exists.
    recovered = ProcurementStore(pg.path, model_review=True, postgres=config)
    assert recovered.detail(new_id, 'test')['id'] == new_id
    assert recovered.intake(new_event, {'staff@example.invalid': 'test'}) == new_id
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    assert hashlib.sha256(backup.read_bytes()).hexdigest() == backup_before


    assert cursor.read_bytes() == cursor_before
