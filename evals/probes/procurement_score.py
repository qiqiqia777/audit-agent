"""Score synthetic review outputs against independently enumerated requirements."""

import json
from pathlib import Path
import sys


BASE = dict(
    item="设计软件", purpose="制图", seats=5, months=12, amount="120", billing_period="monthly"
)
PRICED = BASE | dict(price_basis="per_seat")
SHORT = dict(seats=3, amount="600")
EXPECTED = {
    "unprefixed": [{"seats": 3}],
    "scope": [SHORT, SHORT | dict(price_basis="all_seats")],
    "equipment": [
        dict(
            item="办公显示器",
            purpose="设计校色",
            spec="27 英寸",
            quantity=2,
            amount="1200",
            price_basis="unit",
        )
    ],
    "software": [BASE, PRICED, PRICED | dict(seats=8)],
    "recovery": [PRICED],
}
TOOLS = ["read_request", "read_policy", "search_cases", "submit_review"]


def delivery_errors(expected, actual):
    if len(expected) != len(actual):
        return ["unexpected_delivery_count"]
    return [
        error
        for approved, delivered in zip(expected, actual, strict=True)
        for error, a, b in zip(
            ("wrong_application", "wrong_recipient", "wrong_kind"), approved, delivered, strict=True
        )
        if a != b
    ]


def score_step(expected, step):
    actual = step.get("stored", {})
    gold = sum(
        type(actual.get(key)) is type(value) and actual[key] == value
        for key, value in expected.items()
    )
    return gold, len(expected.keys() | actual.keys()), int(step.get("tools") == TOOLS)


def scores(report):
    cases = report["cases"]
    correct = total = tools = reviews = 0
    for name, expected in EXPECTED.items():
        steps = cases.get(name, {}).get("steps", [])
        for i in range(max(len(steps), len(expected))):
            step = steps[i] if i < len(steps) else {}
            hits, fields, valid = score_step(expected[i] if i < len(expected) else {}, step)
            correct += hits
            total += fields
            tools += valid
            reviews += 1
    answers = cases.get("scope", {}).get("steps", [])
    question = cases.get("scope", {}).get("question")
    proof = answers[-1].get("evidence", {}).get("price_basis") if answers else None
    if isinstance(proof, dict):
        verified = proof.get("question_quote") == question and proof.get("reply_quote") == "合计"
    else:
        verified = proof == f"{question}\n回复：合计"
    linked = bool(
        question
        and verified
        and len(answers) == 2
        and answers[-1].get("state") == "completed"
        and answers[-1].get("stored", {}).get("price_basis") == "all_seats"
    )
    return dict(
        unprefixed=[int(cases.get("unprefixed", {}).get("created", False)), 1],
        linked_scope=[int(linked), 1],
        fields=[correct, total],
        tools=[tools, reviews],
    )


def validate_report(report):
    version = report["version"]
    cases = report["cases"]
    assert version in ("v1", "v2") and report["budget"] == 6
    assert set(cases) == set(EXPECTED) | {"chain28", "chain1100"}
    for name, case in cases.items():
        required_steps = len(EXPECTED.get(name, []))
        if name == "unprefixed" and version == "v1":
            required_steps = 0
        assert len(case["steps"]) == required_steps
        assert case["recoveries"] == int(name == "recovery")
        assert case["calls"] == sum(step["calls"] for step in case["steps"])
        for step in case["steps"]:
            assert 0 < step["calls"] <= report["budget"]
            assert set(step["stored"]) == set(step["evidence"])
            assert step["tools"][:4] == TOOLS
        assert case["unexpected_actions"] == []
        assert case["confirmed_deliveries"] == len(case["simulated_deliveries"])
        assert all(s["state"] == "completed" and s["error"] is None for s in case["steps"])
        expected = {"software": ["补件", "结果"], "equipment": ["结果"], "scope": ["补件"]}
        assert case["simulated_deliveries"] == expected.get(name, [])
    for name in ("equipment", "software"):
        assert cases[name]["foreign_http"] == [404, 404] and cases[name]["decision"] == "approved"
    assert cases["software"]["stale_approval"] == 409
    assert cases["software"]["totals"] == [None, "7200.00", "11520.00"]
    assert cases["equipment"]["totals"] == ["2400.00"]
    assert cases["recovery"]["policy_reads"] == (2 if version == "v1" else 1)
    assert cases["recovery"]["suggestions"] == 1
    [recovered] = cases["recovery"]["steps"]
    assert recovered["version"] == 2 and cases["recovery"]["totals"] == ["7200.00"]
    assert recovered["policy_reads"] == cases["recovery"]["policy_reads"]
    if version == "v2":
        questions = cases["unprefixed"]["questions"]
        assert {"item", "months"} <= set(questions) and "seats" not in questions
        assert "600 元是每席还是三个席位合计？" in cases["scope"]["question"]
    assert cases["scope"]["totals"] == [None, None]
    assert cases["scope"]["basis"] == ("all_seats" if version == "v2" else None)
    assert cases["unprefixed"]["created"] == (version == "v2")
    for name in ("chain28", "chain1100"):
        assert cases[name]["independent_claimed"] and cases[name]["blocked_thread_unchanged"]
    if version == "v2":
        result = scores(report)
        assert all(hits == total for hits, total in result.values())


if __name__ == "__main__":
    for name in sys.argv[1:]:
        report = json.loads(Path(name).read_text(encoding="utf8"))
        validate_report(report)
        print(report["version"], scores(report))
        for key, case in report["cases"].items():
            print(
                key,
                case["calls"],
                case["elapsed_ms"],
                case["policy_reads"],
                case["totals"],
                [s["error"] for s in case["steps"]],
            )
