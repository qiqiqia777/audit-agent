"""One set of numeric and CNY evidence rules for inbound mail and review replay."""

from decimal import Decimal
import re

DIGITS = "零一二三四五六七八九"
NUM = r"(?:[0-9]+(?:\.[0-9]+)?|[零一二两三四五六七八九十百千万]+)"
_CNY = re.compile(
    rf"(?:[￥¥]|人民币|(?:报价|预计费用|年费|月费|季费)\s*[:：]?)\s*[+＋−－-]?\s*({NUM})"
    rf"|(?<![0-9零一二两三四五六七八九十百千万])({NUM})\s*(?:元|块)"
)


def number(token):
    if token.isascii():
        return Decimal(token)
    token = token.replace("两", "二")
    if len(token) == 1 and token in DIGITS:
        return DIGITS.index(token)
    # Reject ambiguous abbreviated forms (e.g. 一千二).
    if not re.fullmatch(
        r"[一二三四五六七八九]?十[一二三四五六七八九]?|"
        r"[一二三四五六七八九]千(?:[一二三四五六七八九]百)?|"
        r"[一二三四五六七八九]百(?:[一二三四五六七八九]十)?",
        token,
    ):
        raise ValueError("UnsupportedNumber")
    value, digit = 0, None
    for char in token:
        if char in DIGITS:
            digit = DIGITS.index(char)
        else:
            value += (digit or 1) * {"十": 10, "百": 100, "千": 1000}[char]
            digit = None
    return value + (digit or 0)


def mentions_price(text):
    return bool(_CNY.search(text))


def quoted_amounts(text):
    """Only compare values. A match never establishes scope or a billing period."""
    amounts = set()
    for match in _CNY.finditer(text):
        token = match[1] or match[2]
        start, end = match.span(1 if match[1] else 2)
        if (
            re.search(r"[0-9][,.．]$", text[max(0, start - 2):start])
            or re.match(r"[,.．][0-9]|[十百千万亿]", text[end:end + 2])
            or re.search(r"[-+＋−－负]\s*$", text[:match.start()])
            or re.search(r"[-+＋−－]", text[match.start():start])
        ):
            raise ValueError("AmbiguousAmount")
        amounts.add(number(token))
    return amounts


def ambiguous_seat_count(text):
    """Do not interpret the tail of a signed or separated count as new seats."""
    return bool(re.search(
        rf"(?:[负+＋−－-]\s*|[0-9][,.．]){NUM}\s*个?\s*(?:席|账号|帐号|人|位|名|份)",
        text,
    ))
