"""Opt-in configuration is safe without importing a PostgreSQL driver."""

import pytest

from email_agent.procurement_postgres import PostgresConfig


@pytest.mark.parametrize("schema", ["public", "pg_catalog", "MixedCase", "x;drop", "", "a" * 64])
def test_reject_shared_or_unsafe_schema(schema):
    with pytest.raises(ValueError):
        PostgresConfig(database="fictional", user="procurement", password="secret", schema=schema)


def test_password_is_not_in_config_representation():
    config = PostgresConfig(database="fictional", user="procurement", password="fictional-secret")
    assert config.password not in repr(config)
