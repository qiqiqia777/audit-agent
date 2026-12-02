from evals.integration.test_procurement_postgres_behavior import postgres_stores as postgres_stores
from evals.deterministic.test_procurement_snapshot import (
    test_snapshot_keeps_old_question_and_ambiguous_links as test_snapshot_keeps_old_question_and_ambiguous_links,
    test_claim_binds_conversation_and_read_request_is_data as test_claim_binds_conversation_and_read_request_is_data,
    test_claim_skips_job_changed_before_snapshot as test_claim_skips_job_changed_before_snapshot,
    setup_request,
)
from evals.deterministic.test_procurement_conversation import mail


def test_postgres_snapshot_survives_committed_intake_during_assembly(tmp_path, monkeypatch):
    from email_agent import procurement_conversation
    store, staff, ident = setup_request(tmp_path)
    version = store.detail(ident, 'design')['version']
    original = procurement_conversation.project
    def inject(db, application_id, department):
        store.intake(mail('<during-snapshot@test>', '数量：7', f'Re: 申请 #{ident}'), staff)
        return original(db, application_id, department)
    monkeypatch.setattr(procurement_conversation, 'project', inject)
    snap = store.review_snapshot(ident, 'design')
    assert snap['version'] == snap['conversation']['version'] == version
    assert 'quantity' not in snap['materials']
    assert all('数量：7' != e['body'] for e in snap['conversation']['events'])
    assert all('数量：7' != body for body in snap['sources'])
    assert store.detail(ident, 'design')['version'] > version
