"""Offline, all-or-nothing SQLite import into an empty versioned PG schema.

Stop the mailbox and business worker before running. Keep their data directory
(including imap_state.json) in place. Never pass a live, changing source database.
"""
import hashlib
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from email_agent.procurement_postgres import connect, initialize, schema_version


TABLES = (
    "original_mail", "applications", "outbound_aliases", "review_jobs", "followups",
    "followup_attempts", "incoming_changes", "revisions", "notification_attempts",
    "conversation_index",
)
IDENTITIES = {"applications": "id", "review_jobs": "id", "followups": "id",
              "followup_attempts": "id", "incoming_changes": "arrival_id",
              "notification_attempts": "id", "conversation_index": "id"}


class ImportRejected(RuntimeError):
    """Safe import error; excludes source records and connection credentials."""


def _rows(db, table, columns):
    order = "rowid" if table == "incoming_changes" else ",".join(columns)
    selected = ["rowid AS arrival_id" if c == "arrival_id" else c for c in columns]
    return db.execute(f"SELECT {','.join(selected)} FROM {table} ORDER BY {order}").fetchall()


def import_sqlite(source, config):
    """Read a consistent source snapshot; upgrade only a temporary backup copy.

    Re-running against nonempty targets is deliberately refused. On any insert or
    verification error the whole import rolls back; restart against that empty
    schema. The retained IMAP cursor is neither reset nor advanced by this tool.
    """
    from email_agent.procurement import ProcurementStore
    from psycopg import Error, sql

    source = Path(source).resolve(strict=True)
    initialize(config)
    try:
        with tempfile.TemporaryDirectory(prefix="procurement-import-") as directory:
            snapshot = Path(directory) / "snapshot.sqlite"
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
                if src.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise ImportRejected("Source integrity check failed")
                tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {"applications", "original_mail"} <= tables or tables - set(TABLES) - {"sqlite_sequence"}:
                    raise ImportRejected("Unsupported source table inventory")
                with closing(sqlite3.connect(snapshot)) as dst:
                    src.backup(dst)
            # Reuse the existing legacy category/closed_at/attempt backfills on
            # the disposable copy, never the source or its backup.
            ProcurementStore(snapshot)
            with closing(sqlite3.connect(snapshot)) as src, connect(config) as db:
                schema_version(db)
                target_tables = TABLES + ('inbound_mail', 'inbound_events', 'inbound_resolutions')
                db.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(
                    sql.SQL(",").join(sql.Identifier(t) for t in target_tables)))
                if any(db.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(
                    sql.Identifier(t))).fetchone() for t in target_tables):
                    raise ImportRejected("Target is not empty; import refused")
                counts = {}
                digests = {}
                for table in TABLES:
                    columns = [r[0] for r in db.execute(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position",
                        (config.schema, table))]
                    source_columns = {r[1] for r in src.execute(f"PRAGMA table_info({table})")}
                    if source_columns != set(columns) - ({"arrival_id"} if table == "incoming_changes" else set()):
                        raise ImportRejected("Unsupported source columns")
                    rows = _rows(src, table, columns)
                    statement = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                        sql.Identifier(table), sql.SQL(",").join(map(sql.Identifier, columns)),
                        sql.SQL(",").join(sql.Placeholder() for _ in columns))
                    for row in rows:
                        db.execute(statement, row)
                    # Compare every value, including raw JSON/text and money,
                    # rather than accepting matching row counts alone.
                    actual = db.execute(sql.SQL("SELECT {} FROM {}").format(
                        sql.SQL(",").join(map(sql.Identifier, columns)), sql.Identifier(table))).fetchall()
                    def encode(row):
                        return json.dumps(row, ensure_ascii=True, allow_nan=False)
                    expected = sorted(map(encode, rows))
                    if sorted(map(encode, actual)) != expected:
                        raise ImportRejected("Imported values differ from source snapshot")
                    counts[table] = len(rows)
                    digests[table] = hashlib.sha256("\n".join(expected).encode()).hexdigest()
                for table, column in IDENTITIES.items():
                    maximum = db.execute(sql.SQL("SELECT coalesce(max({}),0) FROM {}").format(
                        sql.Identifier(column), sql.Identifier(table))).fetchone()[0]
                    # ALTER SEQUENCE is transactional (setval is not).
                    sequence = db.execute("SELECT pg_get_serial_sequence(%s,%s)",
                                          (f"{config.schema}.{table}", column)).fetchone()[0]
                    db.execute(sql.SQL("ALTER SEQUENCE {} RESTART WITH {}").format(
                        sql.Identifier(config.schema, sequence.split(".")[-1]),
                        sql.Literal(max(1, maximum + 1))))
                return {"tables": counts, "sha256": digests, "cursor": "retained in place"}
    except (sqlite3.Error, Error, ValueError, OverflowError):
        raise ImportRejected("Import failed; source unchanged, target transaction rolled back") from None


def main(argv=None):
    import argparse
    from email_agent.procurement_postgres import PostgresConfig, PostgresUnavailable, SchemaVersionError

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        report = import_sqlite(args.source, PostgresConfig(**json.loads(args.config.read_text())))
    except (OSError, ValueError, TypeError, ImportRejected, PostgresUnavailable, SchemaVersionError):
        parser.exit(1, "Import refused; inspect configuration and source locally; no records printed\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
