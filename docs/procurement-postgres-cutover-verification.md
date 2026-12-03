# PostgreSQL cutover rehearsal (#60 / parent #56)

Dependency: PR #70 (#59), base codex/issue-59-history-import,
baseline 8add938443b382edc8e58b1993eb6289ee05e4e7. This is an isolated
rehearsal, never permission to switch the real runtime database.

## Operator procedure

1. Stop mailbox ingestion, maintenance, Web mutations and the single review worker.
   Confirm their processes are stopped; freeze the deployment/config version.
   Never use concurrent SQLite/PostgreSQL writers or claim cross-database atomicity.
2. Retain the original data directory, especially imap_state.json, runtime locks,
   mail/attachment references and private configuration. Use SQLite's backup API
   on the stopped source into a fresh destination; integrity-check the snapshot,
   hash source/backup and retain both. A raw copy of an active WAL database is unsafe.
3. In the dedicated target schema run the versioned initialization and import CLI:
   `.venv/bin/python -m email_agent.procurement_import --source /isolated/backup.sqlite --config /private/import.json`.
   Import config keys: database,user,password,host,port,schema; no credentials in logs.
   Compare the import report's nine-table counts and field digests, primary keys,
   relationships, sequences and retained cursor before readiness.
4. While writers remain stopped, validate the explicit PostgreSQL configuration
   through ProcurementStore and authenticated HTTP reads. Keep the same runtime
   directory. If readiness fails before any PG write, stop all candidate processes,
   retain target diagnostics, restore the SQLite backup into a fresh file and point
   the stopped deployment back to it. Validate counts/versions/cursor before restart.
5. After readiness, start one business worker and the existing ingestion process.
   Record the first committed PG write as the point beyond which the old SQLite
   backup is stale. Never automatically repoint to SQLite after that point.
6. On failure after new writes: stop all writers, retain PG, deployment config and
   cursor, inventory every new/changed application/version, original mail, attempt,
   decision and waiting/review state since the import. Keep uncertain deliveries
   unknown and reconcile receipts before retry. Recover forward on PostgreSQL with
   a compatible application version; verify new records and deduplication before
   restart. This project has no reverse exporter. If reverse migration is required,
   leave service stopped until a separately reviewed export/reconciliation procedure
   preserves all new/changed records. Do not discard them by restoring stale SQLite.

## Reproduce on VMware Ubuntu

Use an independent checkout and venv, ordinary role and the existing dedicated PG
instance. Test config is private JSON host/port/user/password/test_db; test_db must
be procurement_test. Fixtures create/drop only their random owned schema.

```sh
.venv/bin/python -c 'import sys,email_agent; print(sys.executable,email_agent.__file__)'
PROCUREMENT_PG_TEST_CONFIG=/private/test-client.json .venv/bin/python -m pytest -q -s evals/integration
.venv/bin/python -m ruff check --config pyproject.toml minihermes evals email_agent scripts/procurement_demo.py
.venv/bin/python scripts/validate_skills.py
.venv/bin/python -m pytest -q evals/deterministic
MINIHERMES_HOME="$PWD/data/gate" .venv/bin/python -m minihermes.ops.release_gate
```

The cutover test uses fictional SQLite, SQLite backup/restore, real PG import,
readiness fault injection before write enablement, a committed new PG application,
stale-source comparison and PG reopen/replay. It does not simulate an actual
service outage or exercise a production deployment supervisor. Import failure and
rollback/retry are covered by test_invalid_relationship_rolls_back_and_can_retry.
No new product behavior is introduced; existing APIs are exercised directly.

## Parent acceptance mapping

| #56 criterion | Evidence / boundary |
|---|---|
| 1 inventory/schema/transactions | #57 storage document and integration initialization; #59 import |
| 2 historical fidelity | #59 nine-table counts and full field comparison, legacy tests |
| 3 sequence/constraints | #57 constraints; #59 imported sequences and new writes |
| 4 public business paths | #58 integration modules, PG with model/SMTP substitutes, HTTP test_client |
| 5 deduplication/rollback/restart | #58 business regressions, #59 imported recovery/cursor; #60 reopen |
| 6 versions/departments/waits/unknown | #58 public boundary regressions; #59 imported attempts |
| 7 real PG regression | final integration run below; CI/offline listed separately |
| 8 migration/cutover failure | #59 transactional import failure; #60 pre-write restore and post-write forward recovery |
| 9 reproducibility/evidence | commands above and committed reports for #57-60 |

PR evidence from earlier children is inherited evidence, not a claim that this run
repeated their historical real model/mail/browser tests. No new real model, SMTP,
mailbox, browser or human QA. No actual runtime switch or whole-database backup
restore; only fictional SQLite backup and owned-schema PG operations. Parent stays
open until all child PRs are actually merged and final acceptance is reconciled.

## Execution evidence (2026-12-02)
VMware Ubuntu 24.04.4 LTS, Python 3.12.3, PostgreSQL 16.14, container healthy.
Tested implementation 2334f00 (full SHA in PR); interpreter/import resolved to
/home/wanglili/procurement-upgrade/issue-60. Ordinary-role restrictions are asserted
by integration tests; only random schemas in procurement_test are used.
Commands above: real PG integration rerun 79 passed / 22.15s; first run 78 passed,
1 failed because an authenticated GET unexpectedly redirected to /login in the
inherited followup-recovery test. Original final-integration.log is retained;
root cause is unresolved, so this PR remains draft despite the passing rerun.
Ruff and skills passed; release gate 329 passed / 11 existing live skipped,
12.79s; judge skipped without provider key. No thresholds/assertions relaxed.
Independent Standards and Spec found the self-raised readiness exception did not
exercise a public boundary. Replaced it with real PostgreSQL schema version 99
and ProcurementStore rejection, then restored version 1. Added retained-cursor
bytes assertions. Final re-review recorded in PR. No production switch performed.
