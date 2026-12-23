"""P0 regressions. Real Node, no network or business database."""

from contextlib import nullcontext
import json
from unittest.mock import Mock

import pytest

from email_agent.procurement import ProcurementStore
from email_agent.purchase import worker
from email_agent.purchase.facts import interpret
from email_agent.purchase.review import facts
from evals.integration.test_procurement_consumer import STAFF, mail

BODY = "申请订阅星云软件用于制图，3席，期限12个月，每席位每月120元"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "model_owner", lambda _: nullcontext(Mock()))
    return ProcurementStore(tmp_path / "app.sqlite", model_review=True, v2_intake=True)


@pytest.mark.parametrize(
    "suffix",
    [
        "，报价360元",
        "，全部席位合计每月120元",
        "，按年计费",
        "\n报价：360",
        "，年费360元",
        "，每席位每月200元",
    ],
)
def test_conflicting_quotes(store, tmp_path, suffix):
    body = BODY + suffix
    ident = store.intake(mail("<p0@test>", body, "设计组"), STAFF)
    assert ident
    assert "amount" not in store.detail(ident, "design")["materials"]
    assert worker.run_once(store, tmp_path)
    row = store.detail(ident, "design")
    assert row["review"]["estimated_total_cny"] is None
    assert row["materials"]["seats"] == 3
    assert "price_basis" not in row["materials"]
    assert "冲突" in store.followups(ident, "design", 0)[0]["body"]
    with pytest.raises(ValueError, match="材料"):
        store.decide(ident, "design", "demo", row["version"], "approved")


def test_conflicting_reply_and_correction(store, tmp_path):
    ident = store.intake(mail("<p0@test>", BODY), STAFF)
    assert worker.run_once(store, tmp_path)
    assert store.detail(ident, "design")["review"]["estimated_total_cny"] == "4320.00"
    store.intake(mail("<bad@test>", "报价600元，报价900元", "回复", reply="<p0@test>"), STAFF)
    assert worker.run_once(store, tmp_path)
    row = store.detail(ident, "design")
    assert row["version"] == 4 and row["review"]["estimated_total_cny"] is None
    assert "amount" not in facts(store.review_snapshot(ident, "design"))[1]
    store.intake(mail("<ok@test>", "全部席位合计每月360元", "回复", reply="<bad@test>"), STAFF)
    assert worker.run_once(store, tmp_path)
    row = store.detail(ident, "design")
    assert row["review"]["estimated_total_cny"] == "4320.00"
    assert not row["review"]["questions"]
    assert not row["notification_attempts"]


def test_equipment_and_history():
    assert "amount" not in interpret("报价：1200元\n报价：3600元", "equipment").fields
    assert interpret(BODY + "\n> 报价360元", "software").fields["amount"] == "120"


def test_model_round_trip(store, tmp_path):
    from email_agent.durable.provider import Provider

    ident = store.intake(mail("<p0@test>", BODY), STAFF)
    calls = []

    def request(args):
        assert args["model"] == "test-model"
        calls.append(args)
        messages = args["messages"]
        if len(calls) == 1:
            names = ["read_request", "read_policy", "search_cases"]
            proposal = {}
        elif len(calls) == 2:
            source = json.loads(next(m["content"] for m in messages if m["role"] == "tool"))
            names = ["submit_review"]
            proposal = dict(
                application=ident,
                version=1,
                materials=source["materials"],
                evidence=source["evidence"],
                clauses=["SW-1", "SW-2"],
                cases=[],
                summary="由模型适配器返回",
            )
        else:
            return {"content": "完成"}
        return {
            "tool_calls": [
                dict(id=name, function=dict(name=name, arguments=json.dumps(proposal)))
                for name in names
            ]
        }

    provider = Provider("test-model", request)
    with pytest.raises(worker.Interrupted):
        worker.run_once(store, tmp_path, provider=provider, cut="before_write")
    assert worker.run_once(store, tmp_path, provider=provider)
    review = store.detail(ident, "design")["review"]
    assert review["model_summary"] == "由模型适配器返回"
    assert review["execution_record"]["model"] == "test-model"
    assert review["execution_record"]["calls"] == len(calls) == 3
    assert review["estimated_total_cny"] == "4320.00"


def test_no_provider_fallback(store, tmp_path):
    from email_agent.durable.provider import Provider

    ident = store.intake(mail("<provider@test>", BODY), STAFF)
    next_mail = mail("<next@test>", BODY.replace("120元", "100元"))
    second = store.intake(next_mail, STAFF)
    assert second and second != ident
    store.intake(next_mail, STAFF)
    assert store.detail(second, "design")["version"] == 1
    provider = Provider("test-model", Mock(side_effect=ValueError("ProviderFailed")))
    with pytest.raises(worker.Interrupted):
        worker.run_once(store, tmp_path, provider=provider, cut="after_claim")
    with pytest.raises(RuntimeError, match="original review provider"):
        worker.run_once(store, tmp_path)
    with pytest.raises(RuntimeError, match="original review provider"):
        worker.run_once(store, tmp_path, provider=Provider("other", Mock()))
    assert worker.run_once(store, tmp_path, provider=provider)
    row = store.detail(ident, "design")
    assert row["model_review"] == {"state": "failed", "error": "ProviderFailed"}
    assert provider.request.call_count == 1
    with pytest.raises(ValueError, match="尚未完成"):
        store.decide(ident, "design", "demo", row["version"], "approved")

    assert worker.run_once(store, tmp_path)
    following = store.detail(second, "design")
    assert following["version"] == 2
    assert following["model_review"]["state"] == "completed"
    assert following["review"]["estimated_total_cny"] == "3600.00"
    assert not worker.run_once(store, tmp_path)
    assert store.detail(ident, "design")["model_review"] == row["model_review"]


def test_offline_refuses_non_test_db(tmp_path, monkeypatch):
    from email_agent import procurement_storage

    config = tmp_path / "config.json"
    config.write_text(json.dumps(dict(database="production", user="demo", password="")))
    monkeypatch.setenv("PROCUREMENT_POSTGRES_CONFIG", str(config))
    monkeypatch.setattr(procurement_storage, "ProcurementStore", Mock(side_effect=AssertionError))
    with pytest.raises(ValueError, match="procurement_test"):
        procurement_storage.open_store(tmp_path / "unused", offline=True)


def test_live_requires_configuration(monkeypatch):
    from email_agent.durable.provider import live_provider

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(ValueError, match="configuration"):
        live_provider()


def test_previous_mixed_quote_cannot_be_approved(store, tmp_path, monkeypatch):
    from email_agent.purchase import facts as parser

    with monkeypatch.context() as old:
        old.setattr(parser, "conflicting_quote", lambda _: False)
        ident = store.intake(mail("<old@test>", BODY + "，报价360元"), STAFF)
        assert worker.run_once(store, tmp_path)
    row = store.detail(ident, "design")
    assert row["review"]["estimated_total_cny"] == "12960.00"
    with pytest.raises(ValueError, match="报价冲突"):
        store.decide(ident, "design", "demo", row["version"], "approved")
    assert not store.detail(ident, "design")["notification_attempts"]


def test_equivalent_scope_labels_are_not_conflicts():
    action = interpret(BODY + "，每席单价120.00元", "software")
    assert action.fields["amount"] == "120" and not action.quote_conflict


def test_uncertain_conflicting_reply_holds_approval(store, tmp_path):
    ident = store.intake(mail("<first@test>", BODY), STAFF)
    assert worker.run_once(store, tmp_path)
    store.intake(mail("<new@test>", "报价600元还是900元？", "回复", reply="<first@test>"), STAFF)
    assert worker.run_once(store, tmp_path)
    row = store.detail(ident, "design")
    assert row["version"] == 4
    assert row["review"]["estimated_total_cny"] is None
    assert "amount" not in row["materials"]


def test_provider_exchange_matches_worker_protocol():
    from types import SimpleNamespace
    from evals.probes import v2_link

    frames = iter(
        [
            dict(stage="model", args={"model": v2_link.pair.MODEL}),
            dict(stage="reviewed", record=dict(model=v2_link.pair.MODEL, calls=1)),
        ]
    )
    sent = []
    message = Mock()
    message.model_dump.return_value = {"content": "ok"}
    client = Mock()
    client._call.return_value = SimpleNamespace(choices=[SimpleNamespace(message=message)])
    v2_link.review_v2(lambda _: next(frames), sent.append, client)
    assert sent == [{"model": v2_link.pair.MODEL}, {"content": "ok"}, "ok"]
