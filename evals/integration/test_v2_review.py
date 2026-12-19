"""V2-01..03. Explicit test database, HTTP client, real Node/pi, no delivery."""

import json
from contextlib import closing

import pytest
from werkzeug.security import generate_password_hash

from email_agent.procurement import ProcurementStore
from email_agent.procurement_consumer import consumer
from email_agent.procurement_ingress import DurableInbox
from email_agent.procurement_web import create_app
from evals.integration.test_procurement_consumer import STAFF, IMAP, mail
from evals.integration.test_procurement_postgres import config as config

BODY = (
    "采购对象：办公显示器\n业务用途：设计校色\n规格：27 英寸\n数量：2\n报价：1200元\n费用口径：单价"
)


@pytest.fixture
def order(tmp_path, config):
    store = ProcurementStore(tmp_path / "unused.sqlite", model_review=True, postgres=config)
    inbox = DurableInbox(config, IMAP)
    event = mail("<display@example.invalid>", BODY, "设备采购申请")
    assert inbox.put(event) == inbox.put(event)
    with consumer(store, STAFF) as queue:
        assert queue.work_once()
        assert not queue.work_once()
    [application] = store.inbox("design")
    return store, application["id"]


def test_display(order, tmp_path):
    from email_agent.purchase.worker import run_once

    store, ident = order
    sent = []
    managers = {"boss": dict(department="design", password_hash=generate_password_hash("demo"))}
    client = create_app(store, managers, lambda *a: sent.append(a)).test_client()
    client.get("/login")
    with client.session_transaction() as session:
        csrf = session["csrf"]
    assert (
        client.post("/login", data=dict(user="boss", password="demo", csrf=csrf)).status_code == 302
    )
    path = f"/requests/{ident}"
    with client.session_transaction() as session:
        form = dict(version=1, decision="approved", csrf=session["csrf"])
    assert client.post(path, data=form).status_code == 409
    assert run_once(store, tmp_path)
    assert not run_once(store, tmp_path)
    page = client.get(path)
    assert page.status_code == 200
    assert all(
        item in page.text
        for item in ("2400.00", "办公显示器", "EQ-1", "EQ-2", "采购制度", "执行标识")
    )
    assert client.post(path, data=form).status_code == 409
    with closing(store.connect()) as db:
        [job] = db.execute("SELECT * FROM review_jobs").fetchall()
        result = json.loads(job["result"])
        assert job["state"] == "completed" and job["version"] == 2
        assert result["input_version"] == 1 and result["result_version"] == 2
        assert result["execution"] in page.text
        assert result["tools"] == ["read_request", "read_policy", "search_cases", "submit_review"]
        assert result["calls"] == 3
        assert db.execute("SELECT count(*) FROM notification_attempts").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM revisions").fetchone()[0] == 1
    assert not sent and store.detail(ident, "design")["decision"] is None


@pytest.mark.parametrize("fault", ["wrong_version", "fake_quote", "foreign_case", "skip_policy"])
def test_rejected_submission(order, tmp_path, fault):
    from email_agent.purchase.worker import run_once

    store, ident = order
    run_once(store, tmp_path, scenario=fault)
    row = store.detail(ident, "design")
    assert row["model_review"]["state"] == "failed" and row["model_review"]["error"]
    assert row["version"] == 1 and row["decision"] is None
    with pytest.raises(ValueError):
        store.decide(ident, "design", "boss", 1, "approved")


@pytest.mark.parametrize(
    "cut,reads,calls", [("before_commit", 2, 3), ("after_commit", 1, 4), ("after_submission", 1, 3)]
)
def test_recovery(order, tmp_path, cut, reads, calls):
    from email_agent.durable.bridge import Interrupted
    from email_agent.purchase.worker import run_once

    store, ident = order
    with pytest.raises(Interrupted):
        run_once(store, tmp_path, cut=cut)
    with closing(store.connect()) as db:
        row = db.execute("SELECT * FROM review_jobs").fetchone()
        assert row["state"] == "running"
        marker = json.loads(row["result"])
    assert run_once(store, tmp_path)
    with closing(store.connect()) as db:
        [job] = db.execute("SELECT * FROM review_jobs").fetchall()
        result = json.loads(job["result"])
        assert job["state"] == "completed", job["error"]
        assert result["execution"] == marker["execution"]
        assert result["attempts"].count("read_policy") == reads
        assert result["tools"].count("read_policy") == 1
        assert result["calls"] == calls
        assert db.execute("SELECT count(*) FROM revisions").fetchone()[0] == 1
    assert store.detail(ident, "design")["review"]["estimated_total_cny"] == "2400.00"


def test_exhausted_budget_after_restart(order, tmp_path):
    from email_agent.durable.bridge import Interrupted
    from email_agent.purchase.worker import run_once

    store, ident = order
    with pytest.raises(Interrupted):
        run_once(store, tmp_path, budget=2, cut="after_commit")
    assert run_once(store, tmp_path, budget=2)
    assert store.detail(ident, "design")["model_review"]["error"] == "BudgetExceeded"


def test_stale_owner_and_changed_input(order, tmp_path):
    from email_agent.durable.bridge import Interrupted, model_owner
    from email_agent.purchase.worker import run_once

    store, ident = order
    with model_owner(store.postgres), pytest.raises(BlockingIOError):
        run_once(store, tmp_path)
    with pytest.raises(Interrupted):
        run_once(store, tmp_path, cut="after_submission")
    inbox = DurableInbox(store.postgres, IMAP)
    inbox.put(
        mail("<change@example.invalid>", "数量：3", "补充", reply="<display@example.invalid>")
    )
    with consumer(store, STAFF) as queue:
        assert queue.work_once()
    assert run_once(store, tmp_path)
    assert run_once(store, tmp_path)
    assert not run_once(store, tmp_path)
    assert store.detail(ident, "design")["review"]["estimated_total_cny"] == "3600.00"
    with closing(store.connect()) as db:
        assert [r[0] for r in db.execute("SELECT state FROM review_jobs ORDER BY id")] == [
            "superseded",
            "completed",
        ]


@pytest.mark.parametrize("cut", ["after_claim", "before_submit", "before_write", "after_write"])
def test_handoff(order, tmp_path, cut):
    from email_agent.durable.bridge import Interrupted
    from email_agent.purchase.worker import run_once

    store, ident = order
    with pytest.raises(Interrupted):
        run_once(store, tmp_path, cut=cut)
    with closing(store.connect()) as db:
        job = dict(db.execute("SELECT * FROM review_jobs").fetchone())
        marker = json.loads(job["result"])
        assert job["state"] == ("completed" if cut == "after_write" else "running")
    assert run_once(store, tmp_path) == (cut != "after_write")
    assert not run_once(store, tmp_path)
    with closing(store.connect()) as db:
        [done] = db.execute("SELECT * FROM review_jobs").fetchall()
        result = json.loads(done["result"])
        assert result["execution"] == marker["execution"] and result["calls"] == 3
        assert done["state"] == "completed"
    store.finish_review({**job, "version": 1}, result, claim=job["result"])
    row = store.detail(ident, "design")
    assert row["version"] == 2 and len(row["versions"]) == 2


def test_superseded_subscription(config, tmp_path):
    from email_agent.durable.bridge import Interrupted
    from email_agent.purchase.worker import run_once

    store = ProcurementStore(tmp_path / "unused.sqlite", model_review=True, postgres=config)
    inbox = DurableInbox(config, IMAP)
    inbox.put(
        mail(
            "<five@example.invalid>",
            "采购对象：绘图软件\n业务用途：设计\n席位数：5\n订阅期限：12个月\n每席位每月120元",
            "软件订阅申请",
        )
    )
    with consumer(store, STAFF) as queue:
        assert queue.work_once()
    [app] = store.inbox("design")
    ident = app["id"]
    with pytest.raises(Interrupted):
        run_once(store, tmp_path, cut="after_submission")
    inbox.put(
        mail("<eight@example.invalid>", "改成 8 席\n> 5 席", "补充", reply="<five@example.invalid>")
    )
    with consumer(store, STAFF) as queue:
        assert queue.work_once()
    assert run_once(store, tmp_path)
    assert run_once(store, tmp_path)
    assert not run_once(store, tmp_path)
    row = store.detail(ident, "design")
    assert row["version"] == 3 and row["review"]["estimated_total_cny"] == "11520.00"
    with closing(store.connect()) as db:
        old, new = db.execute("SELECT * FROM review_jobs ORDER BY id").fetchall()
        assert (old["state"], new["state"]) == ("superseded", "completed")
        prior = json.loads(old["result"])
        assert prior["review"]["estimated_total_cny"] == "7200.00"
        assert prior["result_version"] is None and prior["calls"] == 3
    client = create_app(
        store,
        {"boss": dict(department="design", password_hash=generate_password_hash("demo"))},
        lambda *a: pytest.fail(),
    ).test_client()
    client.get("/login")
    with client.session_transaction() as session:
        csrf = session["csrf"]
    assert (
        client.post("/login", data=dict(user="boss", password="demo", csrf=csrf)).status_code == 302
    )
    page = client.get(f"/requests/{ident}")
    assert all(
        s in page.text
        for s in (
            "旧建议已失效",
            prior["execution"],
            "7200.00",
            "11520.00",
            json.loads(new["result"])["execution"],
        )
    )


def test_resume_missing_policy(order, tmp_path):
    from email_agent.durable.bridge import Interrupted
    from email_agent.purchase.worker import run_once

    store, ident = order
    with pytest.raises(Interrupted):
        run_once(store, tmp_path, scenario="skip_policy", cut="after_submission")
    assert run_once(store, tmp_path, scenario="skip_policy")
    assert store.detail(ident, "design")["model_review"]["error"] == "MissingReads"


def test_resume_with_new_case(order, tmp_path):
    from email_agent.durable.bridge import Interrupted
    from email_agent.purchase.worker import run_once

    store, ident = order
    with pytest.raises(Interrupted):
        run_once(store, tmp_path, cut="after_submission")
    other = ProcurementStore(
        tmp_path / "unused.sqlite", model_review=False, postgres=store.postgres
    )
    case = other.intake(mail("<case@example.invalid>", BODY, "设备采购申请"), STAFF)
    other.decide(case, "design", "boss", 1, "approved")
    assert run_once(store, tmp_path)
    row = store.detail(ident, "design")
    assert row["model_review"]["state"] == "completed"
    assert row["review"]["execution_record"]["calls"] == 3
