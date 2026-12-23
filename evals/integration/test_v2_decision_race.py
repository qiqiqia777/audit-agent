"""Competing manager POSTs on SQLite and isolated Ubuntu PostgreSQL, with fake delivery."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from werkzeug.security import generate_password_hash

from email_agent.procurement import ProcurementStore, result_notice
from email_agent.procurement_web import create_app
from email_agent.purchase.worker import run_once
from evals.integration.test_procurement_consumer import STAFF, mail
from evals.integration.test_procurement_postgres import config as config


def test_opposite_decisions_one_notice(config, tmp_path, monkeypatch):
    store = ProcurementStore(
        tmp_path / "unused.sqlite", model_review=True, postgres=config, v2_intake=True
    )
    ident = store.intake(mail("<decision-race@test>"), STAFF)
    assert run_once(store, tmp_path)
    assert_one_notice(store, ident, monkeypatch)


def test_local_decision_race(tmp_path, monkeypatch):
    store = ProcurementStore(tmp_path / "race.sqlite", v2_intake=True)
    ident = store.intake(mail("<decision-race@test>"), STAFF)
    assert_one_notice(store, ident, monkeypatch)


def assert_one_notice(store, ident, monkeypatch):
    path = f"/requests/{ident}"
    version = store.detail(ident, "design")["version"]
    choices = {"alice": "approved", "bob": "rejected"}
    managers = {
        name: dict(department="design", password_hash=generate_password_hash("demo"))
        for name in choices
    }
    calls = []

    def deliver(record, body):
        calls.append((record["sender"], record["outbound_message_id"], body))

    app = create_app(store, managers, deliver)
    app.testing = True
    ready = Barrier(2, timeout=10)
    delivery_lock = store.delivery_lock

    def synchronized(*args, **kwargs):
        ready.wait()
        return delivery_lock(*args, **kwargs)

    monkeypatch.setattr(store, "delivery_lock", synchronized)

    def submit(name):
        client = app.test_client()
        client.get("/login")
        with client.session_transaction() as session:
            login = dict(user=name, password="demo", csrf=session["csrf"])
        assert client.post("/login", data=login).status_code == 302
        assert client.get(path).status_code == 200
        with client.session_transaction() as session:
            data = dict(csrf=session["csrf"], version=version, decision=choices[name])
        return name, client.post(path, data=data).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = dict(pool.map(submit, choices))
    assert sorted(responses.values()) == [302, 409]
    winner = next(name for name, code in responses.items() if code == 302)
    record = store.detail(ident, "design")
    assert record["decided_by"] == winner
    assert record["decision"] == choices[winner]
    assert record["notification_status"] == "sent"
    [attempt] = record["notification_attempts"]
    assert attempt["state"] == "sent"
    assert calls == [("fictional@example.invalid", attempt["message_id"], result_notice(record))]


def test_supplement_during_approval(config, tmp_path, monkeypatch):
    """Commit the employee edit after POST starts but before the decision transaction."""
    from threading import Event

    store = ProcurementStore(
        tmp_path / "unused.sqlite", model_review=True, postgres=config, v2_intake=True
    )
    ident = store.intake(mail("<original@test>"), STAFF)
    assert run_once(store, tmp_path)
    before = store.detail(ident, "design")
    assert before["review"]["estimated_total_cny"] == "7200.00"
    calls = []
    managers = {"boss": dict(department="design", password_hash=generate_password_hash("demo"))}
    app = create_app(store, managers, lambda *args: calls.append(args))
    app.testing = True
    entered, resume = Event(), Event()
    decide = store.decide

    def pause(*args):
        entered.set()
        assert resume.wait(10)
        return decide(*args)

    monkeypatch.setattr(store, "decide", pause)

    def approve():
        client = app.test_client()
        client.get("/login")
        with client.session_transaction() as session:
            login = dict(user="boss", password="demo", csrf=session["csrf"])
        assert client.post("/login", data=login).status_code == 302
        path = f"/requests/{ident}"
        assert client.get(path).status_code == 200
        with client.session_transaction() as session:
            data = dict(csrf=session["csrf"], version=before["version"], decision="approved")
        return client.post(path, data=data).status_code

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(approve)
        try:
            assert entered.wait(10)
            edit = mail("<edit@test>", "改成8席", f"采购申请 #{ident}", reply="<original@test>")
            assert store.intake(edit, STAFF) == ident
            changed = store.detail(ident, "design")
            assert changed["version"] == before["version"] + 1
            assert changed["materials"]["seats"] == 8
        finally:
            resume.set()
        assert pending.result(timeout=10) == 409
    assert store.detail(ident, "design") == changed
    assert run_once(store, tmp_path)
    after = store.detail(ident, "design")
    assert after["version"] == changed["version"] + 1
    assert after["review"]["estimated_total_cny"] == "11520.00"
    assert after["model_review"]["state"] == "completed"
    assert not after["decision"] and not after["notification_attempts"] and not calls
