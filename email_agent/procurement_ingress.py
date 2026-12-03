"""Opt-in PostgreSQL receiver. Does not process applications or call networks."""
import hashlib
import json
import uuid

from email_agent.events import EventType
from email_agent.procurement_postgres import connect, initialize


class IngressConflict(ValueError):
    """An existing source key has different immutable mail content."""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


class DurableInbox:
    persist_before_cursor = True

    def __init__(self, config, imap):
        self.config = config
        # Folder names are case-sensitive except the IMAP reserved INBOX name.
        folder = 'INBOX' if imap.folder.upper() == 'INBOX' else imap.folder
        self.scope = _digest(_json([imap.host.casefold(), imap.port, imap.user, folder]))
        self.cursor_scope = _digest(_json([self.scope, config.host, config.port,
                                          config.database, config.schema]))
        initialize(config)

    def put(self, event):
        if event.event_type is not EventType.EMAIL_INBOUND:
            raise ValueError('Ingress accepts only email inbound events')
        # Transport UID and generated Event IDs/timestamps change on redelivery.
        # Keep immutable message fields; full decoded payload is stored separately.
        metadata = {k: v for k, v in event.metadata.items() if k not in ('uid', 'uidvalidity')}
        immutable = _json({'content': event.content, 'metadata': metadata})
        digest = _digest(immutable)
        mid = str(metadata.get('message_id') or '').strip()
        if mid:
            identity = 'mid:' + mid
        else:
            uid = str(event.metadata.get('uid') or '')
            epoch = str(event.metadata.get('uidvalidity') or '')
            if not uid.isdecimal() or not epoch.isdecimal() or int(uid) <= 0 or int(epoch) <= 0:
                raise ValueError('Missing Message-ID requires positive IMAP UIDVALIDITY and UID')
            identity = 'imap:' + epoch + ':' + uid
        source = self.scope + ':' + identity
        with connect(self.config) as db:
            # Serialize receiver commits in this schema, preserving receive order.
            db.execute('SELECT pg_advisory_xact_lock(hashtext(current_database()), hashtext(%s))',
                       ('ingress:' + self.config.schema,))
            prior = db.execute('SELECT payload_hash FROM inbound_mail WHERE source_key=%s',
                               (source,)).fetchone()
            if prior:
                if prior[0] != digest:
                    raise IngressConflict('Source key content conflict; cursor must not advance')
                return db.execute('SELECT event_id FROM inbound_events WHERE source_key=%s',
                                  (source,)).fetchone()[0]
            event_id = uuid.uuid4().hex
            db.execute('INSERT INTO inbound_mail(source_key,payload,payload_hash) VALUES (%s,%s,%s)',
                       (source, _json(event.to_dict()), digest))
            db.execute('INSERT INTO inbound_events(event_id,source_key,event_type) VALUES (%s,%s,%s)',
                       (event_id, source, event.event_type.value))
        return event_id
