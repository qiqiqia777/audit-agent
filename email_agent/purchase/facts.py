"""Extract verifiable facts from the current author's text only."""

from dataclasses import dataclass
import json
import re

from email_agent.procurement import equipment_fields
from minihermes.ops.procurement import review_equipment, review_subscription

RULES = {"equipment": review_equipment, "software": review_subscription}
DIGITS = "零一二三四五六七八九"


@dataclass(frozen=True)
class Action:
    category: str | None
    fields: dict
    action: str
    query: bool = False
    start: str | None = None


def fresh(body):
    return re.split(
        r"(?mi)^\s*(?:>|--\s*$|-----Original Message|On .+ wrote:|在.+写道[：:])", body, 1
    )[0].strip()


def number(token):
    return int(token) if token.isascii() else DIGITS.index(token.replace("两", "二"))


STATUS_QUESTION = re.compile(
    r"\s*(?:(?:另外|顺便)\s*)?(?:(?:请问|想问一下)\s*)?(?:我的|这笔|这个)?"
    r"(?:[1-9][0-9]{0,8}\s*(?:席位|席|个账号)的)?(?:申请)?"
    r"(?:审批到哪(?:一步|里)?了|(?:审批)?进度(?:如何|怎么样了?|到哪了)|审批结果(?:出来了吗|如何))"
    r"[。！!？?]*"
)
TRAILING_QUERY = re.compile(r"[，,。；;\n]" + STATUS_QUESTION.pattern + r"\Z")
LEADING_QUERY = re.compile(STATUS_QUESTION.pattern + r"(?:[，,；;\n]|(?<=[。！!？?]))")


def denied_amount(text):
    return bool(
        re.search(r"不是|并非|不再是", text)
        and re.search(r"[0-9]+(?:\.[0-9]+)?\s*元", text)
        and not re.search(r"[?？]|吗", text)
    )


def interpret(body, category=None):
    text = fresh(body)
    query = bool(re.search("审批到哪|进度|审批结果", text))

    def unchanged(kind):
        return Action(category, {}, kind, query)

    if STATUS_QUESTION.fullmatch(text):
        return unchanged("note")
    # Strip only a separate status clause, preserving uncertainty in the correction.
    if query:
        if leading := LEADING_QUERY.match(text):
            text = text[leading.end() :].strip()
        text = TRAILING_QUERY.sub("", text).strip()

    if re.fullmatch(r"(?:合计|全部席位|每席)[。！!]*", text):
        return unchanged("scope")
    if re.search(r"[?？]|吗|能否|可否", text):
        return unchanged("clarify")
    if re.search(r"不是|并非|不再是", text) and re.search(r"报价|每席|费用|元", text):
        return unchanged("clarify")
    if re.search("取消|撤回", re.sub(r"(?:不用|无需|不要|不必|不)(?:再)?(?:取消|撤回)", "", text)):
        return unchanged("withdraw")
    if re.search(
        "还是|暂定|不确定|不要改|不改|可能|是否|暂不|不买|不采购|已批准|审批通过|不需要|先别", text
    ):
        return unchanged("clarify")
    if not category and re.search("想加|增加|新增|增购|购买|订阅|采购|申请|续费", text):
        software = bool(re.search("账号|席位|软件|订阅", text))
        device = bool(re.search("设备|显示器|电脑|打印机", text))
        if software != device:
            category = "software" if software else "equipment"
    if not category:
        return unchanged("note")
    fields = equipment_fields(text)
    if category == "software":
        counts = re.findall(
            r"(?<![0-9一二三四五六七八九十百千万])([1-9][0-9]{0,8}|[一二两三四五六七八九])\s*个?\s*(?:账号|席位|席)",
            text,
        )
        counts += re.findall(r"数量改[成为]\s*([1-9]\d{0,8})\s*个", text)
        units = {number(c) for c in counts}
        if len(units) > 1:
            return unchanged("clarify")
        if units:
            fields["seats"] = units.pop()
        for field, pattern in (
            ("item", r"产品是\s*([^，,。；\n]+)"),
            ("purpose", r"(?:用来|用于)\s*([^，,。；\n]+)"),
        ):
            if match := re.search(pattern, text):
                fields[field] = match[1].strip()
        if term := re.search(
            r"(?:期限|订阅)\s*([1-9][0-9]{0,3}|[一二两三四五六七八九])\s*(年|个月)", text
        ):
            fields["months"] = number(term[1]) * (12 if term[2] == "年" else 1)
        if period := re.search(r"按(月|季度|年)计费", text):
            fields["billing_period"] = {"月": "monthly", "季度": "quarterly", "年": "yearly"}[
                period[1]
            ]
        if price := re.search(r"报价\s*([0-9]+(?:\.[0-9]{1,2})?)\s*元", text):
            fields["amount"] = price[1]
    good = RULES[category](fields)["materials"]
    if fields != good:
        return unchanged("clarify")
    action = "update" if fields else "promise" if re.search("明天|下周|稍后", text) else "note"
    return Action(category, good, action, query, "下个月" if "下个月" in text else None)


def validate(confirmed, materials):
    if (
        not isinstance(materials, dict)
        or confirmed != materials
        or any(type(materials[k]) is not type(v) for k, v in confirmed.items())
    ):
        raise ValueError("UnverifiedMaterials")


def scope_question(materials):
    amount, seats = materials.get("amount"), materials.get("seats")
    if not amount or not seats:
        return None
    return f"{amount} 元是每席还是{DIGITS[seats] if seats < 10 else seats}个席位合计？"


def scope_answer(materials, version, question, reply):
    expected = scope_question(materials)
    if (
        not expected
        or not question["source"].startswith("followup_attempt:")
        or question["state"] != "sent"
        or question["closed"]
        or question["version"] != version
        or not question["order"]
        or not reply["order"]
        or question["order"] >= reply["order"]
        or question["body"].count("还是") != 1
        or expected not in question["body"]
        or reply["reply_status"] != "unique"
        or reply["reply_to"] != [question["source"]]
    ):
        return None
    return {"合计": "all_seats", "全部席位": "all_seats", "每席": "per_seat"}.get(
        fresh(reply["body"]).rstrip("。！!")
    )


def new_request(subject, body):
    """Conservative offline admission for unthreaded procurement mail."""
    text = fresh(body)
    if re.match(r"(?i)^\s*(?:re|fw|fwd|回复|转发|自动回复)\s*[:：]", subject):
        return None
    if re.search(
        r"不|没|已|吗|[?？]|取消|撤回|改成|改为|补充|审批|进度|自动回复|退信", subject + "\n" + text
    ):
        return None
    action = interpret(text)
    if action.query or action.action != "update":
        return None
    if not re.search(r"想加|申请购买|申请采购|需要采购|计划采购|希望购买|申请订阅|申请增购", text):
        return None
    return action


def passive_reply(body):
    """Only whole, known non-material replies can bypass re-review."""
    text = fresh(body)
    return bool(
        STATUS_QUESTION.fullmatch(text)
        or re.fullmatch(r"(?:收到(?:了)?|明天(?:补(?:充)?|给报价单|补报价单))[。！!？?]*", text)
    )


def linked_scope(db, ident, key, body, direct_refs):
    """Resolve inside the intake transaction, before closing the current wait."""
    if len(direct_refs) != 1:
        return None
    matches = db.execute(
        """SELECT a.materials,a.version AS current_version,f.version,f.closed_at,
                  t.body,t.state,t.id,q.id AS question_order,r.id AS reply_order
           FROM applications a JOIN followups f ON f.application_id=a.id
           JOIN followup_attempts t ON t.followup_id=f.id
           JOIN conversation_index q ON q.source_type='followup_attempt'
             AND q.application_id=a.id AND q.source_key=CAST(t.id AS TEXT)
           JOIN conversation_index r ON r.source_type='mail' AND r.source_key=?
           WHERE a.id=? AND a.category='software' AND a.decision IS NULL
             AND f.state='sent' AND t.message_id=? AND t.recipient=a.sender""",
        (key, ident, direct_refs[0]),
    ).fetchall()
    if len(matches) != 1:
        return None
    row = matches[0]
    source = f"followup_attempt:{row['id']}"
    question = dict(
        source=source,
        state=row["state"],
        closed=row["closed_at"] is not None,
        version=row["version"],
        body=row["body"],
        order=row["question_order"],
    )
    reply = dict(body=body, order=row["reply_order"], reply_status="unique", reply_to=[source])
    return scope_answer(json.loads(row["materials"]), row["current_version"], question, reply)
