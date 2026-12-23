"""Validate supplied evidence. Never infer a missing material from the mail."""

from decimal import Decimal
import re

from email_agent.purchase.facts import conflicting_quote, denied_amount
from email_agent.purchase.quote import NUM, ambiguous_seat_count, mentions_price, number, quoted_amounts

UNITS = {
    "seats": r"席|位|人|个(?!月)|名|份|账号|帐号",
    "quantity": r"台|套|件|个(?!月)|部|把|张|块|只|支|本",
    "months": r"个月|月|年",
}
BASIS = {
    "software": {
        "per_seat": r"每(?:个|位)?(?:人|席|账号)|一人|一个人|每个账号|per_seat",
        "all_seats": r"合计|全部席位|加起来|一起算|所有人|总价|all_seats",
    },
    "equipment": {"unit": r"单价|每台|每件|一台|每套|每个", "total": r"整批|总价|合计|总共"},
}
PERIOD = {
    "monthly": r"每月|按月|月费|一个月|元/月|monthly|计费周期[：:]\s*月",
    "quarterly": r"每季|按季|季费|元/季|quarterly|计费周期[：:]\s*季度",
    "yearly": r"每年|按年|年费|元/年|yearly|计费周期[：:]\s*年",
}


def unsafe_price(body):
    if mentions_price(body) and re.search(
        r"并非|不是|不再是|负\s*|[-+−]\s*" + NUM + r"\s*(?:元|块)", body
    ):
        return True
    if conflicting_quote(body) or denied_amount(body):
        return True
    return bool(
        re.search(
            r"美元|美金|欧元|港币|日元|英镑|港元|澳元|加元|USD|EUR|JPY|GBP|HKD|[$€]|(?:价格|报价|金额).{0,8}(?:有误|不对|不准|有问题)",
            body,
            re.I,
        )
    )


def verify_correction(body, category, fields):
    """An earlier count can be a literal match but cannot support a correction."""
    name = "seats" if category == "software" else "quantity"
    targets = {
        number(token)
        for token in re.findall(
            rf"(?:改成|改为|调整为|更正为|变更为)\s*({NUM})\s*(?:{UNITS[name]})", body
        )
    }
    if targets and targets != {fields.get(name)}:
        raise ValueError("CorrectionMismatch:" + name)


def matches_quote(body, materials, category):
    """Check explicit terms against the full quote, including retained fields."""
    basis = materials.get("price_basis")
    if basis and any(
        re.search(pattern, body) and key != basis
        for key, pattern in BASIS[category].items()
    ):
        return False
    if basis == "all_seats":
        counts = {
            number(token)
            for token in re.findall(rf"({NUM})\s*个?(?:人|席|账号|帐号|位)", body)
        }
        if counts and counts != {materials.get("seats")}:
            return False
    if category == "software" and materials.get("billing_period") and any(
        re.search(pattern, body) and period != materials.get("billing_period")
        for period, pattern in PERIOD.items()
    ):
        return False
    amounts = quoted_amounts(body)
    return not amounts or (
        bool(materials.get("amount")) and amounts == {Decimal(str(materials["amount"]))}
    )


def verify(name, value, quote, category, body):
    def reject():
        raise ValueError("EvidenceMismatch:" + name)

    if name in ("item", "spec", "purpose"):
        if value not in quote or value.strip() != value:
            reject()
        return value
    if name in ("billing_period", "price_basis"):
        labels = PERIOD if name == "billing_period" else BASIS[category]
        if value not in labels or not re.search(labels[value], quote):
            reject()
        if any(re.search(pattern, body) for key, pattern in labels.items() if key != value):
            reject()
        return value
    if name == "seats" and ambiguous_seat_count(body):
        reject()
    if name in ("quantity", "months"):
        # A decimal year can represent a whole number of months (1.5年 = 18).
        separator = "[,．]" if name == "months" else "[,.．]"
        label = "订阅期限" if name == "months" else "数量"
        if re.search(
            rf"(?:[负+＋−－-]\s*|[0-9]{separator}){NUM}\s*(?:{UNITS[name]})"
            rf"|{label}[：:]\s*[0-9]+{separator}[0-9]",
            body,
        ):
            reject()
    # A literal substring can still truncate a number or its unit.
    digits = "0-9零一二两三四五六七八九十百千万"
    if not any(
        not (
            re.match(f"[{digits}]", quote)
            and re.search(rf"(?:[{digits}负+−-]|[0-9][,.])$", body[: match.start()])
        )
        and not (
            re.search(f"[{digits}]$", quote)
            and re.match(rf"[{digits}]|[.,][0-9]", body[match.end() :])
        )
        and not (
            name in ("seats", "quantity")
            and quote.endswith("个")
            and body[match.end() :].startswith("月")
        )
        for match in re.finditer(re.escape(quote), body)
    ) or re.search(r"(?:[负+−-]\s*|[0-9],)" + NUM, quote):
        reject()
    if name == "amount":
        if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", value) or Decimal(value) <= 0:
            reject()
        if quoted_amounts(quote) != {Decimal(value)}:
            reject()
        return value
    if name not in UNITS or not re.fullmatch(r"[1-9][0-9]{0,6}", value):
        reject()
    # Exclude rate expressions before checking the cited duration. A sentence
    # may independently state both a one-month rate and a one-year term.
    if name in ("months", "seats"):
        rate = rf"(?:一|1)个月\s*(?=[￥¥]|人民币|{NUM}\s*(?:元|块))"
        if name == "seats":
            rate = rf"(?:一|1)个?人\s*(?=每月|每年|每季|{rate})"
        if quote not in re.sub(rate, "\0", body):
            reject()
    label = {"months": "订阅期限", "quantity": "数量", "seats": "席位数"}[name]
    numbers = {number(t) for t in re.findall(label + r"[：:]\s*(" + NUM + r")(?![0-9年])", quote)}
    for token, unit in re.findall(r"(" + NUM + r")\s*(" + UNITS[name] + r")", quote):
        if name == "months" and unit == "年":
            numbers.add(number(token) * 12)
        else:
            numbers.add(number(token))
    if name == "months" and "半年" in quote:
        numbers.add(6)
    if numbers != {int(value)}:
        reject()
    return int(value)
