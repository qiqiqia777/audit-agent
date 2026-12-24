"""Exercise the same price and quantity boundaries through both V2 intake paths."""

from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from email_agent.procurement import ProcurementStore
from email_agent.purchase import worker
from email_agent.purchase.facts import interpret
from email_agent.purchase.proposals import Manual, validate
from email_agent.purchase.review import facts
from evals.deterministic.test_agent_intake import context, proposal
from evals.integration.test_procurement_consumer import STAFF, mail


BODY = "申请订阅星云软件用于制图，3席，期限12个月，每席位每月120元"


@pytest.mark.parametrize(
    "text,extra",
    [
        ("改成8席，每席每年120元", []),
        ("改成8席，全部席位每月120元", []),
        ("调整为8席，五席合计每月120元", [("price_basis", "all_seats", "合计")]),
    ],
)
def test_correction_checks_the_entire_quote(text, extra):
    old = dict(seats=5, months=12, amount="120", billing_period="monthly", price_basis="per_seat")
    ctx = context(text) | {"application": dict(category="software", materials=old)}
    fields = [("seats", "8", "8席"), ("amount", "120", "120元"), *extra]
    with pytest.raises(Manual, match="QuoteScopeMismatch"):
        validate(proposal(text, *fields, intent="update_materials"), ctx)


def test_complete_annual_correction_is_allowed():
    text = "改成8席，每席每年120元"
    old = dict(seats=5, months=12, amount="120", billing_period="monthly", price_basis="per_seat")
    ctx = context(text) | {"application": dict(category="software", materials=old)}
    data = proposal(text, ("seats", "8", "8席"), ("amount", "120", "120元"),
                    ("billing_period", "yearly", "每年"), ("price_basis", "per_seat", "每席"),
                    intent="update_materials")
    from email_agent.purchase.facts import RULES

    updated = old | validate(data, ctx).fields | dict(item="软件", purpose="制图")
    assert RULES["software"](updated)["estimated_total_cny"] == "960.00"


@pytest.mark.parametrize("text", ["报价不对，先别批", "改成8席，改成9席", "暂停审批"])
def test_rule_intake_requires_resolution_before_approval(text, tmp_path):
    store = ProcurementStore(tmp_path / "hold.sqlite", v2_intake=True)
    ident = store.intake(mail("<first@test>"), STAFF)
    store.intake(mail("<hold@test>", text, "回复", reply="<first@test>"), STAFF)
    row = store.detail(ident, "design")
    assert row["intake_pending"] and row["version"] == 1
    with pytest.raises(ValueError, match="核对"):
        store.decide(ident, "design", "boss", 1, "approved")
    [pending] = store.pending_changes("design")
    with pytest.raises(LookupError):
        store.assign_change(pending["mail_key"], ident, "other")
    store.assign_change(pending["mail_key"], ident, "design")
    assert not store.detail(ident, "design")["intake_pending"]
    store.decide(ident, "design", "boss", 1, "approved")


@pytest.mark.parametrize("price", ["￥90", "¥ 90", "九十元", "90块", "人民币90", "90元"])
def test_disputed_price_cannot_be_ignored(price):
    body = BODY + "，供应商最新确认为每席位每月" + price
    action = interpret(body, "software")
    assert action.quote_conflict
    assert not {"amount", "price_basis", "billing_period"} & action.fields.keys()
    with pytest.raises(Manual, match="QuoteRequiresConfirmation"):
        validate(proposal(body, ("amount", "120", "120元")), context(body))


def test_equivalent_cny_prices_and_quoted_history():
    body = BODY + "，每席位每月￥120.00\n> 原价90元"
    action = interpret(body, "software")
    assert not action.quote_conflict and action.fields["amount"] == "120"
    current = body.splitlines()[0]
    accepted = validate(proposal(current, ("amount", "120", "￥120.00")), context(current))
    assert accepted.fields["amount"] == "120"


@pytest.mark.parametrize(
    "price", ["-￥120", "￥-120", "人民币120万", "￥120,000", "￥120．50", "－￥120", "￥＋120", "1．120元"]
)
def test_currency_prefix_must_not_drop_sign_or_magnitude(price):
    body = "每人每月" + price
    assert interpret(body, "software").quote_conflict
    with pytest.raises(Manual, match="QuoteRequiresConfirmation"):
        validate(proposal(body, ("amount", "120", price)), context(body))


def test_unparsed_replacement_price_invalidates_old_quote(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "model_owner", lambda _: nullcontext(Mock()))
    store = ProcurementStore(tmp_path / "test.sqlite", v2_intake=True, model_review=True)
    ident = store.intake(mail("<first@test>", BODY), STAFF)
    assert worker.run_once(store, tmp_path)
    store.intake(mail("<edit@test>", "最新价格￥90", "回复", reply="<first@test>"), STAFF)
    assert worker.run_once(store, tmp_path)
    row = store.detail(ident, "design")
    assert row["review"]["estimated_total_cny"] is None
    assert "amount" not in facts(store.review_snapshot(ident, "design"))[0]
    with pytest.raises(ValueError, match="材料"):
        store.decide(ident, "design", "demo", row["version"], "approved")


def test_monthly_rate_cannot_be_cited_as_duration():
    body = "给美术组订三个账号，先买一年吧。销售说一个人一个月120块。"
    price = ("amount", "120", "120块")
    for quote in ("一个月", "一个人一个月120块"):
        with pytest.raises(ValueError, match="months"):
            validate(proposal(body, price, ("months", "1", quote)), context(body))
    with pytest.raises(ValueError, match="seats"):
        validate(proposal(body, price, ("seats", "1", "一个人")), context(body))
    correct = proposal(
        body, price, ("months", "12", "一年"), ("billing_period", "monthly", "一个月")
    )
    assert validate(correct, context(body)).fields["months"] == 12
    short = "只订一个月，每席每月120块"
    data = proposal(short, price, ("months", "1", "一个月"))
    assert validate(data, context(short)).fields["months"] == 1


@pytest.mark.parametrize(
    "category,name,unit", [("software", "seats", "席"), ("equipment", "quantity", "台")]
)
def test_correction_cannot_reuse_the_previous_number(category, name, unit):
    body = f"原来3{unit}，现在改成8{unit}。"
    ctx = context(body) | {"application": {"category": category, "materials": {name: 3}}}
    data = proposal(body, (name, "3", "3" + unit), category=category, intent="update_materials")
    with pytest.raises(ValueError, match=name):
        validate(data, ctx)
    data["fields"][0].update(value="8", quote="8" + unit)
    assert validate(data, ctx).fields == {name: 8}


def test_scope_answer_must_match_the_quoted_group_even_if_model_omits_count():
    question = {"id": 77, "fields": ["price_basis"], "body": "120元是每席还是三个席位合计？"}
    app = {"category": "software", "materials": {"seats": 3, "amount": "120"}}

    def answer(body):
        data = proposal(
            body, ("price_basis", "all_seats", "一起算"), intent="answer_question", question_id=77
        )
        return validate(data, context(body) | {"application": app, "question": question})

    with pytest.raises(Manual):
        answer("五个人一起算的")
    assert answer("三个人一起算的").fields == {"price_basis": "all_seats"}
    assert answer("120元是三个人一起算的").fields == {"price_basis": "all_seats"}
    with pytest.raises(Manual):
        answer("90元是三个人一起算的")


def test_equipment_batch_repricing_matches_review_replay(tmp_path):
    store = ProcurementStore(tmp_path / "test.sqlite", v2_intake=True)
    body = "采购对象：显示器\n业务用途：制图\n规格：24寸\n数量：2\n预计费用：2400元\n费用口径：整批总价"
    ident = store.intake(mail("<base@test>", body, "设备采购申请"), STAFF)
    assert store.detail(ident, "design")["materials"]["amount"] == "2400"
    store.intake(mail("<change@test>", "数量：3", "回复", reply="<base@test>"), STAFF)
    row = store.detail(ident, "design")
    assert row["materials"] == facts(store.review_snapshot(ident, "design"))[0]
    assert not {"amount", "price_basis"} & row["materials"].keys()
    assert row["review"]["estimated_total_cny"] is None



@pytest.mark.parametrize("count", ["1.5", "1．5", "1,125", "－5", "负 5"])
def test_seat_correction_requires_a_whole_unsigned_count(count):
    body = f"改为{count}席"
    result = interpret(body, "software")
    assert result.action == "clarify" and not result.fields


@pytest.mark.parametrize("count", ["1．5", "－5", "负 5"])
@pytest.mark.parametrize("whole", [True, False])
def test_proposed_seats_cannot_take_a_numeric_suffix(count, whole):
    body = f"改为{count}席"
    ctx = context(body) | {"application": {"category": "software", "materials": {"seats": 3}}}
    data = proposal(body, ("seats", "5", body if whole else "5席"), intent="update_materials")
    with pytest.raises(ValueError, match="seats"):
        validate(data, ctx)


@pytest.mark.parametrize(
    "body,quote,value",
    [
        ("改为1．5台", "1．5台", "5"),
        ("改为1．5台", "5台", "5"),
        ("改为－5台", "－5台", "5"),
        ("改为负 5套", "5套", "5"),
        ("数量：1．5", "数量：1", "1"),
        ("数量：1．5", "数量：1．5", "1"),
    ],
)
def test_equipment_count_requires_complete_number(body, quote, value):
    ctx = context(body) | {"application": {"category": "equipment", "materials": {"quantity": 3}}}
    data = proposal(
        body, ("quantity", value, quote), category="equipment", intent="update_materials"
    )
    with pytest.raises(ValueError, match="quantity"):
        validate(data, ctx)


@pytest.mark.parametrize(
    "body,quote,value",
    [
        ("改为1．5年", "5年", "60"),
        ("改为1．5年", "1．5年", "60"),
        ("改为－5个月", "5个月", "5"),
        ("改为负 5个月", "负 5个月", "5"),
        ("订阅期限：1．5", "订阅期限：1", "1"),
    ],
)
def test_duration_requires_complete_number(body, quote, value):
    ctx = context(body) | {"application": {"category": "software", "materials": {"months": 3}}}
    data = proposal(body, ("months", value, quote), intent="update_materials")
    with pytest.raises(ValueError, match="months"):
        validate(data, ctx)


def test_decimal_year_can_still_support_whole_months():
    body = "改为1.5年"
    ctx = context(body) | {"application": {"category": "software", "materials": {"months": 3}}}
    data = proposal(body, ("months", "18", "1.5年"), intent="update_materials")
    assert validate(data, ctx).fields == {"months": 18}
