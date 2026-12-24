"""Replay only the verified V2 notification against a synthetic local alias fixture."""

from contextlib import closing
import os
import imaplib
from pathlib import Path
from queue import Queue
import ssl
from tempfile import TemporaryDirectory

from dotenv import dotenv_values
from imap_tools import MailMessage

from email_agent.events import Event, EventType
from email_agent.procurement import ProcurementStore
from email_agent.sources.imap_poller import ImapPoller, _message_id
from evals.probes.v2_receipt import read_matching
from evals.probes.v2_trial import inspect_trial


def replay(box, user, path):
    if inspect_trial(path, "v2") != "verified":
        raise ValueError("requires verified V2 receipt")
    tag, raw = read_matching(box, user, path)
    message = MailMessage.from_bytes(raw)
    mid = _message_id(message)
    if not mid:
        raise ValueError("missing Message-ID")
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        queue = Queue()
        poller = ImapPoller(queue, None, folder)
        poller._emit_email(message, mid)
        event = queue.get_nowait()
        marker = f"<v2-{tag}@example.invalid>"
        outbound = event.metadata["audit_message_id"]
        if (event.metadata["in_reply_to"] != marker or not outbound
                or event.metadata["from"].lower() != user):
            raise ValueError("parser mismatch")
        store = ProcurementStore(folder / "fixture.sqlite", v2_intake=True)
        staff = {user: "design"}
        source = Event(EventType.EMAIL_INBOUND, "账号需求", {
            "from": user, "message_id": marker, "subject": "账号需求",
            "email_thread": "设计组下个月想加三个账号",
        })
        ident = store.intake(source, staff)
        with closing(store.connect()) as db, db:
            db.execute("""INSERT INTO notification_attempts
                (application_id,actor,recipient,body,state,message_id)
                VALUES(?, 'design', ?, 'fixture', 'sent', ?)""", (ident, user, outbound))
        before = store.detail(ident, "design")
        for _ in range(2):
            if store.intake(event, staff) is not None or store.detail(ident, "design") != before:
                raise RuntimeError("unexpected change")
            with closing(store.connect()) as db:
                aliases = db.execute("SELECT * FROM outbound_aliases").fetchall()
                if [tuple(row) for row in aliases] != [(mid, ident)]:
                    raise RuntimeError("alias mismatch")
                if db.execute("SELECT count(*) FROM applications").fetchone()[0] != 1:
                    raise RuntimeError("duplicate application")


def main():
    path = Path("data/procurement-acceptance/live-linked-04-device/v2.jsonl")
    data = dotenv_values(os.environ["PROCUREMENT_TRIAL_MAIL_ENV"], interpolate=False)
    user = data["IMAP_USER"].strip().lower()
    with imaplib.IMAP4_SSL(data["IMAP_HOST"], int(data["IMAP_PORT"]),
                          ssl_context=ssl.create_default_context(), timeout=15) as box:
        box.login(user, data["IMAP_PASSWORD"])
        replay(box, user, path)
    print("verified notification replayed twice, one alias, unchanged application")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(type(exc).__name__) from None
