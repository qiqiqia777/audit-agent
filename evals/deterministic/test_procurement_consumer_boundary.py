"""Offline guard tests; PostgreSQL ownership is validated in integration tests."""
from types import SimpleNamespace

import pytest

from email_agent.procurement_consumer import consumer, Consumer, ConsumerBusy


def test_consumer_rejects_non_postgres_before_connect():
    with pytest.raises(ValueError, match='requires PostgreSQL'):
        with consumer(SimpleNamespace(postgres=None), {}):
            pytest.fail('non-PostgreSQL consumer entered')


def test_consumer_refuses_closed_scope_and_overlapping_call():
    worker = Consumer(None, None, {})
    worker.active = False
    with pytest.raises(ValueError, match='scope has ended'):
        worker.work_once()
    worker.active = True
    worker._processing.acquire()
    try:
        with pytest.raises(ConsumerBusy):
            worker.work_once()
    finally:
        worker._processing.release()


@pytest.mark.parametrize('key,expected', [
    ('mid:<original@test>', '<original@test>'),
    ('a' * 64 + ':mid:<original@test>', '<original@test>'),
    ('a' * 64 + ':imap:1:2', None),
])
def test_scoped_inbound_smtp_thread_headers(monkeypatch, key, expected):
    from email_agent import procurement_web
    captured = {}
    def send(**kwargs):
        captured.update(kwargs)
        return {'message_id': '<fictional-out@test>'}
    monkeypatch.setattr(procurement_web, 'send_email', send)
    cfg = SimpleNamespace(smtp=SimpleNamespace(host='fictional', port=465,
                          user='sender@example.invalid', password='fictional'),
                          send_whitelist=['fictional@example.invalid'])
    procurement_web.smtp_delivery(cfg)({'inbound_key': key, 'sender': 'fictional@example.invalid',
                                       'id': 1}, 'fictional body')
    assert captured['in_reply_to'] == expected
    assert captured['references'] == expected
