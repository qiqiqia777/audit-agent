# Procurement PostgreSQL business compatibility (#58)

Parent #56; prerequisite #57 / PR68 merged. Baseline
`332d502503b5bad1d536f3c1e3f5157256d2b343`. Product/test revision
`b08d0e64771c9965e49a0fdee46139d091edd64f`.

## Behavior and configuration

The existing public ProcurementStore methods accept an explicit PostgresConfig;
SQLite remains the default. A finite SQL adapter maps parameters, conflict ignores,
generated IDs, arrival ordering, row access and UTC seconds timestamps. Short
business writes use the schema advisory transaction lock, preserving serial mutation.
Connections commit/rollback and close before model or SMTP calls. Existing delivery
file locks and the single review-worker lock remain; run all three roles with the
same procurement data directory. No cross-host/multi-worker deployment is supported.

Mailbox, review worker and web entrypoints share PROCUREMENT_POSTGRES_CONFIG.
When unset, applications.sqlite remains selected. When set, invalid configuration
fails startup rather than silently falling back. Use a private mode-600 JSON file:

```json
{"host":"127.0.0.1","port":5432,"database":"isolated_database","user":"ordinary_role","password":"REPLACE_LOCALLY","schema":"procurement_trial"}
```

Install the existing optional `.[dev,postgres]` extra in a task-local venv. Export
`PROCUREMENT_POSTGRES_CONFIG=/private/runtime.json` to all three Ubuntu processes.
Do not point it at actual runtime data as part of this PR. Empty-schema creation
uses the existing version-1 initializer. Historical SQLite delivery backfills remain
on the SQLite path; historical import and sequence repair belong to #59.
The mailbox's IMAP JSON cursor is retained unchanged, as inventoried in #57.

## Actual VMware Ubuntu acceptance

Ubuntu 24.04.4 LTS, Python 3.12.3, PostgreSQL 16.14 (healthy dedicated container).
Interpreter and imports resolved inside the issue-58 checkout. Normal procurement
role has no superuser/CREATEDB/CREATEROLE (foundation integration asserts this).
Only procurement_test with random run-owned test_issue57/test_issue58 schemas was
used; fixtures drop only their own schemas. Credentials are read locally, never
included in code or evidence. Windows only coordinated/edited/reviewed/published.

```sh
PROCUREMENT_PG_TEST_CONFIG=/private/test-client.json .venv/bin/python -m pytest -q -s evals/integration
.venv/bin/python -m ruff check --config pyproject.toml minihermes evals email_agent scripts/procurement_demo.py
.venv/bin/python scripts/validate_skills.py
MINIHERMES_HOME="$PWD/data/gate" .venv/bin/python -m minihermes.ops.release_gate
```

Actual revision b08d0e6: real PostgreSQL **70 passed (19.52s)**; Ruff passed.
Release gate: **327 passed / 11 existing live skipped**; judge skipped (no key).
Skill validation and dependency check passed. Independent final reviews are recorded
in the PR and handoff.
Initial 11 public/HTTP tests failed before implementation. Timestamp regression
failed with a 29-character PostgreSQL timestamp before the UTC seconds fix.

## Acceptance mapping and limits

- #58 / #56 criteria 4: inbound, persisted review with scripted model, HTTP
  approval/department checks, followups and notification attempts run on actual PG.
- #58 / #56 criteria 5: duplicate mail, injected mid-intake rollback, reopen,
  ambiguous multiple-application assignment and mailbox-before-cursor regression.
- #58 / #56 criteria 6: stale model/approval versions, department/application
  isolation, deadlines, drafts, in-flight sending, refusal, unknown/manual recovery.
- #58 / #56 criteria 7 (business portion): reused existing public tests across
  seven procurement suites, equipment intake and subscription changes; default
  SQLite suite is separately exercised by release gate. PostgreSQL-only tests also
  check explicit entrypoint config, rollback, UTC formatting and no transaction
  during scripted model calls or between delivery claim and finish.

Excluded PG runs: SQLite legacy ALTER/backfill tests (historical import is #59),
SQLite-specific subprocess lock constructor test, demo CLI and mailbox CLI wiring
unit tests. Those remain in the default offline regression. Not every existing
SQLite test is claimed to run on PG. Model/SMTP substitutes and HTTP test_client
are controlled integration evidence: no real model, mailbox, SMTP, browser or
human acceptance was performed. No real runtime switch, historical import,
backup/restore drill, automatic approval or business external mail. #59/#60 and
parent #56 remain incomplete; no automatic merge authorization.
