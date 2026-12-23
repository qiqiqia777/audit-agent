"""Recheck a single accepted test notification without model or SMTP access."""

import os
import imaplib
import json
from email import message_from_bytes, policy
from pathlib import Path
import ssl
import sys

from dotenv import dotenv_values

from evals.probes.v2_trial import digest, inspect_trial


def verify(box, user, path, version):
    if inspect_trial(path, version) != "awaiting_receipt":
        raise ValueError("not pending")
    tag, _ = read_matching(box, user, path)
    with path.open("a", encoding="utf8") as stream:
        print(json.dumps(dict(tag=tag, stage="verified", recovered=True)), file=stream)


def read_matching(box, user, path):
    reserved, _, attempt, *_ = map(json.loads, path.read_bytes().splitlines())
    tag = reserved["tag"]
    marker = f"<v2-{tag}@example.invalid>"
    if box.select("INBOX", readonly=True)[0] != "OK":
        raise RuntimeError("select")
    status, rows = box.uid("SEARCH", None, "HEADER", "Subject", f'"{tag}"')
    if status != "OK":
        raise RuntimeError("search")
    ids = rows[0].split()
    [uid] = ids
    status, rows = box.uid("FETCH", uid, "(BODY.PEEK[])")
    if status != "OK":
        raise RuntimeError("fetch")
    msg = message_from_bytes(rows[0][1], policy=policy.default)
    body = msg.get_body().get_content().replace("\r\n", "\n")
    checks = dict(
        subject=tag in str(msg["Subject"]),
        reply=str(msg["In-Reply-To"]).strip() == marker,
        outbound=digest(str(msg["X-Audit-Message-ID"]).strip()) == attempt["outbound"],
        body=digest(body.removesuffix("\n")) == attempt["body"] or digest(body) == attempt["body"],
        recipient=[a.addr_spec.lower() for a in msg["To"].addresses] == [user],
        sender=[a.addr_spec.lower() for a in msg["From"].addresses] == [user],
    )
    print(checks)
    if not all(checks.values()):
        raise ValueError("mismatch")
    return tag, rows[0][1]


def main(version):
    if version not in ("v1", "v2"):
        raise ValueError("version")
    path = Path("data/procurement-acceptance/live-linked-04-device") / f"{version}.jsonl"
    data = dotenv_values(os.environ["PROCUREMENT_TRIAL_MAIL_ENV"], interpolate=False)
    user = data["IMAP_USER"].strip().lower()
    with imaplib.IMAP4_SSL(data["IMAP_HOST"], int(data["IMAP_PORT"]),
                          ssl_context=ssl.create_default_context(), timeout=15) as box:
        box.login(user, data["IMAP_PASSWORD"])
        verify(box, user, path, version)


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception as exc:
        raise SystemExit(type(exc).__name__) from None
