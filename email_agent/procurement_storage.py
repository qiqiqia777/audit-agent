"""Shared explicit opt-in for the procurement mailbox, worker and HTTP entrypoints."""
import json
import os
from pathlib import Path

from email_agent.procurement import ProcurementStore
from email_agent.procurement_postgres import PostgresConfig


def open_store(path, model_review=True):
    private_config = os.getenv("PROCUREMENT_POSTGRES_CONFIG")
    config = None
    if private_config:
        try:
            config = PostgresConfig(**json.loads(Path(private_config).read_text()))
        except (OSError, ValueError, TypeError):
            raise ValueError("Invalid private procurement PostgreSQL configuration") from None
    return ProcurementStore(path, model_review=model_review, postgres=config)
