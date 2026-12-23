"""Resume pre-description-change jobs with real pi and simulated PG ownership."""

from contextlib import nullcontext
import shutil
from unittest.mock import Mock

import pytest

from email_agent.procurement import ProcurementStore
from email_agent.purchase import worker
from evals.integration.test_procurement_consumer import STAFF, mail


@pytest.mark.parametrize("change", ["legacy", "unknown", "materials", "policy", "case", "budget"])
def test_resume_description_upgrade(tmp_path, monkeypatch, change):
    if not shutil.which("node") and change == "legacy":
        pytest.skip("requires Node")
    store = ProcurementStore(tmp_path / "db.sqlite", model_review=True, v2_intake=True)
    ident = store.intake(mail("<upgrade@test>"), STAFF)
    monkeypatch.setattr(worker, "model_owner", lambda _: nullcontext(Mock()))
    current = worker.contract
    receipts = []
    invoke = worker.invoke

    def tracked(script, data, **kwargs):
        receipt = invoke(script, data, **kwargs)
        receipts.append((receipt["execution"], receipt["attempts"], receipt["calls"]))
        return receipt

    monkeypatch.setattr(worker, "invoke", tracked)

    def previous(*args):
        spec = current(*args)
        spec["tools"][-1]["description"] = (
            "unknown" if change == "unknown" else "提交建议和逐字段证据，不能审批或发信"
        )
        if change == "materials":
            spec["reads"]["read_request"]["materials"]["item"] = "changed"
        if change == "policy":
            spec["reads"]["read_policy"]["version"] = "old"
        if change == "case":
            spec["reads"]["search_cases"].append({"id": -1})
        return spec

    monkeypatch.setattr(worker, "contract", previous)
    with pytest.raises(worker.Interrupted):
        worker.run_once(
            store, tmp_path, cut="before_write" if change == "legacy" else "before_submit"
        )
    monkeypatch.setattr(worker, "contract", current)
    if change != "legacy":
        monkeypatch.setattr(worker, "invoke", Mock(side_effect=AssertionError))
    assert worker.run_once(store, tmp_path, budget=5 if change == "budget" else 6)
    row = store.detail(ident, "design")
    review = row["model_review"]
    if change == "legacy":
        assert review["state"] == "completed", review.get("error")
        assert len(receipts) == 2 and receipts[0] == receipts[1]
        assert receipts[0][2] > 0
        assert row["version"] == 2
        assert row["review"]["estimated_total_cny"] == "7200.00"
        assert not worker.run_once(store, tmp_path)
    else:
        assert review["error"] == ("CaseUnavailable" if change == "case" else "ContractChanged")
