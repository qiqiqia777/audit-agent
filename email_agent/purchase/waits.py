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
        execution = result["execution"]
        wait = result["wait"]
        if (
            not re.fullmatch("[a-f0-9]{32}", execution)
            or row["version"] != result["result_version"]
        ):
            raise ValueError("InvalidWaitBinding")
        key = digest(
            [
                store.postgres.schema,
                row["application_id"],
                row["version"],
                execution,
                wait["reason"],
            ]
        )
        root = Path(directory).resolve()
        root.mkdir(exist_ok=True, parents=True)
        path = root / (execution + ".wait.sqlite")
        data = dict(path=str(path), binding=key)
        if wait["state"] == "sleeping":
            if not path.is_file() or wait["binding"] != key:
                raise Interrupted("WaitHistoryMissing")
            data["id"] = wait["task"]
        event = next_event(row)
        if event:
            data["event"] = event
        receipt = invoke("wait.mts", data)
        if cut == ("after_signal" if event else "after_park"):
            raise Interrupted(cut)
        if event:
            if receipt["outcome"] != {"status": "completed", "result": event}:
                raise Interrupted("UnexpectedWake")
            wait.update(state="completed", event=event, delivery=receipt["delivery"])
        else:
            if receipt["active"]:
                raise Interrupted("StillActive")
            wait.update(state="sleeping")
        wait.update(binding=key, task=receipt["id"])
        with db:
            saved = db.execute(
                "UPDATE review_jobs SET result=? WHERE id=? AND state='completed' AND result=?",
                (json.dumps(result, ensure_ascii=False), row["id"], row["result"]),
            )
            if saved.rowcount != 1:
                raise Interrupted("WaitChanged")
        return True
