"""One exclusive journal per synthetic review, with no automatic retry."""

import hashlib
import json
import os
import uuid


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Trial:
    def __init__(self, path, version):
        self.path = path
        self.tag = uuid.uuid4().hex
        self.marker = f"<v2-{self.tag}@example.invalid>"
        self.append("reserved", version=version)

    def append(self, stage, **data):
        with self.path.open("x" if stage == "reserved" else "a", encoding="utf8") as stream:
            print(json.dumps(dict(tag=self.tag, stage=stage, **data)), file=stream)
            stream.flush()
            os.fsync(stream.fileno())

    def review(self, row):
        from email_agent.procurement_conversation import inbound_message_id

        if (
            inbound_message_id(row["inbound_key"]) != self.marker
            or row["model_review"]["state"] != "completed"
            or row["decision"] or row["notification_attempts"]
        ):
            raise ValueError("unbound review")
        self.ident = row["id"]
        self.revision = row["version"]
        self.total = row["review"]["estimated_total_cny"]
        self.append("reviewed", application=self.ident, revision=self.revision, total=self.total)

    def deliver(self, row, body, transport):
        from email_agent.procurement_conversation import inbound_message_id

        if (
            row["id"] != self.ident or row["version"] != self.revision
            or inbound_message_id(row["inbound_key"]) != self.marker
            or row["decision"] != "approved" or row["decided_by"] != "design"
            or row["review"]["estimated_total_cny"] != self.total
            or row["sender"] != "fictional@example.invalid"
            or not row["outbound_message_id"] or not body
        ):
            raise ValueError("unbound decision")
        self.path.with_suffix(".attempt").touch(exist_ok=False)
        mid = row["outbound_message_id"]
        self.append("attempt", outbound=digest(mid), body=digest(body))
        try:
            receipt = transport(row, body)
            if receipt["message_id"] != mid:
                raise TimeoutError("receipt mismatch")
        except Exception:
            self.append("unknown")
            raise
        self.append("accepted")
        return receipt

    def verify(self, row, inbox):
        [attempt] = row["notification_attempts"]
        [reply] = inbox
        events = [json.loads(line) for line in self.path.read_text().splitlines()]
        if (
            [e["stage"] for e in events] != ["reserved", "reviewed", "attempt", "accepted"]
            or any(e["tag"] != self.tag for e in events)
            or attempt["state"] != "sent"
            or digest(attempt["message_id"]) != events[2]["outbound"]
            or digest(attempt["body"]) != events[2]["body"]
            or reply != (self.marker, attempt["message_id"], attempt["body"])
        ):
            raise ValueError("unverified receipt")
        self.append("verified")

def inspect_trial(path, version):
    """Read journal only. No result authorizes a resend."""
    import re

    try:
        raw = path.read_bytes()
        events = [json.loads(line) for line in raw.splitlines()]
        stages = [event["stage"] for event in events]
        normal = ["reserved", "reviewed", "attempt", "accepted", "verified"]
        if not raw.endswith(b"\n") or not stages or (
            stages != normal[:len(stages)] and stages != normal[:3] + ["unknown"]
        ):
            return "invalid"
        tag = events[0]["tag"]
        if (
            not re.fullmatch("[0-9a-f]{32}", tag)
            or events[0]["version"] != version
            or any(event["tag"] != tag for event in events)
        ):
            return "invalid"
        locked = path.with_suffix(".attempt").is_file()
        if len(events) < 3:
            return "unknown" if locked else "incomplete"
        if not locked or any(
            not re.fullmatch("[0-9a-f]{64}", events[2][key]) for key in ("body", "outbound")
        ):
            return "invalid"
        return {"verified": "verified", "accepted": "awaiting_receipt"}.get(stages[-1], "unknown")
    except FileNotFoundError:
        return "missing"
    except (ValueError, KeyError, TypeError):
        return "invalid"


if __name__ == "__main__":
    from pathlib import Path
    import sys

    directory = Path(sys.argv[1])
    results = {v: inspect_trial(directory / f"{v}.jsonl", v) for v in ("v1", "v2")}
    print(json.dumps(results))
    sys.exit(0 if all(state == "verified" for state in results.values()) else 1)
