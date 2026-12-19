"""V2 business decisions must not depend on trusting a provider."""

import pytest

from email_agent.purchase.facts import interpret, validate, scope_answer


def test_start_is_not_term():
    body = "设计组下个月想加三个账号"
    proposal = interpret(body)
    assert proposal.category == "software"
    assert proposal.fields == {"seats": 3}
    assert proposal.start == "下个月"
    for key, value in [
        ("months", 1),
        ("item", "虚构软件"),
        ("purpose", "虚构用途"),
        ("billing_period", "monthly"),
        ("seats", True),
    ]:
        with pytest.raises(ValueError):
            validate(proposal.fields, {**proposal.fields, key: value})


@pytest.mark.parametrize(
    "body,fields,action",
    [
        ("改成8席，明天给报价单", {"seats": 8}, "update"),
        ("改成 8 席，还是改成 6 席？", {}, "clarify"),
        ("收到", {}, "note"),
        ("明天给报价单", {}, "promise"),
        ("不用取消，数量改成 8 个", {"seats": 8}, "update"),
        ("这笔先取消", {}, "withdraw"),
        (
            "产品是 Figma，用来画图，期限一年",
            {"item": "Figma", "purpose": "画图", "months": 12},
            "update",
        ),
        ("改成 8 席，另外审批到哪了\n> 改成5席", {"seats": 8}, "update"),
        ("合计\n> 原问题", {}, "scope"),
    ],
)
def test_replies(body, fields, action):
    result = interpret(body, "software")
    assert (result.fields, result.action) == (fields, action)
    assert result.query == ("审批到哪" in body)


def test_total_requires_an_open_question():
    materials = {"amount": "600", "seats": 3}
    question = dict(
        body="600 元是每席还是三个席位合计？",
        state="sent",
        version=2,
        closed=False,
        source="followup_attempt:1",
        order=2,
    )
    reply = dict(
        body="合计\n> 原问题", reply_status="unique", reply_to=[question["source"]], order=3
    )
    assert scope_answer(materials, 2, question, reply) == "all_seats"
    for patch in [dict(state="unknown"), dict(version=1), dict(closed=True), dict(order=4)]:
        assert scope_answer(materials, 2, question | patch, reply) is None
    assert scope_answer(materials, 2, question, reply | {"reply_status": "ambiguous"}) is None
