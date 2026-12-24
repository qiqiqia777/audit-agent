import pytest

from email_agent.purchase.facts import interpret
from email_agent.purchase.review import facts


def test_annual_fee_keeps_original_proof_without_assuming_scope():
    body = "设计组申请软件订阅，年费 7200.50 元。\n> 原报价600元"
    fields, proof = facts({"category": "software", "mail_history": [{"body": body}]})
    assert fields == {"amount": "7200.50", "billing_period": "yearly"}
    assert proof == dict.fromkeys(fields, body)


@pytest.mark.parametrize(
    "text",
    [
        "年费7200元吗？",
        "去年年费7200元",
        "年费7200元，年费8000元",
        "按月计费，年费7200元",
        "预算，年费7200元",
        "年费0元",
        "年费7200.123元",
        "年费7200元起",
        "收到\n> 年费7200元",
    ],
)
def test_uncertain_annual_fee(text):
    assert not interpret(text, "software").fields


def test_annual_review_writeback(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock
    from email_agent.purchase import worker
    from email_agent.procurement import ProcurementStore
    from email_agent.purchase.worker import run_once
    from evals.integration.test_procurement_consumer import STAFF, mail
    from evals.probes.mime_review import BODY

    monkeypatch.setattr(worker, "model_owner", lambda _: nullcontext(Mock()))
    store = ProcurementStore(tmp_path / "annual.sqlite", model_review=True, v2_intake=True)
    ident = store.intake(mail("<annual@test>", BODY, "软件订阅申请"), STAFF)
    assert run_once(store, tmp_path / "runs", budget=6)
    row = store.detail(ident, "design")
    review = row["review"]
    expected = {"amount": "7200", "billing_period": "yearly"}
    assert row["materials"] == review["materials"] == expected
    assert review["evidence"] == dict.fromkeys(expected, BODY)
    assert review["estimated_total_cny"] is None
    assert review["status"] == "needs_clarification"
    assert {q["field"] for q in review["questions"]} == {
        "item",
        "purpose",
        "seats",
        "months",
        "price_basis",
    }
    assert set(review["cited_clause_ids"]) == {"SW-1", "SW-2"}
    assert row["decision"] is None and not row["notification_attempts"]


@pytest.mark.parametrize(
    "first, reply, expected",
    [
        ("年费7200元", "按月计费", {"billing_period": "monthly"}),
        ("年费7200元", "按年计费", {"amount": "7200", "billing_period": "yearly"}),
        ("每席位每月120元", "年费7200元", {"amount": "7200", "billing_period": "yearly"}),
        ("每席位每月120元", "按月计费，报价900元", {"amount": "900", "billing_period": "monthly"}),
        (
            "年费7200元",
            "全部席位合计每年8000元",
            {"amount": "8000", "billing_period": "yearly", "price_basis": "all_seats"},
        ),
        (
            "每席位每月120元",
            "每席位每年800元",
            {"amount": "800", "billing_period": "yearly", "price_basis": "per_seat"},
        ),
    ],
)
def test_revised_quote(tmp_path, first, reply, expected):
    from email_agent.procurement import ProcurementStore
    from evals.integration.test_procurement_consumer import STAFF, mail

    store = ProcurementStore(tmp_path / "quote.sqlite", v2_intake=True)
    body = "申请软件订阅，" + first
    ident = store.intake(mail("<first@test>", body, "软件订阅申请"), STAFF)
    store.intake(mail("<edit@test>", reply, "回复", reply="<first@test>"), STAFF)
    row = store.detail(ident, "design")
    fields, proof = facts(store.review_snapshot(ident, "design"))
    assert row["materials"] == fields == expected
    assert proof == {
        key: body if key == "amount" and reply == "按年计费" else reply for key in expected
    }
    assert row["decision"] is None and not row["notification_attempts"]
