"""Single V2 scope clarification through a self-addressed mailbox."""
import argparse
from contextlib import nullcontext
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
import smtplib
import subprocess
import tempfile
import time
import uuid

from imap_tools import MailMessage
from evals.probes import v2_link as link
from evals.probes.v2_application import ApplicationSnapshot
from evals.probes.v2_inbound import search
from evals.probes.v2_trial import digest

ROOT = Path("data/procurement-acceptance/live-06")
BODY = link.BODY.split("\n费用口径")[0]


def receive(account, tag, marker, reply, expected):
    for delay in (2, 12, 25, 30):
        time.sleep(delay)
        with account.inbox() as box:
            ids = search(box, tag)
            if not ids:
                continue
            [uid] = ids
            epoch = int(box.response("UIDVALIDITY")[1][0])
            status, rows = box.uid("FETCH", uid, "(UID BODY.PEEK[])")
            assert status == "OK"
            [item] = [r for r in rows if isinstance(r, tuple)]
            msg = MailMessage([item])
            assert msg.uid == uid.decode() and tag in msg.subject
            assert msg.from_.lower() == account.user and tuple(a.lower() for a in msg.to) == (account.user,)
            assert msg.headers["x-audit-message-id"] == (marker,)
            assert msg.headers["in-reply-to"] == (reply,)
            assert msg.text.replace("\r\n", "\n").removesuffix("\n") == expected
            return ApplicationSnapshot(epoch, msg)
    raise TimeoutError


def complete(tmp, base, account, trial, read, send):
    events = base / "events.jsonl"
    page = read("browser")
    row, draft = page["row"], page["draft"]
    assert row["version"] == 2 and not row["decision"] and not row["notification_attempts"]
    assert "120 元是每席还是五个席位合计" in draft
    assert row["review"]["estimated_total_cny"] is None
    assert {q["field"] for q in row["review"]["questions"]} == {"price_basis"}
    tag = uuid.uuid4().hex
    cmd = ["node", str(Path(__file__).with_name("v2_browser.mjs")),
           "http://127.0.0.1:49286/login", str(row["id"]), draft, "", "start"]
    with subprocess.Popen(cmd) as browser:
        msg = read("deliver")
        record = msg["row"]
        assert record["mail_kind"] == "补件" and record["id"] == row["id"]
        assert record["sender"] == "fictional@example.invalid" and msg["body"] == draft
        mid = record["outbound_message_id"]
        (base / "followup.attempt").touch(exist_ok=False)
        link.log(events, stage="followup_reserved", tag=tag, outbound=digest(mid), body=digest(draft))
        if account:
            transport = link.smtp_delivery(link.AppConfig(tmp, 60, None, account.smtp, (account.user,)))
            receipt = transport(dict(record, sender=account.user, mail_kind=f"补件 [虚构测试 {tag}]"), draft)
        else:
            receipt = {"message_id": mid}
        assert receipt["message_id"] == mid
        send(receipt)
        read("delivered")
        assert browser.wait(timeout=45) == 0
        send("browser_ok")
    assert read("waiting")["mid"] == mid
    link.log(events, stage="waiting", duplicate=409, foreign=404)
    answer = "每席"
    reply_tag = uuid.uuid4().hex
    marker = f"<v2-{reply_tag}@example.invalid>"
    if account:
        receive(account, tag, mid, trial.marker, draft)
        link.log(events, stage="followup_verified")
        (base / "reply.attempt").touch(exist_ok=False)
        link.log(events, stage="reply_reserved", tag=reply_tag)
        link.send_email(host=account.smtp.host, port=account.smtp.port, user=account.user,
                        password=account.smtp.password, from_addr=account.user, to=account.user,
                        subject=f"回复 [{reply_tag}]", body=answer, in_reply_to=mid, references=mid,
                        message_id=marker, factory=partial(smtplib.SMTP_SSL, context=account.ctx))
        source = receive(account, reply_tag, marker, mid, answer)
        messages = []

        class Sink:
            persist_before_cursor = True
            cursor_scope = "link06reply"

            def put(self, event):
                messages.append(event.metadata)

        poller = link.ImapPoller(Sink(), None, tmp, client_factory=lambda: nullcontext(source),
                                  startup_time=datetime.now() - timedelta(days=2))
        assert poller.poll_once() == 1
        [meta] = messages
        assert meta["in_reply_to"] == mid and meta["from"].lower() == account.user
        answer = meta["email_thread"].strip()
        assert answer == "每席"
        link.log(events, stage="reply_verified")
    send(dict(answer=answer, reply=mid, marker=marker))
    snapshot = read("review")["snapshot"]
    assert snapshot["version"] == 3 and not snapshot["cases"]
    link.review_v2(read, send, link.model(events, "v2-reply") if account else None)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live06", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        base, account, body = tmp, None, BODY
        if args.live06:
            base = ROOT
            base.mkdir(exist_ok=True)
            if (base / "v2.jsonl").exists():
                raise FileExistsError
            account = link.Account()
            body = account.application(tmp, base, BODY)
        link.run("v2", base, tmp, account, body, supplement=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        import traceback
        print(type(error).__name__, [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(error.__traceback__)])
        raise SystemExit(1) from None
