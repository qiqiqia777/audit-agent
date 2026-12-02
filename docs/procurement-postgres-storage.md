# PostgreSQL storage inventory (#57, parent #56)

Baseline: `9907c64281b8b757c08bd82b31920a4e4da96bb1`.
This inventory describes source behavior, not completed PostgreSQL acceptance.
The default procurement runtime remains SQLite until #58 is implemented.

## Existing procurement database

`email_agent/procurement.py::ProcurementStore` owns nine tables in
`procurement/applications.sqlite`. Its constructor also adds `category` to older
applications and `closed_at` to older followups, then backfills missing historical
delivery attempts. Backfill is business data migration, separate from empty-schema
creation. No SQLite foreign keys are declared by this baseline.

| Table | Primary key | Other constraints | Stored content and relationships |
| --- | --- | --- | --- |
| original_mail | mail_key TEXT | body NOT NULL | Original email body; referenced by applications.inbound_key and incoming_changes.mail_key |
| outbound_aliases | message_id TEXT | application_id NOT NULL | Self-mail alias to application |
| applications | id INTEGER | inbound_key UNIQUE NOT NULL; sender, department, materials, review NOT NULL | Current materials/review JSON text, version default 1, decision, decided_by, decided_at, notification_status; category NOT NULL default equipment |
| review_jobs | id INTEGER | UNIQUE(application_id, version); application_id, version NOT NULL; state NOT NULL default pending | Persisted review state, error and result JSON text |
| followups | id INTEGER | UNIQUE(application_id, version, kind); application_id, version, kind, body NOT NULL; state NOT NULL default draft | Question/reminder draft and sending state; sent_at/due_at epoch seconds; message_id, closed_at |
| followup_attempts | id INTEGER | followup_id, actor, recipient, body, state NOT NULL; created_at NOT NULL default CURRENT_TIMESTAMP | Attempts belong to followups; message_id, receipt, wait_seconds, completed_at, verified_by, verification_note, verified_at |
| incoming_changes | mail_key TEXT | remaining fields nullable | sender, department, patch JSON, candidates JSON, applied_to application, body; SQLite rowid supplies arrival ordering |
| revisions | (application_id, version) | SQLite composite key columns are not explicitly NOT NULL | Historical materials/review JSON text |
| notification_attempts | id INTEGER | application_id, actor, recipient, body, state NOT NULL; created_at NOT NULL default CURRENT_TIMESTAMP | Decision notification attempts, completed_at, message_id, receipt, verified_by, verification_note, verified_at |

There are no explicit CREATE INDEX statements beyond primary/unique constraints.
Integer primary keys use SQLite-generated rowids. PostgreSQL must use sequences
that accept explicitly imported identifiers and are advanced after import (#59).
Composite-key nullability differences must be detected during import, rather than
silently dropping invalid rows. Foreign-key relationships above are logical at this
baseline; PostgreSQL constraints require import validation before enabling them.

## Representations and SQL adaptation

- Preserve email body and all JSON-bearing values as TEXT first, including
  materials, review, result, patch and candidates. JSONB conversion would change
  round-trip representation and is outside this compatibility migration.
- Money is inside materials/review JSON; there is no separate SQL money column.
  Preserve source strings/numbers without float conversion during import.
- Keep textual timestamps textual. Keep sent_at, due_at and wait_seconds as double
  precision values; do not reinterpret them as timezone-aware timestamps.
- SQLite `?` parameters become psycopg `%s`; `INSERT OR IGNORE` requires explicit
  conflict behavior; `.lastrowid` becomes `INSERT ... RETURNING id`.
- `PRAGMA table_info` and constructor ALTER statements become versioned migrations.
  `executescript`, sqlite3.Row, positional/name access and sqlite-specific exception
  types require adapter review in #58. Do not blindly replace SQL strings.
- Preserve incoming_changes rowid order with an explicit arrival-order column and
  import ordering. Existing rows have no trustworthy arrival timestamp to invent.
- Do not translate `BEGIN IMMEDIATE` literally. Preserve serial business mutation
  and rollback using PostgreSQL transactions and explicit locking where needed.

## Transaction and external-effect boundaries

`intake` commits original mail plus creation/change/review scheduling together.
Self-mail alias handling uses a separate short transaction. `assign_change`,
`followups`, `claim_followup`, `finish_followup`, `verify_followup`, `decide`,
`request_recheck`, `claim_review`, `finish_review`, `claim_notification`,
`finish_notification` and `verify_notification` each open their own connection and
transaction. Preserve department checks, version checks and send state transitions.

`claim_review` commits its running marker before calling `detail` and loading
sources on later connections: the baseline does not provide a consistent review
snapshot; #62 owns that improvement. Model work runs outside this claim transaction.
Delivery uses retained OS lock files under `.delivery-locks/<database filename>`;
the claim/send/finish lifecycle must preserve uncertain sends and verification
exclusion. SMTP must remain outside database transactions. No additional worker or
parallel model call is introduced by this migration.

## Independent state retained in place

`email_agent/procurement_mailbox.py` gives ImapPoller the procurement directory.
`email_agent/sources/imap_poller.py` persists `last_uid` and its bounded seen-ID state
in `imap_state.json`, replacing a temporary JSON file atomically. This cursor stays
in place in #56; it advances after synchronous ProcurementInbox.put/intake returns.
Do not reset it during migration. Atomic queue-plus-cursor changes belong to #64.

MiniHermes `state.db` (calendar_events, facts/FTS, episodes, chat_log), tracing,
generic receipts, provider configuration and actual mailbox data are independent
and are not migrated by this ticket. Do not copy these files to Ubuntu test fixtures.

## Acceptance status

Inventory is source-derived. PostgreSQL foundation validation is recorded separately
in procurement-postgres-foundation-verification.md; parent #56 remains incomplete.

## Opt-in schema operations on Ubuntu

Install `python -m pip install -e '.[dev,postgres]'` in a task-specific virtual
environment. The existing SQLite commands do not read PostgreSQL configuration.
Create a private, mode-600 JSON file outside version control:

```json
{"host":"127.0.0.1","port":5432,"database":"isolated_test_database","user":"ordinary_role","password":"REPLACE_LOCALLY"}
```

Use the matching checkout's interpreter on Ubuntu:

```sh
.venv/bin/python -m email_agent.procurement_postgres --config /private/client.json --schema procurement_trial
# Repeat the same command to verify version 1; unknown versions are rejected.
PROCUREMENT_PG_TEST_CONFIG=/private/test-client.json .venv/bin/python -m pytest -q evals/integration/test_procurement_postgres.py
```

The integration test config uses `test_db` instead of `database` and may also
contain `dev_db` (unused). Tests create random `test_issue57_<uuid>` schemas in
that explicitly selected database and drop only their own schema in fixture cleanup.
Use only a dedicated test database with a normal application role. The initialization
command never drops data and refuses unversioned objects. Existing versioned schemas
must have exactly the version-1 table inventory. Version 1 adds logical foreign keys
and explicit incoming_changes arrival ordering; #59 must reject incompatible source
data and import rowid ordering before this becomes a runtime backend.
