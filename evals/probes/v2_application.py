"""Read a single fictional self-application into a disconnected poller fixture."""

from dataclasses import dataclass
from email import message_from_bytes, policy
import re

from imap_tools import MailMessage

BODY = "申请采购设计软件，年费7200元。"


@dataclass(frozen=True)
class ApplicationSnapshot:
    epoch: int
    message: MailMessage

    def uidvalidity(self):
        return self.epoch

    def uids(self):
        return [self.message.uid]

    def fetch(self, criteria, *, mark_seen=False):
        # Never forward poller criteria to the mailbox.
        if mark_seen:
            raise ValueError("durable read-only replay only")
        return [self.message]


def capture(box, user, tag):
    if not re.fullmatch(r"v2-app-[0-9a-f]{32}", tag):
        raise ValueError("invalid tag")
    if box.select("INBOX", readonly=True)[0] != "OK":
        raise RuntimeError("select")
    _, [epoch] = box.response("UIDVALIDITY")
    if not epoch or not epoch.isdigit() or int(epoch) <= 0:
        raise ValueError("invalid epoch")
    quoted = f'"{tag}"'
    status, rows = box.uid(
        "SEARCH", None, "HEADER", "Subject", quoted, "HEADER", "X-V2-Application", quoted
    )
    if status != "OK":
        raise RuntimeError("search")
    [uid] = rows[0].split()
    if not re.fullmatch(rb"[1-9][0-9]*", uid):
        raise ValueError("invalid UID")
    status, rows = box.uid("FETCH", uid, "(UID BODY.PEEK[])")
    if status != "OK":
        raise RuntimeError("fetch")
    [part] = [row for row in rows if isinstance(row, tuple)]
    message = MailMessage([part])
    msg = message_from_bytes(part[1], policy=policy.default)
    if (
        not user
        or message.from_.lower() != user.lower()
        or message.text.strip() != BODY
        or message.uid != uid.decode()
        or msg.get_all("Subject") != [tag]
        or msg.get_all("X-V2-Application") != [tag]
        or len(msg.get_all("Message-ID", [])) != 1
        or any(
            key in msg for key in ("In-Reply-To", "References", "X-Audit-Message-ID", "Cc", "Bcc")
        )
        or msg.is_multipart()
        or msg.get_content_type() != "text/plain"
        or msg.get_content().replace("\r\n", "\n").removesuffix("\n") != BODY
        or any(
            [a.addr_spec.lower() for h in msg.get_all(k, []) for a in h.addresses] != [user.lower()]
            for k in ("From", "To")
        )
    ):
        raise ValueError("unexpected application")
    return ApplicationSnapshot(int(epoch), message)
