"""V2-06 linked short answers, with no mail or model service."""

from email_agent.procurement import ProcurementStore
from email_agent.purchase.review import facts
from evals.legacy_review import claim_fixture
from evals.integration.test_procurement_consumer import STAFF, mail


def test_short_answer_requires_sent_question(tmp_path):
    path = tmp_path / "scope.sqlite"
    store = ProcurementStore(path, v2_intake=True)
    body = "席位数：3\n报价：600元"
    ident = store.intake(mail("<first@test>", body), STAFF)
    before = store.detail(ident, "design")
    store.intake(mail("<reply@test>", "合计", "回复", reply="<first@test>"), STAFF)
    assert store.detail(ident, "design")["version"] == before["version"]
    assert "price_basis" not in facts(store.review_snapshot(ident, "design"))[0]


def test_scope_uses_one_open_attempt_and_survives_truncation(tmp_path):
    from email_agent.purchase.review import accept, contract

    store = ProcurementStore(tmp_path / "linked.sqlite", model_review=True, v2_intake=True)
    ids = []
    sent = []
    for label in ("a", "b"):
        ident = store.intake(mail(f"<{label}@test>", "席位数：3\n报价：600元"), STAFF)
        ids.append(ident)
        work = claim_fixture(store)
        spec = contract(work["snapshot"])
        results = [dict(name=k, value=v) for k, v in spec["reads"].items()]
        results.append(dict(name=spec["submit"], value=spec["script"]["proposal"]))
        receipt = dict(execution=work["binding"]["execution"], calls=3, attempts=[], results=results)
        store.finish_review(work["job"], accept(spec, receipt, receipt["execution"], 6), claim=work["marker"])
        [draft] = store.followups(ident, "design", 0)
        sent.append(store.claim_followup(ident, "design", draft["id"]))
        store.finish_followup(draft["id"], "sent", 100, 172800)
    a, b = ids
    conflict = mail("<mixed@test>", "合计", f"申请 #{b}", reply=sent[0]["message_id"])
    assert store.intake(conflict, STAFF) is None
    [pending] = store.pending_changes("design")
    store.assign_change(pending["mail_key"], b, "design")
    assert store.detail(b, "design")["version"] == 2
    assert store.followups(b, "design", 86500)[0]["closed_at"] is None
    store.intake(mail("<ok@test>", "合计", "回复", reply=sent[0]["message_id"]), STAFF)
    assert store.detail(a, "design")["materials"]["price_basis"] == "all_seats"
    store.intake(mail("<late@test>", "每席", "回复", reply=sent[0]["message_id"]), STAFF)
    assert store.detail(a, "design")["version"] == 3
    for i in range(24):
        store.intake(mail(f"<note{i}@test>", "业务用途：绘图", f"申请 #{a}"), STAFF)
    snapshot = store.review_snapshot(a, "design")
    assert snapshot["conversation"]["omitted_count"] > 0
    fields, quotes = facts(snapshot)
    assert fields["price_basis"] == "all_seats"
    assert sent[0]["body"] in quotes["price_basis"]


def test_v2_consumer_checks_due_without_new_mail(tmp_path):
    from email_agent.procurement_consumer import Consumer
    from contextlib import closing
    import pytest

    path = tmp_path / "due.sqlite"
    store = ProcurementStore(path, v2_intake=True)
    ident = store.intake(mail("<timer@test>", "想加三个账号", "账号需求"), STAFF)
    [draft] = store.followups(ident, "design", 0)
    sent = store.claim_followup(ident, "design", draft["id"])
    store.finish_followup(draft["id"], "sent", 100, 60)
    reopened = ProcurementStore(path, v2_intake=True)
    worker = Consumer(reopened, None, STAFF, 3, 30)
    worker.check_deadlines(161)
    worker.check_deadlines(165)
    with closing(store.connect()) as db:
        [reminder] = db.execute("SELECT * FROM followups WHERE kind='reminder'").fetchall()
        assert reminder["state"] == "draft"
    store.intake(mail("<answer@test>", "产品是 Figma", "回复", reply=sent["message_id"]), STAFF)
    with pytest.raises(ValueError):
        store.claim_followup(ident, "design", reminder["id"])
