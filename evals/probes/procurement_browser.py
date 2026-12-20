"""Opt-in browser verification with synthetic records and no SMTP transport.

Run explicitly with pytest -s. The server closes after the approved page renders
or after four minutes. This module is outside normal test discovery.
"""

import time

from flask import request
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

from email_agent.procurement import ProcurementStore
from email_agent.procurement_web import create_app
from email_agent.purchase.worker import run_once
from email_agent.purchase.waits import reconcile
from evals.integration.test_procurement_consumer import STAFF, mail
from evals.integration.test_procurement_postgres import config as config
from evals.integration.test_v2_review import BODY


def test_browser(config, tmp_path):
    store = ProcurementStore(
        tmp_path / "unused.sqlite", model_review=True, postgres=config, v2_intake=True
    )
    short = store.intake(mail("<scope@test>", "席位数：3\n报价：600元"), STAFF)
    assert run_once(store, tmp_path)
    [draft] = store.followups(short, "design", time.time())
    attempt = store.claim_followup(short, "design", draft["id"])
    store.finish_followup(draft["id"], "sent", time.time() - 86400, 172800)
    assert reconcile(store, tmp_path)
    assert (
        store.intake(mail("<reply@test>", "合计", "回复", reply=attempt["message_id"]), STAFF)
        == short
    )
    assert reconcile(store, tmp_path)
    assert run_once(store, tmp_path)
    ready = store.intake(mail("<display@test>", BODY, "设备采购申请"), STAFF)
    assert run_once(store, tmp_path)
    assert reconcile(store, tmp_path)
    simulated = []

    def transport(row, body):
        simulated.append((row["id"], row["sender"]))

    app = create_app(
        store,
        {"design": dict(department="design", password_hash=generate_password_hash("demo"))},
        transport,
    )
    viewed = set()

    @app.after_request
    def observed(response):
        response.headers["X-Procurement-Fixture"] = "v2-12-simulated"
        if request.method == "GET" and response.status_code == 200:
            if request.path == f"/requests/{short}" and "回复：合计" in response.get_data(
                as_text=True
            ):
                viewed.add("scope")
            if (
                simulated
                and request.path == f"/requests/{ready}"
                and "已批准 · design ·" in response.get_data(as_text=True)
            ):
                viewed.add("approved")
        return response

    with make_server("127.0.0.1", 0, app) as server:
        server.timeout = 1
        print(f"http://127.0.0.1:{server.server_port}/login", flush=True)
        end = time.monotonic() + 240
        while len(viewed) < 2 and time.monotonic() < end:
            server.handle_request()
    assert viewed == {"scope", "approved"}
    assert simulated == [(ready, "fictional@example.invalid")]
    assert not store.detail(short, "design")["decision"]
    assert store.detail(ready, "design")["decision"] == "approved"
    assert reconcile(store, tmp_path)
    assert not reconcile(store, tmp_path)
