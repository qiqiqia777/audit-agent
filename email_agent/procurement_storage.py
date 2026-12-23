"""Shared explicit opt-in for the procurement mailbox, worker and HTTP entrypoints."""
import json
import os
from pathlib import Path

from email_agent.procurement import ProcurementStore
from email_agent.procurement_postgres import PostgresConfig


def open_store(path, model_review=True, *, offline=False, require_postgres=False):
    private_config = os.getenv("PROCUREMENT_POSTGRES_CONFIG")
    config = None
    if private_config:
        try:
            config = PostgresConfig(**json.loads(Path(private_config).read_text()))
        except (OSError, ValueError, TypeError):
            raise ValueError("Invalid private procurement PostgreSQL configuration") from None
    if require_postgres and config is None:
        raise ValueError("V2 requires PostgreSQL")
    if offline and (config is None or config.database != "procurement_test"):
        raise ValueError("Offline worker requires procurement_test")
    return ProcurementStore(path, model_review=model_review, postgres=config)
