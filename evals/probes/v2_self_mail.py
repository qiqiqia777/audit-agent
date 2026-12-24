"""Opt-in, single self-addressed followup. Default is entirely offline."""

import argparse
import imaplib
import ssl
import time
import uuid
from email import message_from_bytes, policy
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import dotenv_values
from werkzeug.security import generate_password_hash

from email_agent.config import AppConfig, SmtpConfig
from email_agent.events import Event, EventType
from email_agent.procurement import ProcurementStore
from email_agent.procurement_web import create_app, smtp_delivery
from email_agent.sending.whitelist import is_allowed


def exercise(folder, user, marker, transport):
    store = ProcurementStore(folder / "test.sqlite", v2_intake=True)
    event = Event(
        EventType.EMAIL_INBOUND,
        "账号需求",
        {
            "from": user,
            "subject": "账号需求",
            "message_id": marker,
            "email_thread": "设计组下个月想加三个账号",
        },
    )
    ident = store.intake(event, {user: "design"})
    calls = []

    def deliver(row, body):
        if calls or row["sender"] != user or row["mail_kind"] != "补件":
            raise RuntimeError("unsafe transport")
        calls.append(row["outbound_message_id"])
        print("attempt", calls[0], flush=True)
        return transport(row, body)

    client = create_app(
        store,
        {"boss": dict(department="design", password_hash=generate_password_hash("demo"))},
        deliver,
    ).test_client()
    client.get("/login")
    with client.session_transaction() as session:
        token = session["csrf"]
    login = client.post("/login", data=dict(user="boss", password="demo", csrf=token))
    with client.session_transaction() as session:
        csrf = session["csrf"]
    path = f"/requests/{ident}"
    if login.status_code != 302 or client.get(path).status_code != 200 or calls:
        raise RuntimeError("preview")
    [draft] = store.followups(ident, "design", 0)
    form = dict(csrf=csrf, followup=draft["id"])
    first = client.post(path, data=form)
    [sent] = store.followups(ident, "design", 0)
    print("state", sent["state"], flush=True)
    if first.status_code != 302 or sent["state"] != "sent":
        raise RuntimeError("verify delivery before any retry")
    duplicate = client.post(path, data=form)
    if duplicate.status_code != 409 or len(calls) != 1 or not sent["due_at"]:
        raise RuntimeError("duplicate or missing timer")
    print("duplicate 409, timer started")
    return calls[0], draft["body"]


def live(folder, env, *, trial=None, approve=None):
    data = dotenv_values(env, interpolate=False)
    user = data["IMAP_USER"].strip().lower()
    allowed = [a.strip() for a in data["SEND_WHITELIST"].split(",") if a.strip()]
    if not is_allowed(user, allowed or [user]):
        raise PermissionError("self absent from whitelist")
    smtp = SmtpConfig(data["SMTP_HOST"], int(data["SMTP_PORT"]), user, data["IMAP_PASSWORD"])
    transport = smtp_delivery(AppConfig(folder, 60, None, smtp, (user,)))
    tag = trial.tag if trial else uuid.uuid4().hex
    marker = f"<v2-{tag}@example.invalid>"

    def tagged(row, body):
        kind = "处理结果" if trial else "补件"
        return transport(dict(row, sender=user, mail_kind=f"{kind} [虚构测试 {tag}]"), body)

    print("marker", marker, flush=True)
    def connection():
        return imaplib.IMAP4_SSL(
            data["IMAP_HOST"], int(data["IMAP_PORT"]),
            ssl_context=ssl.create_default_context(), timeout=15,
        )

    def matches(box):
        status, rows = box.uid("SEARCH", None, "HEADER", "Subject", f'"{tag}"')
        if status != "OK":
            raise RuntimeError("search")
        return rows[0].split()

    def poll(box, delays):
        for delay in delays:
            time.sleep(delay)
            if box.select("INBOX", readonly=True)[0] != "OK":
                raise RuntimeError("refresh")
            ids = matches(box)
            if ids:
                [uid] = ids
                status, rows = box.uid("FETCH", uid, "(BODY.PEEK[])")
                msg = message_from_bytes(rows[0][1], policy=policy.default)
                if (
                    status == "OK"
                    and tag in str(msg["Subject"])
                    and str(msg["In-Reply-To"]).strip() == marker
                    and str(msg["X-Audit-Message-ID"]).strip() == mid
                    and [a.addr_spec.lower() for a in msg["To"].addresses] == [user]
                    and [a.addr_spec.lower() for a in msg["From"].addresses] == [user]
                    and msg.get_body().get_content().replace("\r\n", "\n") in (body, body + "\n")
                ):
                    print("IMAP verified one matching message and body")
                    return [(marker, mid, body)]
                raise RuntimeError("receipt mismatch")

    with connection() as box:
        box.login(user, smtp.password)
        if box.select("INBOX", readonly=True)[0] != "OK":
            raise RuntimeError("select")

        if matches(box):
            raise RuntimeError("collision")
        if trial:
            sent = []

            def deliver(row, text):
                receipt = trial.deliver(row, text, tagged)
                sent.append((receipt["message_id"], text))
                return receipt

            approve(deliver)
            [(mid, body)] = sent
        else:
            mid, body = exercise(folder, user, marker, tagged)
        receipt = poll(box, (2, 5, 10))
        if receipt:
            return receipt

    # Spend the last lookup on a fresh session. Never re-enter approval or SMTP.
    time.sleep(15)
    with connection() as fresh:
        fresh.login(user, smtp.password)
        receipt = poll(fresh, (0,))
        if receipt:
            return receipt
        raise TimeoutError("receipt pending")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--send-self", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        if args.send_self:
            try:
                live(Path(tmp), args.send_self)
            except Exception as exc:
                raise SystemExit(type(exc).__name__) from None
        else:
            exercise(
                Path(tmp),
                "staff@example.invalid",
                "<dry@example.invalid>",
                lambda row, body: {"message_id": row["outbound_message_id"]},
            )
