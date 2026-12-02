"""Run on Ubuntu, against a dedicated test database only.

PROCUREMENT_PG_TEST_CONFIG names a private JSON file with host/port/user/password/test_db.
Each test owns a random schema; no database-wide cleanup is permitted.
"""

import json
import os
import uuid
from pathlib import Path

import pytest


@pytest.fixture
def config():
    path = os.getenv("PROCUREMENT_PG_TEST_CONFIG")
    if not path:
        pytest.skip("requires explicit Ubuntu test database configuration")
    from email_agent.procurement_postgres import PostgresConfig, connect

    data = json.loads(Path(path).read_text())
    if data["test_db"] != "procurement_test":
        pytest.fail("Use only the dedicated procurement_test database")
    cfg = PostgresConfig(
        host=data["host"], port=data["port"], database=data["test_db"],
        user=data["user"], password=data["password"],
        schema="test_issue57_" + uuid.uuid4().hex,
    )
    yield cfg
    from psycopg import sql
    with connect(cfg) as db:
        db.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(cfg.schema)))


def test_initialize_repeat_constraints_and_version(config):
    from email_agent.procurement_postgres import connect, initialize, schema_version
    from psycopg.errors import ForeignKeyViolation, UniqueViolation

    assert initialize(config) == 2
    assert initialize(config) == 2
    with connect(config) as db:
        assert db.execute("SELECT current_database()").fetchone()[0] == "procurement_test"
        permissions = db.execute(
            "SELECT rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname=current_user"
        ).fetchone()
        assert permissions == (False, False, False)
        print("PostgreSQL", db.execute("SHOW server_version").fetchone()[0])
        assert schema_version(db) == 2
        assert db.execute("SELECT count(*) FROM applications").fetchone()[0] == 0
        ident = db.execute("""INSERT INTO applications
            (inbound_key,sender,department,materials,review)
            VALUES ('mid:fictional','staff@example.invalid','test','{}','{}') RETURNING id
            """).fetchone()[0]
        db.execute("INSERT INTO review_jobs(application_id,version) VALUES (%s,1)", (ident,))
        db.execute("SET TIME ZONE 'Pacific/Honolulu'")
        timestamp = db.execute("""INSERT INTO notification_attempts
            (application_id,actor,recipient,body,state) VALUES (%s,'test','x@example.invalid','x','draft')
            RETURNING created_at""", (ident,)).fetchone()[0]
        utc_now = db.execute("SELECT to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC',"
                             "'YYYY-MM-DD HH24:MI:SS')").fetchone()[0]
        assert timestamp == utc_now
    with pytest.raises(UniqueViolation), connect(config) as db:
        db.execute("INSERT INTO review_jobs(application_id,version) VALUES (%s,1)", (ident,))
    with pytest.raises(ForeignKeyViolation), connect(config) as db:
        db.execute("INSERT INTO review_jobs(application_id,version) VALUES (-999,1)")
    with connect(config) as db:
        assert db.execute("SELECT count(*) FROM review_jobs").fetchone()[0] == 1


def test_reject_newer_version(config):
    from email_agent.procurement_postgres import SchemaVersionError, connect, initialize

    initialize(config)
    with connect(config) as db:
        db.execute("UPDATE procurement_schema_version SET version=999")
    with pytest.raises(SchemaVersionError):
        initialize(config)


def test_transaction_rolls_back(config):
    from email_agent.procurement_postgres import connect, initialize

    initialize(config)
    with pytest.raises(RuntimeError), connect(config) as db:
        db.execute("INSERT INTO original_mail VALUES ('mid:rollback','fictional')")
        raise RuntimeError("injected interruption")
    with connect(config) as db:
        assert db.execute("SELECT count(*) FROM original_mail").fetchone()[0] == 0


def test_reject_unversioned_objects(config):
    from email_agent.procurement_postgres import SchemaVersionError, connect, initialize
    from psycopg import sql

    with connect(config) as db:
        db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(config.schema)))
        db.execute(sql.SQL("CREATE TABLE {}.foreign_data(id integer)").format(
            sql.Identifier(config.schema)))
    with pytest.raises(SchemaVersionError):
        initialize(config)


def test_connection_failure_is_redacted(config):
    from dataclasses import replace
    from email_agent.procurement_postgres import PostgresUnavailable, connect

    cfg = replace(config, port=1, password="fictional-secret-do-not-print")
    with pytest.raises(PostgresUnavailable) as error:
        with connect(cfg):
            pass
    assert cfg.password not in str(error.value)
    assert cfg.password not in repr(cfg)
