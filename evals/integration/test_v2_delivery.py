"""V2-11 PostgreSQL and HTTP; every transport outcome is simulated."""

import smtplib

import pytest
from werkzeug.security import generate_password_hash

from email_agent.procurement import ProcurementStore
from email_agent.procurement_web import create_app
from email_agent.purchase.waits import reconcile
from email_agent.purchase.worker import run_once
from evals.integration.test_procurement_consumer import STAFF, mail
from evals.integration.test_procurement_postgres import config as config


@pytest.mark.parametrize("kind", ["followup", "notification"])
def test_unknown_then_refused_then_sent(config, tmp_path, kind):
    store = ProcurementStore(
        tmp_path / "unused.sqlite", model_review=True, postgres=config, v2_intake=True
    )
    request = mail("<delivery@test>")
    followup = kind == "followup"
    if followup:
        request.metadata["email_thread"] = "席位数：5"
    ident = store.intake(request, STAFF)
    assert run_once(store, tmp_path)
    calls = []

    def transport(record, body):
        calls.append((record["sender"], body, record["outbound_message_id"]))
        if len(calls) == 1:
            raise ConnectionResetError()
        if len(calls) == 2:
            raise smtplib.SMTPRecipientsRefused({record["sender"]: (550, b"refused")})

    client = create_app(
        store,
        {"boss": dict(department="design", password_hash=generate_password_hash("demo"))},
        transport,
    ).test_client()
    client.get("/login")
    with client.session_transaction() as session:
        token = session["csrf"]
    assert (
        client.post("/login", data=dict(user="boss", password="demo", csrf=token)).status_code
        == 302
    )
    with client.session_transaction() as session:
        csrf = session["csrf"]
    path = f"/requests/{ident}"
    assert client.get(path).status_code == 200
    if followup:
        [draft] = store.followups(ident, "design", 0)
        first = dict(followup=draft["id"])
    else:
        first = dict(decision="approved", version=2)

    def attempts():
        if followup:
            return store.followups(ident, "design", 0)[0]["attempts"]
        return store.detail(ident, "design")["notification_attempts"]

    def post(data):
        return client.post(path, data=dict(csrf=csrf, **data)).status_code

    def retry(attempt):
        if followup:
            return dict(followup=draft["id"], followup_attempt=attempt)
        return dict(retry="yes", attempt=attempt)

    assert post(first) == 302
    [unknown] = attempts()
    assert unknown["state"] == "unknown"
    assert reconcile(store, tmp_path) == (not followup)
    assert not reconcile(store, tmp_path)
    assert post(retry(unknown["id"])) == 409
    if followup:
        verify = dict(verify_followup=draft["id"], followup_attempt=unknown["id"], delivered="no")
        assert store.followups(ident, "design", 0)[0]["due_at"] is None
    else:
        verify = dict(verify="no", attempt=unknown["id"])
    assert post(dict(**verify, note="")) == 409
    assert post(dict(**verify, note="模拟收件箱核对未送达")) == 302
    assert len(calls) == 1
    assert post(retry(unknown["id"])) == 302
    checked, refused = attempts()
    assert (
        checked["verified_by"] == "boss" and checked["verification_note"] == "模拟收件箱核对未送达"
    )
    assert refused["state"] == "failed"
    assert post(retry(unknown["id"])) == 409
    assert post(retry(refused["id"])) == 302
    assert post(retry(refused["id"])) == 409
    assert [a["state"] for a in attempts()] == ["failed", "failed", "sent"]
    assert len(calls) == 3 and len({c[2] for c in calls}) == 3
    assert {c[:2] for c in calls} == {("fictional@example.invalid", calls[0][1])}
    assert reconcile(store, tmp_path) == followup
    assert store.detail(ident, "design")["decision"] == (None if followup else "approved")
