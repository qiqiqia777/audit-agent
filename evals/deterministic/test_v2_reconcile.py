"""Fail closed on mismatched historical summaries and simulated deliveries."""

import pytest

from evals.probes.v2_reconcile import reconcile


@pytest.mark.parametrize("fault", ["none", "amount", "revision", "attempt", "evidence", "duplicate", "extra"])
def test_reconcile(fault):
    history, replay = [], []
    for version in ("v1", "v2"):
        history.extend([dict(version=version, attempt=1), dict(tokens=100, tools=["submit_review"])])
        if version == "v2":
            history.append(dict(matches=dict(application=True, version=True, materials=True, evidence=True)))
        row = dict(version=version, state="completed", revision=2, total="7200.00", calls=1)
        history.append(row)
        replay.extend([row.copy(), dict(version=version, browser=True, deliveries=1)])
    if fault == "none":
        assert len(reconcile(history, replay)) == 2
        return
    if fault == "amount":
        replay[0]["total"] = "7201.00"
    elif fault == "revision":
        replay[2]["revision"] = 3
    elif fault == "attempt":
        history[0]["attempt"] = 2
    elif fault == "evidence":
        history[-2]["matches"]["evidence"] = False
    elif fault == "duplicate":
        replay[-1]["deliveries"] = 2
    else:
        history.append(history[0])
    with pytest.raises(ValueError):
        reconcile(history, replay)
