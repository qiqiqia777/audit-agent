"""Public scheduler regression, synthetic queue only; no PostgreSQL claims."""
import json
from types import SimpleNamespace

import pytest

from email_agent.procurement_consumer import Consumer
from email_agent.events import Event, EventType


def thread_rows(length, all_references):
    rows = []
    for i in range(length):
        references = ' '.join(f'<thread-{j}@test>' for j in range(i)) if all_references else ''
        meta = {'from': 'staff@example.invalid', 'subject': '软件订阅申请' if i == 0 else '补充',
                'message_id': f'<thread-{i}@test>', 'references': references,
                'in_reply_to': f'<thread-{i-1}@test>' if i else ''}
        rows.append({'id': i + 1, 'application_id': None,
                     'source_key': f'scope:mid:<thread-{i}@test>',
                     'event_id': str(i), 'payload': json.dumps(Event(EventType.EMAIL_INBOUND, meta['subject'], meta).to_dict()),
                     'state': 'retry' if i == 0 else 'pending',
                     'attempts': 1 if i == 0 else 0, 'next_attempt_at': 1e20})
    meta = {'from': 'staff@example.invalid', 'subject': '软件订阅申请', 'message_id': '<independent@test>'}
    rows.append({'id': length + 1, 'application_id': None, 'source_key': 'scope:mid:<independent@test>',
                 'event_id': 'independent', 'payload': json.dumps(Event(EventType.EMAIL_INBOUND, meta['subject'], meta).to_dict()),
                 'state': 'pending', 'attempts': 0, 'next_attempt_at': None})
    for row in rows:
        row['intake_record'] = None
    return rows


class QueueDB:
    """Minimal SQL boundary double; real PostgreSQL coverage lives in integration."""
    def __init__(self, rows):
        self.rows = rows
        self.claimed = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, args=()):
        if query.startswith('SELECT e.*,m.payload'):
            return SimpleNamespace(fetchall=lambda: [dict(row) for row in self.rows])
        if query.startswith('SELECT payload'):
            return SimpleNamespace(fetchone=lambda: (next(r['payload'] for r in self.rows if r['source_key'] == args[0]),))
        if query.startswith("UPDATE inbound_events SET state='processing'"):
            self.claimed.append(args[-1])
            return SimpleNamespace(rowcount=1)
        if query.startswith("UPDATE inbound_events SET state='succeeded'"):
            return SimpleNamespace(rowcount=1)
        raise AssertionError('Unexpected SQL in synthetic scheduler boundary')


@pytest.mark.parametrize('length,all_references', [(28, True), (1100, False)])
def test_waiting_thread_does_not_stall_independent_request(monkeypatch, length, all_references):
    rows = thread_rows(length, all_references)
    loads = json.loads
    decoded = []
    def bounded_decode(payload, *args, **kwargs):
        decoded.append(None)
        # Deterministic work budget; fail old exponential traversal promptly,
        # instead of adding a wall-clock performance threshold to CI.
        assert len(decoded) <= 2 * len(rows) + 10, 'Repeatedly decoding the same ancestors'
        return loads(payload, *args, **kwargs)
    monkeypatch.setattr(json, 'loads', bounded_decode)
    applied = []
    store = SimpleNamespace(_intake=lambda db, event, staff, source_key: applied.append(source_key) or 7)
    db = QueueDB(rows)
    worker = Consumer(store, db, {'staff@example.invalid': 'design'})
    assert worker.work_once()
    assert applied == ['scope:mid:<independent@test>']
    assert db.claimed == [length + 1]
    assert worker.blocked == {'event_id': '0', 'reason': 'retry'}
    assert rows[0]['attempts'] == 1 and all(r['attempts'] == 0 for r in rows[1:])
