"""Run explicitly with python -m pytest from each isolated source tree."""

from contextlib import nullcontext
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate
from pathlib import Path


from imap_tools import MailMessage

from evals.integration.test_procurement_postgres import config as config

USER = "employee@example.invalid"
BODY = "虚构测试，无需处理。设计组申请采购设计软件订阅，年费7200元。"


class Snapshot:
    def uidvalidity(self):
        return 2

    def uids(self):
        return ["8"]

    def fetch(self, criteria, *, mark_seen):
        assert not mark_seen
        msg = EmailMessage()
        msg["From"] = msg["To"] = USER
        msg["Subject"] = "软件订阅申请 [" + "a" * 32 + "]"
        msg["X-Audit-Message-ID"] = "<v2-" + "a" * 32 + "@example.invalid>"
        msg["Message-ID"] = "<rewritten@test>"
        msg["Date"] = formatdate(1797822000)
        msg.set_content(BODY)
        return [MailMessage([(b"1 (UID 8 BODY[] {500}", msg.as_bytes())])]


def test_mime_review(config, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parent))
    import procurement_compare as pair
    from email_agent.procurement_postgres import connect
    from email_agent.sources.imap_poller import ImapPoller

    assert Path(pair.email_agent.__file__).resolve().is_relative_to(Path.cwd())
    v2 = (Path.cwd() / "email_agent/purchase/worker.py").is_file()
    store = pair.open_test_store(config.schema, v2, tmp_path)

    def poll(key):
        folder = tmp_path / key
        folder.mkdir(exist_ok=True)
        return ImapPoller(
            pair.DurableInbox(config, pair.IMAP),
            pair.IMAP,
            folder,
            startup_time=datetime.fromtimestamp(1797822000),
            client_factory=lambda: nullcontext(Snapshot()),
        ).poll_once()

    assert poll("initial") == 1
    with pair.consumer(store, {USER: "design"}) as queue:
        assert queue.work_once()
    with connect(config) as db:
        [(ident, sender, dept)] = db.execute("SELECT id,sender,department FROM applications")
        assert (sender, dept) == (USER, "design")
    assert store.detail(ident, "design")["version"] == 1
    step = (
        pair.durable_review(store, tmp_path, False)
        if v2
        else pair.legacy_review(store, ident, False, False)
    )
    row = store.detail(ident, "design")
    print("V2" if v2 else "V1", step["calls"], row["model_review"]["state"])
    assert row["model_review"]["state"] == "completed"
    assert 0 < step["calls"] <= pair.BUDGET
    expected = {"amount": "7200", "billing_period": "yearly"} if v2 else {}
    review = row["review"]
    assert step["proposal"] == row["materials"] == review["materials"] == expected
    assert {k: v.strip() for k, v in review["evidence"].items()} == dict.fromkeys(expected, BODY)
    assert review["estimated_total_cny"] is None
    assert review["status"] == "needs_clarification"
    missing = {"item", "purpose", "seats", "months", "price_basis", "amount", "billing_period"}
    assert {q["field"] for q in review["questions"]} == missing - expected.keys()
    assert set(review["cited_clause_ids"]) == {"SW-1", "SW-2"}
    assert poll("initial") == 0
    assert poll("lost") == 1
    store = pair.open_test_store(config.schema, v2, tmp_path)
    with pair.consumer(store, {USER: "design"}) as queue:
        assert not queue.work_once()
    with connect(config) as db:
        for table in ("applications", "inbound_mail", "inbound_events", "review_jobs"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (1,)
        assert db.execute("SELECT state,attempts FROM inbound_events").fetchone() == (
            "succeeded",
            1,
        )
    after = store.detail(ident, "design")
    assert after["model_review"] == row["model_review"]
    assert row["version"] == after["version"] == 2
    assert after["materials"] == row["materials"]
    assert after["decision"] is None and not after["notification_attempts"]
    if v2:
        from email_agent.purchase.worker import run_once

        assert not run_once(store, tmp_path, budget=pair.BUDGET)
    else:
        from evals.legacy_review import work_once

        assert not work_once(store, None, "scripted", pair.BUDGET)
