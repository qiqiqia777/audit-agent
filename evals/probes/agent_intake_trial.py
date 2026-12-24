"""Isolated PG trial. Controller sends fictional mail and model replies only."""

from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from email_agent.durable.provider import Provider
from email_agent.procurement import ProcurementStore
from email_agent.procurement_consumer import consumer
from email_agent.procurement_ingress import DurableInbox
from email_agent.procurement_postgres import connect
from email_agent.purchase.receive import AgentIntake
from email_agent.purchase.worker import run_once
from evals.integration.test_procurement_consumer import BODY, IMAP, STAFF, mail
from evals.integration.test_procurement_postgres import config


def request(args):
    print(json.dumps({"request": args}), flush=True)
    return json.loads(input())


def trial(cfg, root, index, body):
    store = ProcurementStore(root / "unused", postgres=cfg, model_review=True, v2_intake=True)
    ref = ""
    if 3 <= index <= 9:
        ref = "<seed@test.invalid>"
        seed = BODY.split("\n费用口径")[0] if index == 7 else BODY
        ident = store.intake(mail(ref, seed), STAFF)
        assert run_once(store, root)
        if index == 7:
            [draft] = store.followups(ident, "design", 0)
            ref = store.claim_followup(ident, "design", draft["id"])["message_id"]
            store.finish_followup(draft["id"], "sent", 100, 172800)

    inbox = DurableInbox(cfg, IMAP)
    event = inbox.put(mail(f"<intake-{index}@test.invalid>", body, "员工来信", reply=ref))
    agent = AgentIntake(root, Provider("deepseek-v4-flash", request), budget=4)
    with consumer(store, STAFF, intake=agent) as queue:
        assert queue.work_once()
        assert not queue.work_once()
    with connect(cfg) as db:
        state, error, app, record = db.execute(
            "SELECT state,error,application_id,intake_record FROM inbound_events WHERE event_id=%s",
            (event,),
        ).fetchone()
    result = dict(state=state, error=error, proposal=json.loads(record or "{}").get("proposal"))
    if app:
        run_once(store, root)
        row = store.detail(app, "design")
        assert not row["decision"] and not row["notification_attempts"]
        result.update(
            materials=row["materials"],
            version=row["version"],
            review=row["model_review"]["state"],
            pending=row["intake_pending"],
            withdrawal=bool(row["review"].get("withdrawal_requested")),
        )
    return result


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    while (case := input().strip()) != "done":
        with closing(config.__wrapped__()) as fixture, TemporaryDirectory() as tmp:
            result = trial(next(fixture), Path(tmp), *json.loads(case))
        print(json.dumps({"result": result}), flush=True)
