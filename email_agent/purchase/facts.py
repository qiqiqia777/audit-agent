"""Extract verifiable facts from the current author's text only."""

from dataclasses import dataclass
import json
import re

from email_agent.procurement import equipment_fields
from email_agent.purchase.quote import ambiguous_seat_count, mentions_price, quoted_amounts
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
    quote_conflict: bool = False


def fresh(body):
    return re.split(
        r"(?mi)^\s*(?:>|--\s*$|-----Original Message|On .+ wrote:|在.+写道[：:])", body, 1
    )[0].strip()


def approval_on_hold(body):
    return bool(re.search("暂缓审批|先别批|暂时别批|暂停审批|等我确认|报价不对", body))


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


def without_status_question(text):
    """Keep uncertainty in the correction itself, ignoring a separate status query."""
    if leading := LEADING_QUERY.match(text):
        text = text[leading.end() :].strip()
    return TRAILING_QUERY.sub("", text).strip()


def denied_amount(text):
    text = without_status_question(text)
    return bool(
        re.search(r"不是|并非|不再是", text)
        and mentions_price(text)
        and not re.search(r"[?？]|吗", text)
    )


QUOTE_FIELDS = {"amount", "price_basis", "billing_period"}


def conflicting_quote(text):
    """Inspect all assertions before the single-value extractors overwrite one another."""
    try:
        amounts = quoted_amounts(text)
    except ValueError:
        return True
    scopes = (
        r"每席|per_seat|单价|\bunit\b",
        r"全部席位|all_seats|整批|总价|\btotal\b|合计\s*[0-9]",
    )
    periods = (
        r"每月|按月计费|月费|元/月|计费周期\s*[:：]\s*(?:按?月|monthly)",
        r"每季度|按季度计费|季费|元/季|计费周期\s*[:：]\s*(?:季度|quarterly)",
        r"每年|按年计费|年费|元/年|计费周期\s*[:：]\s*(?:年|yearly)",
    )
    return len(amounts) > 1 or any(
        sum(bool(re.search(pattern, text)) for pattern in group) > 1
        for group in (scopes, periods)
    )


def stale_quote_fields(current, patch):
    """Apply the same price invalidations on intake, correction and history replay."""
    if any(k in patch and k in current and patch[k] != current[k] for k in ("item", "spec")):
        return QUOTE_FIELDS - patch.keys()
    size = {"all_seats": "seats", "total": "quantity"}.get(current.get("price_basis"))
    if size and size in patch and patch[size] != current.get(size):
        return {"amount", "price_basis"} - patch.keys()
    period = current.get("billing_period")
    if period and patch.get("billing_period", period) != period:
        return {"amount", "price_basis"} - patch.keys()
    if "amount" in patch and patch["amount"] != current.get("amount"):
        return {"price_basis"} - patch.keys()
    return set()


def interpret(body, category=None):
    text = fresh(body)
    query = bool(re.search("审批到哪|进度|审批结果", text))

    def unchanged(kind):
        conflict = kind == "clarify" and conflicting_quote(text)
        return Action(category, {}, kind, query, quote_conflict=conflict)

    if STATUS_QUESTION.fullmatch(text):
        return unchanged("note")
    if query:
        text = without_status_question(text)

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
    conflict = conflicting_quote(text)
    fields = equipment_fields(text)
    if category == "software":
        if ambiguous_seat_count(text):
            return unchanged("clarify")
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
        # Only the explicit opening phrase supplies a product name.
        if product := re.match(r"^申请订阅([a-zA-Z0-9\u4e00-\u9fff]{1,24}软件)\s*用于", text):
            if (
                text.count("申请订阅") != 1
                or re.search("软件|或|和|及|与|不|没|取消", product[1][:-2])
                or fields.get("item", product[1]) != product[1]
                or re.search(r"吗|[?？]|取消|暂缓", text)
            ):
                return unchanged("clarify")
            fields["item"] = product[1]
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
        if scoped := re.fullmatch(
            r"(每席位|全部席位合计)每年\s*([0-9]{1,12}(?:\.[0-9]{1,2})?)\s*元[。！!]?", text
        ):
            fields.update(
                amount=scoped[2],
                billing_period="yearly",
                price_basis="per_seat" if scoped[1] == "每席位" else "all_seats",
            )
        # A fee period alone establishes neither the term nor the seat scope.
        if not conflict and (annual := re.search(
            r"(?:^|[，,。；;\n])\s*年费\s*([0-9]{1,12}(?:\.[0-9]{1,2})?)\s*元[。！!]?\s*$",
            text,
        )):
            if re.search(r"元|报价|计费|年费|月费|季费|预算|例如|假设|原价|待确认|仅供参考", text[: annual.start()]):
                return unchanged("clarify")
            fields.update(amount=annual[1], billing_period="yearly")
    # A new price outside the legacy parser's supported formats must not
    # silently leave a previous quote ready for approval.
    if conflict or (mentions_price(text) and "amount" not in fields):
        conflict = True
        for key in QUOTE_FIELDS:
            fields.pop(key, None)
    good = RULES[category](fields)["materials"]
    if conflict:
        return Action(category, good, "update", query, quote_conflict=True)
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


def replies_to_superseded_quote(db, ident, key, current):
    """A price reply belongs to the seats and amount in the original question."""
    indexed = db.execute(
        """SELECT reply_ids FROM conversation_index
           WHERE application_id=? AND source_type='mail' AND source_key=?""",
        (ident, key),
    ).fetchone()
    refs = set(json.loads(indexed["reply_ids"]) or []) if indexed else set()
    if not refs:
        return False
    for alias in db.execute(
        "SELECT source_key,reply_ids FROM conversation_index WHERE application_id=? AND source_type='alias'",
        (ident,),
    ).fetchall():
        if alias["source_key"] in refs:
            refs.update(json.loads(alias["reply_ids"]) or [])
    questions = db.execute(
        """SELECT f.message_id,t.message_id AS attempt_id,f.version
           FROM followups f LEFT JOIN followup_attempts t ON t.followup_id=f.id
           WHERE f.application_id=? AND f.state='sent'""",
        (ident,),
    ).fetchall()
    versions = [
        q["version"] for q in questions
        if q["message_id"] in refs or q["attempt_id"] in refs
    ]
    if not versions:
        return False
    # Returning to the original seat count does not revive the original quote.
    history = db.execute(
        "SELECT materials FROM revisions WHERE application_id=? AND version>=?",
        (ident, min(versions)),
    ).fetchall()
    for revision in history:
        previous = json.loads(revision["materials"])
        if any(previous.get(k) and previous[k] != current.get(k) for k in ("seats", "amount")):
            return True
    return False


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
