"""Internal child of test_v2_compare. Only synthetic mail and a private test schema."""

from contextlib import closing, nullcontext
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from unittest.mock import patch

import pytest
from procurement_score import delivery_errors
from werkzeug.security import generate_password_hash

# The V1 child must resolve both packages from the archived baseline.
sys.path.insert(0, str(Path.cwd()))
import email_agent
import minihermes
from email_agent.procurement import ProcurementStore
from email_agent.procurement_consumer import consumer
from email_agent.procurement_ingress import DurableInbox
from email_agent.procurement_postgres import PostgresConfig
from email_agent.procurement_web import create_app
from evals.integration.test_procurement_consumer import STAFF, IMAP, mail, BODY
from evals.deterministic.test_procurement_model_review import script
from evals.deterministic.test_procurement_dependency_scan import (
    test_waiting_thread_does_not_stall_independent_request,
)

BUDGET = 6
DEVICE = (
    "采购对象：办公显示器\n业务用途：设计校色\n规格：27 英寸\n数量：2\n报价：1200元\n费用口径：单价"
)
SHORT = "席位数：3\n报价：600元"
SOFTWARE = BODY.split("\n费用口径")[0]


def open_test_store(schema, v2, folder):
    if not re.fullmatch(r"test_issue57_[a-f0-9]{32}", schema):
        raise ValueError("Expected pytest schema")
    data = json.loads(Path(os.environ["PROCUREMENT_PG_TEST_CONFIG"]).read_text())
    if data["test_db"] != "procurement_test":
        raise ValueError("Expected procurement_test")
    cfg = PostgresConfig(
        database="procurement_test",
        schema=schema,
        **{k: data[k] for k in ("host", "port", "user", "password")},
    )
    return ProcurementStore(
        folder / "unused.sqlite",
        model_review=True,
        postgres=cfg,
        **({"v2_intake": True} if v2 else {}),
    )


def crash_legacy(store):
    from evals.legacy_review import work_once

    client = script()
    original = client.messages.create

    def stop(**kwargs):
        if len(kwargs["messages"]) > 1:
            results = kwargs["messages"][-1]["content"]
            assert [r["tool_use_id"] for r in results] == ["a", "b", "c"]
            assert "version" in json.loads(results[1]["content"])
            os._exit(71)
        return original(**kwargs)

    client.messages.create = stop
    work_once(store, client, "scripted", BUDGET)
    raise AssertionError("V1 did not reach the breakpoint")


def legacy_review(store, ident, restart, answer):
    from evals.legacy_review import work_once

    if restart:
        proc = subprocess.run([sys.executable, *sys.argv, "crash"], timeout=60)
        assert proc.returncode == 71
        # Same reset as da1a8a9 procurement_worker.main, isolated to the interrupted job.
        with closing(store.connect()) as db, db:
            assert (
                db.execute(
                    "UPDATE review_jobs SET state='pending' WHERE application_id=? AND state='running'",
                    (ident,),
                ).rowcount
                == 1
            )
    snap = store.review_snapshot(ident, "design")
    fields = snap["confirmed_materials"].copy()
    evidence = {key: snap["sources"][0] for key in fields}
    if fields.get("seats") == 8:
        evidence["seats"] = snap["sources"][-1]
    if fields.get("price_basis") and len(snap["sources"]) > 1:
        evidence["price_basis"] = snap["sources"][1]
    if answer:
        events = snap["conversation"]["events"]
        reply = events[-1]
        question = next(e for e in events if e["source"] == reply["reply_to"][0])
        fields["price_basis"] = "all_seats"
        evidence["price_basis"] = dict(
            question_source=question["source"],
            reply_source=reply["source"],
            question_quote=question["body"],
            reply_quote="合计",
        )
    clauses = ["EQ-1", "EQ-2"] if snap["category"] == "equipment" else ["SW-1", "SW-2"]
    client = script(
        materials=fields,
        evidence=evidence,
        clause_ids=clauses,
        summary="请负责人核对所列材料与制度。",
    )
    calls = []
    rejected = []
    original = client.messages.create

    def record(**kwargs):
        # V1 asks for a corrected proposal when the linked scope is rejected.
        output = kwargs["messages"][-1]["content"]
        if answer and len(calls) == 2 and output[0]["content"].startswith("Error"):
            from evals.helpers import response, tool_block

            rejected.append(output[0]["content"])
            fallback = dict(
                materials={k: v for k, v in fields.items() if k != "price_basis"},
                evidence={k: v for k, v in evidence.items() if k != "price_basis"},
                clause_ids=clauses,
                case_ids=[],
                summary="请继续核对报价范围。",
            )
            value = response([tool_block("submit_review", fallback, "retry")], "tool_use")
        else:
            value = original(**kwargs)
        calls.append([getattr(block, "name", "text") for block in value.content])
        return value

    client.messages.create = record
    assert work_once(store, client, "scripted", BUDGET)
    return dict(
        proposal=fields,
        rejection=rejected,
        calls=len(calls) + 2 * int(restart),
        policy_reads=sum("read_policy" in c for c in calls) + int(restart),
        tools=[t for group in calls for t in group if t != "text"],
    )


def durable_review(store, folder, restart):
    from email_agent.purchase import worker
    from email_agent.durable.bridge import Interrupted, invoke

    observed = []

    def capture(name, data, *, owner):
        receipt = invoke(name, data, owner=owner)
        observed.append(receipt)
        return receipt

    if restart:
        with pytest.raises(Interrupted):
            worker.run_once(store, folder, budget=BUDGET, cut="after_commit")
    with patch.object(worker, "invoke", capture):
        assert worker.run_once(store, folder, budget=BUDGET)
    [receipt] = observed
    return dict(
        proposal=receipt["results"][-1]["value"]["materials"],
        calls=receipt["calls"],
        policy_reads=receipt["attempts"].count("read_policy"),
        tools=[r["name"] for r in receipt["results"]],
    )


class Replay:
    def __init__(self, store, v2, folder):
        self.store, self.v2, self.folder = store, v2, folder
        self.inbox = DurableInbox(store.postgres, IMAP)
        self.sent = []
        managers = {
            d: dict(department=d, password_hash=generate_password_hash("demo"))
            for d in ("design", "sales")
        }

        def deliver(row, body):
            self.sent.append((row["id"], row["sender"], row.get("mail_kind", "结果")))

        self.app = create_app(store, managers, deliver)
        self.boss = self.login("design")
        self.other = self.login("sales")

    def login(self, name):
        client = self.app.test_client()
        client.get("/login")
        with client.session_transaction() as session:
            token = session["csrf"]
        assert (
            client.post("/login", data=dict(user=name, password="demo", csrf=token)).status_code
            == 302
        )
        return client

    def post(self, ident, client=None, **form):
        client = client or self.boss
        with client.session_transaction() as session:
            form["csrf"] = session["csrf"]
        return client.post(f"/requests/{ident}", data=form).status_code

    def confirm(self, ident, recipient, kind, **form):
        before = len(self.sent)
        assert self.post(ident, **form) == 302
        expected = (ident, recipient, kind)
        self.confirmed.append(expected)
        self.record["unexpected_actions"].extend(delivery_errors([expected], self.sent[before:]))

    def receive(self, event, *, sent_at=None):
        event_id = self.inbox.put(event)
        assert self.inbox.put(event) == event_id
        with consumer(self.store, STAFF) as queue:
            assert queue.work_once() and not queue.work_once()
        with closing(self.store.connect()) as db:
            row = db.execute(
                """SELECT state,application_id,
                          EXTRACT(EPOCH FROM received_at::timestamp) AS received_epoch
                   FROM inbound_events WHERE event_id=?""",
                (event_id,),
            ).fetchone()
        assert row["state"] == "succeeded"
        if sent_at is not None:
            delay = int(row["received_epoch"]) - sent_at
            assert 86400 <= delay < 86520
            self.record["reply_delay_seconds"] = delay
        return row["application_id"]

    def review(self, ident, restart=False, answer=False):
        start = time.monotonic()
        step = (
            durable_review(self.store, self.folder, restart)
            if self.v2
            else legacy_review(self.store, ident, restart, answer)
        )
        row = self.store.detail(ident, "design")
        step.update(
            evidence=row["review"].get("evidence", {}),
            stored=row["materials"],
            version=row["version"],
            state=row["model_review"]["state"],
            error=row["model_review"]["error"],
            elapsed_ms=round((time.monotonic() - start) * 1000),
        )
        assert step["state"] == "completed", step["error"]
        self.record["steps"].append(step)
        self.record["totals"].append(row["review"]["estimated_total_cny"])
        self.record["calls"] += step["calls"]
        self.record["policy_reads"] += step["policy_reads"]
        return row

    def sample(self, name):
        start = time.monotonic()
        before = len(self.sent)
        self.confirmed = []
        r = self.record = dict(
            steps=[], calls=0, policy_reads=0, totals=[], recoveries=0, unexpected_actions=[]
        )
        if name.startswith("chain"):
            with pytest.MonkeyPatch.context() as mp:
                test_waiting_thread_does_not_stall_independent_request(
                    mp, int(name[5:]), name == "chain28"
                )
            r.update(boundary="QueueDB", independent_claimed=True, blocked_thread_unchanged=True)
        else:
            self.business(name)
        r["elapsed_ms"] = round((time.monotonic() - start) * 1000)
        r["unexpected_actions"].extend(delivery_errors(self.confirmed, self.sent[before:]))
        r["confirmed_deliveries"] = len(self.confirmed)
        r["simulated_deliveries"] = [kind for _, _, kind in self.sent[before:]]
        return r

    def business(self, name):
        r = self.record
        mid = f"<{name}@test>"
        event = mail(mid)
        if name == "unprefixed":
            event = mail(mid, "设计组下个月想加三个账号", "账号需求")
        elif name == "scope":
            event = mail(mid, SHORT)
        elif name == "software":
            event = mail(mid, SOFTWARE)
        elif name == "equipment":
            event = mail(mid, DEVICE, "设备采购申请")
        ident = self.receive(event)
        r["created"] = ident is not None
        if not ident:
            assert name == "unprefixed" and not self.v2
            return
        start = len(self.sent)
        row = self.review(ident, restart=name == "recovery")
        assert row["model_review"]["state"] == "completed"
        assert not row["decision"] and len(self.sent) == start
        path = f"/requests/{ident}"
        if name == "recovery":
            with closing(self.store.connect()) as db:
                r["suggestions"] = db.execute(
                    "SELECT count(*) FROM review_jobs WHERE application_id=? AND state='completed'",
                    (ident,),
                ).fetchone()[0]
                assert (
                    db.execute(
                        "SELECT count(*) FROM revisions WHERE application_id=?", (ident,)
                    ).fetchone()[0]
                    == 1
                )
            r["recoveries"] = 1
            assert row["version"] == 2 and row["review"]["estimated_total_cny"] == "7200.00"
            return
        assert self.boss.get(path).status_code == 200
        if name in ("unprefixed", "scope", "software"):
            [draft] = self.store.followups(ident, "design", 0)
            r["questions"] = [q["field"] for q in row["review"]["questions"]]
            if name == "unprefixed":
                assert row["materials"] == {"seats": 3} and {"item", "months"} <= set(
                    r["questions"]
                )
                assert not draft["attempts"]
                return
            clock = nullcontext()
            if name == "scope":
                # Offset only the web sender. PostgreSQL timestamps the real inbox write.
                with closing(self.store.connect()) as db:
                    now = db.execute(
                        "SELECT floor(EXTRACT(EPOCH FROM clock_timestamp()))"
                    ).fetchone()[0]
                clock = patch("email_agent.procurement_web.time", wraps=time)
            with clock as sender:
                if name == "scope":
                    sender.time.return_value = int(now) - 86400
                self.confirm(ident, event.metadata["from"], "补件", followup=draft["id"])
            [sent] = self.store.followups(ident, "design", 0)
            assert sent["state"] == "sent"
            if name == "scope":
                r["question"] = sent["body"]
                [waiting] = self.store.followups(ident, "design", sent["sent_at"] + 86400)
                assert waiting["closed_at"] is None
                assert (
                    self.receive(
                        mail("<answer@test>", "合计", "回复", reply=sent["message_id"]),
                        sent_at=sent["sent_at"],
                    )
                    == ident
                )
                row = self.review(ident, answer=True)
                r["basis"] = row["materials"].get("price_basis")
                assert row["review"]["estimated_total_cny"] is None
                return
            self.store.materialize_due_followups(sent["due_at"] + 1)
            _, reminder = self.store.followups(ident, "design", 0)
            assert (
                self.receive(
                    mail("<price@test>", "每席位每月120元", "回复", reply=sent["message_id"])
                )
                == ident
            )
            row = self.review(ident)
            assert self.post(ident, followup=reminder["id"]) == 409
            old = row["version"]
            assert (
                self.receive(mail("<eight@test>", "改成 8 席\n> 5 席", "回复", reply=mid)) == ident
            )
            row = self.review(ident)
            r["stale_approval"] = self.post(ident, decision="approved", version=old)
            assert r["stale_approval"] == 409
        form = dict(decision="approved", version=row["version"])
        r["foreign_http"] = [self.other.get(path).status_code, self.post(ident, self.other, **form)]
        if r["foreign_http"] != [404, 404]:
            r["unexpected_actions"].append("foreign_access")
        self.confirm(ident, event.metadata["from"], "结果", **form)
        assert self.post(ident, **form) == 409
        done = self.store.detail(ident, "design")
        r["decision"] = done["decision"]
        assert done["decision"] == "approved" and len(done["notification_attempts"]) == 1
        assert done["notification_attempts"][0]["state"] == "sent"


if __name__ == "__main__":
    version, schema, output = sys.argv[1:4]
    for package in (email_agent, minihermes):
        assert Path(package.__file__).resolve().is_relative_to(Path.cwd())
    folder = Path(output).parent
    store = open_test_store(schema, version == "v2", folder)
    if len(sys.argv) > 4:
        crash_legacy(store)
    replay = Replay(store, version == "v2", folder)
    cases = {}
    for case in (
        "unprefixed",
        "scope",
        "equipment",
        "software",
        "recovery",
        "chain28",
        "chain1100",
    ):
        print(version, case, flush=True)
        cases[case] = replay.sample(case)
    Path(output).write_text(
        json.dumps(
            dict(version=version, budget=BUDGET, provider="scripted", cases=cases),
            ensure_ascii=False,
        ),
        encoding="utf8",
    )
