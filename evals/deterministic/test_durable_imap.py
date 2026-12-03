"""Offline poller contract; the sink below is not PostgreSQL acceptance."""
from datetime import datetime

import pytest

from email_agent.sources import imap_poller
from evals.deterministic.test_imap_poller import FakeClient, FakeMessage, IMAP


class Sink:
    persist_before_cursor = True
    cursor_scope = 'fictional_destination'

    def __init__(self):
        self.events = []
        self.fail = False

    def put(self, event):
        if self.fail:
            raise OSError('fictional persistence failure')
        self.events.append(event)


def test_durable_order_failure_replay_and_epoch(tmp_path, monkeypatch):
    sink = Sink()
    messages = [FakeMessage('2', 'two', datetime(2020, 1, 1), '', 'same'),
                FakeMessage('1', 'one', datetime(2020, 1, 2), '', 'same')]
    client = FakeClient(messages)
    def poll():
        return imap_poller.ImapPoller(sink, IMAP, tmp_path, client_factory=lambda: client)
    sink.fail = True
    with pytest.raises(OSError):
        poll().poll_once()
    assert not poll()._state_path.exists()
    sink.fail = False
    save = imap_poller._save_state
    def fail_save(*args):
        raise OSError('fictional cursor failure')
    monkeypatch.setattr(imap_poller, '_save_state', fail_save)
    with pytest.raises(OSError):
        poll().poll_once()
    assert [e.metadata['uid'] for e in sink.events] == ['1', '2']
    monkeypatch.setattr(imap_poller, '_save_state', save)
    assert poll().poll_once() == 2  # Replay is the sink's dedup responsibility.
    assert poll().poll_once() == 0
    client.epoch = 2
    client.messages = [messages[1]]
    assert poll().poll_once() == 1
    assert sink.events[-1].metadata['uidvalidity'] == '2'
