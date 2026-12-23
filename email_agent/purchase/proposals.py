"""Closed intake proposal schema and application-independent authorization checks."""

from dataclasses import dataclass
import re

from email_agent.purchase.evidence import (
    matches_quote,
    unsafe_price,
    verify,
    verify_correction,
)
from email_agent.purchase.facts import approval_on_hold
from email_agent.purchase.quote import mentions_price


INTENTS = (
    "create_request",
    "update_materials",
    "answer_question",
    "query_status",
    "request_withdrawal",
    "acknowledge",
    "promise_supplement",
    "needs_clarification",
    "irrelevant",
)
FIELDS = {
    "software": ("item", "purpose", "seats", "months", "amount", "billing_period", "price_basis"),
    "equipment": ("item", "purpose", "spec", "quantity", "amount", "price_basis"),
}
WRITE = INTENTS[:3]


def closed(properties):
    return dict(
        type="object", properties=properties, required=list(properties), additionalProperties=False
    )


TEXT = dict(type="string", minLength=1, maxLength=512)
FIELD = closed(
    dict(
        name=dict(type="string", enum=sorted(set().union(*FIELDS.values()))),
        value=TEXT,
        source=dict(type="string", enum=["current"]),
        quote=TEXT,
    )
)
SCHEMA = closed(
    dict(
        intent=dict(type="string", enum=list(INTENTS)),
        intent_quote=TEXT,
        query_status=dict(type="boolean"),
        category=dict(type="string", enum=[*FIELDS, "unknown"]),
        question_id=dict(type="integer", minimum=0),
        fields=dict(type="array", maxItems=7, items=FIELD),
    )
)


class Manual(ValueError):
    """Non-correctable business ambiguity. No automatic mutation."""


@dataclass(frozen=True)
class Proposal:
    intent: str
    category: str
    query: bool
    fields: dict
    evidence: dict
    question_id: int


def validate(data, context):
    if not isinstance(data, dict) or data.keys() != SCHEMA["properties"].keys():
        raise ValueError("InvalidProposalKeys")
    intent, category = data["intent"], data["category"]
    body = context["body"]
    current = context["application"]
    question = context["question"]
    if intent not in INTENTS or category not in (*FIELDS, "unknown"):
        raise ValueError("InvalidAction")
    quote = data["intent_quote"]
    if not isinstance(quote, str) or not quote.strip() or len(quote) > 512 or quote not in body:
        raise ValueError("MissingIntentEvidence")
    if type(data["query_status"]) is not bool or type(data["question_id"]) is not int:
        raise ValueError("InvalidActionType")
    if intent == "create_request" and current:
        raise Manual("BoundThread")
    if current and category not in ("unknown", current["category"]):
        raise Manual("CategoryMismatch")
    if not current and (
        intent in ("update_materials", "answer_question", "request_withdrawal", "query_status")
        or data["query_status"]
        and intent != "create_request"
    ):
        raise Manual("UnboundRequest")
    if intent in WRITE and category not in FIELDS:
        raise ValueError("CategoryRequired")
    if intent == "answer_question":
        if not question or question["id"] != data["question_id"]:
            raise Manual("InvalidQuestion")
    elif data["question_id"] != 0:
        raise ValueError("UnexpectedQuestion")
    entries = data["fields"]
    if not isinstance(entries, list) or len(entries) > 7:
        raise ValueError("InvalidFields")
    if entries and intent not in WRITE:
        raise ValueError("UnexpectedFields")
    if not entries and intent in ("answer_question", "update_materials"):
        raise ValueError("MissingFields")
    if approval_on_hold(body):
        raise Manual("ApprovalOnHold")
    if intent == "request_withdrawal" and re.search("不(?:用|要|必)?撤|别撤|无需撤", body):
        raise Manual("WithdrawalDisputed")
    if unsafe_price(body):
        raise Manual("QuoteRequiresConfirmation")
    fields, evidence = {}, {}
    for item in entries:
        if not isinstance(item, dict) or item.keys() != FIELD["properties"].keys():
            raise ValueError("InvalidFieldKeys")
        if any(not isinstance(v, str) or not v.strip() or len(v) > 512 for v in item.values()):
            raise ValueError("InvalidFieldType")
        name = item["name"]
        if name not in FIELDS[category]:
            raise ValueError("InvalidField:" + name + " allowed=" + ",".join(FIELDS[category]))
        if name in fields:
            raise ValueError("DuplicateField:" + name)
        if item["source"] != "current" or item["quote"] not in body:
            raise ValueError("MissingFieldEvidence:" + name)
        if intent == "answer_question" and name not in question["fields"]:
            raise ValueError("NotAsked:" + name)
        if (
            name == "price_basis"
            and intent == "update_materials"
            and not any(isinstance(f, dict) and f.get("name") == "amount" for f in entries)
        ):
            raise ValueError("ScopeNeedsBoundQuestion")
        fields[name] = verify(name, item["value"], item["quote"], category, body)
        evidence[name] = item["quote"]
    if intent in WRITE:
        verify_correction(body, category, fields)
        scope_answer = intent == "answer_question" and "price_basis" in fields
        if mentions_price(body) and "amount" not in fields and not scope_answer:
            raise ValueError("MissingFieldEvidence:amount")
        if current or "price_basis" in fields:
            materials = (current["materials"] if current else {}) | fields
            if not matches_quote(body, materials, category):
                raise Manual("QuoteScopeMismatch")
    return Proposal(
        intent,
        category,
        data["query_status"] or intent == "query_status",
        fields,
        evidence,
        data["question_id"],
    )
