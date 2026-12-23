"""V2-12 scoring must count missing or rejected observations."""

from evals.probes.procurement_score import score_step, scores


def test_missing_does_not_disappear_from_denominator():
    result = scores({"cases": {}})
    assert result["fields"][0] == 0 and result["fields"][1] > 0
    assert result["linked_scope"] == [0, 1] and result["unprefixed"] == [0, 1]
    assert result["tools"] == [0, 8]


def test_rejected_proposal_does_not_count_as_verified_scope():
    report = {
        "cases": {
            "scope": {
                "steps": [
                    {},
                    {
                        "proposal": {"price_basis": "all_seats"},
                        "stored": {"price_basis": "all_seats"},
                        "state": "failed",
                    },
                ]
            }
        }
    }
    assert scores(report)["linked_scope"] == [0, 1]


def test_incorrect_types_fabricated_fields_and_missing_reads():
    step = dict(stored={"seats": True, "months": 1}, state="completed", tools=["submit_review"])
    assert score_step({"seats": 1}, step) == (0, 2, 0)


def test_completed_review_needs_matching_linked_evidence():
    step = dict(stored={"price_basis": "all_seats"}, state="completed", evidence={})
    report = {
        "cases": {"scope": {"question": "600 元是每席还是三个席位合计？", "steps": [{}, step]}}
    }
    assert scores(report)["linked_scope"] == [0, 1]
    step["evidence"]["price_basis"] = "600 元是每席还是三个席位合计？\n回复：合计"
    assert scores(report)["linked_scope"] == [1, 1]


def test_archived_results_have_complete_observations():
    import json
    from pathlib import Path
    from evals.probes.procurement_score import validate_report

    directory = Path(__file__).resolve().parents[2] / "docs/prd/evidence/v2-12"
    for version in ("v1", "v2"):
        report = json.loads((directory / f"{version}.json").read_text(encoding="utf8"))
        assert report["version"] == version
        validate_report(report)


def test_short_reply_cannot_hide_wrong_recipient():
    from evals.probes.procurement_score import delivery_errors

    expected = [(3, "fictional@example.invalid", "补件")]
    assert delivery_errors(expected, expected) == []
    assert delivery_errors(expected, [(3, "other@example.invalid", "补件")]) == ["wrong_recipient"]
    assert delivery_errors(expected, [(4, "fictional@example.invalid", "补件")]) == [
        "wrong_application"
    ]
    assert delivery_errors([], expected) == ["unexpected_delivery_count"]


def test_original_scenario_regressions_fail_even_with_correct_field_scores():
    import json
    from pathlib import Path

    import pytest

    from evals.probes.procurement_score import validate_report

    archive = Path(__file__).resolve().parents[2] / "docs/prd/evidence/v2-12/v2.json"
    for mutation in (
        "missing_term",
        "repeat_seats",
        "wrong_version",
        "wrong_total",
        "reads",
        "wrong_question",
    ):
        report = json.loads(archive.read_text(encoding="utf8"))
        cases = report["cases"]
        questions = cases["unprefixed"]["questions"]
        recovery = cases["recovery"]
        if mutation == "missing_term":
            questions.remove("months")
        elif mutation == "repeat_seats":
            questions.append("seats")
        elif mutation == "wrong_version":
            recovery["steps"][0]["version"] = 1
        elif mutation == "wrong_total":
            recovery["totals"] = [None]
        elif mutation == "wrong_question":
            cases["scope"]["question"] = "600 元是月费还是年费？"
            cases["scope"]["steps"][1]["evidence"]["price_basis"] = (
                "600 元是月费还是年费？\n回复：合计"
            )
        else:
            recovery["steps"][0]["policy_reads"] += 1
        assert scores(report) == scores(json.loads(archive.read_text(encoding="utf8")))
        with pytest.raises(AssertionError):
            validate_report(report)
