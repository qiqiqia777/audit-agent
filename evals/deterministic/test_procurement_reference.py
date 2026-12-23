from contextlib import closing

import pytest

from email_agent.procurement import ProcurementStore
from email_agent.procurement_mailbox import ProcurementInbox
from evals.legacy_review import claim_fixture, work_once
from evals.deterministic.test_procurement_conversation import mail
from evals.helpers import ScriptedClient, response, text_block, tool_block

BODY = '申请订阅设计软件用于出图，需要5个席位，订阅12个月，按月报价6000元。'
MATERIALS = {'item': '设计软件', 'purpose': '出图', 'seats': 5, 'months': 12,
             'amount': '6000', 'billing_period': 'monthly'}


def client_for(materials, evidence):
    return ScriptedClient([
        response([tool_block('read_request', {}, 'r'), tool_block('read_policy', {}, 'p'),
                  tool_block('search_cases', {}, 'c')], 'tool_use'),
        response([tool_block('submit_review', {'materials': materials, 'evidence': evidence,
                  'clause_ids': ['SW-1', 'SW-2'], 'case_ids': [], 'summary': '虚构样本审查'}, 's')], 'tool_use'),
        response([text_block('建议已提交')]),
    ])


def sent_question(tmp_path, state='sent'):
    path = tmp_path / 'reference.sqlite'
    store = ProcurementStore(path, model_review=True)
    staff = {'staff@example.invalid': 'design'}
    inbox = ProcurementInbox(store, staff)
    inbox.put(mail('<initial@test>', BODY, '软件订阅申请'))
    ident = store.inbox('design')[0]['id']
    assert work_once(store, client_for(MATERIALS, {k: BODY for k in MATERIALS}), 'scripted')
    draft = store.followups(ident, 'design', 100)[0]
    attempt = store.claim_followup(ident, 'design', draft['id'])
    store.finish_followup(draft['id'], state, 100, 60, attempt_id=attempt['attempt_id'])
    return store, inbox, ident, attempt


def answer(inbox, ident, question, body='后者', mid='<answer@test>'):
    event = mail(mid, body, f'Re: 申请 #{ident}', question['message_id'])
    inbox.put(event)
    inbox.put(event)
    return event


def pair(store, ident, mid='<answer@test>'):
    events = store.review_snapshot(ident, 'design')['conversation']['events']
    reply = next(e for e in events if e['message_id'] == mid)
    question = next(e for e in events if e['source'] == reply['reply_to'][0])
    return {'question_source': question['source'], 'reply_source': reply['source'],
            'question_quote': question['body'], 'reply_quote': reply['body']}


def test_reference_reports_exact_quote_mismatch_and_accepts_full_retry(tmp_path):
    from minihermes.ops.procurement_review import review_request
    store, inbox, ident, question = sent_question(tmp_path)
    answer(inbox, ident, question, '后者\r\n')
    proof = pair(store, ident)
    good = client_for(MATERIALS | {'price_basis': 'all_seats'},
                      {k: BODY for k in MATERIALS} | {'price_basis': proof})
    bad = client_for(MATERIALS | {'price_basis': 'all_seats'},
                     {k: BODY for k in MATERIALS} | {'price_basis': proof | {'reply_quote': '后者'}})
    good._script.insert(1, bad._script[1])
    result = review_request(good, 'scripted', store.review_snapshot(ident, 'design'))
    assert result['review']['evidence']['price_basis']['reply_quote'] == '后者\r\n'
    errors = [call['output'] for call in result['trace'] if call['output'].startswith('Error')]
    assert len(errors) == 1 and 'reply_quote' in errors[0] and '换行' in errors[0]


@pytest.mark.parametrize('reply,prior', [('后者', '后者'), ('按上次说的', '后者'),
                                      ('按上次说的', '费用口径：全部席位')])
def test_reference_public_chain_saves_verified_pair_and_restarts(tmp_path, reply, prior):
    store, inbox, ident, question = sent_question(tmp_path)
    answer(inbox, ident, question, prior)
    if reply != '后者':
        answer(inbox, ident, question, reply, '<again@test>')
    proof = pair(store, ident, '<again@test>' if reply != '后者' else '<answer@test>')
    evidence = {k: BODY for k in MATERIALS} | {'price_basis': proof}
    # Process pending intermediate jobs serially; stale ones may be skipped.
    for _ in range(3):
        if not work_once(store, client_for(MATERIALS | {'price_basis': 'all_seats'}, evidence), 'scripted'):
            break
    result = ProcurementStore(store.path, model_review=True, postgres=store.postgres).detail(ident, 'design')
    assert result['model_review']['state'] == 'completed'
    assert result['review']['estimated_total_cny'] == '72000.00'
    saved = result['review']['evidence']['price_basis']
    assert saved['question_quote'] == question['body']
    assert saved['reply_quote'] == reply
    assert saved['resolved_value'] == 'all_seats'
    assert saved['reply_source'] == proof['reply_source']
    assert not work_once(store, client_for({}, {}), 'scripted')
    assert len(store.conversation(ident, 'design')['events']) == (4 if reply != '后者' else 3)


@pytest.mark.parametrize('tamper', ['wrong_value', 'unsent', 'failed', 'foreign', 'truncate', 'truncate_reply', 'ambiguous', 'plain_quote', 'missing_question', 'repeat_ambiguous', 'repeat_ambiguous_old', 'plain_body', 'fragment', 'failed_plain_body', 'old_scope'])
def test_reference_rejects_invalid_employee_facts(tmp_path, tamper):
    from minihermes.ops.procurement_review import review_request
    store, inbox, ident, question = sent_question(tmp_path, 'unknown' if tamper == 'unsent' else 'failed' if tamper in ('failed', 'failed_plain_body') else 'sent')
    if tamper == 'old_scope':
        answer(inbox, ident, question, '费用口径：每席', '<oldscope@test>')
    answer(inbox, ident, question, '前者' if tamper == 'repeat_ambiguous_old' else '后者')
    proof = pair(store, ident)
    if tamper == 'truncate_reply':
        proof['reply_quote'] = '后'
    if tamper == 'missing_question':
        proof['question_source'] = 'followup:999999'
    if tamper in ('repeat_ambiguous', 'repeat_ambiguous_old'):
        if tamper == 'repeat_ambiguous_old':
            for i in range(25):
                inbox.put(mail(f'<filler{i}@test>', f'补充说明{i}', f'Re: 申请 #{ident}'))
        answer(inbox, ident, question, '后者' if tamper == 'repeat_ambiguous_old' else '前者', '<prior2@test>')
        answer(inbox, ident, question, '按上次说的', '<again@test>')
        proof = pair(store, ident, '<again@test>')
    if tamper == 'foreign':
        proof['question_source'] = 'followup_attempt:999999'
    if tamper == 'truncate':
        proof['question_quote'] = '全部席位合计'
    if tamper == 'ambiguous':
        event = mail('<ambiguous@test>', '后者', f'Re: 申请 #{ident}', question['message_id'] + ' <missing@test>')
        inbox.put(event)
        proof['reply_source'] = 'mail:mid:<ambiguous@test>'
    if tamper == 'old_scope':
        proof = '费用口径：每席'
    if tamper in ('plain_body', 'failed_plain_body'):
        proof = BODY
    if tamper == 'fragment':
        proof = '者'
    if tamper == 'plain_quote':
        proof = '后者'
    materials = MATERIALS | {'price_basis': 'per_seat' if tamper in ('wrong_value', 'old_scope') else 'all_seats'}
    client = client_for(materials, {k: BODY for k in MATERIALS} | {'price_basis': proof})
    with pytest.raises(ValueError):
        review_request(client, 'scripted', store.review_snapshot(ident, 'design'), max_iterations=2)
    with closing(store.connect()) as db:
        assert db.execute('SELECT count(*) FROM notification_attempts').fetchone()[0] == 0


def test_reference_ambiguity_clarifies_and_stale_result_cannot_save(tmp_path):
    from minihermes.ops.procurement_review import review_request
    store, inbox, ident, question = sent_question(tmp_path)
    answer(inbox, ident, question, '按上次说的')  # No previous employee selection.
    work = claim_fixture(store)
    # Omit the ambiguous field instead of turning a system question into a fact.
    result = review_request(client_for(MATERIALS, {k: BODY for k in MATERIALS}),
                            'scripted', work['snapshot'])
    assert any(q['field'] == 'price_basis' for q in result['review']['questions'])
    answer(inbox, ident, question, '后者', '<newer@test>')
    store.finish_review(work['job'], result, claim=work['marker'])
    assert 'price_basis' not in store.detail(ident, 'design')['materials']
    with closing(store.connect()) as db:
        assert db.execute('SELECT state FROM review_jobs WHERE id=?', (work['job']['id'],)).fetchone()[0] == 'superseded'


def test_reference_cross_application_and_department_sources_rejected(tmp_path):
    from minihermes.ops.procurement_review import review_request
    store, inbox, ident, question = sent_question(tmp_path)
    answer(inbox, ident, question)
    proof = pair(store, ident)
    inbox.put(mail('<other@test>', BODY, '软件订阅申请'))
    other = max(r['id'] for r in store.inbox('design'))
    assert other != ident
    snap = store.review_snapshot(other, 'design')
    with pytest.raises(ValueError):
        review_request(client_for(MATERIALS | {'price_basis': 'all_seats'},
                                  {k: BODY for k in MATERIALS} | {'price_basis': proof}),
                       'scripted', snap, max_iterations=2)
    with pytest.raises(LookupError):
        store.review_snapshot(ident, 'sales')


@pytest.mark.parametrize('prior', ['不含全部席位', '尚不确定是否覆盖全部席位', '全部席位价格尚未确定'])
def test_reference_rejects_unconfirmed_prior_scope(tmp_path, prior):
    from minihermes.ops.procurement_review import review_request
    store, inbox, ident, question = sent_question(tmp_path)
    answer(inbox, ident, question, prior)
    answer(inbox, ident, question, '按上次说的', '<again@test>')
    proof = pair(store, ident, '<again@test>')
    with pytest.raises(ValueError):
        review_request(client_for(MATERIALS | {'price_basis': 'all_seats'},
                                  {k: BODY for k in MATERIALS} | {'price_basis': proof}),
                       'scripted', store.review_snapshot(ident, 'design'), max_iterations=2)


@pytest.mark.parametrize('body', ['不含全部席位', '尚不确定是否覆盖全部席位', '全部席位价格尚未确定', '可能覆盖全部席位'])
def test_direct_scope_rejects_unconfirmed_employee_statement(tmp_path, body):
    from minihermes.ops.procurement_review import review_request
    store, inbox, ident, question = sent_question(tmp_path)
    answer(inbox, ident, question, body)
    with pytest.raises(ValueError):
        review_request(client_for(MATERIALS | {'price_basis': 'all_seats'},
                                  {k: BODY for k in MATERIALS} | {'price_basis': body}),
                       'scripted', store.review_snapshot(ident, 'design'), max_iterations=2)


def test_direct_scope_preserves_existing_aggregate_monthly_wording(tmp_path):
    body = '申请订阅设计软件用于出图，需要5个席位，订阅12个月，全部席位合计每月6000元。'
    store = ProcurementStore(tmp_path / 'aggregate.sqlite', model_review=True)
    inbox = ProcurementInbox(store, {'staff@example.invalid': 'design'})
    inbox.put(mail('<aggregate@test>', body, '软件订阅申请'))
    ident = store.inbox('design')[0]['id']
    materials = MATERIALS | {'price_basis': 'all_seats'}
    assert work_once(store, client_for(materials, {k: body for k in materials}), 'scripted')
    detail = store.detail(ident, 'design')
    assert detail['model_review']['state'] == 'completed'
    assert detail['review']['estimated_total_cny'] == '72000.00'


def test_latest_reference_supersedes_earlier_explicit_scope(tmp_path):
    from minihermes.ops.procurement_review import review_request
    store, inbox, ident, question = sent_question(tmp_path)
    answer(inbox, ident, question, '费用口径：每席', '<oldscope@test>')
    answer(inbox, ident, question)
    result = review_request(client_for(MATERIALS | {'price_basis': 'all_seats'},
                                      {k: BODY for k in MATERIALS} | {'price_basis': pair(store, ident)}),
                            'scripted', store.review_snapshot(ident, 'design'))
    assert result['materials']['price_basis'] == 'all_seats'
    assert result['review']['estimated_total_cny'] == '72000.00'
