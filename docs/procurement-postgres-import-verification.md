# Historical SQLite import (#59, parent #56)

Baseline: 3a6ce6693c008d0b99c7863201f5ee0067cd20e8 (PR69 merged).

Run with mailbox, review worker and web mutations stopped. Keep the original
procurement data directory and imap_state.json in place: this tool neither resets
nor advances the cursor. Do not run against a changing source. Use a separately
preserved backup for operational recovery; no actual runtime switch is performed.

```sh
.venv/bin/python -m email_agent.procurement_import --source /isolated/legacy.sqlite --config /private/import.json
PROCUREMENT_PG_TEST_CONFIG=/private/test-client.json .venv/bin/python -m pytest -q -s evals/integration
.venv/bin/python -m ruff check --config pyproject.toml minihermes evals email_agent scripts/procurement_demo.py
.venv/bin/python scripts/validate_skills.py
MINIHERMES_HOME="$PWD/data/gate" .venv/bin/python -m minihermes.ops.release_gate
```

Private import JSON has host, port, database, user, password, schema. Never commit
it. Use an ordinary role and a dedicated empty schema. The importer opens SQLite
mode=ro, makes a consistent temporary backup and runs existing category/closed_at
and delivery-attempt compatibility backfills only on that disposable copy. Raw
materials, money JSON strings, historical plain text review, body, identifiers,
relations, versions and states remain unchanged. Missing legacy attempts follow
the existing ProcurementStore constructor rules, with migration attribution.

All nine tables are locked and copied in one PostgreSQL transaction. Every value
is compared to the normalized snapshot; the report contains only row counts and
SHA256 digests, never messages or credentials. Incoming rowid becomes arrival_id;
identity sequences restart above imported maxima using transactional ALTER
SEQUENCE. FK/unique/null errors reject the entire batch. A failed batch can be
retried against the still-empty schema; a successful or otherwise nonempty target
is refused, with no overwrite or silent per-row skip. Initialization may leave an
empty version-1 schema after failure. This is restart-from-empty, not incremental
resume. Unknown source tables/columns are rejected.

#56 mapping: historical-data portion of acceptance 1/2/3. Tests use fictional
SQLite databases on VMware Ubuntu and run-owned random schemas in procurement_test.
They exercise read-only source, all nine tables including legacy backfill,
raw text/money, FK failure after earlier table inserts and rollback/retry,
nonempty target/repeat refusal, sequence advancement, repeated inbound dedup,
pending review claim and retention of cursor bytes and waiting/unknown attempts.
Existing PG behavior suite separately covers recovery transitions and permissions.
No real model, SMTP, mailbox, browser, human QA, runtime switch, backup restore
or #60 drill is claimed. Parent #56 remains incomplete.

Actual commands/results and independent review will be appended before delivery.

## Verified implementation
On VMware Ubuntu 24.04.4 LTS / Python 3.12.3 / PostgreSQL 16.14 healthy,
implementation SHA 0244dbb14e3d5ca5a7c6bc9ba70cf05f036b9e9d was tested using
the commands above. Import targeted tests: 8 passed (1.72s). Full integration:
78 passed; offline gate: 329 passed, 11 existing live skipped, judge skipped
(no provider key). Ruff, runtime skill validation and pip check passed.
Ordinary role superuser/createdb/createrole all false is asserted by the PG suite.
The interpreter and email_agent import resolved to the issue-59 Ubuntu checkout.

Two independent Standards/Spec reviewers inspected fixed baseline through final
implementation SHA. Standards found missing offline boundary coverage; added two
deterministic CLI refusal/redaction cases. Spec found imported-state recovery
missing; added draft/in-flight followup and pending/in-flight notification recovery
and IMAP replay/cursor continuation tests. Both re-reviewed final implementation
and reported no remaining actionable findings. Their review was static; execution
results here are from the coordinating agent. Actual in-flight state is unknown.
Initial new import tests failed twice because the module did not exist; a first
implementation run exposed a test expecting the wrong public claim_review return
shape, corrected to job.application_id. All original logs retained locally.
No assertions or gate thresholds were weakened.
