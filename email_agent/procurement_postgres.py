"""Opt-in PostgreSQL schema foundation; does not switch ProcurementStore's backend."""

import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path


class PostgresUnavailable(RuntimeError):
    """Safe diagnostic without connection strings or server-provided details."""


class SchemaVersionError(RuntimeError):
    """Refuse unknown or unversioned schemas instead of adopting existing data."""


@dataclass(frozen=True)
class PostgresConfig:
    database: str
    user: str
    password: str = field(repr=False)
    host: str = "127.0.0.1"
    port: int = 5432
    schema: str = "procurement"

    def __post_init__(self):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", self.schema) or (
            self.schema == "public" or self.schema.startswith("pg_")
        ):
            raise ValueError("Use a dedicated lowercase procurement schema")
        if not self.database or not self.user or not 1 <= self.port <= 65535:
            raise ValueError("Database, user and a valid port are required")


@contextmanager
def connect(config):
    """Commit on success, rollback on error, always close; no global connection."""
    try:
        import psycopg
        from psycopg import sql
    except ImportError:
        raise PostgresUnavailable("Install the optional postgres extra") from None
    try:
        db = psycopg.connect(
            host=config.host, port=config.port, dbname=config.database,
            user=config.user, password=config.password, connect_timeout=5,
        )
    except psycopg.Error:
        raise PostgresUnavailable(
            "PostgreSQL connection failed; check service, database and credentials locally"
        ) from None
    with db:
        db.execute(sql.SQL("SET search_path TO {}, pg_catalog").format(
            sql.Identifier(config.schema)))
        yield db


def schema_version(db):
    rows = db.execute("SELECT version FROM procurement_schema_version").fetchall()
    if len(rows) != 1 or rows[0][0] not in (1, 2, 3, 4, 5, 6):
        raise SchemaVersionError("Unsupported procurement schema version")
    return rows[0][0]


def initialize(config):
    """Atomically initialize or upgrade a dedicated versioned schema."""
    with connect(config) as db:
        from psycopg import sql

        db.execute("SELECT pg_advisory_xact_lock(hashtext(current_database()), hashtext(%s))",
                   (config.schema,))
        db.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(config.schema)))
        tables = {row[0] for row in db.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname=%s", (config.schema,))}
        if tables:
            if "procurement_schema_version" not in tables:
                raise SchemaVersionError("Refusing an unversioned nonempty schema")
            expected = {
                "original_mail", "outbound_aliases", "applications", "review_jobs",
                "followups", "followup_attempts", "incoming_changes", "revisions",
                "notification_attempts", "procurement_schema_version",
            }
            version = schema_version(db)
            if version >= 2:
                expected.add('conversation_index')
            if version >= 3:
                expected.update({'inbound_mail', 'inbound_events'})
            if version >= 4:
                expected.add('inbound_resolutions')
            if tables != expected:
                raise SchemaVersionError("Procurement schema table inventory differs from version")
            if version == 1:
                db.execute(Path(__file__).with_name('procurement_schema_v2.sql').read_text())
            if version < 3:
                db.execute(Path(__file__).with_name('procurement_schema_v3.sql').read_text())
            if version < 4:
                db.execute(Path(__file__).with_name('procurement_schema_v4.sql').read_text())
            if version < 5:
                db.execute(Path(__file__).with_name('procurement_schema_v5.sql').read_text())
            if version < 6:
                db.execute(Path(__file__).with_name('procurement_schema_v6.sql').read_text())
            return schema_version(db)
        other_objects = db.execute(
            "SELECT 1 FROM pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid "
            "WHERE n.nspname=%s LIMIT 1", (config.schema,)
        ).fetchone()
        if other_objects:
            raise SchemaVersionError("Refusing an unversioned nonempty schema")
        migration = Path(__file__).with_name("procurement_schema_v1.sql").read_text()
        db.execute(migration)
        db.execute(Path(__file__).with_name('procurement_schema_v2.sql').read_text())
        db.execute(Path(__file__).with_name('procurement_schema_v3.sql').read_text())
        db.execute(Path(__file__).with_name('procurement_schema_v4.sql').read_text())
        db.execute(Path(__file__).with_name('procurement_schema_v5.sql').read_text())
        db.execute(Path(__file__).with_name('procurement_schema_v6.sql').read_text())
        return schema_version(db)


def main(argv=None):
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Initialize a dedicated PostgreSQL procurement schema")
    parser.add_argument("--config", required=True, type=Path, help="Private JSON connection configuration")
    parser.add_argument("--schema", required=True)
    args = parser.parse_args(argv)
    try:
        config = json.loads(args.config.read_text())
        version = initialize(PostgresConfig(**config, schema=args.schema))
    except (OSError, ValueError, TypeError, PostgresUnavailable, SchemaVersionError):
        parser.exit(1, "Initialization failed; check private configuration, connection and schema version\n")
    print(f"Procurement schema version {version}")


if __name__ == "__main__":
    main()
