"""Single isolated V2 worker trial. The controller supplies only model replies."""

from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from email_agent.durable.provider import Provider
from email_agent.procurement import ProcurementStore
from email_agent.purchase.worker import run_once
from evals.integration.test_procurement_consumer import STAFF, mail
from evals.integration.test_procurement_postgres import config

BODY = "申请订阅冰川软件用于虚构样图，4席，期限6个月，每席位每月90元，报价360元"


def request(args):
    print(json.dumps({"request": args}), flush=True)
    return json.loads(input())


def exercise(cfg, root):
    store = ProcurementStore(root / "unused", postgres=cfg, model_review=True, v2_intake=True)
    ident = store.intake(mail("<p0-07@test.invalid>", BODY, "设计组"), STAFF)
    provider = Provider("deepseek-v4-flash", request)
    assert run_once(store, root, provider=provider, budget=6)
    row = store.detail(ident, "design")
    assert row["model_review"]["state"] == "completed", row["model_review"]["error"]
    review = row["review"]
    assert review["estimated_total_cny"] is None
    assert "price_basis" not in row["materials"] and "amount" not in row["materials"]
    assert row["materials"]["seats"] == 4
    assert not row["decision"] and not row["notification_attempts"]
    assert "冲突" in store.followups(ident, "design", 0)[0]["body"]
    assert not run_once(store, root, provider=provider, budget=6)
    record = review["execution_record"]
    return dict(calls=record["calls"], status=review["status"], tools=record["tools"],
                total=review["estimated_total_cny"], version=row["version"])


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    with closing(config.__wrapped__()) as fixture, TemporaryDirectory() as tmp:
        summary = exercise(next(fixture), Path(tmp))
    print(json.dumps({"result": summary}), flush=True)
