"""V2-09/10. Signals have no authority to decide or send."""

import json
from contextlib import closing

import pytest

from email_agent.purchase.worker import run_once
from evals.integration.test_procurement_postgres import config as config
from email_agent.durable.bridge import Interrupted
from email_agent.procurement import ProcurementStore
from email_agent.procurement_consumer import consumer
from email_agent.procurement_ingress import DurableInbox
from evals.integration.test_procurement_consumer import STAFF, IMAP, mail


def wait_state(store, ident):
    with closing(store.connect()) as db:
        result = db.execute(
            "SELECT result FROM review_jobs WHERE application_id=? ORDER BY id LIMIT 1", (ident,)
        ).fetchone()[0]
    return json.loads(result)["wait"]


@pytest.mark.parametrize("reason", ["manager", "materials"])
def test_business_wait(config, tmp_path, reason):
    from email_agent.purchase.waits import reconcile

    def reopen():
        return ProcurementStore(
            tmp_path / "unused.sqlite", postgres=config, model_review=True, v2_intake=True
        )

    store = reopen()
    inbox = DurableInbox(config, IMAP)

    def consume(event):
        inbox.put(event)
        with consumer(store, STAFF) as queue:
            assert queue.work_once()

    first = mail("<one@test>")
    if reason == "materials":
        first.metadata["email_thread"] = "席位数：5"
    consume(first)
    assert run_once(store, tmp_path)
    [a] = store.inbox("design")
    ident = a["id"]
    if reason == "materials":
        [draft] = store.followups(ident, "design", 0)
        assert not reconcile(store, tmp_path)
        sent = store.claim_followup(ident, "design", draft["id"])
        store.finish_followup(draft["id"], "sent", 100, 172800)
    with pytest.raises(Interrupted):
        reconcile(store, tmp_path, cut="after_park")
    assert reconcile(reopen(), tmp_path)
    parked = wait_state(store, ident)
    assert parked["reason"] == reason and parked["state"] == "sleeping"
    assert not reconcile(store, tmp_path)
    consume(mail("<two@test>"))
    assert run_once(store, tmp_path)
    b = next(app for app in store.inbox("design") if app["id"] != ident)
    assert store.detail(b["id"], "design")["model_review"]["state"] == "completed"
    assert reconcile(store, tmp_path)
    assert wait_state(store, ident) == parked
    if reason == "manager":
        with pytest.raises(LookupError):
            store.decide(ident, "sales", "outsider", 2, "approved")
        with pytest.raises(ValueError):
            store.decide(ident, "design", "boss", 1, "approved")
        assert not reconcile(store, tmp_path)
        store.decide(ident, "design", "boss", 2, "approved")
        with pytest.raises(ValueError):
            store.decide(ident, "design", "boss", 2, "approved")
        event = "approved"
    else:
        consume(mail("<ack@test>", "收到", "回复", reply=sent["message_id"]))
        assert not reconcile(store, tmp_path)
        consume(mail("<edit@test>", "改成8席", "回复", reply=sent["message_id"]))
        event = "version_changed"
    with pytest.raises(Interrupted):
        reconcile(store, tmp_path, cut="after_signal")
    assert reconcile(reopen(), tmp_path)
    assert not reconcile(store, tmp_path)
    done = wait_state(store, ident)
    assert done["task"] == parked["task"] and done["state"] == "completed"
    assert done["event"] == event and done["delivery"] == "closed"
    row = store.detail(ident, "design")
    assert len(row["notification_attempts"]) == (1 if reason == "manager" else 0)
    if reason == "materials":
        assert run_once(store, tmp_path)
        assert store.detail(ident, "design")["materials"]["seats"] == 8


def test_mail_queues_during_model_call(config, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import time

    store = ProcurementStore(
        tmp_path / "unused.sqlite", postgres=config, model_review=True, v2_intake=True
    )
    inbox = DurableInbox(config, IMAP)
    inbox.put(mail("<a@test>"))
    with consumer(store, STAFF) as queue:
        assert queue.work_once()
        [a] = store.inbox("design")
        with ThreadPoolExecutor(max_workers=1) as pool:
            active = pool.submit(run_once, store, tmp_path, cut="hold_model")
            deadline = time.monotonic() + 20
            while not list(tmp_path.glob("*.blocked")):
                assert not active.done() and time.monotonic() < deadline
                time.sleep(0.05)
            [marker] = tmp_path.glob("*.blocked")
            try:
                inbox.put(mail("<b@test>"))
                for count in [8, 6]:
                    inbox.put(
                        mail(f"<edit{count}@test>", f"改成{count}席", "回复", reply="<a@test>")
                    )
                for _ in range(3):
                    assert queue.work_once()
                with pytest.raises(BlockingIOError):
                    run_once(store, tmp_path / "second")
                assert not active.done()
                with closing(store.connect()) as db:
                    assert [
                        row[0] for row in db.execute("SELECT state FROM review_jobs ORDER BY id")
                    ] == ["running", "pending", "pending", "pending"]
            finally:
                marker.with_suffix(".release").touch()
            assert active.result(timeout=40)
    while run_once(store, tmp_path):
        pass
    row = store.detail(a["id"], "design")
    assert [v["materials"]["seats"] for v in row["versions"]] == [5, 8, 6, 6]
    with closing(store.connect()) as db:
        jobs = db.execute("SELECT state,result FROM review_jobs ORDER BY id").fetchall()
    assert [job["state"] for job in jobs] == ["superseded", "completed", "superseded", "completed"]
    assert json.loads(jobs[0]["result"])["calls"] == 3


@pytest.mark.parametrize("decision,early", [("approved", False), ("rejected", True)])
def test_http_decision_wake(config, tmp_path, decision, early):
    from werkzeug.security import generate_password_hash
    from email_agent.procurement_web import create_app
    from email_agent.purchase.waits import reconcile
    from email_agent.durable.bridge import invoke

    store = ProcurementStore(
        tmp_path / "unused.sqlite", postgres=config, model_review=True, v2_intake=True
    )
    ident = store.intake(mail("<http@test>"), STAFF)
    assert run_once(store, tmp_path)
    if not early:
        assert reconcile(store, tmp_path)
        parked = wait_state(store, ident)
        [history] = tmp_path.glob("*.wait.sqlite")
        with pytest.raises(Interrupted):
            invoke(
                "wait.mts",
                dict(path=str(history), binding="wrong", id=parked["task"], event="approved"),
            )
        assert store.detail(ident, "design")["decision"] is None
    calls = []
    managers = {
        name: dict(department=name, password_hash=generate_password_hash("demo"))
        for name in ("design", "sales")
    }
    app = create_app(store, managers, lambda record, body: calls.append((record["sender"], body)))
    path = f"/requests/{ident}"

    def login(user):
        client = app.test_client()
        client.get("/login")
        with client.session_transaction() as session:
            token = session["csrf"]
        assert (
            client.post("/login", data=dict(user=user, password="demo", csrf=token)).status_code
            == 302
        )
        with client.session_transaction() as session:
            return client, dict(version=2, decision=decision, csrf=session["csrf"])

    outsider, bad = login("sales")
    assert outsider.post(path, data=bad).status_code == 404
    client, form = login("design")
    assert client.post(path, data={**form, "version": 1}).status_code == 409
    assert not calls
    assert client.post(path, data=form).status_code == 302
    assert client.post(path, data=form).status_code == 409
    assert len(calls) == 1 and calls[0][0] == "fictional@example.invalid"
    assert reconcile(store, tmp_path)
    assert not reconcile(store, tmp_path)
    assert wait_state(store, ident)["event"] == decision
    row = store.detail(ident, "design")
    assert row["decision"] == decision
    [notice] = row["notification_attempts"]
    assert notice["state"] == "sent"


def test_missing_wait_does_not_block_other_applications(config, tmp_path):
    from email_agent.purchase.waits import reconcile

    store = ProcurementStore(
        tmp_path / "unused.sqlite", postgres=config, model_review=True, v2_intake=True
    )
    a = store.intake(mail("<first@test>"), STAFF)
    assert run_once(store, tmp_path)
    assert reconcile(store, tmp_path)
    [path] = tmp_path.glob("*.wait.sqlite")
    path.rename(path.with_suffix(".unavailable"))
    store.decide(a, "design", "boss", 2, "approved")
    b = store.intake(mail("<second@test>"), STAFF)
    assert reconcile(store, tmp_path)
    failed = wait_state(store, a)
    assert failed["state"] == "manual" and failed["error"] == "WaitHistoryMissing"
    assert run_once(store, tmp_path)
    assert reconcile(store, tmp_path)
    store.decide(b, "design", "boss", 2, "rejected")
    assert reconcile(store, tmp_path)
    assert wait_state(store, b)["event"] == "rejected"
    assert not reconcile(store, tmp_path)


@pytest.mark.parametrize("early", [True, False])
def test_restart_cannot_rebind_pending_wait(config, tmp_path, early):
    from email_agent.purchase.waits import reconcile

    store = ProcurementStore(
        tmp_path / "unused.sqlite", postgres=config, model_review=True, v2_intake=True
    )
    ident = store.intake(mail("<moved@test>"), STAFF)
    assert run_once(store, tmp_path)
    if early:
        store.decide(ident, "design", "boss", 2, "approved")
    with pytest.raises(Interrupted):
        reconcile(store, tmp_path, cut="after_signal" if early else "after_park")
    assert reconcile(store, tmp_path / "wrong")
    assert not (tmp_path / "wrong").exists()
    assert wait_state(store, ident)["error"] == "WaitBindingChanged"
    row = store.detail(ident, "design")
    assert row["wait_alerts"] == [dict(version=2, error="WaitBindingChanged")]
    assert len(row["notification_attempts"]) == int(early)
