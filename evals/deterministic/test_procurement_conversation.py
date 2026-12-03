import pytest

from types import SimpleNamespace

from email_agent.events import Event, EventType
from email_agent.procurement import ProcurementStore


def mail(mid, body, subject='设备采购申请', reply=''):
    return Event(EventType.EMAIL_INBOUND, subject, {
        'from': 'staff@example.invalid', 'subject': subject,
        'message_id': mid, 'email_thread': body, 'in_reply_to': reply,
    })


@pytest.mark.parametrize('as_list', [False, True])
def test_received_folded_audit_header_preserves_sent_question_alias(tmp_path, as_list):
    from email_agent.config import ImapConfig
    from email_agent.procurement_mailbox import ProcurementInbox
    from email_agent.sources.imap_poller import ImapPoller

    store = ProcurementStore(tmp_path / 'folded.sqlite')
    staff = {'staff@example.invalid': 'design'}
    ident = store.intake(mail('<initial@test>', '采购对象：显示器'), staff)
    draft = store.followups(ident, 'design', 100)[0]
    sent = store.claim_followup(ident, 'design', draft['id'])
    store.finish_followup(draft['id'], 'sent', 100, 60, attempt_id=sent['attempt_id'])
    marker = '\r\n ' + sent['message_id'] + ' \r\n'
    received = SimpleNamespace(subject='采购补件', text=sent['body'], from_='staff@example.invalid',
                               to=('staff@example.invalid',), date=None, uid='1',
                               headers={'x-audit-message-id': [marker] if as_list else marker})
    poller = ImapPoller(ProcurementInbox(store, staff),
                        ImapConfig('unused.invalid', 993, '', '', 'INBOX'), tmp_path)
    poller._emit_email(received, '<provider@test>')
    store.intake(mail('<reply@test>', '后者', 'Re:', '<provider@test>'), staff)
    events = store.conversation(ident, 'design')['events']
    assert len(events) == 3  # Echo is an alias, never employee material.
    assert events[-1]['reply_to'] == [events[1]['source']]
    assert events[-1]['reply_status'] == 'unique'


def test_conversation_recovers_order_sources_and_permissions(tmp_path):
    path = tmp_path / 'conversation.sqlite'
    store = ProcurementStore(path)
    staff = {'staff@example.invalid': 'design'}
    initial = mail('<first@test>', '采购对象：显示器')
    ident = store.intake(initial, staff)
    other = store.intake(mail('<other@test>', '采购对象：键盘'), staff)
    draft = store.followups(ident, 'design', 100)[0]
    view = store.conversation(ident, 'design')
    assert [e['state'] for e in view['events']] == ['received', 'draft']
    sent = store.claim_followup(ident, 'design', draft['id'])
    store.finish_followup(draft['id'], 'sent', 100, 60, attempt_id=sent['attempt_id'])
    for mid, body in [('<reply1@test>', '规格：27英寸'), ('<reply2@test>', '数量：2')]:
        event = mail(mid, body, f'Re: 申请 #{ident}', sent['message_id'])
        assert store.intake(event, staff) == ident
        assert store.intake(event, staff) == ident
    view = ProcurementStore(path).conversation(ident, 'design')
    events = view['events']
    assert [e['direction'] for e in events] == ['inbound', 'outbound', 'inbound', 'inbound']
    assert [e['order'] for e in events] == sorted(e['order'] for e in events)
    assert events[1]['body'] == sent['body']
    assert events[1]['state'] == 'sent' and events[1]['read'] is None
    assert events[-1]['reply_to'] == [events[1]['source']]
    assert events[-1]['reply_status'] == 'unique'
    assert not any(e['message_id'] == '<other@test>' for e in events)
    assert len(store.conversation(other, 'design')['events']) == 1
    with pytest.raises(LookupError):
        store.conversation(ident, 'sales')


@pytest.mark.parametrize('state', ['failed', 'unknown', 'sent'])
def test_conversation_attempt_state_and_legacy_unknown(tmp_path, state):
    store = ProcurementStore(tmp_path / 'legacy.sqlite')
    ident = store.intake(mail('<legacy@test>', '采购对象：显示器'), {'staff@example.invalid': 'design'})
    draft = store.followups(ident, 'design', 100)[0]
    attempt = store.claim_followup(ident, 'design', draft['id'])
    store.finish_followup(draft['id'], state, 100, 60, attempt_id=attempt['attempt_id'])
    with store.connect() as db:
        db.execute('DELETE FROM conversation_index')
    events = store.conversation(ident, 'design')['events']
    assert events[1]['state'] == state
    assert all(e['order'] is None and e['recorded_at'] is None for e in events)
    assert events[0]['reply_status'] == 'unknown'
    assert events[1]['body'] == attempt['body']


def test_conversation_keeps_earlier_reply_and_ambiguous_references(tmp_path):
    store = ProcurementStore(tmp_path / 'references.sqlite')
    staff = {'staff@example.invalid': 'design'}
    ident = store.intake(mail('<first@test>', '采购对象：显示器'), staff)
    request = store.followups(ident, 'design', 100)[0]
    first = store.claim_followup(ident, 'design', request['id'])
    store.finish_followup(request['id'], 'sent', 100, 60, attempt_id=first['attempt_id'])
    reminder = next(r for r in store.followups(ident, 'design', 161) if r['kind'] == 'reminder')
    second = store.claim_followup(ident, 'design', reminder['id'])
    store.finish_followup(reminder['id'], 'sent', 161, 60, attempt_id=second['attempt_id'])
    response = mail('<reply@test>', '规格：27英寸', f'Re: 申请 #{ident}', first['message_id'])
    response.metadata['references'] = first['message_id'] + ' ' + second['message_id']
    store.intake(response, staff)
    events = store.conversation(ident, 'design')['events']
    assert events[-1]['reply_to'] == [events[1]['source']]
    assert events[-1]['reply_status'] == 'unique'
    ambiguous = mail('<ambiguous@test>', '数量：2', f'Re: 申请 #{ident}',
                     first['message_id'] + ' ' + second['message_id'])
    store.intake(ambiguous, staff)
    assert store.conversation(ident, 'design')['events'][-1]['reply_status'] == 'ambiguous'


def test_conversation_notification_retry_reads_attempt_body(tmp_path):
    store = ProcurementStore(tmp_path / 'notice.sqlite')
    ident = store.intake(mail('<notice@test>', '采购对象：显示器'), {'staff@example.invalid': 'design'})
    result = store.decide(ident, 'design', 'manager', 1, 'rejected')
    attempt = result['notification_attempts'][0]
    assert store.conversation(ident, 'design')['events'][-1]['state'] == 'pending'
    claimed = store.claim_notification(ident, 'design', 'manager', attempt['id'])
    store.finish_notification(claimed['id'], 'failed', {})
    retry = store.claim_notification(ident, 'design', 'manager', claimed['id'])
    store.finish_notification(retry['id'], 'sent', {'message_id': '<sent@test>'})
    events = store.conversation(ident, 'design')['events']
    assert [e['state'] for e in events] == ['received', 'failed', 'sent']
    assert events[-1]['body'] == retry['body'] and events[-1]['read'] is None
    assert store.conversation(ident, 'design') == store.conversation(ident, 'design')


def test_conversation_outbound_headers_and_provider_alias(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from email_agent.procurement_web import smtp_delivery
    from email_agent import procurement_web

    captured = {}
    def fake_send(**kwargs):
        captured.update(kwargs)
        return {'message_id': kwargs['message_id']}
    monkeypatch.setattr(procurement_web, 'send_email', fake_send)
    cfg = SimpleNamespace(smtp=SimpleNamespace(host='test', port=465, user='test@example.invalid',
                                               password='fictional'),
                          send_whitelist=['staff@example.invalid'])
    store = ProcurementStore(tmp_path / 'alias.sqlite')
    staff = {'staff@example.invalid': 'design'}
    ident = store.intake(mail('<source@test>', '采购对象：显示器'), staff)
    draft = store.followups(ident, 'design', 100)[0]
    attempt = store.claim_followup(ident, 'design', draft['id'])
    receipt = smtp_delivery(cfg)(dict(store.detail(ident, 'design'),
                                    outbound_message_id=attempt['message_id']), attempt['body'])
    store.finish_followup(draft['id'], 'sent', 100, 60, attempt_id=attempt['attempt_id'], receipt=receipt)
    events = store.conversation(ident, 'design')['events']
    assert captured['in_reply_to'] == '<source@test>'
    assert events[1]['reply_to'] == [events[0]['source']]
    assert events[1]['reply_status'] == 'unique'
    echo = mail('<provider@test>', attempt['body'])
    echo.metadata['audit_message_id'] = attempt['message_id']
    assert store.intake(echo, staff) is None
    store.intake(mail('<answer@test>', '规格：27英寸', 'Re:', '<provider@test>'), staff)
    events = store.conversation(ident, 'design')['events']
    assert events[-1]['reply_to'] == [events[1]['source']]
    assert events[-1]['reply_status'] == 'unique'
