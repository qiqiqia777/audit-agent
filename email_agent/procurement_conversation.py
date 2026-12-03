"""Authorized business-source projection; no duplicate bodies or delivery states."""
import json
import re


def inbound_message_id(key):
    """Recover the wire ID from legacy or mailbox-scoped business source keys."""
    match = re.fullmatch(r'(?:[0-9a-f]{64}:)?mid:(.+)', key)
    return match[1] if match else None


def record(db, kind, key, ident=None, replies=None):
    db.execute(
        'INSERT OR IGNORE INTO conversation_index(source_type,source_key,application_id,reply_ids) '
        'VALUES(?,?,?,?)', (kind, str(key), ident,
                          json.dumps(list(dict.fromkeys(replies)) if replies is not None else None)),
    )
    if ident is not None:
        db.execute(
            'UPDATE conversation_index SET application_id=? WHERE source_type=? AND source_key=? '
            'AND application_id IS NULL', (ident, kind, str(key)),
        )


def project(db, ident, department):
    application = db.execute(
        'SELECT * FROM applications WHERE id=? AND department=?', (ident, department),
    ).fetchone()
    if application is None:
        raise LookupError('未找到本部门申请')
    indexed = {(r['source_type'], r['source_key']): dict(r) for r in db.execute(
        'SELECT * FROM conversation_index WHERE application_id=?', (ident,),
    )}
    events = []

    def add(kind, key, direction, body, state, message_id=None, time=None, receipt=None):
        meta = indexed.get((kind, str(key)))
        replies = json.loads(meta['reply_ids']) if meta else None
        if receipt and 'in_reply_to' in json.loads(receipt):
            reply = json.loads(receipt)['in_reply_to']
            replies = [reply] if reply else []
        events.append({
            'source': f'{kind}:{key}', 'direction': direction, 'body': body,
            'state': state, 'message_id': message_id, 'read': None,
            'order': meta['id'] if meta else None,
            'recorded_at': meta['recorded_at'] if meta else None,
            'time': time, 'reply_ids': replies,
        })

    original = db.execute('SELECT body FROM original_mail WHERE mail_key=?',
                          (application['inbound_key'],)).fetchone()
    if original:
        key = application['inbound_key']
        add('mail', key, 'inbound', original['body'], 'received',
            inbound_message_id(key))
    for row in db.execute(
        'SELECT * FROM incoming_changes WHERE applied_to=? AND department=? AND sender=? ORDER BY rowid',
        (ident, department, application['sender']),
    ):
        key = row['mail_key']
        add('mail', key, 'inbound', row['body'], 'received',
            inbound_message_id(key))
    for row in db.execute('SELECT * FROM followups WHERE application_id=? ORDER BY id', (ident,)):
        attempts = db.execute('SELECT * FROM followup_attempts WHERE followup_id=? ORDER BY id',
                              (row['id'],)).fetchall()
        if not attempts:
            add('followup', row['id'], 'outbound', row['body'], row['state'],
                row['message_id'], row['sent_at'])
        for attempt in attempts:
            add('followup_attempt', attempt['id'], 'outbound', attempt['body'], attempt['state'],
                attempt['message_id'], attempt['completed_at'], attempt['receipt'])
    for row in db.execute('SELECT * FROM notification_attempts WHERE application_id=? ORDER BY id', (ident,)):
        add('notification_attempt', row['id'], 'outbound', row['body'], row['state'],
            row['message_id'], row['completed_at'], row['receipt'])
    # Legacy enumeration is stable, but explicitly not a known chronology.
    events.sort(key=lambda e: (e['order'] is not None, e['order'] or 0))
    aliases = {key: json.loads(meta['reply_ids']) for (kind, key), meta in indexed.items()
               if kind == 'alias'}
    for event in events:
        refs = event['reply_ids']
        canonical = {mid for ref in (refs or []) for mid in (aliases.get(ref) or [ref])}
        targets = [e['source'] for e in events if e['message_id'] in canonical]
        event['reply_to'] = targets
        event['reply_status'] = (
            'unknown' if refs is None else 'none' if not refs else
            'unique' if len(targets) == 1 and len(refs) == 1 else
            'ambiguous' if len(targets) > 1 or len(refs) > 1 else 'unresolved'
        )
    return {'session_id': f'procurement:{ident}', 'application_id': ident,
            'version': application['version'], 'events': events,
            'ordering': 'recorded_order_with_unknown_legacy'}


def context(view, recent=20):
    """Keep recent events, original mail and conservative unresolved question context.

    Delivery is not proof of an answer: retain all followup questions/attempts until
    a semantic resolution contract exists. Preserve every ambiguous reply target.
    """
    events = view['events']
    keep = {e['source'] for e in events[-recent:]}
    if events:
        keep.add(events[0]['source'])
    keep.update(e['source'] for e in events
                if e['source'].startswith(('followup:', 'followup_attempt:')))
    # Preserve every earlier answer to retained questions. Dropping one could
    # make a later 'as before' look uniquely supported when it is ambiguous.
    keep.update(e['source'] for e in events if e['direction'] == 'inbound'
                and any(target in keep for target in e['reply_to']))
    by_source = {e['source']: e for e in events}
    pending = list(keep)
    while pending:
        for target in by_source[pending.pop()]['reply_to']:
            if target not in keep and target in by_source:
                keep.add(target)
                pending.append(target)
    return view | {'events': [e for e in events if e['source'] in keep],
                   'recent_limit': recent, 'omitted_count': len(events) - len(keep),
                   'unresolved_policy': 'retain_all_followup_questions_without_semantic_resolution'}
