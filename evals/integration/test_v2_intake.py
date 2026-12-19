"""V2-04/05 synthetic inbound events, real PostgreSQL and Flask, simulated delivery."""

from contextlib import closing
from werkzeug.security import generate_password_hash

from email_agent.procurement import ProcurementStore
from email_agent.procurement_consumer import consumer
from email_agent.procurement_ingress import DurableInbox
from email_agent.procurement_web import create_app
from email_agent.purchase.worker import run_once
from evals.integration.test_procurement_consumer import STAFF, IMAP, mail
from evals.integration.test_procurement_postgres import config as config


def test_unprefixed_request(config, tmp_path):
    store = ProcurementStore(
        tmp_path / "unused.sqlite", model_review=True, postgres=config, v2_intake=True
    )
    inbox = DurableInbox(config, IMAP)
    body = "设计组下个月想加三个账号"
    event = mail("<new@example.invalid>", body, "账号需求")
    assert inbox.put(event) == inbox.put(event)
    with consumer(store, STAFF) as queue:
        assert queue.work_once()
        assert not queue.work_once()
    [app] = store.inbox("design")
    ident = app["id"]
    assert store.detail(ident, "design")["materials"] == {"seats": 3}
    assert run_once(store, tmp_path)
    row = store.detail(ident, "design")
    assert row["materials"] == {"seats": 3}
    assert row["review"]["evidence"]["seats"] == body
    missing = {q["field"] for q in row["review"]["questions"]}
    assert {"item", "months", "purpose", "amount"} <= missing and "seats" not in missing
    sent = []
    client = create_app(
        store,
        {"boss": dict(department="design", password_hash=generate_password_hash("demo"))},
        lambda record, body: sent.append((record["sender"], body)),
    ).test_client()
    client.get("/login")
    with client.session_transaction() as session:
        csrf = session["csrf"]
    assert (
        client.post("/login", data=dict(user="boss", password="demo", csrf=csrf)).status_code == 302
    )
    page = client.get(f"/requests/{ident}")
    assert page.status_code == 200 and body in page.text and "发送补件请求" in page.text
    [draft] = store.followups(ident, "design", 0)
    assert draft["state"] == "draft" and not draft["attempts"]
    with closing(store.connect()) as db:
        assert not db.execute("SELECT * FROM notification_attempts").fetchall()
    inbox.put(mail("<second@example.invalid>"))
    inbox.put(
        mail(
            "<conflict@example.invalid>",
            "改成8席",
            f"申请 #{ident}",
            reply="<second@example.invalid>",
        )
    )
    with consumer(store, STAFF) as queue:
        assert queue.work_once()
        assert queue.work_once()
    [pending] = store.pending_changes("design")
    assert pending["candidates"] == sorted(a["id"] for a in store.inbox("design"))
    assert not store.pending_changes("sales")
    assert sorted(
        store.detail(a["id"], "design")["materials"]["seats"] for a in store.inbox("design")
    ) == [3, 5]

    assert not sent and draft["due_at"] is None
    with client.session_transaction() as session:
        form = dict(csrf=session["csrf"], followup=draft["id"], recipient="other@example.invalid")
    assert client.post(f"/requests/{ident}", data=form).status_code == 302
    assert client.post(f"/requests/{ident}", data=form).status_code == 409
    assert sent == [("fictional@example.invalid", draft["body"])]
    [posted] = store.followups(ident, "design", 0)
    assert posted["state"] == "sent" and len(posted["attempts"]) == 1
    assert posted["due_at"] == posted["sent_at"] + 48 * 3600
    reopened = ProcurementStore(tmp_path / "unused.sqlite", model_review=True, postgres=config)
    [saved] = reopened.followups(ident, "design", 0)
    assert saved["due_at"] == posted["due_at"]

    ack = mail("<ack@example.invalid>", "明天给报价单", "Re: 账号需求", reply="<new@example.invalid>")
    assert inbox.put(ack) == inbox.put(ack)
    with consumer(store, STAFF) as queue:
        assert queue.work_once()
        assert not queue.work_once()
    unchanged = store.detail(ident, "design")
    assert unchanged["version"] == row["version"]
    assert unchanged["mail_history"][-1]["body"] == "明天给报价单"
    question = "请问 8 席的申请审批进度如何？"
    query = mail("<status@example.invalid>", question, "Re: 账号需求", reply=posted["message_id"])
    assert inbox.put(query) == inbox.put(query)
    with consumer(store, STAFF) as queue:
        assert queue.work_once()
        assert not queue.work_once()
    unchanged = store.detail(ident, "design")
    assert unchanged["mail_history"][-1]["body"] == question
    assert unchanged["version"] == row["version"]
    assert unchanged["materials"] == {"seats": 3}
    [waiting] = store.followups(ident, "design", saved["due_at"] - 1)
    assert waiting["closed_at"] is None and waiting["due_at"] == saved["due_at"]

    report = mail("<dsn@example.invalid>", "改成8席", "Report", reply=posted["message_id"])
    report.metadata.update({"from": "mailer-daemon@example.invalid"})
    assert inbox.put(report) == inbox.put(report)
    with consumer(store, STAFF) as queue:
        assert queue.work_once()
        assert not queue.work_once()
    with closing(store.connect()) as db:
        assert db.execute(
            "SELECT count(*) FROM conversation_index WHERE source_type='delivery_report' AND application_id=?",
            (ident,),
        ).fetchone()[0] == 1
    assert store.detail(ident, "design") == unchanged
