"""One fictional employee self-mail. Default mode can only reconcile a prior attempt."""
import argparse
from contextlib import closing, nullcontext
import imaplib
import json
import os
from pathlib import Path
import re
import ssl
from tempfile import TemporaryDirectory
import time
import uuid

from dotenv import dotenv_values
from imap_tools import MailMessage

from email_agent.procurement import ProcurementStore
from email_agent.sending.smtp import send_email
from email_agent.sending.whitelist import is_allowed
from email_agent.sources.imap_poller import ImapPoller, _message_id

BODY = "虚构测试，无需处理。设计组申请采购设计软件订阅，年费7200元。"
LEDGER = Path(__file__).resolve().parents[2] / "data/procurement-acceptance/inbound-01.json"


def search(box, tag):
    if not re.fullmatch("[0-9a-f]{32}", tag):
        raise ValueError("invalid tag")
    if box.select("INBOX", readonly=True)[0] != "OK":
        raise RuntimeError("select")
    status, rows = box.uid("SEARCH", None, "HEADER", "Subject", f'"{tag}"')
    if status != "OK" or len(rows) != 1:
        raise RuntimeError("search")
    return rows[0].split()


class SingleMessage:
    """The poller can only see a validated snapshot, even for ALL."""
    def __init__(self, box, tag, user, ids, *, expected_body=BODY):
        [uid] = ids
        if not uid.isdigit():
            raise ValueError("invalid UID")
        self.epoch = int(box.response("UIDVALIDITY")[1][0])
        status, rows = box.uid("FETCH", uid, "(UID BODY.PEEK[])")
        if status != "OK":
            raise RuntimeError("fetch")
        [item] = [r for r in rows if isinstance(r, tuple)]
        msg = MailMessage([item])
        if (msg.uid != uid.decode() or not _message_id(msg)
                or msg.subject not in (f"软件订阅申请 [{tag}]", f"软件订阅申请[{tag}]")
                or msg.from_.lower() != user or tuple(a.lower() for a in msg.to) != (user,)
                or msg.text.replace("\r\n", "\n").removesuffix("\n") != expected_body
                or msg.headers.get("x-audit-message-id") != (f"<v2-{tag}@example.invalid>",)
                or msg.headers.get("in-reply-to") or msg.headers.get("references")):
            raise ValueError("unexpected message")
        self.msg = msg

    def uidvalidity(self):
        return self.epoch

    def uids(self):
        return [self.msg.uid]

    def fetch(self, criteria, *, mark_seen):
        if mark_seen:
            raise PermissionError
        return [self.msg]


def replay(client, user, folder):
    store = ProcurementStore(folder / "test.sqlite", model_review=True, v2_intake=True)

    class Sink:
        persist_before_cursor = True
        cursor_scope = "fixture"

        def put(self, event):
            if event.metadata["from"].lower() != user or BODY not in event.metadata["email_thread"]:
                raise ValueError("parser")
            store.intake(event, {user: "design"})

    for key, expected in [("first", 1), ("first", 0), ("lost", 1)]:
        path = folder / key
        path.mkdir(exist_ok=True)
        poller = ImapPoller(Sink(), None, path, client_factory=lambda: nullcontext(client))
        if poller.poll_once() != expected:
            raise RuntimeError("cursor")
        with closing(store.connect()) as db:
            [(ident, sender, dept)] = db.execute("SELECT id,sender,department FROM applications")
            jobs = list(db.execute("SELECT application_id,version FROM review_jobs"))
            if (sender, dept) != (user, "design") or list(map(tuple, jobs)) != [(ident, 1)]:
                raise RuntimeError("duplicate or wrong destination")


def run(box, user, send=None, path=LEDGER):
    if send and path.exists():
        raise FileExistsError("already reserved")
    if send:
        tag = uuid.uuid4().hex
        if search(box, tag):
            raise RuntimeError("collision")
        with path.open("x", encoding="utf8") as log:
            print(json.dumps(dict(tag=tag, stage="reserved")), file=log, flush=True)
            os.fsync(log.fileno())
        send(from_addr=user, to=user, subject=f"软件订阅申请 [{tag}]",
             body=BODY, message_id=f"<v2-{tag}@example.invalid>")
        print("SMTP accepted", flush=True)
    else:
        [entry] = path.read_bytes().splitlines()
        tag = json.loads(entry)["tag"]
    for delay in (0, 3, 8, 15):
        time.sleep(delay)
        ids = search(box, tag)
        if ids:
            client = SingleMessage(box, tag, user, ids)
            with TemporaryDirectory() as folder:
                replay(client, user, Path(folder))
            with path.open("a", encoding="utf8") as log:
                print(json.dumps(dict(tag=tag, stage="verified")), file=log)
            print("one receipt, polls 1/0/1, one application and job")
            return
    raise RuntimeError("pending receipt")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--send-once", action="store_true")
    args = parser.parse_args()
    data = dotenv_values(os.environ["PROCUREMENT_TRIAL_MAIL_ENV"], interpolate=False)
    user = data["IMAP_USER"].strip().lower()
    allowed = [a.strip() for a in data["SEND_WHITELIST"].split(",") if a.strip()]
    if not is_allowed(user, allowed or [user]):
        raise PermissionError
    ctx = ssl.create_default_context()

    def send(**kwargs):
        import smtplib
        from functools import partial
        send_email(host=data["SMTP_HOST"], port=int(data["SMTP_PORT"]), user=user,
                   password=data["IMAP_PASSWORD"], factory=partial(smtplib.SMTP_SSL, context=ctx),
                   **kwargs)

    with imaplib.IMAP4_SSL(data["IMAP_HOST"], int(data["IMAP_PORT"]),
                          ssl_context=ctx, timeout=15) as box:
        box.login(user, data["IMAP_PASSWORD"])
        run(box, user, send if args.send_once else None)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(type(exc).__name__) from None
