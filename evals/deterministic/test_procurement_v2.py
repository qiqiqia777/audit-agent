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


@pytest.mark.parametrize("body", ["不是每席位每月120元", "每席位每月120元吗？"])
def test_uncertain_price(body):
    assert not interpret(body, "software").fields


def test_reference_cannot_inherit_basis():
    from email_agent.purchase.review import facts

    snapshot = dict(
        category="software",
        mail_history=[dict(body="每席位每月120元"), dict(body="报价：600元\n费用口径按上次说的")],
    )
    fields, quotes = facts(snapshot)
    assert fields["amount"] == "600" and "price_basis" not in fields and "price_basis" not in quotes


def test_owner_fencing(tmp_path):
    from email_agent.procurement import ProcurementStore
    from email_agent.purchase.worker import claim
    from evals.integration.test_procurement_consumer import STAFF, mail
    import json

    store = ProcurementStore(tmp_path / "test.sqlite", model_review=True)
    ident = store.intake(mail("<old@test>"), STAFF)
    old = claim(store)
    new = claim(store)
    assert old["binding"]["owner"] != new["binding"]["owner"]
    store.finish_review(old["job"], error="Stale", claim=json.dumps(old["binding"]))
    row = store.detail(ident, "design")
    assert row["version"] == 1 and row["model_review"]["state"] == "running"


def test_proposal_replay_validation():
    from email_agent.purchase.review import contract, accept

    spec = contract(
        dict(
            category="software",
            mail_history=[dict(body="改成8席")],
            id=1,
            version=1,
            conversation={},
            cases=[],
        )
    )
    results = [dict(name=k, value=v) for k, v in spec["reads"].items()]
    proposal = spec["script"]["proposal"]
    submit = dict(name="submit_review", value=proposal)
    receipt = dict(execution="one", calls=2, results=results + [submit, submit], attempts=[])
    with pytest.raises(ValueError, match="DuplicateSubmission"):
        accept(spec, receipt, "one", 6)
    receipt["results"].pop()
    proposal["evidence"]["seats"] = "改成9席"
    with pytest.raises(ValueError, match="UnverifiedEvidence"):
        accept(spec, receipt, "one", 6)
