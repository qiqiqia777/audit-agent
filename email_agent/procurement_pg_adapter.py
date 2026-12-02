"""Finite SQL dialect bridge for the existing procurement business methods.

Only ProcurementStore SQL uses this adapter. No general SQLite emulation or DDL.
"""
import re

from email_agent.procurement_postgres import connect


class Record(dict):
    """Keep the store's existing named and positional row access."""

    def __getitem__(self, key):
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)


def record_factory(cursor):
    names = [column.name for column in (cursor.description or ())]
    return lambda values: Record(zip(names, values))


class BusinessConnection:
    def __init__(self, config):
        self.config = config
        self._scope = connect(config)
        self.db = self._scope.__enter__()
        self.db.row_factory = record_factory

    def __enter__(self):
        return self

    def __exit__(self, kind, error, traceback):
        if kind is None:
            self.db.commit()
        else:
            self.db.rollback()

    def close(self):
        # Read-only callers use closing() without entering a transaction scope.
        self.db.rollback()
        self._scope.__exit__(None, None, None)

    def execute(self, statement, parameters=()):
        if statement == "BEGIN IMMEDIATE":
            # Same schema's short business mutations serialize, as SQLite did.
            # Network calls occur only after this connection has closed.
            return self.db.execute(
                "SELECT pg_advisory_xact_lock(hashtext(current_database()), hashtext(%s))",
                (self.config.schema,),
            )
        statement = statement.replace("ORDER BY rowid", "ORDER BY arrival_id")
        statement = statement.replace(
            "CURRENT_TIMESTAMP",
            "to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')",
        )
        ignore = statement.lstrip().startswith("INSERT OR IGNORE")
        statement = statement.replace("INSERT OR IGNORE", "INSERT")
        # Current store statements have no literal ? or percent characters.
        statement = statement.replace("?", "%s")
        if ignore:
            statement += " ON CONFLICT DO NOTHING"
        generated = re.match(
            r"\s*INSERT INTO (applications|followup_attempts|notification_attempts)\b", statement
        )
        if generated:
            statement += " RETURNING id"
        cursor = self.db.execute(statement, parameters)
        if generated:
            row = cursor.fetchone()
            return InsertResult(row[0] if row else None)
        return cursor


class InsertResult:
    def __init__(self, ident):
        self.lastrowid = ident
