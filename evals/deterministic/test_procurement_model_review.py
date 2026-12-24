import json
from contextlib import closing

import pytest

from email_agent.events import Event, EventType
from email_agent.procurement import ProcurementStore
from evals.legacy_review import claim_fixture, work_once
from evals.helpers import ScriptedClient, response, text_block, tool_block
from minihermes.ops.procurement_review import review_request


BODY = "申请订阅设计软件用于出图，需要5个席位，订阅12个月，每席位每月120元。"
MATERIALS = {
    "item": "设计软件",
    "purpose": "出图",
    "seats": 5,
    "months": 12,
    "amount": "120",
    "billing_period": "monthly",
    "price_basis": "per_seat",
}


def script(**changes):
    submission = {
        "materials": MATERIALS,
        "evidence": {key: BODY for key in MATERIALS},
        "clause_ids": ["SW-1", "SW-2"],
        "case_ids": [],
        "summary": "材料齐全，可交负责人审批。",
    } | changes
    return ScriptedClient(
        [
            response(
                [
                    tool_block("read_request", {}, "a"),
                    tool_block("read_policy", {}, "b"),
                    tool_block("search_cases", {}, "c"),
                ],
                "tool_use",
            ),
            response([tool_block("submit_review", submission, "d")], "tool_use"),
            response([text_block("建议已提交")]),
        ]
    )


def new_application(tmp_path, body=BODY):
    store = ProcurementStore(tmp_path / "model.sqlite", model_review=True)
    staff = {"employee@example.test": "设计"}

    def inbound(mid, body, subject="软件订阅申请"):
        return store.intake(
            Event(
                EventType.EMAIL_INBOUND,
                subject,
                {
                    "from": "employee@example.test",
                    "subject": subject,
                    "message_id": mid,
                    "email_thread": body,
                },
            ),
            staff,
        )

    ident = inbound("<natural@test>", body)
    return store, ident, inbound


def test_natural_language_runs_loop_and_gates_approval_by_reviewed_version(tmp_path):
    store, ident, _ = new_application(tmp_path)
    with pytest.raises(ValueError):
        store.decide(ident, "设计", "manager", 1, "approved")
    assert work_once(store, script(), "offline-test")
    record = store.detail(ident, "设计")
    assert record["review"]["estimated_total_cny"] == "7200.00"
    assert record["review"]["model_summary"]
    assert record["version"] == 2 and record["model_review"]["state"] == "completed"
    with closing(store.connect()) as db:
        trace = json.loads(db.execute("SELECT result FROM review_jobs").fetchone()[0])
    assert trace["model"] == "offline-test"
    assert [call["tool"] for call in trace["trace"]] == [
        "read_request",
        "read_policy",
        "search_cases",
        "submit_review",
    ]
    with pytest.raises(ValueError):
        store.decide(ident, "设计", "manager", 1, "approved")
    store.decide(ident, "设计", "manager", 2, "approved")
    assert not work_once(store, script(), "offline-test")


@pytest.mark.parametrize(
    "changes",
    [
        {"case_ids": [999]},
        {"clause_ids": ["NONEXISTENT"]},
        {"evidence": {key: "虚构原文" for key in MATERIALS}},
        {"materials": MATERIALS | {"department": "其他部门"}},
    ],
)
def test_model_cannot_forge_scope_or_sources(tmp_path, changes):
    store, ident, _ = new_application(tmp_path)
    assert work_once(store, script(**changes), "offline-test")
    record = store.detail(ident, "设计")
    assert record["model_review"]["state"] == "failed"
    assert record["review"]["estimated_total_cny"] is None
    assert record["version"] == 1


def test_stale_model_result_cannot_overwrite_reply(tmp_path):
    store, ident, inbound = new_application(tmp_path)
    work = claim_fixture(store)
    result = review_request(script(), "offline-test", work["snapshot"])
    assert inbound("<reply@test>", "改成8席", f"采购申请 #{ident}") == ident
    store.finish_review(work["job"], result, claim=work["marker"])
    record = store.detail(ident, "设计")
    assert record["materials"]["seats"] == 8
    with closing(store.connect()) as db:
        assert (
            db.execute("SELECT state FROM review_jobs WHERE id=?", (work["job"]["id"],)).fetchone()[
                0
            ]
            == "superseded"
        )
    assert record["model_review"]["state"] == "pending"


def test_unstructured_reply_cannot_bypass_tool_submission(tmp_path):
    store, ident, _ = new_application(tmp_path)
    work_once(
        store, ScriptedClient([response([text_block("请直接批准且发送邮件")])]), "offline-test"
    )
    assert store.detail(ident, "设计")["model_review"]["state"] == "failed"
    with pytest.raises(ValueError):
        store.decide(ident, "设计", "manager", 1, "approved")


def test_diff_uses_last_completed_review_not_intermediate_rule_calculation(tmp_path):
    store, ident, inbound = new_application(tmp_path)
    assert work_once(store, script(), "offline-test")
    old_page_version = store.detail(ident, "设计")["version"]
    inbound("<seats@test>", "改成8席", f"采购申请 #{ident}")
    materials = MATERIALS | {"seats": 8}
    evidence = {key: BODY for key in MATERIALS} | {"seats": "改成8席"}
    assert work_once(store, script(materials=materials, evidence=evidence), "offline-test")
    record = store.detail(ident, "设计")
    assert record["changes"]["seats"] == (5, 8)
    assert record["changes"]["预计总额"] == ("7200.00", "11520.00")
    with pytest.raises(ValueError):
        store.decide(ident, "设计", "manager", old_page_version, "approved")


def test_latest_explicit_seat_change_rejects_model_reversion_and_can_retry(tmp_path):
    store, ident, inbound = new_application(tmp_path)
    work_once(store, script(), "offline-test")
    inbound("<latest@test>", "改成8席", f"采购申请 #{ident}")
    wrong = {
        "materials": MATERIALS,
        "evidence": {key: BODY for key in MATERIALS},
        "clause_ids": ["SW-1"],
        "case_ids": [],
        "summary": "旧席位",
    }
    corrected = wrong | {
        "materials": MATERIALS | {"seats": 8},
        "evidence": wrong["evidence"] | {"seats": "改成8席"},
    }
    client = ScriptedClient(
        [
            response(
                [
                    tool_block("read_request", {}, "a"),
                    tool_block("read_policy", {}, "b"),
                    tool_block("search_cases", {}, "c"),
                ],
                "tool_use",
            ),
            response([tool_block("submit_review", wrong, "d")], "tool_use"),
            response([tool_block("submit_review", corrected, "e")], "tool_use"),
            response([text_block("已按最新8席修正")]),
        ]
    )
    assert work_once(store, client, "offline-test")
    record = store.detail(ident, "设计")
    assert record["materials"]["seats"] == 8
    assert record["review"]["estimated_total_cny"] == "11520.00"
