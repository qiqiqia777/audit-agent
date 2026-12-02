"""Existing public/HTTP contract tests, using actual isolated PostgreSQL schemas."""
import json
import os
import uuid
from dataclasses import replace
from pathlib import Path

import pytest

from evals.deterministic.test_procurement_web import test_manager_previews_then_sends_once_for_the_reviewed_version as test_manager_previews_then_sends_once_for_the_reviewed_version
from evals.deterministic.test_procurement_web import test_history_renders_previous_materials_and_only_authorized_mail as test_history_renders_previous_materials_and_only_authorized_mail
from evals.deterministic.test_procurement_followups import test_followup_success_starts_timer_and_reply_cancels_reminder as test_followup_success_starts_timer_and_reply_cancels_reminder
from evals.deterministic.test_procurement_followups import test_reply_to_outbound_message_without_application_number as test_reply_to_outbound_message_without_application_number
from evals.deterministic.test_procurement_followups import test_rewritten_outbound_id_can_anchor_employee_reply as test_rewritten_outbound_id_can_anchor_employee_reply
from evals.deterministic.test_procurement_model_review import test_natural_language_runs_loop_and_gates_approval_by_reviewed_version as test_natural_language_runs_loop_and_gates_approval_by_reviewed_version
from evals.deterministic.test_procurement_model_review import test_model_cannot_forge_scope_or_sources as test_model_cannot_forge_scope_or_sources
from evals.deterministic.test_procurement_model_review import test_stale_model_result_cannot_overwrite_reply as test_stale_model_result_cannot_overwrite_reply
from evals.deterministic.test_procurement_model_review import test_unstructured_reply_cannot_bypass_tool_submission as test_unstructured_reply_cannot_bypass_tool_submission
from evals.deterministic.test_procurement_model_review import test_diff_uses_last_completed_review_not_intermediate_rule_calculation as test_diff_uses_last_completed_review_not_intermediate_rule_calculation
from evals.deterministic.test_procurement_model_review import test_latest_explicit_seat_change_rejects_model_reversion_and_can_retry as test_latest_explicit_seat_change_rejects_model_reversion_and_can_retry
from evals.deterministic.test_procurement_notifications import test_web_recovers_delivery_without_replacing_decision as test_web_recovers_delivery_without_replacing_decision
from evals.deterministic.test_procurement_notifications import test_concurrent_claim_and_restart_after_decision as test_concurrent_claim_and_restart_after_decision
from evals.deterministic.test_procurement_notifications import test_smtp_acceptance_uses_submission_result_not_noop as test_smtp_acceptance_uses_submission_result_not_noop
from evals.deterministic.test_procurement_runtime import test_runtime_ticks_create_only_one_due_reminder_while_other_request_finishes as test_runtime_ticks_create_only_one_due_reminder_while_other_request_finishes
from evals.deterministic.test_procurement_runtime import test_reply_committed_before_send_claim_prevents_sending as test_reply_committed_before_send_claim_prevents_sending
from evals.deterministic.test_procurement_runtime import test_send_claim_first_records_the_inflight_send_without_reopening_wait as test_send_claim_first_records_the_inflight_send_without_reopening_wait
from evals.deterministic.test_procurement_runtime import test_no_wait_timer_before_confirmed_request_send as test_no_wait_timer_before_confirmed_request_send
from evals.deterministic.test_procurement_followup_recovery import test_followup_failure_can_be_verified_and_retried_once as test_followup_failure_can_be_verified_and_retried_once
from evals.deterministic.test_procurement_followup_recovery import test_verified_delivery_uses_actual_send_time_and_rejects_late_result as test_verified_delivery_uses_actual_send_time_and_rejects_late_result
from evals.deterministic.test_procurement_followup_recovery import test_verification_rejects_unrepresentable_send_time_without_server_error as test_verification_rejects_unrepresentable_send_time_without_server_error
from evals.deterministic.test_procurement_followup_recovery import test_recovery_rejects_foreign_department_and_old_version as test_recovery_rejects_foreign_department_and_old_version
from evals.deterministic.test_procurement_followup_recovery import test_retry_claim_is_atomic_and_old_completion_cannot_replace_new_attempt as test_retry_claim_is_atomic_and_old_completion_cannot_replace_new_attempt
from evals.deterministic.test_procurement_followup_recovery import test_reply_invalidates_old_verification_form as test_reply_invalidates_old_verification_form
from evals.deterministic.test_procurement_followup_recovery import test_active_delivery_cannot_be_verified_or_retried as test_active_delivery_cannot_be_verified_or_retried
from evals.deterministic.test_procurement_amount_evidence import test_unconfirmed_amount_must_match_quoted_currency as test_unconfirmed_amount_must_match_quoted_currency
from evals.deterministic.test_procurement_amount_evidence import test_matching_amount_keeps_deterministic_total as test_matching_amount_keeps_deterministic_total
from evals.deterministic.test_procurement_amount_evidence import test_model_can_correct_rejected_amount_within_the_same_review as test_model_can_correct_rejected_amount_within_the_same_review
from evals.deterministic.test_procurement_amount_evidence import test_missing_tool_submission_gets_feedback_within_original_iteration_budget as test_missing_tool_submission_gets_feedback_within_original_iteration_budget
from evals.deterministic.test_procurement_amount_evidence import test_labelled_amount_without_currency_can_be_verified as test_labelled_amount_without_currency_can_be_verified
from evals.deterministic.test_procurement_amount_evidence import test_labelled_amount_does_not_accept_partial_or_invented_prices as test_labelled_amount_does_not_accept_partial_or_invented_prices

from evals.deterministic.test_equipment_intake import (
    test_equipment_event_survives_restart_and_is_scoped_to_department as test_equipment_event_survives_restart_and_is_scoped_to_department,
    test_mailbox_persists_before_cursor_and_decision_is_once_only as test_mailbox_persists_before_cursor_and_decision_is_once_only,
)
from evals.deterministic.test_subscription_changes import (
    test_versioned_clarification_and_ambiguous_reply as test_versioned_clarification_and_ambiguous_reply,
)


@pytest.fixture(autouse=True)
def postgres_stores(monkeypatch):
    from email_agent.procurement import ProcurementStore
    from email_agent.procurement_postgres import PostgresConfig, connect

    path = os.getenv("PROCUREMENT_PG_TEST_CONFIG")
    if not path:
        pytest.skip("requires explicit Ubuntu PostgreSQL test configuration")
    from psycopg import sql

    data = json.loads(Path(path).read_text())
    assert data["test_db"] == "procurement_test"
    base = PostgresConfig(database=data["test_db"], user=data["user"],
                          password=data["password"], host=data["host"], port=data["port"])
    configs = {}
    original = ProcurementStore.__init__

    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "deterministic"))

    def create(self, path, model_review=False, *, postgres=None):
        key = str(path)
        if key not in configs:
            configs[key] = replace(base, schema="test_issue58_" + uuid.uuid4().hex)
        original(self, path, model_review=model_review, postgres=postgres or configs[key])

    monkeypatch.setattr(ProcurementStore, "__init__", create)
    yield
    for config in configs.values():
        with connect(config) as db:
            db.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(config.schema)))


def test_intake_interruption_rolls_back_original_and_job(tmp_path, monkeypatch):
    from email_agent.procurement import ProcurementStore
    from email_agent.events import Event, EventType
    store = ProcurementStore(tmp_path / "rollback.sqlite", model_review=True)
    event = Event(EventType.EMAIL_INBOUND, "", {
        "from": "employee@example.test", "subject": "设备采购申请",
        "message_id": "<rollback@test>", "email_thread": "采购对象：显示器",
    })
    original = store._enqueue_review
    def fail(*args):
        raise RuntimeError("injected interruption")
    monkeypatch.setattr(store, "_enqueue_review", fail)
    with pytest.raises(RuntimeError, match="injected"):
        store.intake(event, {"employee@example.test": "设计"})
    from contextlib import closing
    with closing(store.connect()) as db:
        for table in ["original_mail", "applications", "review_jobs", "conversation_index"]:
            assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0
    monkeypatch.setattr(store, "_enqueue_review", original)
    ident = store.intake(event, {"employee@example.test": "设计"})
    assert store.intake(event, {"employee@example.test": "设计"}) == ident

def test_business_timestamps_keep_sqlite_utc_seconds(tmp_path):
    from evals.deterministic.test_procurement_notifications import request_store
    store, ident = request_store(tmp_path)
    record = store.decide(ident, "设计", "manager", 1, "approved")
    assert len(record["decided_at"]) == 19
    assert record["decided_at"][10] == " "


def test_model_and_delivery_release_database_transaction(tmp_path):
    from evals.deterministic.test_procurement_model_review import new_application, script
    from email_agent.procurement_worker import work_once
    from email_agent.procurement_postgres import connect
    store, ident, _ = new_application(tmp_path)

    def assert_unlocked():
        with connect(store.postgres) as db:
            assert db.execute(
                "SELECT pg_try_advisory_xact_lock(hashtext(current_database()), hashtext(%s))",
                (store.postgres.schema,),
            ).fetchone()[0]
            assert db.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE usename=current_user "
                "AND datname=current_database() AND pid <> pg_backend_pid() "
                "AND state='idle in transaction'"
            ).fetchone()[0] == 0

    client = script()
    complete = client.messages.create

    def checked(**kwargs):
        assert_unlocked()
        return complete(**kwargs)

    client.messages.create = checked
    assert work_once(store, client, "offline-test")
    record = store.decide(ident, "设计", "manager", 2, "approved")
    with store.delivery_lock("notification", ident):
        attempt = store.claim_notification(ident, "设计", "manager", record["notification_attempts"][-1]["id"])
        assert_unlocked()  # SMTP submission happens between claim and finish.
        store.finish_notification(attempt["id"], "sent", {"message_id": "<fictional@test>"})


def test_explicit_entrypoint_config_opens_actual_postgres(tmp_path, monkeypatch):
    from dataclasses import asdict
    from email_agent.procurement import ProcurementStore
    from email_agent.procurement_storage import open_store
    store = ProcurementStore(tmp_path / "entry.sqlite")
    private = tmp_path / "private.json"
    private.write_text(json.dumps(asdict(store.postgres)))
    private.chmod(0o600)
    monkeypatch.setenv("PROCUREMENT_POSTGRES_CONFIG", str(private))
    reopened = open_store(store.path)
    assert reopened.postgres == store.postgres
    from contextlib import closing
    with closing(reopened.connect()) as db:
        assert db.execute("SELECT current_database()").fetchone()[0] == "procurement_test"
