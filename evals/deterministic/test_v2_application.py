from contextlib import nullcontext
from email.message import EmailMessage
from queue import Queue
from unittest.mock import Mock, call

import pytest

from email_agent.sources.imap_poller import ImapPoller
from evals.deterministic.test_imap_poller import IMAP
from evals.probes.v2_application import BODY, capture

TAG = "v2-app-" + "a" * 32


def mailbox(*, ids=b"7", sender=IMAP.user, body=BODY, uid=b"7", subject=TAG):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["X-V2-Application"] = TAG
    msg["From"] = sender
    msg["To"] = IMAP.user
    msg["Message-ID"] = "<fiction@test>"
    msg.set_content(body)
    box = Mock()
    box.select.return_value = ("OK", [])
    box.response.return_value = ("UIDVALIDITY", [b"52"])
    box.uid.side_effect = [
        ("OK", [ids]),
        ("OK", [(b"1 (UID " + uid + b" BODY[] {99}", msg.as_bytes()), b")"]),
    ]
    return box


def test_scoped_restart(tmp_path):
    box = mailbox()
    snap = capture(box, IMAP.user, TAG)
    queue = Queue()
    queue.persist_before_cursor = True
    queue.cursor_scope = "fixture"

    def poll():
        return ImapPoller(
            queue, IMAP, tmp_path, client_factory=lambda: nullcontext(snap)
        ).poll_once()

    assert poll() == 1
    assert poll() == 0
    event = queue.get_nowait()
    assert queue.empty()
    assert BODY in event.metadata["email_thread"]
    assert event.metadata["uidvalidity"] == "52"
    box.select.assert_called_once_with("INBOX", readonly=True)
    quoted = f'"{TAG}"'
    assert box.uid.call_args_list == [
        call("SEARCH", None, "HEADER", "Subject", quoted, "HEADER", "X-V2-Application", quoted),
        call("FETCH", b"7", "(UID BODY.PEEK[])"),
    ]
    with pytest.raises(ValueError):
        snap.fetch("ALL", mark_seen=True)


@pytest.mark.parametrize("ids", [b"", b"7 8", b"1:*", b"0"])
def test_no_fetch(ids):
    box = mailbox(ids=ids)
    with pytest.raises(ValueError):
        capture(box, IMAP.user, TAG)
    assert box.uid.call_count == 1


@pytest.mark.parametrize(
    "changes",
    [dict(sender="other@test"), dict(body="other"), dict(uid=b"8"), dict(subject=TAG + "extra")],
)
def test_mismatch(changes):
    with pytest.raises(ValueError):
        capture(mailbox(**changes), IMAP.user, TAG)


def test_invalid_tag():
    box = mailbox()
    with pytest.raises(ValueError):
        capture(box, IMAP.user, TAG + '" ALL')
    assert not box.mock_calls
