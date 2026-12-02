# PostgreSQL foundation verification — #57 / parent #56

Run date: 2026-12-02, Asia/Shanghai. Baseline:
`9907c64281b8b757c08bd82b31920a4e4da96bb1`.
Tested implementation commit: `517e35752b000acbdcc5caec9b7866a22616ecd0`.
Subsequent report-only commits do not change the tested implementation.

## Behavior and scope

Adds optional `[postgres]` dependency, private explicit connection configuration,
transaction/connection lifecycle, dedicated-schema version-1 initialization and
integration fixtures. Default ProcurementStore and its SQLite entrypoints are
unchanged. No queue, session, worker, runtime switch or historical import is added.
No dependency PR. Nine-table inventory and field/SQL/transaction mapping:
[storage inventory](procurement-postgres-storage.md).

## Actual execution environment

All database commands and tests ran through SSH on VMware Ubuntu 24.04.4 LTS,
Python 3.12.3, psycopg 3.3.9, PostgreSQL 16.14. The existing dedicated procurement
container was healthy; no container, database, volume or system Python was replaced.
Python environment and imports were confirmed under the independent issue-57
checkout. Its branch matches the Windows implementation commit above.

Test database: `procurement_test`. Tests assert current_database and ordinary role
privileges (superuser, CREATEDB, CREATEROLE all false). Each fixture owns a random
`test_issue57_<uuid>` schema, creates only synthetic email/application data and drops
only that schema. The development database was not used. Credentials remained in
Ubuntu-private configuration; no credentials or private host identifiers appear here.

## Reproduce on Ubuntu

From the isolated checkout using its Python environment:

```sh
git rev-parse HEAD
.venv/bin/python --version
.venv/bin/python -m pip check
PROCUREMENT_PG_TEST_CONFIG=/private/test-client.json .venv/bin/python -m pytest -q -s evals/integration/test_procurement_postgres.py
.venv/bin/python -m ruff check --config pyproject.toml minihermes evals email_agent scripts/procurement_demo.py
.venv/bin/python scripts/validate_skills.py
MINIHERMES_HOME="$PWD/data/gate" .venv/bin/python -m minihermes.ops.release_gate
```

Private test configuration keys: host, port, user, password, test_db; test_db must
equal procurement_test. Optional dev_db is unused. See inventory for initialization
CLI configuration (database rather than test_db). Never put private files in Git.

## Observed results

| Evidence | Result |
| --- | --- |
| Baseline deterministic suite, Ubuntu | 315 passed, 11 existing live tests skipped |
| Before implementation, new public-module integration tests | 4 import errors: module absent |
| PostgreSQL integration, tested commit | 5 passed in 0.42s |
| Final deterministic suite through release gate | 322 passed, 11 existing live tests skipped |
| Ruff | Passed |
| Runtime skill validator | Passed, 2 skills |
| Release gate | Open; judge skipped because no Anthropic key |
| pip check | No broken requirements |

PostgreSQL cases cover empty dedicated-schema initialization/repeat/version checks,
generated identifiers, unique and foreign-key enforcement, transaction rollback,
unversioned-object rejection, and credential-redacted connection failure. Unknown
versions are rejected. Tests verify cleanup using schema-scoped fixture teardown.

## Independent review and repair

Standards and Spec independently reviewed baseline through b8dec5d. Standards found
no blocking violations; EOF whitespace and SQL indentation were cleaned up. Spec
identified PostgreSQL's session-dependent timestamp text. A real PostgreSQL test
with Pacific/Honolulu session timezone reproduced the difference (1 failed, 4 passed).
The fix uses UTC second-resolution text, matching SQLite's default representation;
the same tests passed after repair. Final-head re-review is recorded in the PR.

## Limits and acceptance mapping

- #57 connection/schema/version and isolated-fixture criteria: exercised on real
  PostgreSQL in fresh schemas within the dedicated test database. This is not a
  CREATE DATABASE or whole-database cleanup drill; normal role lacks CREATEDB.
- #57 inventory criterion: source-derived mapping covers nine tables, JSON/money/
  time representations, logical relationships, SQLite SQL features, transaction
  boundaries, OS delivery locks and retained IMAP JSON cursor.
- PostgreSQL constraints add logical foreign keys and NOT NULL composite keys;
  #59 must validate incompatible historical data before importing. Sequence
  advancement after explicit historical identifiers belongs to #59.
- #58 runtime adaptation, #59 import and #60 cutover/rollback remain unimplemented.
  Parent #56 is not accepted or delivered by this foundation alone.
- No real model, SMTP, mailbox, browser or human acceptance was run. The skipped
  live tests are not evidence for those capabilities. Actual runtime remains SQLite.
- No automatic merge or issue closure. Latest-head CI must be checked on the PR.
