"""P1-01 public workflow. Real PG and Node; every provider is scripted."""

import json
import pytest
from email_agent.procurement import ProcurementStore
from email_agent.procurement_consumer import consumer
from email_agent.procurement_ingress import DurableInbox
from email_agent.procurement_postgres import connect, initialize
from email_agent.purchase.receive import AgentIntake
from email_agent.purchase.worker import run_once
from evals.integration.test_procurement_consumer import STAFF, IMAP, mail
from evals.integration.test_procurement_postgres import config as config
from evals.deterministic.test_agent_intake import BODY, valid, proposal, scripted


@pytest.fixture
def env(config, tmp_path):
    store = ProcurementStore(
        tmp_path / "unused", model_review=True, v2_intake=True, postgres=config
    )
    return store, DurableInbox(config, IMAP)


def receive(env, root, event, data):
    store, inbox = env
    ident = inbox.put(event)
    assert inbox.put(event) == ident
    provider, calls = scripted(data)
    with consumer(store, STAFF, intake=AgentIntake(root, provider)) as worker:
        assert worker.work_once()
        assert not worker.work_once()
    with connect(store.postgres) as db:
        row = db.execute(
            "SELECT state,error,application_id,intake_record FROM inbound_events WHERE event_id=%s",
            (ident,),
        ).fetchone()
    return row, calls


def test_create_review_query_and_pause(env, tmp_path):
    store, _ = env
    row, calls = receive(env, tmp_path, mail("<agent@test>", BODY, "新同事"), valid())
    assert row[:2] == ("succeeded", None) and len(calls) == 2
    ident = row[2]
    assert run_once(store, tmp_path)
    detail = store.detail(ident, "design")
    assert detail["review"]["estimated_total_cny"] == "4320.00"
    assert detail["review"]["evidence"]["amount"] == "九十块"
    body = "改成六个账号，另外现在是什么状态？"
    data = proposal(body, ("seats", "6", "六个账号"), intent="update_materials")
    row, _ = receive(
        env,
        tmp_path,
        mail("<update@test>", body, "回复", reply="<agent@test>"),
        data | {"query_status": True},
    )
    assert json.loads(row[3])["status"]["version"] == 3
    assert run_once(store, tmp_path)
    assert store.detail(ident, "design")["review"]["estimated_total_cny"] == "6480.00"
    for action, text in [
        ("acknowledge", "明白了"),
        ("query_status", "进度如何？"),
        ("promise_supplement", "等我回来给你"),
    ]:
        row, _ = receive(
            env,
            tmp_path,
            mail(f"<{action}@test>", text, "回复", reply="<agent@test>"),
            proposal(text, intent=action),
        )
        assert row[0] == "succeeded"
        assert store.detail(ident, "design")["version"] == 4
    text = "金额有误，暂停"
    row, _ = receive(
        env,
        tmp_path,
        mail("<pause@test>", text, "回复", reply="<update@test>"),
        proposal(text, intent="needs_clarification"),
    )
    assert row[0] == "manual" and store.detail(ident, "design")["intake_pending"]
    with pytest.raises(ValueError, match="核对"):
        store.decide(ident, "design", "boss", 4, "approved")
    assert store.pending_intake("sales") == []
    [task] = store.pending_intake("design")
    with pytest.raises(ValueError):
        store.resolve_intake("sales", "other", task["event_id"], task["attempts"], "test")
    store.resolve_intake("design", "demo", task["event_id"], task["attempts"], "已核对")
    assert not store.pending_intake("design")
    assert not store.detail(ident, "design")["notification_attempts"]


@pytest.mark.parametrize("text", ["四个人一起算的", "五个人一起算的"])
def test_answer_bound_question(env, tmp_path, text):
    store, _ = env
    data = valid()
    data["fields"].pop()
    body = BODY.replace("每人", "")
    data["intent_quote"] = body
    row, _ = receive(env, tmp_path, mail("<agent@test>", body, "新同事"), data)
    ident = row[2]
    assert run_once(store, tmp_path)
    [draft] = store.followups(ident, "design", 0)
    message = store.claim_followup(ident, "design", draft["id"])
    store.finish_followup(draft["id"], "sent", 100, 172800)
    [attempt] = store.followups(ident, "design", 0)[0]["attempts"]
    row, _ = receive(
        env,
        tmp_path,
        mail("<answer@test>", text, "回复", reply=message["message_id"]),
        proposal(
            text,
            ("price_basis", "all_seats", text if text.startswith("四") else "一起算"),
            intent="answer_question",
            question_id=attempt["id"],
        ),
    )
    if text.startswith("五"):
        assert row[:2] == ("manual", "QuoteScopeMismatch")
        assert not run_once(store, tmp_path)
        detail = store.detail(ident, "design")
        assert detail["intake_pending"] and "price_basis" not in detail["materials"]
        assert detail["review"]["estimated_total_cny"] is None
        return
    assert row[0] == "succeeded"
    assert run_once(store, tmp_path)
    detail = store.detail(ident, "design")
    assert detail["review"]["estimated_total_cny"] == "1080.00"
    assert detail["review"]["evidence"]["price_basis"].endswith(text)
    assert not detail["decision"]


@pytest.mark.parametrize("by_subject", [False, True])
def test_approval_sees_queued_price_dispute_before_consumer_claim(env, tmp_path, by_subject):
    store, inbox = env
    row, _ = receive(env, tmp_path, mail("<a@test>", BODY, "申请A"), valid())
    ident = row[2]
    assert run_once(store, tmp_path)
    version = store.detail(ident, "design")["version"]
    inbox.put(mail("<foreign@test>", "暂停审批", f"申请 #{ident}", sender="other@example.invalid"))
    inbox.put(mail("<different@test>", "请购买设备", "另一份申请"))
    assert not store.detail(ident, "design")["intake_pending"]
    subject, reply = (f"申请 #{ident}", "") if by_subject else ("回复", "<a@test>")
    inbox.put(mail("<hold@test>", "金额有误，请暂停审批", subject, reply=reply))
    assert store.detail(ident, "design")["intake_pending"]
    with pytest.raises(ValueError, match="核对"):
        store.decide(ident, "design", "boss", version, "approved")
    detail = store.detail(ident, "design")
    assert not detail["decision"] and not detail["notification_attempts"]


def test_queued_acknowledgement_releases_hold_after_processing(env, tmp_path):
    store, inbox = env
    row, _ = receive(env, tmp_path, mail("<first@test>", BODY, "新同事"), valid())
    ident = row[2]
    assert run_once(store, tmp_path)
    before = store.detail(ident, "design")
    reply = mail("<ack@test>", "收到", "回复", reply="<first@test>")
    inbox.put(reply)
    assert store.detail(ident, "design")["intake_pending"]
    receive(env, tmp_path, reply, proposal("收到", intent="acknowledge"))
    after = store.detail(ident, "design")
    assert not after["intake_pending"] and after["version"] == before["version"]
    assert after["materials"] == before["materials"]


def test_isolation(env, tmp_path):
    store, _ = env
    row, _ = receive(env, tmp_path, mail("<start@test>", BODY, "需求"), valid())
    ident = row[2]
    row, calls = receive(
        env,
        tmp_path,
        mail("<other@test>", BODY, "回复", reply="<start@test>", sender="other@example.invalid"),
        valid(),
    )
    assert row[0] == "manual" and not calls
    assert store.detail(ident, "design")["version"] == 1


def test_lost_commit_replays_without_provider(env, tmp_path, monkeypatch):
    store, inbox = env
    inbox.put(mail("<replay@test>", BODY, "新同事"))
    provider, calls = scripted(valid())
    agent = AgentIntake(tmp_path, provider)
    commit = agent.commit

    def fail(*args):
        commit(*args)
        raise RuntimeError("cut")

    with consumer(store, STAFF, intake=agent, retry_delay=0) as queue:
        monkeypatch.setattr(agent, "commit", fail)
        with pytest.raises(RuntimeError, match="cut"):
            queue.work_once()
        assert not store.inbox("design")
    with consumer(store, STAFF, intake=AgentIntake(tmp_path, provider)) as queue:
        assert queue.work_once()
        assert not queue.work_once()
    assert len(calls) == 2
    assert len(store.inbox("design")) == 1


def test_v5_upgrade_preserves_events(env, config):
    _, inbox = env
    event = inbox.put(mail("<prior@test>"))
    with connect(config) as db:
        db.execute("ALTER TABLE inbound_events DROP COLUMN intake_record")
        db.execute("UPDATE procurement_schema_version SET version=5")
    assert initialize(config) == initialize(config) == 6
    with connect(config) as db:
        assert db.execute("SELECT event_id,intake_record FROM inbound_events").fetchone() == (
            event,
            None,
        )


def test_busy_retry(env, tmp_path):
    from email_agent.durable.bridge import model_owner

    store, inbox = env
    first, _ = receive(env, tmp_path, mail("<earlier@test>", BODY, "新同事"), valid())
    inbox.put(mail("<busy@test>", BODY, "新同事"))
    provider, calls = scripted(valid())
    with consumer(store, STAFF, intake=AgentIntake(tmp_path, provider)) as queue:
        with model_owner(store.postgres):
            assert not queue.work_once()
        assert not calls
        with connect(store.postgres) as db:
            assert db.execute(
                "SELECT state,attempts,intake_record FROM inbound_events WHERE state='retry'"
            ).fetchone() == (
                "retry",
                0,
                None,
            )
            db.execute("UPDATE inbound_events SET next_attempt_at=0 WHERE state='retry'")
        assert run_once(store, tmp_path)
        assert store.detail(first[2], "design")["version"] == 2
        assert queue.work_once()
    assert len(calls) == 2 and len(store.inbox("design")) == 2


def test_stale_snapshot(env, tmp_path, monkeypatch):
    store, inbox = env
    row, _ = receive(env, tmp_path, mail("<first@test>", BODY, "新同事"), valid())
    ident = row[2]
    body = "改成六个账号"
    inbox.put(mail("<late@test>", body, "回复", reply="<first@test>"))
    provider, calls = scripted(proposal(body, ("seats", "6", "六个"), intent="update_materials"))
    agent = AgentIntake(tmp_path, provider)
    original = agent.process

    def race(*args):
        result = original(*args)
        assert run_once(store, tmp_path)
        return result

    monkeypatch.setattr(agent, "process", race)
    with consumer(store, STAFF, intake=agent) as queue:
        assert queue.work_once()
    detail = store.detail(ident, "design")
    assert detail["materials"]["seats"] == 4 and detail["intake_pending"]
    with connect(store.postgres) as db:
        error, audit = db.execute(
            "SELECT error,intake_record FROM inbound_events WHERE state='manual'"
        ).fetchone()
        assert error == "IntakeSnapshotChanged" and json.loads(audit)["calls"] == len(calls) == 2


def test_withdrawal_and_automatic_reply(env, tmp_path):
    store, _ = env
    row, _ = receive(env, tmp_path, mail("<new@test>", BODY, "新同事"), valid())
    ident = row[2]
    assert run_once(store, tmp_path)
    body = "请撤回申请"
    data = proposal(body, intent="request_withdrawal")
    auto = mail("<auto@test>", body, "自动回复：请撤回", reply="<new@test>")
    row, calls = receive(env, tmp_path, auto, data)
    assert not calls and row[0] == "succeeded"
    assert store.detail(ident, "design")["version"] == 2
    row, _ = receive(env, tmp_path, mail("<cancel@test>", body, "回复", reply="<new@test>"), data)
    assert row[0] == "succeeded"
    assert run_once(store, tmp_path)
    detail = store.detail(ident, "design")
    assert detail["review"]["withdrawal_requested"]
    with pytest.raises(ValueError, match="撤回"):
        store.decide(ident, "design", "boss", detail["version"], "approved")
