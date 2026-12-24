"""Offline provider interruption after pi commits the read-only tools."""

import json
import shutil
from types import SimpleNamespace

import pytest

from email_agent.procurement import ProcurementStore
from email_agent.purchase.review import contract
from evals.legacy_review import claim_fixture
from evals.integration.test_procurement_consumer import STAFF, mail
from evals.probes import v2_pair


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
def test_provider_timeout_resume(tmp_path, monkeypatch):
    store = ProcurementStore(tmp_path / "db.sqlite", model_review=True, v2_intake=True)
    store.intake(mail("<retry@test>"), STAFF)
    spec = contract(claim_fixture(store)["snapshot"])
    script = spec["script"]
    seen = []
    children = []
    popen = v2_pair.subprocess.Popen

    def launch(*args, **kwargs):
        children.append(popen(*args, **kwargs))
        return children[-1]

    monkeypatch.setattr(v2_pair.subprocess, "Popen", launch)

    def provider(args):
        seen.append(args["messages"])
        if len(seen) == 2:
            raise TimeoutError
        names = {1: script["reads"], 3: [spec["submit"]], 4: []}[len(seen)]
        calls = [
            dict(
                id=name,
                function=dict(
                    name=name,
                    arguments=json.dumps(script["proposal"] if name == spec["submit"] else {}),
                ),
            )
            for name in names
        ]
        msg = SimpleNamespace(model_dump=lambda: dict(content="ok", tool_calls=calls))
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    with pytest.raises(TimeoutError):
        v2_pair.durable(tmp_path, spec, provider)
    assert children[0].returncode is not None
    result = v2_pair.durable(tmp_path, spec, provider)
    assert seen[1] == seen[2]
    assert result["calls"] == len(seen) == 4
    assert result["tools"] == [*script["reads"], spec["submit"]]
    assert all(result["attempts"].count(name) == 1 for name in result["tools"])
    assert result["review"]["estimated_total_cny"] == "7200.00"


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
def test_provider_timeout_consumes_last_call(tmp_path, monkeypatch):
    store = ProcurementStore(tmp_path / "db.sqlite", model_review=True, v2_intake=True)
    store.intake(mail("<budget@test>"), STAFF)
    spec = contract(claim_fixture(store)["snapshot"])
    monkeypatch.setattr(v2_pair, "BUDGET", 1)

    def timeout(args):
        raise TimeoutError

    with pytest.raises(TimeoutError):
        v2_pair.durable(tmp_path, spec, timeout)
    with pytest.raises(RuntimeError, match="BudgetExceeded"):
        v2_pair.durable(tmp_path, spec, lambda args: pytest.fail("extra provider call"))
