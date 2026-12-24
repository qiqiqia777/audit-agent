"""Delayed answers must stay attached to the quote that was actually asked about."""

import pytest

from email_agent.procurement import ProcurementStore
from email_agent.purchase.review import accept, contract, facts
from evals.legacy_review import claim_fixture
from evals.integration.test_procurement_consumer import STAFF, mail


def sent_question(store, ident):
    work = claim_fixture(store)
    spec = contract(work["snapshot"])
    results = [dict(name=k, value=v) for k, v in spec["reads"].items()]
    results.append(dict(name=spec["submit"], value=spec["script"]["proposal"]))
    receipt = dict(execution=work["binding"]["execution"], calls=3, attempts=[], results=results)
    store.finish_review(work["job"], accept(spec, receipt, receipt["execution"], 6), claim=work["marker"])
    [draft] = [f for f in store.followups(ident, "design", 0) if f["state"] == "draft"]
    mid = store.claim_followup(ident, "design", draft["id"])["message_id"]
    store.finish_followup(draft["id"], "sent", 100, 172800)
    return mid


@pytest.mark.parametrize("amount", ["800", "600"])
@pytest.mark.parametrize("late_first", [True, False])
def test_late_scope_after_repricing(tmp_path, amount, late_first):
    path = tmp_path / "scope.sqlite"
    store = ProcurementStore(path, model_review=True, v2_intake=True)
    ident = store.intake(mail("<first@test>", "席位数：3\n报价：600元"), STAFF)
    old = sent_question(store, ident)
    store.intake(mail("<edit@test>", "年费" + amount + "元", "回复", reply=old), STAFF)
    current = sent_question(store, ident)
    before = store.detail(ident, "design")
    assert before["materials"] == {"seats": 3, "billing_period": "yearly", "amount": amount}
    store = ProcurementStore(path, model_review=True, v2_intake=True)
    late = mail("<late@test>", "每席", "回复", reply=old)
    if late_first:
        store.intake(late, STAFF)
        store.intake(late, STAFF)
    row = store.detail(ident, "design")
    assert row["version"] == before["version"]
    assert (
        row["materials"] == before["materials"] == facts(store.review_snapshot(ident, "design"))[0]
    )
    assert claim_fixture(store) is None
    store.intake(mail("<valid@test>", "合计", "回复", reply=current), STAFF)
    if not late_first:
        store.intake(late, STAFF)
        store.intake(late, STAFF)
    row = store.detail(ident, "design")
    fields, proof = facts(store.review_snapshot(ident, "design"))
    assert row["version"] == before["version"] + 1
    assert row["materials"] == fields == dict(before["materials"], price_basis="all_seats")
    events = store.conversation(ident, "design")["events"]
    assert sum(e["source"] == "mail:mid:<late@test>" for e in events) == 1
    assert f"{amount} 元是每席" in proof["price_basis"]
    assert proof["price_basis"].endswith("回复：合计")
    assert row["decision"] is None and not row["notification_attempts"]


@pytest.mark.parametrize(
    "answer",
    ["合计", "每席", "全部席位\n> 全部席位合计每月600元", "全部席位合计每月600元"],
)
@pytest.mark.parametrize("via_alias", [False, True])
def test_late_answer_after_seat_change(tmp_path, answer, via_alias):
    path = tmp_path / "seat-change.sqlite"
    store = ProcurementStore(path, model_review=True, v2_intake=True)
    original = "申请订阅星云软件用于制图，3席，期限12个月，按月计费，报价600元"
    ident = store.intake(mail("<first@test>", original), STAFF)
    old = sent_question(store, ident)
    store.intake(mail("<confirmed@test>", "合计", "回复", reply=old), STAFF)
    confirmed = store.detail(ident, "design")
    assert confirmed["review"]["estimated_total_cny"] == "7200.00"
    assert "三个席位合计" in facts(store.review_snapshot(ident, "design"))[1]["price_basis"]
    store.intake(mail("<edit@test>", "改成8席", "回复", reply="<first@test>"), STAFF)
    before = store.detail(ident, "design")
    expected = dict(confirmed["materials"], seats=8)
    del expected["amount"], expected["price_basis"]
    assert before["materials"] == expected
    assert before["review"]["estimated_total_cny"] is None

    store = ProcurementStore(path, model_review=True, v2_intake=True)
    if via_alias:
        echo = mail("<alias@test>", "旧问题")
        echo.metadata["audit_message_id"] = old
        store.intake(echo, STAFF)
        old = "<alias@test>"
    late = mail("<late@test>", answer, "回复", reply=old)
    store.intake(late, STAFF)
    store.intake(late, STAFF)
    row = store.detail(ident, "design")
    fields, proof = facts(store.review_snapshot(ident, "design"))
    assert row["materials"] == fields == expected
    assert row["version"] == before["version"]
    assert row["review"]["estimated_total_cny"] is None
    assert not {"amount", "price_basis"}.intersection(proof)
    assert proof["seats"] == "改成8席"
    events = store.conversation(ident, "design")["events"]
    assert sum(e["source"] == "mail:mid:<late@test>" for e in events) == 1
    assert row["decision"] is None and not row["notification_attempts"]

    assert claim_fixture(store) == {"skip": True}  # Superseded three-seat review.
    current = sent_question(store, ident)
    fresh = "全部席位合计每月900元"
    store.intake(mail("<new@test>", fresh, "回复", reply=current), STAFF)
    updated = store.detail(ident, "design")
    fields, proof = facts(store.review_snapshot(ident, "design"))
    assert updated["materials"] == fields == dict(expected, amount="900", price_basis="all_seats")
    assert updated["review"]["estimated_total_cny"] == "10800.00"
    assert proof["amount"] == proof["price_basis"] == fresh
    assert updated["decision"] is None and not updated["notification_attempts"]


@pytest.mark.parametrize("restore_seats", [False, True])
def test_old_full_quote_cannot_replace_new_quote(tmp_path, restore_seats):
    path = tmp_path / "reprice.sqlite"
    store = ProcurementStore(path, model_review=True, v2_intake=True)
    first = "申请订阅星云软件用于制图，3席，期限12个月，按月计费，报价600元"
    ident = store.intake(mail("<first@test>", first), STAFF)
    old = sent_question(store, ident)
    store.intake(mail("<edit@test>", "改成8席", "回复", reply="<first@test>"), STAFF)
    if restore_seats:
        store.intake(mail("<back@test>", "改成3席", "回复", reply="<edit@test>"), STAFF)
        assert claim_fixture(store) == {"skip": True}
    current = sent_question(store, ident)
    fresh = "全部席位合计每月900元"
    store.intake(mail("<new@test>", fresh, "回复", reply=current), STAFF)
    before = store.detail(ident, "design")
    assert before["materials"]["seats"] == (3 if restore_seats else 8)
    assert before["review"]["estimated_total_cny"] == "10800.00"

    store = ProcurementStore(path, model_review=True, v2_intake=True)
    late = mail("<late@test>", "全部席位合计每月600元", "回复", reply=old)
    store.intake(late, STAFF)
    store.intake(late, STAFF)
    row = store.detail(ident, "design")
    fields, proof = facts(store.review_snapshot(ident, "design"))
    assert row["materials"] == fields == before["materials"]
    assert row["version"] == before["version"]
    assert row["review"]["estimated_total_cny"] == "10800.00"
    assert proof["amount"] == proof["price_basis"] == fresh
    events = store.conversation(ident, "design")["events"]
    assert sum(e["source"] == "mail:mid:<late@test>" for e in events) == 1
    assert row["decision"] is None and not row["notification_attempts"]


def test_answered_question_cannot_restore_original_amount(tmp_path):
    store = ProcurementStore(tmp_path / "answered.sqlite", model_review=True, v2_intake=True)
    check_answered_quote(store)


def check_answered_quote(store):
    body = "申请订阅星云软件用于制图，3席，期限12个月，按月计费，报价600元"
    ident = store.intake(mail("<first@test>", body), STAFF)
    question = sent_question(store, ident)
    fresh = "全部席位合计每月900元"
    store.intake(mail("<new@test>", fresh, "回复", reply=question), STAFF)
    before = store.detail(ident, "design")
    assert before["review"]["estimated_total_cny"] == "10800.00"
    store.intake(mail("<late@test>", "全部席位合计每月600元", "回复", reply=question), STAFF)
    row = store.detail(ident, "design")
    fields, proof = facts(store.review_snapshot(ident, "design"))
    assert row["version"] == before["version"]
    assert row["materials"] == fields == before["materials"]
    assert row["review"]["estimated_total_cny"] == "10800.00"
    assert proof["amount"] == proof["price_basis"] == fresh
    assert row["decision"] is None and not row["notification_attempts"]
