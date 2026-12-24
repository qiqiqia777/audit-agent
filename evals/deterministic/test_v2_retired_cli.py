"""The retired launcher must exit before loading settings or opening a queue."""

import runpy
import sys
import tomllib
from pathlib import Path

import pytest

from email_agent.config import AppConfig


def test_only_v2_review_script():
    project = Path(__file__).resolve().parents[2] / "pyproject.toml"
    scripts = tomllib.loads(project.read_text(encoding="utf-8"))["project"]["scripts"]
    assert scripts["procurement-review-v2"] == "email_agent.purchase.worker:main"
    assert "procurement-review" not in scripts


def test_old_module_rejects_retry_before_config(monkeypatch):
    module = "email_agent.procurement_worker"
    monkeypatch.delitem(sys.modules, module, raising=False)
    monkeypatch.setattr(sys, "argv", [module, "--once", "--retry-failed"])
    monkeypatch.setattr(AppConfig, "from_env", lambda *_: pytest.fail("read configuration"))
    with pytest.raises(SystemExit, match="email_agent.purchase.worker"):
        runpy.run_module(module, run_name="__main__")


@pytest.mark.parametrize("name", ["model", "software", "expressions"])
def test_retired_verification_scripts_exit_before_arguments(name, monkeypatch):
    import argparse

    script = Path(__file__).resolve().parents[2] / "scripts" / f"verify_procurement_{name}.py"
    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", lambda *_: pytest.fail("parsed args"))
    with pytest.raises(SystemExit, match="V1 审查入口已停用"):
        runpy.run_path(str(script), run_name="__main__")


def test_old_module_has_no_worker():
    from email_agent import procurement_worker

    assert not hasattr(procurement_worker, "work_once")


@pytest.mark.parametrize("v2, database, schema", [
    (True, None, None),
    (False, "production", "test_issue57_" + "a" * 32),
    (False, "procurement_test", "public"),
])
def test_legacy_fixture_rejects_non_test_queue(v2, database, schema):
    from types import SimpleNamespace

    from evals.legacy_review import work_once

    pg = SimpleNamespace(database=database, schema=schema) if database else None
    store = SimpleNamespace(v2_intake=v2, postgres=pg, claim_review=lambda: pytest.fail("claimed"))
    with pytest.raises(ValueError, match="isolated"):
        work_once(store, None, "offline-test")


def test_store_has_no_legacy_claim():
    from email_agent.procurement import ProcurementStore

    assert not hasattr(ProcurementStore, "claim_review")


@pytest.mark.parametrize("marker", [None, "", "{}", "legacy", '{"executor":"pi"}'])
def test_unmarked_write_cannot_drain_legacy_job(tmp_path, marker):
    from contextlib import closing

    from email_agent.procurement import ProcurementStore
    from evals.integration.test_procurement_consumer import STAFF, mail

    store = ProcurementStore(tmp_path / "old.sqlite", model_review=True)
    ident = store.intake(mail("<old@test>"), STAFF)
    with closing(store.connect()) as db, db:
        db.execute("UPDATE review_jobs SET state='running', result=?", (marker,))
        job = dict(db.execute("SELECT * FROM review_jobs").fetchone())
    with pytest.raises(TypeError):
        store.finish_review(job, error="OldWorker")
    with pytest.raises(ValueError, match="claim"):
        store.finish_review(job, error="OldWorker", claim=marker)
    with closing(store.connect()) as db:
        assert dict(db.execute("SELECT * FROM review_jobs").fetchone()) == job
    assert store.detail(ident, "design")["version"] == 1


def test_legacy_fixture_rejects_workspace_sqlite():
    from types import SimpleNamespace

    from evals.legacy_review import work_once

    store = SimpleNamespace(v2_intake=False, postgres=None, path=Path.cwd() / "runtime.sqlite")
    with pytest.raises(ValueError, match="isolated"):
        work_once(store, None, "offline-test")


def test_wrong_execution_cannot_complete_owned_review(tmp_path):
    import json

    from email_agent.procurement import ProcurementStore
    from email_agent.purchase.worker import claim
    from evals.integration.test_procurement_consumer import STAFF, mail

    store = ProcurementStore(tmp_path / "new.sqlite", model_review=True, v2_intake=True)
    ident = store.intake(mail("<new@test>"), STAFF)
    work = claim(store)
    result = dict(execution="unrelated", review={"questions": []}, materials={})
    with pytest.raises(ValueError, match="execution"):
        store.finish_review(work["job"], result, claim=json.dumps(work["binding"]))
    row = store.detail(ident, "design")
    assert row["version"] == 1 and row["model_review"]["state"] == "running"
