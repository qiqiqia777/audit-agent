"""V2-09 only: test signals have no authority to decide or send."""

import pytest
from email_agent.durable.bridge import invoke
from email_agent.purchase.worker import run_once
from evals.integration.test_v2_review import order as order
from evals.integration.test_procurement_postgres import config as config


@pytest.mark.parametrize("reason", ["materials", "manager"])
def test_review_while_parked(order, tmp_path, reason):
    store, other = order
    path = str(tmp_path / "wait.sqlite")
    sleeping = invoke("wait_probe.mts", dict(path=path, reason=reason))
    assert not sleeping["active"]
    assert run_once(store, tmp_path)
    assert store.detail(other, "design")["review"]["estimated_total_cny"] == "2400.00"
    wake = dict(path=path, reason=reason, id=sleeping["id"])
    resumed = invoke("wait_probe.mts", wake)
    assert resumed == dict(delivery="delivered", outcome=dict(status="completed", result=reason))
    assert invoke("wait_probe.mts", wake)["delivery"] == "closed"
