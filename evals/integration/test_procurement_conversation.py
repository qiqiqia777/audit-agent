"""Same public-boundary contract on ordinary-role, isolated real PostgreSQL."""
from evals.integration.test_procurement_postgres_behavior import postgres_stores as postgres_stores
from evals.deterministic.test_procurement_conversation import (
    test_conversation_recovers_order_sources_and_permissions as test_conversation_recovers_order_sources_and_permissions,
    test_conversation_attempt_state_and_legacy_unknown as test_conversation_attempt_state_and_legacy_unknown,
    test_conversation_keeps_earlier_reply_and_ambiguous_references as test_conversation_keeps_earlier_reply_and_ambiguous_references,
    test_conversation_notification_retry_reads_attempt_body as test_conversation_notification_retry_reads_attempt_body,
    test_conversation_outbound_headers_and_provider_alias as test_conversation_outbound_headers_and_provider_alias,
)


def test_v1_upgrade_keeps_legacy_order_unknown(tmp_path):
    from email_agent.procurement import ProcurementStore
    from email_agent.procurement_postgres import connect, initialize
    from evals.deterministic.test_procurement_conversation import mail

    store = ProcurementStore(tmp_path / 'upgrade.sqlite')
    ident = store.intake(mail('<old@test>', '采购对象：显示器'), {'staff@example.invalid': 'design'})
    with connect(store.postgres) as db:
        db.execute('DROP TABLE inbound_resolutions, inbound_events, inbound_mail, conversation_index')
        db.execute('UPDATE procurement_schema_version SET version=1')
    assert initialize(store.postgres) == 4
    assert initialize(store.postgres) == 4
    events = store.conversation(ident, 'design')['events']
    assert len(events) == 1 and events[0]['body'] == '采购对象：显示器'
    assert events[0]['order'] is None and events[0]['recorded_at'] is None
