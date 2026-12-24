"""Run the same two-worker workload with independent PG sessions on Ubuntu."""

from evals.deterministic.test_v2_serial_restart import exercise_restart
from evals.integration.test_procurement_postgres import config as config


def test_serial_restart_postgres(config, tmp_path, monkeypatch):
    exercise_restart(tmp_path, monkeypatch, config)
