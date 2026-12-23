"""Compound replies during a V2 review must preserve the frozen snapshot."""

import pytest

from email_agent.procurement import ProcurementStore
from email_agent.purchase.facts import passive_reply
from email_agent.purchase.review import contract
from evals.integration.test_procurement_consumer import STAFF, mail


def test_pending_review_keeps_compound_notes(tmp_path):
    store = ProcurementStore(tmp_path / "notes.sqlite", model_review=True, v2_intake=True)
    ident = store.intake(mail("<app@test>", "想加三个账号", "账号需求"), STAFF)

    def snapshot():
        return contract(store.review_snapshot(ident, "design", omit_reply=passive_reply))

    original = snapshot()
    for i, body in enumerate(("收到，明天补，审批到哪了？", "收到。\n明天给报价单。", "审批进度如何？收到")):
        event = mail(f"<note{i}@test>", body, "回复", reply="<app@test>")
        assert store.intake(event, STAFF) == ident
        assert snapshot() == original
    assert len(store.conversation(ident, "design")["events"]) == 4
    edit = mail("<edit@test>", "收到，改成8席，审批到哪了？", "回复", reply="<app@test>")
    assert store.intake(edit, STAFF) == ident
    assert store.detail(ident, "design")["version"] == 2
    assert snapshot() != original


@pytest.mark.parametrize("body", ["收到，撤回", "收到，合计", "明天补，报价600元", "收到，改成8席吗？", "，。"])
def test_material_or_unknown_clause_is_never_suppressed(body):
    assert not passive_reply(body)


@pytest.mark.parametrize("body", ["不是每席位每月120元，审批进度如何？", "审批到哪了？不是每席位每月120元"])
def test_status_question_does_not_hide_price_denial(tmp_path, body):
    from email_agent.purchase.review import facts

    store = ProcurementStore(tmp_path / "price.sqlite", v2_intake=True)
    ident = store.intake(mail("<app@test>"), STAFF)
    original = store.detail(ident, "design")
    assert original["materials"]["amount"]
    for i, text in enumerate(("不是每席位每月120元吗？审批进度如何？", body)):
        store.intake(mail(f"<edit{i}@test>", text, "回复", reply="<app@test>"), STAFF)
        detail = store.detail(ident, "design")
        if i == 0:
            assert detail["materials"] == original["materials"]
    assert detail["version"] == original["version"] + 1
    fields, quotes = facts(store.review_snapshot(ident, "design"))
    for key in ("amount", "price_basis"):
        assert key not in detail["materials"]
        assert key not in fields and key not in quotes
