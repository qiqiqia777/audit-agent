import json

import pytest

from email_agent.durable.provider import Provider
from email_agent.purchase.intake import INSTRUCTIONS, execute
from email_agent.purchase.proposals import Manual, validate


def context(body):
    return dict(
        body=body, subject="需求", candidates=[], application=None, question=None, history=[]
    )


def test_busy_model_does_not_freeze_unstarted_intake(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from email_agent.durable.bridge import ModelBusy
    from email_agent.purchase import receive
    from evals.integration.test_procurement_consumer import STAFF, mail

    worker = SimpleNamespace(db=MagicMock(), staff=STAFF, store=SimpleNamespace(postgres=True))
    worker.db.execute.return_value.fetchone.return_value = None
    monkeypatch.setattr(receive, "snapshot", lambda *args: (None, context("申请软件")))
    monkeypatch.setattr(receive, "model_owner", MagicMock(side_effect=ModelBusy))
    agent = receive.AgentIntake(tmp_path, scripted()[0])
    with pytest.raises(ModelBusy):
        agent.process(worker, mail("<busy@test>"), dict(id=1, source_key="key", intake_record=None))
    assert not list(tmp_path.iterdir())
    assert not any("UPDATE inbound_events" in call.args[0] for call in worker.db.execute.call_args_list)


def proposal(body, *fields, intent="create_request", category="software", question_id=0):
    return dict(
        intent=intent,
        category=category,
        intent_quote=body,
        query_status=False,
        question_id=question_id,
        fields=[dict(name=k, value=v, quote=q, source="current") for k, v, q in fields],
    )


def scripted(*proposals):
    replies = iter(proposals)
    calls = []

    def request(args):
        calls.append(args)
        names = [t["function"]["name"] for t in args["tools"]]
        if len(calls) == 1:
            tools = [(name, {}) for name in names[:-1]]
        else:
            tools = [(names[-1], next(replies))]
        return dict(
            content="",
            tool_calls=[
                dict(
                    id=f"{name}-{len(calls)}", function=dict(name=name, arguments=json.dumps(data))
                )
                for name, data in tools
            ],
        )

    return Provider("fixture", request), calls


BODY = "给美术组再添四个 Pix 帐号，订一年，每人每月九十块。"


def valid():
    return proposal(
        BODY,
        ("item", "Pix", "Pix"),
        ("seats", "4", "四个"),
        ("months", "12", "一年"),
        ("amount", "90", "九十块"),
        ("billing_period", "monthly", "每月"),
        ("price_basis", "per_seat", "每人"),
    )


@pytest.mark.parametrize(
    "key,bad",
    [
        ("item", "Other"),
        ("seats", "40"),
        ("months", "1"),
        ("amount", "900"),
        ("billing_period", "yearly"),
        ("price_basis", "all_seats"),
    ],
)
def test_fabrication(key, bad):
    data = valid()
    next(f for f in data["fields"] if f["name"] == key)["value"] = bad
    with pytest.raises(ValueError):
        validate(data, context(BODY))


@pytest.mark.parametrize(
    "extra",
    [
        {"application_id": 1},
        {"intent": "approve"},
        {"department": "sales"},
        {"question_id": 5},
        {"query_status": 1},
        {"intent_quote": "伪造"},
    ],
)
def test_closed_contract(extra):
    with pytest.raises(ValueError):
        validate(valid() | extra, context(BODY))


def test_source_and_duplicates():
    data = valid()
    data["fields"][0]["source"] = "history"
    with pytest.raises(ValueError):
        validate(data, context(BODY))
    data = valid()
    data["fields"].append(data["fields"][0])
    with pytest.raises(ValueError):
        validate(data, context(BODY))


def test_no_unauthorized_updates():
    with pytest.raises(Manual):
        validate(valid() | {"intent": "update_materials"}, context(BODY))
    with pytest.raises(Manual):
        validate(valid(), context(BODY + "另外报价300元"))


def test_tool_correction_and_replay(tmp_path):
    wrong = valid()
    wrong["fields"][1]["value"] = "8"
    provider, calls = scripted(wrong, valid())
    result, record = execute(context(BODY), provider, None, tmp_path, "trial")
    assert "EvidenceMismatch:seats" in calls[-1]["messages"][-1]["content"]
    for call in calls:
        assert [m for m in call["messages"] if m["role"] == "system"] == [
            {"role": "system", "content": INSTRUCTIONS}
        ]
    assert result.fields["seats"] == 4 and result.fields["months"] == 12
    assert record["calls"] == len(calls) == 3
    assert execute(context(BODY), provider, None, tmp_path, "trial") == (result, record)
    assert len(calls) == 3


def test_budget(tmp_path):
    provider, calls = scripted(valid())
    with pytest.raises(ValueError, match="BudgetExceeded"):
        execute(context(BODY), provider, None, tmp_path, "budget", 1)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "body,name,value,quote",
    [
        ("12台", "quantity", "2", "2台"),
        ("十三台", "quantity", "3", "三台"),
        ("120元", "amount", "20", "20元"),
        ("1,200元", "amount", "200", "200元"),
        ("-5元", "amount", "5", "5元"),
        ("6个月", "seats", "6", "6个"),
        ("6个月", "seats", "6", "6个月"),
        ("12.50元", "amount", "50", "50元"),
    ],
)
def test_partial_evidence(body, name, value, quote):
    category = "equipment" if name == "quantity" else "software"
    with pytest.raises(ValueError):
        validate(proposal(body, (name, value, quote), category=category), context(body))


@pytest.mark.parametrize(
    "body,intent", [("不要撤回", "request_withdrawal"), ("等我确认", "acknowledge")]
)
def test_disputed_action(body, intent):
    with pytest.raises(Manual):
        validate(
            proposal(body, intent=intent), context(body) | {"application": {"category": "software"}}
        )


def test_omitted_new_amount_cannot_keep_old_price():
    body = "改成三个账号，报价每月五十元"
    ctx = context(body) | {"application": {"category": "software", "materials": {"amount": "90"}}}
    with pytest.raises(ValueError, match="MissingFieldEvidence:amount"):
        validate(proposal(body, ("seats", "3", "三个"), intent="update_materials"), ctx)


def test_denied_chinese_price():
    body = "不是五十元"
    with pytest.raises(Manual):
        validate(proposal(body, ("amount", "50", "五十元")), context(body))
