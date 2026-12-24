"""Real CLI, PostgreSQL and pi. Only the external model HTTP call is simulated."""

from dataclasses import asdict
import json
import sys
from types import SimpleNamespace

import pytest

from email_agent.procurement import ProcurementStore
from email_agent.purchase import worker
from evals.integration.test_procurement_consumer import STAFF, mail
from evals.integration.test_procurement_postgres import config as config


def test_cli_review(config, tmp_path, monkeypatch):
    import openai

    store = ProcurementStore(
        tmp_path / "unused", model_review=True, postgres=config, v2_intake=True
    )
    text = "申请订阅霜叶软件用于制图，4席，期限6个月，每席位每月90元，报价360元"
    ident = store.intake(mail("<p0cli@test>", text, "设计组"), STAFF)
    path = tmp_path / "test.json"
    path.touch(mode=0o600)
    path.write_text(json.dumps(asdict(config)))
    monkeypatch.setenv("PROCUREMENT_POSTGRES_CONFIG", str(path))
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-only-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("DEEPSEEK_MODEL", "test-model")
    monkeypatch.setattr(
        sys, "argv", ["worker", "--env-file", str(tmp_path / "absent"), "--live", "--once"]
    )
    calls = []

    def create(**args):
        assert args["model"] == "test-model"
        assert "fixture-only-key" not in json.dumps(args)
        calls.append(args)
        proposal = {}
        if len(calls) == 1:
            names = ["read_request", "read_policy", "search_cases"]
        elif len(calls) == 2:
            source = json.loads(next(m["content"] for m in args["messages"] if m["role"] == "tool"))
            assert source["quote_conflict"] and "amount" not in source["materials"]
            names = ["submit_review"]
            proposal = dict(
                application=ident,
                version=1,
                materials=source["materials"],
                evidence=source["evidence"],
                cases=[],
                clauses=["SW-2"],
                summary="核对两处报价",
            )
        else:
            names = []
        reply = dict(
            content="ok",
            tool_calls=[
                dict(id=name, function=dict(name=name, arguments=json.dumps(proposal)))
                for name in names
            ],
        )
        message = SimpleNamespace(model_dump=lambda **_: reply)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    def client(**options):
        assert options["max_retries"] == 0
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    monkeypatch.setattr(openai, "OpenAI", client)
    worker.main()
    worker.main()
    row = store.detail(ident, "design")
    assert row["model_review"]["state"] == "completed"
    assert row["review"]["model_summary"] == "核对两处报价"
    assert row["review"]["estimated_total_cny"] is None
    assert row["review"]["execution_record"]["calls"] == len(calls) == 3
    assert row["review"]["execution_record"]["model"] == "test-model"
    with pytest.raises(ValueError, match="材料"):
        store.decide(ident, "design", "demo", row["version"], "approved")
    assert not store.detail(ident, "design")["notification_attempts"]


def test_linked_probe_uses_worker_claim(config, tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "probes"))
    import v2_link_pg

    store = ProcurementStore(
        tmp_path / "unused", model_review=True, postgres=config, v2_intake=True
    )
    ident = store.intake(mail("<link-p0@test>", "席位数：7"), STAFF)
    stages = []

    def exchange(stage, **frame):
        stages.append(stage)
        if stage == "review":
            assert frame["snapshot"]["id"] == ident
            return {"model": None}
        assert frame["record"]["input_version"] == 1
        return "ok"

    monkeypatch.setattr(v2_link_pg, "exchange", exchange)
    v2_link_pg.review_v2(store, tmp_path, ident, 1)
    assert stages == ["review", "reviewed"]
    from evals.integration.test_v2_wait import wait_state

    assert wait_state(store, ident)["state"] == "pending"
