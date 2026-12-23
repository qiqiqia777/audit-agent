import json
from contextlib import closing

import pytest

from email_agent.procurement import ProcurementStore
from evals.legacy_review import claim_fixture
from evals.deterministic.test_procurement_conversation import mail


def setup_request(tmp_path):
    store = ProcurementStore(tmp_path / 'snapshot.sqlite', model_review=True)
    staff = {'staff@example.invalid': 'design'}
    ident = store.intake(mail('<initial@test>', '采购对象：显示器'), staff)
    return store, staff, ident


def test_snapshot_keeps_old_question_and_ambiguous_links(tmp_path):
    store, staff, ident = setup_request(tmp_path)
    # Rule-only staging supplies the existing public followup facility.
    store.model_review = False
    draft = store.followups(ident, 'design', 100)[0]
    first = store.claim_followup(ident, 'design', draft['id'])
    store.finish_followup(draft['id'], 'sent', 100, 60, attempt_id=first['attempt_id'])
    reminder = next(r for r in store.followups(ident, 'design', 161) if r['kind'] == 'reminder')
    second = store.claim_followup(ident, 'design', reminder['id'])
    store.finish_followup(reminder['id'], 'sent', 161, 60, attempt_id=second['attempt_id'])
    for i in range(25):
        store.intake(mail(f'<extra{i}@test>', f'补充说明{i}', f'Re: 申请 #{ident}'), staff)
    store.intake(mail('<answer@test>', '后者', f'Re: 申请 #{ident}', first['message_id']), staff)
    snap = store.review_snapshot(ident, 'design')
    view = snap['conversation']
    events = view['events']
    answer = next(e for e in events if e['message_id'] == '<answer@test>')
    assert answer['reply_status'] == 'unique'
    question = next(e for e in events if e['source'] == answer['reply_to'][0])
    assert question['body'] == first['body'] and question['state'] == 'sent'
    assert view['version'] == snap['version']
    assert snap['sources'][-1] == '后者'
    assert events[0]['message_id'] == '<initial@test>'
    store.intake(mail('<ambiguous@test>', '按上次说的', f'Re: 申请 #{ident}',
                      first['message_id'] + ' ' + second['message_id']), staff)
    ambiguous = store.review_snapshot(ident, 'design')['conversation']['events'][-1]
    assert ambiguous['reply_status'] == 'ambiguous'
    assert len(ambiguous['reply_to']) == 2
    with pytest.raises(LookupError):
        store.review_snapshot(ident, 'sales')


def test_claim_binds_conversation_and_read_request_is_data(tmp_path, monkeypatch):
    from minihermes.ops import procurement_review
    store, staff, ident = setup_request(tmp_path)
    work = claim_fixture(store)
    snap = work['snapshot']
    assert snap['conversation']['version'] == work['job']['version'] == snap['version']
    class StopModel(Exception):
        pass
    def inspect(client, model, system, messages, tools, **kwargs):
        payload = json.loads(tools.execute('read_request', {}))
        assert payload['conversation'] == snap['conversation']
        assert payload['sources'] == snap['sources']
        assert '邮件' in system and all(m['role'] != 'system' for m in messages)
        # A real new intake completes while the model runs: no transaction/lock held.
        store.intake(mail('<during-model@test>', '数量：2', f'Re: 申请 #{ident}'), staff)
        raise StopModel
    monkeypatch.setattr(procurement_review, 'run_loop', inspect)
    with pytest.raises(StopModel):
        procurement_review.review_request(None, 'scripted', snap)
    store.finish_review(work['job'], {'materials': {}, 'review': {}}, claim=work['marker'])
    assert store.detail(ident, 'design')['materials']['quantity'] == 2
    with closing(store.connect()) as db:
        assert db.execute('SELECT state FROM review_jobs WHERE id=?', (work['job']['id'],)).fetchone()[0] == 'superseded'


def test_claim_skips_job_changed_before_snapshot(tmp_path, monkeypatch):
    store, staff, ident = setup_request(tmp_path)
    original = store.review_snapshot
    def changed(application_id, department):
        store.intake(mail('<claim-gap@test>', '数量：3', f'Re: 申请 #{ident}'), staff)
        return original(application_id, department)
    monkeypatch.setattr(store, 'review_snapshot', changed)
    assert claim_fixture(store) == {'skip': True}
    with closing(store.connect()) as db:
        assert db.execute("SELECT state FROM review_jobs ORDER BY id LIMIT 1").fetchone()[0] == 'superseded'
