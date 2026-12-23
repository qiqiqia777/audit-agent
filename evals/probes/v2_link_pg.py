"""Ubuntu half of the one-sample SSH trial. No mailbox or model secrets."""
import json
import sys
import re
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

sys.path.insert(0, str(Path.cwd()))
import procurement_compare as pair
from email_agent.procurement_postgres import connect
from evals.integration.test_procurement_postgres import config
from werkzeug.serving import make_server


def exchange(stage, **values):
    print(json.dumps(dict(stage=stage, **values)), flush=True)
    return json.loads(input())


def review_v2(store, folder, ident, version):
    """Only model messages cross the pipe. The worker owns the review lifecycle."""
    from email_agent.durable.provider import Provider
    from email_agent.purchase.worker import run_once

    snapshot = store.review_snapshot(ident, "design")
    assert snapshot["version"] == version and not snapshot["cases"]
    options = exchange("review", snapshot=snapshot)
    provider = None
    if options["model"]:
        provider = Provider(options["model"], lambda args: exchange("model", args=args))
    assert run_once(store, folder, provider=provider)
    row = store.detail(ident, "design")
    assert row["model_review"]["state"] == "completed"
    assert row["version"] == version + 1
    assert exchange("reviewed", record=row["review"]["execution_record"]) == "ok"


def exercise(cfg, folder):
    v2 = (Path.cwd() / "email_agent/purchase/worker.py").exists()
    store = pair.open_test_store(cfg.schema, v2, folder)
    event = exchange("ready", v2=v2, worker_protocol=2)
    marker = event["marker"]
    assert re.fullmatch(r"<v2-[a-f0-9]{32}@example.invalid>", marker)
    supplement = event.get("supplement", False)
    expected = pair.BODY.replace("制图", "虚构样稿校对")
    if supplement:
        assert v2
        expected = expected.split("\n费用口径")[0]
    assert event["body"] == expected
    assert event["subject"] == "软件订阅申请"
    inbox = pair.DurableInbox(cfg, pair.IMAP)
    inbox.put(pair.mail(marker, event["body"], event["subject"]))
    with pair.consumer(store, pair.STAFF) as worker:
        assert worker.work_once()
        assert not worker.work_once()
    if v2:
        [application] = store.inbox("design")
        ident = application["id"]
        review_v2(store, folder, ident, 1)
    else:
        # Only the archived V1 checkout has this worker. open_test_store
        # restricts it to procurement_test and a disposable test_issue57 schema.
        from unittest.mock import patch
        from email_agent import procurement_worker as archived

        [application] = store.inbox("design")
        ident = application["id"]
        with patch.object(archived, "review_request",
                          lambda _, model, snapshot, **kw: exchange("review", snapshot=snapshot)):
            if not archived.work_once(store, None, "scripted"):
                raise RuntimeError("MissingHistoricalReview")
    row = store.detail(ident, "design")
    assert row["review"]["estimated_total_cny"] == (None if supplement else "7200.00")
    assert row["model_review"]["state"] == "completed"
    assert not row["decision"] and not row["notification_attempts"]
    actions = []

    def deliver(message, body):
        assert not actions and message["sender"] == "fictional@example.invalid"
        actions.append(message["id"])
        return exchange("deliver", row=message, body=body)

    managers = {d: dict(department=d, password_hash=pair.generate_password_hash("demo"))
                for d in ("design", "sales")}
    app = pair.create_app(store, managers, deliver)

    @app.after_request
    def mark(response):
        response.headers["X-Procurement-Fixture"] = "pair-offline"
        return response

    if supplement:
        [draft] = store.followups(ident, "design", 0)
        assert draft["state"] == "draft" and "五个席位合计" in draft["body"]
        session(app, actions, row, draft["body"])
        [sent] = store.followups(ident, "design", 0)
        assert sent["state"] == "sent" and sent["due_at"] and actions == [ident]
        assert not store.detail(ident, "design")["decision"]
        reply = exchange("waiting", mid=sent["message_id"])
        assert reply["answer"] == "每席" and reply["reply"] == sent["message_id"]
        assert re.fullmatch(r"<v2-[a-f0-9]{32}@example.invalid>", reply["marker"])
        inbox.put(pair.mail(reply["marker"], reply["answer"], "回复", reply=reply["reply"]))
        with pair.consumer(store, pair.STAFF) as worker:
            assert worker.work_once() and not worker.work_once()
        review_v2(store, folder, ident, 3)
        row = store.detail(ident, "design")
        assert row["version"] == 4 and row["review"]["estimated_total_cny"] == "7200.00"
        assert row["model_review"]["state"] == "completed" and not row["decision"]
        assert row["review"]["evidence"]["price_basis"].endswith("回复：每席")
        actions.clear()
    session(app, actions, row)
    final = store.detail(ident, "design")
    assert final["notification_status"] == "sent" and actions == [ident]
    assert final["decision"] == "approved" and final["decided_by"] == "design"
    assert len(final["notification_attempts"]) == 1
    with connect(cfg) as db:
        for table in ("applications", "inbound_mail", "inbound_events", "review_jobs"):
            count = 2 if supplement and table != "applications" else 1
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (count,)
    return final


def session(app, actions, row, draft=None):
    with make_server("127.0.0.1", 49285, app) as server:
        # The only stdin reader during the browser phase is the delivery callback.
        print(json.dumps(dict(stage="browser", row=row, draft=draft)), flush=True)
        server.timeout = 1
        end = time.monotonic() + 75
        while not actions:
            server.handle_request()
            if not actions and time.monotonic() > end:
                raise TimeoutError
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            assert exchange("delivered") == "browser_ok"
        finally:
            server.shutdown()
            thread.join()



if __name__ == "__main__":
    with closing(config.__wrapped__()) as fixture, TemporaryDirectory() as tmp:
        final = exercise(next(fixture), Path(tmp))
    print(json.dumps(dict(stage="done", row=final)), flush=True)
