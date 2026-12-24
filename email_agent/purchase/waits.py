"""Reconcile native waits from committed procurement records, never from client signals."""

from contextlib import closing
import json
from pathlib import Path
import re

from email_agent.durable.bridge import Interrupted, digest, invoke


def next_event(row):
    if row["current_version"] < row["version"] or row["decision"] not in (
        None,
        "approved",
        "rejected",
    ):
        raise ValueError("InvalidWaitSource")
    if row["current_version"] != row["version"]:
        return "version_changed"
    return row["decision"]


def reconcile(store, directory, *, cut=""):
    """Process one ready handoff. The worker can restart after either commit."""
    if not store.postgres:
        raise ValueError("V2 requires PostgreSQL")
    with closing(store.connect()) as db:
        locked = db.execute(
            "SELECT pg_try_advisory_lock(hashtext(current_database()),hashtext(?))",
            ("wait:" + store.postgres.schema,),
        ).fetchone()[0]
        db.db.commit()
        if not locked:
            return False
        # Committed decisions and version transitions are durable wake sources.
        # A draft is not a request to wait for an employee.
        row = db.execute("""
            SELECT j.id,j.application_id,j.version,j.result,a.version AS current_version,a.decision
            FROM review_jobs j JOIN applications a ON a.id=j.application_id
            WHERE j.state='completed'
              AND j.result::jsonb->'wait'->>'state' IN ('pending','sleeping')
              AND (a.version<>j.version OR a.decision IS NOT NULL OR (
                j.result::jsonb->'wait'->>'state'='pending' AND (
                  j.result::jsonb->'wait'->>'reason'='manager' OR EXISTS (
                    SELECT 1 FROM followups f WHERE f.application_id=j.application_id
                    AND f.version=j.version AND f.kind='request' AND f.state='sent'
                    AND f.closed_at IS NULL))))
            ORDER BY j.id LIMIT 1""").fetchone()
        db.db.commit()
        if not row:
            return False
        result = json.loads(row["result"])
        previous = row["result"]

        def save():
            nonlocal previous
            encoded = json.dumps(result, ensure_ascii=False)
            with db:
                saved = db.execute(
                    "UPDATE review_jobs SET result=? WHERE id=? AND state='completed' AND result=?",
                    (encoded, row["id"], previous),
                )
                if saved.rowcount != 1:
                    raise Interrupted("WaitChanged")
            previous = encoded

        def isolate(error):
            wait.update(state="manual", error=error)
            save()
            return True

        execution = result["execution"]
        wait = result["wait"]
        if (
            not re.fullmatch("[a-f0-9]{32}", execution)
            or row["version"] != result["result_version"]
        ):
            return isolate("InvalidWaitBinding")
        key = digest(
            [
                store.postgres.schema,
                row["application_id"],
                row["version"],
                execution,
                wait["reason"],
            ]
        )
        path = Path(directory).resolve() / (execution + ".wait.sqlite")
        location = digest(str(path))
        if "location" not in wait:
            if wait["state"] != "pending":
                return isolate("UnboundHistory")
            path.parent.mkdir(exist_ok=True, parents=True)
            if path.exists() and path.stat().st_size:
                return isolate("UnexpectedWaitHistory")
            path.touch()
            wait.update(location=location, binding=key)
            save()
        if wait["location"] != location or wait["binding"] != key:
            return isolate("WaitBindingChanged")
        if not path.is_file():
            return isolate("WaitHistoryMissing")
        data = dict(path=str(path), binding=key)
        if wait["state"] == "sleeping":
            data["id"] = wait["task"]
        try:
            event = next_event(row)
        except ValueError:
            return isolate("InvalidWaitSource")
        if event:
            data["event"] = event
        try:
            receipt = invoke("wait.mts", data)
        except Interrupted:
            wait["failures"] = wait.get("failures", 0) + 1
            if wait["failures"] >= 3:
                return isolate("WaitRuntimeFailed")
            save()
            return True
        if cut == ("after_signal" if event else "after_park"):
            raise Interrupted(cut)
        if event:
            if receipt["outcome"] != {"status": "completed", "result": event}:
                return isolate("UnexpectedWake")
            wait.update(state="completed", event=event, delivery=receipt["delivery"])
        else:
            if receipt["active"]:
                return isolate("StillActive")
            wait.update(state="sleeping")
        wait.update(binding=key, task=receipt["id"])
        save()
        return True
