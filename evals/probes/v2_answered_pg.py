"""Run explicitly with the sibling late-scope test on the Ubuntu test host."""
from evals.integration.test_procurement_postgres import config as config
from email_agent.procurement import ProcurementStore


def test_answered_quote_pg(config, tmp_path, monkeypatch):
    from pathlib import Path

    here = Path(__file__).resolve().parent
    monkeypatch.syspath_prepend(str(here if (here / "test_v2_late_scope.py").exists() else here.parent / "deterministic"))
    from test_v2_late_scope import check_answered_quote

    store = ProcurementStore(tmp_path / "unused.sqlite", model_review=True, v2_intake=True, postgres=config)
    check_answered_quote(store)
