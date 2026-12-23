"""Run the historical PostgreSQL chain with the V2 intake path enabled."""

import pytest

from evals.integration.test_procurement_dependency_scan import run_chain
from evals.integration.test_procurement_postgres import config as config


@pytest.mark.parametrize("length,all_references", [(28, True), (1100, False)])
def test_v2_chain(config, tmp_path, monkeypatch, length, all_references):
    run_chain(config, tmp_path, monkeypatch, length, all_references, v2_intake=True)
