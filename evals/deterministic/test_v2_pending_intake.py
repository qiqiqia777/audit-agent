"""Check routing before model intake using in-memory rows, without network access."""

import json
import sqlite3
from contextlib import closing

import pytest

from email_agent.purchase.receive import intake_pending


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE inbound_mail (source_key, payload);
            CREATE TABLE inbound_events (application_id, source_key, state);
            CREATE TABLE conversation_index (application_id, source_type, source_key);
            CREATE TABLE followups (id, application_id);
            CREATE TABLE followup_attempts (followup_id, message_id, state);
            INSERT INTO conversation_index VALUES (10, 'mail', 'box:mid:<first@test>');
            INSERT INTO conversation_index VALUES (12, 'mail', 'box:mid:<different@test>');
            INSERT INTO followups VALUES (5, 10);
            INSERT INTO followup_attempts VALUES (5, '<followup@test>', 'sent');
        """)
        yield db


@pytest.mark.parametrize(
    "headers,hold",
    [
        ({"subject": "回复：申请 ＃10"}, True),
        ({"in_reply_to": "<first@test>"}, True),
        ({"references": "<unknown@test> <first@test>"}, True),
        ({"in_reply_to": "<followup@test>"}, True),
        ({"subject": "申请 #12", "in_reply_to": "<different@test>"}, False),
        ({"from": "other@example.invalid", "subject": "申请 #10"}, False),
        ({"subject": "新申请", "email_thread": "申请 #10 暂停审批"}, False),
        ({"in_reply_to": None, "references": ["<first@test>"]}, False),
    ],
)
def test_awaiting_binding(db, headers, hold):
    application = {"id": 10, "sender": "author@example.invalid", "decision": None}
    meta = {"from": "Test <Author@EXAMPLE.invalid>"} | headers
    payload = json.dumps({"metadata": meta})
    db.execute("INSERT INTO inbound_mail VALUES ('box:mid:<edit@test>', ?)", (payload,))
    db.execute("INSERT INTO inbound_events VALUES (NULL, 'box:mid:<edit@test>', 'pending')")
    assert intake_pending(db, application) is hold
    db.execute("UPDATE inbound_events SET application_id=10, state='processing'")
    assert intake_pending(db, application)
    db.execute("UPDATE inbound_events SET state='manual'")
    assert intake_pending(db, application)
    db.execute("UPDATE inbound_events SET state='succeeded'")
    assert not intake_pending(db, application)
