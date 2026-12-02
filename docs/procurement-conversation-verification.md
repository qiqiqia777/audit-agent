# Authorized conversation view (#61 / parent #53)

Baseline: 9b487fa601e0594946ca42ba3189c27992b50626 (PR #71).
Stacked base: codex/issue-60-cutover-rehearsal; dependencies PR #70 and #71
remain unmerged, #71 draft. User explicitly authorized entering this stage on
2026-12-02 despite the prior parent-stage gate. This does not complete #56 or
authorize merging, runtime migration or sending mail. Clock diagnosis is deferred;
prior signed-session failures are retained, not declared fixed by a green run.

## Contract

`ProcurementStore.conversation(application_id, department)` checks the application
and department before returning any source. Session labels do not confer access.
It returns initial mail, assigned incoming changes, followup drafts without attempts,
each actual followup attempt and decision-notification attempt. Actual attempt bodies
and states come from the existing business tables. Reading never drafts or sends.
States received/draft/cancelled/pending/failed/unknown/sent remain distinct; `read`
is always null. Sent does not prove reading. Old plain text is returned unchanged.

Schema version 2 adds conversation_index: unique source type/key, application
association, insertion sequence, observed reply IDs and local recording time.
It stores no message body or delivery state. Business mutations update the index
inside their existing transaction; replay uses unique keys. The sequence orders
recording, not remote delivery or employee reading, and does not use wall-clock
sorting. Drafts replaced by attempts retain separate underlying source IDs.

In-Reply-To takes precedence over References; all observed candidates remain when
no direct reply exists. Reply targets are resolved only inside this authorized
view; absent/unresolved/ambiguous associations are explicit, never guessed from
the most recent question. Successful SMTP receipts retain the actual configured
reply headers. Adapters without that receipt metadata leave outbound association
unknown. Observed provider aliases retain their canonical source Message-ID in
the metadata index and resolve only within the authorized application.
A manual assignment may attach a previously recorded
mail later; order remains the local intake order. Old sources without metadata
have null order/recorded_at/reply IDs and unknown association. Their stable output
enumeration is not a claimed chronology. `time` is an existing business completion
or sent time where available; it is null for inbound mail without such a source.

PostgreSQL initializes v2 or upgrades known v1 transactionally under its existing
advisory lock. Unrecognized versions/inventories remain rejected. SQLite creates
the same metadata table for compatibility. Neither backfills historical chronology.
The importer preserves the new index and its identity along with the nine business
tables; legacy sources receive an empty index on the disposable compatibility copy.

## VMware Ubuntu execution

Independent issue-61 checkout, Ubuntu Python3.12.3 / PostgreSQL16.14, ordinary role,
procurement_test only, random owned schemas cleaned by fixtures. Independent venv
created with `python3 -m venv --without-pip`; a local .pth reuses the prior task's
installed dependencies read-only. Interpreter and email_agent import resolve to
issue-61. No system package installation or credentials copied. Private config
stays on Ubuntu. Reproducible commands (replace paths locally):

```sh
.venv/bin/python -c 'import sys,email_agent; print(sys.executable,email_agent.__file__)'
PROCUREMENT_PG_TEST_CONFIG=/private/test-client.json .venv/bin/python -m pytest -q -s evals/integration
.venv/bin/python -m ruff check --config pyproject.toml minihermes evals email_agent scripts/procurement_demo.py
.venv/bin/python scripts/validate_skills.py
.venv/bin/python -m pytest -q evals/deterministic
MINIHERMES_HOME="$PWD/data/gate" .venv/bin/python -m minihermes.ops.release_gate
```

Initial public-boundary tests: 4 failures (missing conversation API/index), retained.
After implementation: conversation SQLite6 passed; full realPG integration86 passed
/23.65s, including7 conversation/upgrade cases. Ruff and skills passed; deterministic
335 passed/11 existing live skipped,12.85s; gate335 passed/11 skipped,12.35s;
judge skipped with no key. The rollback-index assertion was added afterward and
is verified with the final checks recorded in the PR.

No real model/SMTP/mailbox/browser/human QA, actual runtime switch or parent closure.
Existing clock instability may still affect signed HTTP sessions. This run is finite
acceptance evidence, not proof the environment issue is permanently resolved.
Snapshot/read_request integration belongs to #62, interpretation/evidence to #63.
#53 remains incomplete. Independent review/final commit and CI are recorded in PR.

Independent Standards review found no actionable issues. Spec identified missing
outbound reply headers and provider alias resolution. A new public-boundary test
failed before correction; SMTP success receipts now retain reply headers, unknown
adapters remain unknown, and observed aliases resolve locally. Targeted rerun:
SQLite7 passed /0.26s; realPG8 passed /2.71s. Original failing output retained in
the execution record; no real SMTP or new send permission was used.
