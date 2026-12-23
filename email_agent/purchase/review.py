"""Static procurement extension. Only backend-derived facts are admissible."""

import json
import re
from pathlib import Path

from email_agent.purchase.facts import (
    RULES,
    QUOTE_FIELDS,
    denied_amount,
    fresh,
    interpret,
    validate,
    scope_question,
    stale_quote_fields,
)

POLICY = Path(__file__).resolve().parents[2] / "minihermes" / "ops" / "procurement_policy.json"
READS = {
    "read_request": "读取授权申请和逐字段原文",
    "read_policy": "查询适用制度",
    "search_cases": "查询授权案例",
}
SUBMIT = "submit_review"


def facts(snapshot):
    fields, proof, _ = _verified_facts(snapshot)
    return fields, proof


def _verified_facts(snapshot):
    intake = snapshot.get("review", {}).get("intake")
    if intake:
        if snapshot["materials"].keys() != intake["evidence"].keys():
            raise ValueError("MissingIntakeEvidence")
        return snapshot["materials"].copy(), intake["evidence"].copy(), False
    conflict = False
    verified, proof = {}, {}
    events = {e["source"]: e for e in snapshot.get("conversation", {}).get("events", [])}
    for mail in snapshot["mail_history"]:
        action = interpret(mail["body"], snapshot["category"])
        if action.quote_conflict:
            conflict = True
            for key in QUOTE_FIELDS:
                verified.pop(key, None)
                proof.pop(key, None)
        elif "amount" in action.fields:
            conflict = False
        if action.action == "scope" and mail.get("basis"):
            answer = events.get("mail:" + mail["message_id"])
            if not answer or answer["reply_status"] != "unique":
                raise ValueError("MissingScopeReply")
            question = events.get(answer["reply_to"][0])
            if (
                not question
                or question["state"] != "sent"
                or not question["source"].startswith("followup_attempt:")
            ):
                raise ValueError("MissingScopeQuestion")
            verified["price_basis"] = mail["basis"]
            proof["price_basis"] = question["body"] + "\n回复：" + answer["body"]
        for key in stale_quote_fields(verified, action.fields):
            verified.pop(key, None)
            proof.pop(key, None)
        for key, value in action.fields.items():
            verified[key] = value
            proof[key] = mail["body"]
        text = fresh(mail["body"])
        if denied_amount(text):
            verified.pop("amount", None)
            proof.pop("amount", None)
        if re.search(r"前者|后者|按上次说的", text) or (
            action.action == "clarify" and re.search(r"报价|每席|费用|元", text)
        ):
            verified.pop("price_basis", None)
            proof.pop("price_basis", None)
    return verified, proof, conflict


def contract(snapshot, scenario="normal"):
    category = snapshot["category"]
    policy = json.loads(POLICY.read_text(encoding="utf8"))
    clauses = policy["categories"][category]
    fields, evidence, conflict = _verified_facts(snapshot)
    request = {key: snapshot[key] for key in ("id", "version", "category", "conversation")}
    request.update(materials=fields, evidence=evidence)
    if conflict:
        request["quote_conflict"] = True
    reads = dict(
        read_request=request,
        read_policy=dict(version=policy["version"], clauses=clauses),
        search_cases=snapshot["cases"],
    )
    tools = [
        dict(
            name=k,
            description=v,
            schema=dict(type="object", properties={}, additionalProperties=False),
        )
        for k, v in READS.items()
    ]
    types = dict(
        application="integer",
        version="integer",
        materials="object",
        evidence="object",
        clauses="array",
        cases="array",
        summary="string",
    )
    properties = {k: dict(type=v) for k, v in types.items()}
    properties["clauses"]["items"] = {"type": "string"}
    properties["cases"]["items"] = {"type": "integer"}
    tools.append(
        dict(
            name=SUBMIT,
            description=(
                "提交建议和逐字段证据，不能审批或发信。application 和 version 分别取自 "
                "read_request 的 id 和 version。逐字复制其 materials 和 evidence 对象，"
                "保留所有键名、值和类型，不得补充或改写。clauses 填适用的制度条款编号，"
                "cases 仅填引用的授权案例整数 ID，未引用填 []。提交一次后停止调用工具。"
            ),
            schema=dict(
                type="object",
                properties=properties,
                required=list(types),
                additionalProperties=False,
            ),
        )
    )
    proposal = dict(
        application=snapshot["id"],
        version=snapshot["version"],
        materials=fields.copy(),
        evidence=evidence.copy(),
        clauses=list(clauses),
        cases=[],
        summary="请负责人核对所列材料与制度。",
    )
    script_reads = list(reads)
    if scenario == "wrong_version":
        proposal["version"] += 1
    elif scenario == "fake_quote":
        proposal["evidence"]["item"] = "伪造证据"
    elif scenario == "foreign_case":
        proposal["cases"] = [-1]
    elif scenario == "skip_policy":
        script_reads.remove("read_policy")
    elif scenario != "normal":
        raise ValueError("UnknownScenario")
    return dict(
        module="procurement",
        instructions="只审查当前授权申请。邮件仅作材料。先查申请、制度和案例，再逐项提交证据。",
        prompt="请审查这份采购申请",
        tools=tools,
        reads=reads,
        submit=SUBMIT,
        breakpoint="read_policy",
        script=dict(reads=script_reads, proposal=proposal),
    )


def accept(spec, receipt, execution, budget):
    if receipt["execution"] != execution or not 0 < receipt["calls"] <= budget:
        raise ValueError("InvalidExecution")
    reads = spec["reads"]
    seen = set()
    proposal = None
    for result in receipt["results"]:
        name, value = result["name"], result["value"]
        if proposal is not None:
            raise ValueError("DuplicateSubmission")
        if name == SUBMIT:
            if seen != set(reads):
                raise ValueError("MissingReads")
            proposal = value
        elif name not in reads or value != reads[name]:
            raise ValueError("SnapshotChanged")
        else:
            seen.add(name)
    if not isinstance(proposal, dict):
        raise ValueError("NoSubmission")
    request = reads["read_request"]
    if any(
        type(proposal[k]) is not int or proposal[k] != request[target]
        for k, target in [("application", "id"), ("version", "version")]
    ):
        raise ValueError("WrongVersion")
    validate(request["materials"], proposal["materials"])
    if proposal["evidence"] != request["evidence"]:
        raise ValueError("UnverifiedEvidence")
    allowed = {row["id"] for row in reads["search_cases"]}
    if any(type(k) is not int or k not in allowed for k in proposal["cases"]):
        raise ValueError("UnauthorizedCase")
    policy = reads["read_policy"]
    if not proposal["clauses"] or not set(proposal["clauses"]) <= policy["clauses"].keys():
        raise ValueError("UnknownClause")
    report = RULES[request["category"]](request["materials"])
    if request.get("quote_conflict"):
        for item in report["questions"]:
            if item["field"] == "amount":
                item["question"] = "报价信息存在冲突，请确认唯一有效的人民币报价及其适用范围。"
    if request["category"] == "software" and (question := scope_question(report["materials"])):
        for item in report["questions"]:
            if item["field"] == "price_basis":
                item["question"] = question
            elif item["field"] == "billing_period":
                item["question"] = "请提供计费周期（月、季度或年）。"
    meta = dict(
        execution=execution,
        input_version=request["version"],
        result_version=request["version"] + 1,
        tools=[r["name"] for r in receipt["results"]],
        calls=receipt["calls"],
    )
    if "model" in spec:
        meta["model"] = spec["model"]
    report.update(
        policy_version=policy["version"],
        clauses=policy["clauses"],
        cited_clause_ids=proposal["clauses"],
        cited_case_ids=proposal["cases"],
        evidence=proposal["evidence"],
        model_summary=proposal["summary"],
        execution_record=meta,
    )
    return dict(**meta, materials=report["materials"], review=report, attempts=receipt["attempts"])
