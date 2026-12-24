from email.message import EmailMessage
from email.utils import formatdate

import pytest

from evals.probes.v2_inbound import run

USER = "employee@example.invalid"


class Box:
    raw = None
    fetches = 0
    sent = 0
    fault = ""

    def select(self, folder, readonly):
        assert folder == "INBOX" and readonly
        return ("OK", [])

    def response(self, key):
        assert key == "UIDVALIDITY"
        return key, [b"2"]

    def uid(self, action, *args):
        if action == "SEARCH":
            assert args[:3] == (None, "HEADER", "Subject")
            if not self.raw:
                return "OK", [b""]
            assert args[3].strip('"') in self.subject
            return "OK", [b"8 9" if self.fault == "duplicate" else b"8"]
        assert action == "FETCH" and args == (b"8", "(UID BODY.PEEK[])")
        self.fetches += 1
        return "OK", [(b"1 (UID 8 BODY[] {500}", self.raw), b")"]

    def send(self, from_addr, to, subject, body, message_id):
        assert from_addr == to == USER
        self.sent += 1
        self.subject = subject
        msg = EmailMessage()
        msg["From"] = "other@example.invalid" if self.fault == "sender" else USER
        msg["To"] = USER
        msg["Subject"] = subject
        msg["Date"] = formatdate()
        msg["Message-ID"] = "<rewritten@test>"
        msg["X-Audit-Message-ID"] = message_id
        msg.set_content(body + ("!" if self.fault == "body" else ""))
        self.raw = msg.as_bytes()
        if self.fault == "unknown":
            raise OSError


def test_unknown_reconcile_only(tmp_path):
    box = Box()
    path = tmp_path / "trial"
    box.fault = "unknown"
    with pytest.raises(OSError):
        run(box, USER, box.send, path)
    run(box, USER, path=path)
    with pytest.raises(FileExistsError):
        run(Box(), USER, box.send, path)
    assert box.sent == box.fetches == 1


@pytest.mark.parametrize("fault", ["duplicate", "sender", "body"])
def test_reject(tmp_path, fault):
    box = Box()
    box.fault = fault
    with pytest.raises(ValueError):
        run(box, USER, box.send, tmp_path / "trial")
    assert box.fetches == int(fault != "duplicate")
