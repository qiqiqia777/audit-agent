"""R9 isolated static workflow. No mailbox, account provider or provisioner."""

import json

import pytest

from email_agent.durable.bridge import Interrupted, digest, invoke
from email_agent.events import Event, EventType


def receive_access(mail, directory):
    binding = digest(["it.read", mail.to_dict()])
    task = {"path": str(directory / "access.sqlite"), "binding": binding}
    parked = invoke("wait.mts", task)
    assert parked["active"] is False
    return {**task, "id": parked["id"]}


ROUTES = {"it-demo@example.invalid": receive_access}


def test_access_confirmation_after_restart(tmp_path):
    mail = Event(
        EventType.EMAIL_INBOUND, "申请只读访问虚构项目 Atlas",
        {"to": "it-demo@example.invalid", "from": "staff@example.invalid"},
        event_id="demo-it-01",
    )
    receive = ROUTES[mail.metadata["to"]]
    task = receive(mail, tmp_path)
    audit = tmp_path / "audit.jsonl"
    audit.write_text(json.dumps({"received": mail.to_dict(), "waiting": task}) + "\n")
    # Each invocation starts a fresh Node process. Replayed mail finds the same task.
    assert receive(Event.from_dict(mail.to_dict()), tmp_path) == task
    with pytest.raises(Interrupted):
        invoke("wait.mts", {**task, "binding": "unrelated", "event": "confirmed"})
    saved = json.loads(audit.read_text())
    assert saved["received"] == mail.to_dict()
    decision = {"actor": "demo-it-owner", "task": task["id"], "event": "confirmed"}
    with audit.open("a") as stream:
        stream.write(json.dumps(decision) + "\n")
    waiting, confirmation = map(json.loads, audit.read_text().splitlines())
    wake = {**waiting["waiting"], "event": confirmation["event"]}
    receipt = invoke("wait.mts", wake)
    assert receipt["id"] == confirmation["task"]
    assert receipt["outcome"] == {"status": "completed", "result": "confirmed"}
    replay = invoke("wait.mts", wake)
    assert replay["delivery"] in ("duplicate", "closed")
    assert replay["outcome"] == receipt["outcome"]
    with audit.open("a") as stream:
        stream.write(json.dumps(receipt) + "\n")
    assert list(map(json.loads, audit.read_text().splitlines())) == [saved, decision, receipt]
