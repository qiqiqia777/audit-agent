import json

import pytest

from evals.probes.v2_trial import Trial


@pytest.fixture
def sample(tmp_path):
    trial = Trial(tmp_path / "case.jsonl", "v2")
    row = dict(id=1, version=2, inbound_key="mid:" + trial.marker,
               model_review={"state": "completed"}, decision=None, notification_attempts=[],
               review={"estimated_total_cny": "7200.00"}, sender="fictional@example.invalid")
    trial.review(row)
    row.update(decision="approved", decided_by="design", outbound_message_id="<out@test>")
    return trial, row


@pytest.mark.parametrize("fault", ["timeout", "interrupt", "mismatch"])
def test_once(sample, fault):
    trial, row = sample
    calls = []

    def transport(message, body):
        calls.append(body)
        if fault == "interrupt":
            raise SystemExit
        if fault == "timeout":
            raise TimeoutError
        return {"message_id": "different"}

    with pytest.raises(SystemExit if fault == "interrupt" else TimeoutError):
        trial.deliver(row, "notice", transport)
    with pytest.raises(FileExistsError):
        Trial(trial.path, "v2")
    with pytest.raises(FileExistsError):
        trial.deliver(row, "notice", transport)
    assert calls == ["notice"]
    stage = json.loads(trial.path.read_text().splitlines()[-1])["stage"]
    assert stage == ("attempt" if fault == "interrupt" else "unknown")


@pytest.mark.parametrize("change", [dict(version=3), dict(decision=None), dict(sender="other"),
                                    dict(inbound_key="mid:wrong"), dict(decided_by="sales")])
def test_binding(sample, change):
    trial, row = sample
    with pytest.raises(ValueError, match="unbound decision"):
        trial.deliver(row | change, "notice", lambda *_: pytest.fail("unexpected send"))


@pytest.mark.parametrize("fault", ["missing", "duplicate", "wrong_body", "wrong_thread"])
def test_receipt(sample, fault):
    trial, row = sample
    mid = row["outbound_message_id"]
    trial.deliver(row, "notice", lambda *_: {"message_id": mid})
    row["notification_attempts"] = [dict(state="sent", message_id=mid, body="notice")]
    reply = (trial.marker, mid, "notice")
    inbox = dict(missing=[], duplicate=[reply, reply], wrong_body=[(trial.marker, mid, "other")],
                 wrong_thread=[("other", mid, "notice")])[fault]
    with pytest.raises(ValueError):
        trial.verify(row, inbox)
    assert "verified" not in trial.path.read_text()


def test_process_killed_in_transport(sample):
    import subprocess
    import sys

    from evals.probes.v2_trial import inspect_trial

    trial, row = sample
    code = """
import json, sys, time
from pathlib import Path
from evals.probes.v2_trial import Trial

trial = object.__new__(Trial)
trial.__dict__.update(json.loads(sys.argv[1]))
trial.path = Path(trial.path)

def transport(*args):
    print("entered", flush=True)
    time.sleep(30)

trial.deliver(json.loads(sys.argv[2]), "notice", transport)
"""
    with subprocess.Popen(
        [sys.executable, "-c", code, json.dumps(vars(trial), default=str), json.dumps(row)],
        stdout=subprocess.PIPE, text=True,
    ) as child:
        try:
            assert child.stdout.readline().strip() == "entered"
        finally:
            child.kill()
            child.wait(timeout=10)
    before = trial.path.read_bytes()
    assert inspect_trial(trial.path, "v2") == "unknown"
    with pytest.raises(FileExistsError):
        Trial(trial.path, "v2")
    with pytest.raises(FileExistsError):
        trial.deliver(row, "notice", lambda *_: pytest.fail("resend"))
    assert trial.path.read_bytes() == before


def test_read_only_recovery(sample):
    from evals.probes.v2_trial import inspect_trial

    trial, row = sample
    path = trial.path
    assert inspect_trial(path, "v2") == "incomplete"
    assert inspect_trial(path, "v1") == "invalid"
    trial.deliver(row, "notice", lambda *_: {"message_id": row["outbound_message_id"]})
    assert inspect_trial(path, "v2") == "awaiting_receipt"
    path.write_bytes(path.read_bytes() + b'{"stage":')
    assert inspect_trial(path, "v2") == "invalid"


@pytest.mark.parametrize("fault", ["none", "collision", "wrong_to", "wrong_body", "delayed", "missing", "multiple"])
def test_self_trial(sample, tmp_path, monkeypatch, fault):
    from email.message import EmailMessage
    from evals.probes import v2_self_mail as probe

    trial, row = sample
    user = "self@example.invalid"
    cfg = dict(IMAP_USER=user, IMAP_PASSWORD="fake", IMAP_HOST="example.invalid",
               SMTP_HOST="example.invalid", IMAP_PORT="993", SMTP_PORT="465", SEND_WHITELIST=user)
    monkeypatch.setattr(probe, "dotenv_values", lambda *a, **kw: cfg)
    monkeypatch.setattr(probe.time, "sleep", lambda _: None)
    messages = []

    def transport(record, body):
        assert record["sender"] == user and trial.tag in record["mail_kind"]
        msg = EmailMessage()
        msg["Subject"] = record["mail_kind"]
        msg["In-Reply-To"] = trial.marker
        msg["X-Audit-Message-ID"] = record["outbound_message_id"]
        msg["To"] = user if fault != "wrong_to" else "other@example.invalid"
        msg["From"] = user
        msg.set_content(body if fault != "wrong_body" else "changed")
        messages.append(msg.as_bytes())
        return {"message_id": record["outbound_message_id"]}

    sessions = []
    fetched = []

    class Box:
        def __init__(self):
            sessions.append(self)
            assert len(sessions) <= 2


        def login(self, *args):
            pass

        def select(self, folder, readonly):
            assert readonly and folder == "INBOX"
            return "OK", []

        def uid(self, action, *args):
            if action == "SEARCH":
                assert trial.tag in args[-1]
                if fault in ("delayed", "missing", "multiple"):
                    if len(sessions) == 1 or fault == "missing":
                        return "OK", [b""]
                    return "OK", [b"1 2" if fault == "multiple" else b"1"]
                return "OK", [b"1" if messages or fault == "collision" else b""]
            assert action == "FETCH" and args == (b"1", "(BODY.PEEK[])")
            fetched.append(self)
            return "OK", [(None, messages[0])]

    from contextlib import nullcontext
    monkeypatch.setattr(probe.imaplib, "IMAP4_SSL", lambda *a, **kw: nullcontext(Box()))
    monkeypatch.setattr(probe, "smtp_delivery", lambda cfg: transport)

    def run():
        return probe.live(tmp_path, None, trial=trial, approve=lambda send: send(row, "notice"))

    if fault in ("missing", "multiple"):
        with pytest.raises(TimeoutError if fault == "missing" else ValueError):
            run()
        assert len(sessions) == 2 and not fetched
        from evals.probes.v2_trial import inspect_trial
        assert inspect_trial(trial.path, "v2") == "awaiting_receipt"
    elif fault in ("none", "delayed"):
        inbox = run()
        assert inbox == [(trial.marker, row["outbound_message_id"], "notice")]
        assert len(sessions) == (2 if fault == "delayed" else 1)
        assert fetched == [sessions[-1]]
        row["notification_attempts"] = [
            dict(state="sent", message_id=row["outbound_message_id"], body="notice")
        ]
        trial.verify(row, inbox)
    else:
        with pytest.raises(RuntimeError, match="collision|receipt mismatch"):
            run()
    assert len(messages) == (0 if fault == "collision" else 1)
    assert row["sender"] == "fictional@example.invalid"


@pytest.mark.parametrize("ids", [b"", b"1 2"])
def test_recovery_never_fetches_ambiguous_mail(sample, ids):
    from evals.probes.v2_receipt import verify

    trial, row = sample
    trial.deliver(row, "notice", lambda r, b: {"message_id": r["outbound_message_id"]})
    before = trial.path.read_bytes()

    class Box:
        def select(self, folder, readonly):
            assert readonly
            return "OK", []

        def uid(self, action, *args):
            assert action == "SEARCH" and args == (None, "HEADER", "Subject", f'"{trial.tag}"')
            return "OK", [ids]

    with pytest.raises(ValueError):
        verify(Box(), "self@example.invalid", trial.path, "v2")
    assert trial.path.read_bytes() == before

def test_verified_echo_replay(sample):
    from email.message import EmailMessage
    from evals.probes.v2_echo import replay

    trial, row = sample
    user = "self@example.invalid"
    trial.deliver(row, "notice", lambda r, b: {"message_id": r["outbound_message_id"]})
    row["notification_attempts"] = [dict(state="sent", message_id=row["outbound_message_id"], body="notice")]
    trial.verify(row, [(trial.marker, row["outbound_message_id"], "notice")])
    before = trial.path.read_bytes()
    msg = EmailMessage()
    msg["Subject"] = trial.tag
    msg["From"] = msg["To"] = user
    msg["Message-ID"] = "<rewritten@example.invalid>"
    msg["X-Audit-Message-ID"] = row["outbound_message_id"]
    msg["In-Reply-To"] = trial.marker
    msg.set_content("notice")

    class Box:
        def select(self, folder, readonly):
            assert readonly and folder == "INBOX"
            return "OK", []

        def uid(self, action, *args):
            if action == "SEARCH":
                assert args == (None, "HEADER", "Subject", f'"{trial.tag}"')
                return "OK", [b"1"]
            assert action == "FETCH" and args == (b"1", "(BODY.PEEK[])")
            return "OK", [(None, msg.as_bytes())]

    replay(Box(), user, trial.path)
    msg.set_content("changed")
    with pytest.raises(ValueError, match="mismatch"):
        replay(Box(), user, trial.path)
    assert trial.path.read_bytes() == before
