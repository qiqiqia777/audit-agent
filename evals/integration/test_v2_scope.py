"""V2-06, two open purchases, simulated transport, real pi and PostgreSQL."""

from email_agent.procurement import ProcurementStore
from email_agent.procurement_consumer import consumer
from email_agent.procurement_ingress import DurableInbox
from email_agent.purchase.worker import run_once
from evals.integration.test_procurement_consumer import STAFF, IMAP, mail
from evals.integration.test_procurement_postgres import config as config


def test_next_day_scope(config, tmp_path):
    def reopen():
        return ProcurementStore(
            tmp_path / "unused.sqlite", model_review=True, postgres=config, v2_intake=True
        )

    store = reopen()
    inbox = DurableInbox(config, IMAP)
    for label in ("a", "b"):
        inbox.put(mail(f"<{label}@test>", "采购对象：软件" + label + "\n席位数：3\n报价：600元"))
        with consumer(store, STAFF) as queue:
            assert queue.work_once()
        assert run_once(store, tmp_path)
    a, b = sorted(app["id"] for app in store.inbox("design"))
    sent = {}
    for ident in (a, b):
        [draft] = store.followups(ident, "design", 0)
        assert "600 元是每席还是三个席位合计？" in draft["body"]
        sent[ident] = store.claim_followup(ident, "design", draft["id"])
        store.finish_followup(draft["id"], "sent", 100, 172800)
    store = reopen()
    [open_a] = store.followups(a, "design", 86500)
    assert open_a["due_at"] == 172900
    reply = mail("<answer@test>", "合计", "回复", reply=sent[a]["message_id"])
    assert inbox.put(reply) == inbox.put(reply)
    with consumer(store, STAFF) as queue:
        assert queue.work_once()
        assert not queue.work_once()
    assert run_once(store, tmp_path)
    assert not run_once(store, tmp_path)
    row = store.detail(a, "design")
    assert row["materials"]["price_basis"] == "all_seats"
    assert row["review"]["estimated_total_cny"] is None
    evidence = row["review"]["evidence"]
    assert "600元" in evidence["amount"]
    assert sent[a]["body"] in evidence["price_basis"] and "合计" in evidence["price_basis"]
    assert store.detail(b, "design")["version"] == 2
    [other] = store.followups(b, "design", 86500)
    assert other["closed_at"] is None

    from contextlib import closing
    from email_agent.procurement_web import create_app
    from werkzeug.security import generate_password_hash

    store = reopen()
    with consumer(store, STAFF) as queue:
        assert not queue.work_once()
        queue.check_deadlines(172901)
        queue.check_deadlines(172903)
    with closing(store.connect()) as db:
        [reminder] = db.execute("SELECT * FROM followups WHERE kind='reminder'").fetchall()
        assert reminder["application_id"] == b and reminder["state"] == "draft"
    sent_callbacks = []
    client = create_app(
        store,
        {"boss": dict(department="design", password_hash=generate_password_hash("demo"))},
        lambda *args: sent_callbacks.append(args),
    ).test_client()
    client.get("/login")
    with client.session_transaction() as session:
        csrf = session["csrf"]
    assert (
        client.post("/login", data=dict(user="boss", password="demo", csrf=csrf)).status_code == 302
    )
    page = client.get(f"/requests/{a}")
    assert page.status_code == 200 and "回复：合计" in page.text and "600元" in page.text
    inbox.put(mail("<late@test>", "改成8席", "补充", reply=sent[b]["message_id"]))
    with consumer(store, STAFF) as queue:
        assert queue.work_once()
    with client.session_transaction() as session:
        form = dict(csrf=session["csrf"], followup=reminder["id"])
    assert client.post(f"/requests/{b}", data=form).status_code == 409
    assert not sent_callbacks
