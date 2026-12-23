"""Exercise a stopped legacy writer and a forward-only V2 restart on test PG."""
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing

import pytest

from email_agent.procurement import ProcurementStore
from email_agent.procurement_postgres import connect
from email_agent.purchase import worker
from evals.legacy_review import claim_fixture
from evals.deterministic.test_procurement_model_review import script
from evals.integration.test_procurement_consumer import BODY, STAFF, mail
from evals.integration.test_procurement_postgres import config as config
from minihermes.ops.procurement_review import review_request


def snapshot(cfg):
    with connect(cfg) as db:
        from psycopg import sql

        tables = db.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname=current_schema()"
        ).fetchall()
        rows = {}
        for (table,) in tables:
            rows[table] = db.execute(
                sql.SQL("SELECT * FROM {} ORDER BY 1").format(sql.Identifier(table))
                + (sql.SQL(",2") if table == "revisions" else sql.SQL(""))
            ).fetchall()
        assert len(rows) == 14
        assert not db.execute("""
            SELECT a.id FROM applications a LEFT JOIN original_mail m
            ON a.inbound_key=m.mail_key WHERE m.mail_key IS NULL
        """).fetchall()
        identities = db.execute("""
            SELECT table_name, column_name FROM information_schema.columns
            WHERE table_schema=current_schema() AND is_identity='YES'
        """).fetchall()
        assert len(identities) == 9
        for table, column in identities:
            seq, = db.execute("SELECT pg_get_serial_sequence(%s,%s)", (table, column)).fetchone()
            last, used = db.execute(sql.SQL("SELECT last_value,is_called FROM {}").format(
                sql.Identifier(*seq.split("."))
            )).fetchone()
            high, = db.execute(sql.SQL("SELECT max({}) FROM {}").format(
                sql.Identifier(column), sql.Identifier(table)
            )).fetchone()
            assert high is None or last + int(used) > high, table
        return rows


def _start_old(config, tmp_path):
    legacy = ProcurementStore(tmp_path / "unused.sqlite", model_review=True, postgres=config)
    first = legacy.intake(mail("<old@test>"), STAFF)
    active = claim_fixture(legacy)
    # Simulate the old on-disk state only in this disposable schema.
    with connect(config) as db:
        assert db.execute(
            "UPDATE review_jobs SET result=NULL WHERE id=%s AND result=%s",
            (active["job"]["id"], active["marker"]),
        ).rowcount == 1
    queued = legacy.intake(mail("<pending@test>"), STAFF)
    return first, queued, active


def _drain_old(config, tmp_path, first, active):
    legacy = ProcurementStore(tmp_path / "unused.sqlite", model_review=True, postgres=config)
    # Undo the fixture injection before finishing with the original test owner.
    with connect(config) as db:
        assert db.execute(
            "UPDATE review_jobs SET result=%s WHERE id=%s AND state='running' AND result IS NULL",
            (active["marker"], active["job"]["id"]),
        ).rowcount == 1
    snap = active["snapshot"]
    fields = snap["confirmed_materials"]
    client = script(materials=fields, evidence=dict.fromkeys(fields, BODY))
    legacy.finish_review(active["job"], review_request(client, "scripted", snap),
                         claim=active["marker"])
    record = legacy.decide(first, "design", "demo", 2, "approved")
    attempt = record["notification_attempts"][-1]["id"]
    legacy.claim_notification(first, "design", "demo", attempt)
    legacy.finish_notification(attempt, "unknown", {})
    old = legacy.detail(first, "design")
    assert old["notification_attempts"][-1]["state"] == "unknown"


def test_legacy_writer_drains_before_pi_restart(config, tmp_path):
    def open_store(v2):
        return ProcurementStore(tmp_path / "unused.sqlite", model_review=True,
                                postgres=config, v2_intake=v2)

    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        first, queued, active = pool.submit(_start_old, config, tmp_path).result(timeout=30)
        before = snapshot(config)
        with pytest.raises(RuntimeError, match="Unresolved legacy review"):
            worker.run_once(open_store(True), tmp_path)
        assert snapshot(config) == before
        pool.submit(_drain_old, config, tmp_path, first, active).result(timeout=30)
    # shutdown(wait=True) joins the only legacy executor before handoff.
    from email_agent.procurement_ingress import DurableInbox
    from email_agent.sources.imap_poller import ImapPoller, _save_state
    from evals.deterministic.test_imap_poller import IMAP

    # Simulate a pre-index mail only within the disposable test schema.
    with connect(config) as db:
        assert db.execute(
            "DELETE FROM conversation_index WHERE application_id=%s AND source_type='mail'",
            (first,),
        ).rowcount == 1
    cursor = ImapPoller(DurableInbox(config, IMAP), IMAP, tmp_path)._state_path
    _save_state(cursor, {"last_uid": 37, "seen_ids": ["<old@test>"],
                         "since_date": "2026-12-20", "uidvalidity": 123})
    cursor_bytes = cursor.read_bytes()
    frozen = snapshot(config)

    current = open_store(True)
    assert snapshot(config) == frozen
    with pytest.raises(worker.Interrupted, match="after_claim"):
        worker.run_once(current, tmp_path, cut="after_claim")
    with connect(config) as db:
        [(binding,)] = db.execute("SELECT result FROM review_jobs WHERE state='running'")
    execution = json.loads(binding)["execution"]
    event = mail("<increment@test>", BODY.replace("：5", "：8"))
    added = current.intake(event, STAFF)
    assert added > queued > first
    checkpoint = snapshot(config)

    resumed = open_store(True)
    assert resumed.intake(event, STAFF) == added
    assert snapshot(config) == checkpoint
    assert worker.run_once(resumed, tmp_path)
    assert worker.run_once(resumed, tmp_path)
    assert not worker.run_once(resumed, tmp_path)
    with connect(config) as db:
        jobs = db.execute("SELECT application_id,state,result FROM review_jobs ORDER BY id").fetchall()
    assert [(i, state) for i, state, _ in jobs] == [
        (first, "completed"), (queued, "completed"), (added, "completed")
    ]
    assert json.loads(jobs[1][2])["execution"] == execution
    final = snapshot(config)
    assert cursor.read_bytes() == cursor_bytes
    original = resumed.conversation(first, "design")["events"][0]
    assert original["body"] == BODY and original["reply_status"] == "unknown"
    assert all(original[k] is None for k in ("order", "recorded_at", "reply_ids"))
    for table in checkpoint.keys() - {"applications", "review_jobs", "revisions"}:
        assert final[table] == checkpoint[table], table
    assert set(frozen["revisions"]) <= set(final["revisions"])
    assert final["notification_attempts"] == frozen["notification_attempts"]
    assert final["applications"][0] == frozen["applications"][0]
    assert final["review_jobs"][0] == frozen["review_jobs"][0]
    for ident, total in [(queued, "7200.00"), (added, "11520.00")]:
        row = resumed.detail(ident, "design")
        assert row["version"] == 2 and row["review"]["estimated_total_cny"] == total
        assert row["decision"] is None and not row["notification_attempts"]
