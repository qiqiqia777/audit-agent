"""One PostgreSQL inbound consumer. Optional model intake between short transactions. No SMTP."""
import argparse
import json
import math
import re
import sys
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from email.utils import parseaddr

from email_agent.events import Event
from email_agent.procurement_storage import open_store


class ConsumerBusy(ValueError):
    """Another consumer owns this database/schema or this object is in use."""


@contextmanager
def consumer(store, staff, *, max_attempts=3, retry_delay=30, intake=None):
    if type(max_attempts) is not int or max_attempts < 1:
        raise ValueError('max_attempts must be a positive integer')
    if not math.isfinite(retry_delay) or retry_delay < 0:
        raise ValueError('retry_delay must be finite and nonnegative')
    if store.postgres is None:
        raise ValueError('Inbound consumer requires PostgreSQL')
    with closing(store.connect()) as db:
        # Keep the lock on the very connection that commits all consumer writes.
        # Losing it cannot leave a detached worker writing through another connection.
        locked = db.execute(
            'SELECT pg_try_advisory_lock(hashtext(current_database()), hashtext(?))',
            ('inbound-consumer:' + store.postgres.schema,),
        ).fetchone()[0]
        db.db.commit()
        if not locked:
            raise ConsumerBusy('Inbound consumer already active')
        worker = Consumer(store, db, dict(staff), max_attempts, retry_delay)
        if intake is not None and not (store.v2_intake and store.model_review):
            raise ValueError("Agent intake requires V2 and review jobs")
        worker.intake = intake
        try:
            worker._recover()
            yield worker
        finally:
            worker.active = False
            db.db.rollback()
            # close() releases the session lock, including on exceptions/process exit.


class Consumer:
    def __init__(self, store, db, staff, max_attempts=3, retry_delay=30):
        self.store, self.db, self.staff = store, db, staff
        self.active = True
        self.intake = None
        self._processing = threading.Lock()
        self._next_scan = 0
        self.max_attempts, self.retry_delay = max_attempts, retry_delay
        self.blocked = None

    def _retry(self, head, error):
        state = 'manual' if head['attempts'] >= self.max_attempts else 'retry'
        self.db.execute(
            'UPDATE inbound_events SET state=?,error=?,next_attempt_at=? '
            "WHERE id=? AND state='processing' AND attempts=?",
            (state, error, time.time() + self.retry_delay * max(1, head['attempts']),
             head['id'], head['attempts']))

    def _recover(self):
        # Called only after obtaining the session lock on this same connection.
        with self.db:
            for row in self.db.execute("SELECT * FROM inbound_events WHERE state='processing'").fetchall():
                self._retry(row, 'InterruptedConsumer')

    def retry_manual(self, event_id, actor, reason):
        if not self.active or not actor.strip() or not reason.strip():
            raise ValueError('Active consumer, actor and reason are required')
        if not self._processing.acquire(blocking=False):
            raise ConsumerBusy('Consumer is already processing one event')
        try:
            with self.db:
                row = self.db.execute("SELECT * FROM inbound_events WHERE event_id=? AND state='manual'",
                                      (event_id,)).fetchone()
                if row is None:
                    raise ValueError('Event is not awaiting manual resolution')
                self.db.execute('INSERT INTO inbound_resolutions(event_id,actor,reason,previous_attempts) VALUES(?,?,?,?)',
                                (event_id, actor.strip(), reason.strip(), row['attempts']))
                # Attempts remain monotonic, including operator-authorized retries.
                self.db.execute("UPDATE inbound_events SET state='retry',next_attempt_at=0 WHERE event_id=?", (event_id,))
        finally:
            self._processing.release()

    def _dependency(self, row, sources, dependencies, metadata):
        """Resolve one row from already-resolved, strictly earlier receive IDs."""
        if row['application_id'] is not None:
            return ('application', row['application_id'])
        meta = metadata[row['id']]
        # A durably received malformed field must reach bounded business failure,
        # rather than crashing scheduling forever before attempts are recorded.
        if any(not isinstance(meta.get(field, ''), str)
               for field in ('from', 'subject', 'references', 'in_reply_to')):
            return None
        sender = parseaddr(meta.get('from', ''))[1].casefold()
        department = self.staff.get(sender)
        if department is None:
            return None
        refs = set(re.findall(r'<[^<>\s]+>', meta.get('references', '') + ' ' + meta.get('in_reply_to', '')))
        numbers = {int(n) for n in re.findall(r'申请\s*[#＃]\s*([0-9]{1,12})', meta.get('subject', ''))}
        keys = set()
        for ident in numbers:
            owned = self.db.execute('SELECT id FROM applications WHERE id=? AND sender=? AND department=?',
                                    (ident, sender, department)).fetchone()
            if not owned:
                return None
            keys.add(('application', ident))
        for ref in refs:
            source = row['source_key'].split(':', 1)[0] + ':mid:' + ref
            prior = sources.get(source)
            if prior is not None and prior['id'] < row['id']:
                prior_meta = metadata[prior['id']]
                if (not isinstance(prior_meta.get('from', ''), str)
                        or parseaddr(prior_meta.get('from', ''))[1].casefold() != sender):
                    return None
                key = dependencies.get(prior['id'])
                if key is None:
                    return None
                keys.add(key)
                continue
            found = self.db.execute(
                'SELECT application_id FROM outbound_aliases WHERE message_id=? '
                'UNION SELECT application_id FROM followups WHERE message_id=? '
                'UNION SELECT application_id FROM notification_attempts WHERE message_id=? '
                'UNION SELECT f.application_id FROM followup_attempts t JOIN followups f ON f.id=t.followup_id WHERE t.message_id=?',
                (ref, ref, ref, ref)).fetchall()
            if not found:
                return None
            for candidate in found:
                owned = self.db.execute('SELECT id FROM applications WHERE id=? AND sender=? AND department=?',
                                        (candidate[0], sender, department)).fetchone()
                if not owned:
                    return None
                keys.add(('application', candidate[0]))
        if refs or numbers:
            return next(iter(keys)) if len(keys) == 1 else None
        if meta.get('subject', '').startswith(('软件订阅申请', '设备采购申请')):
            return ('new', row['source_key'])
        return None

    def check_deadlines(self, now):
        """The durable mailbox only enqueues. Scan waits even on an idle consumer."""
        if not self.active:
            raise ValueError("Consumer scope has ended")
        if self.store.v2_intake and now >= self._next_scan:
            self.store.materialize_due_followups(now)
            self._next_scan = now + 1

    def work_once(self):
        if not self.active:
            raise ValueError('Consumer scope has ended')
        if not self._processing.acquire(blocking=False):
            raise ConsumerBusy('Consumer is already processing one event')
        try:
            return self._work_once()
        finally:
            self._processing.release()

    def _work_once(self):
        db = self.db
        with db:
            rows = db.execute('SELECT e.*,m.payload FROM inbound_events e JOIN inbound_mail m USING(source_key) ORDER BY e.id').fetchall()
            # Receive IDs form a DAG: references only reuse earlier rows. Parse
            # each payload once and share results throughout this one snapshot,
            # avoiding recursion and repeated expansion of References ancestors.
            sources = {row['source_key']: row for row in rows}
            metadata = {row['id']: json.loads(row['payload'])['metadata'] for row in rows}
            dependencies = {}
            blocked = set()
            head = None
            self.blocked = None
            for row in rows:
                key = self._dependency(row, sources, dependencies, metadata)
                dependencies[row['id']] = key
                if row['state'] == 'succeeded':
                    continue
                ready = row['state'] == 'pending' or (row['state'] == 'retry' and (row['next_attempt_at'] or 0) <= time.time())
                if ready and not blocked:
                    head = row
                    break
                if ready and key is not None and key not in blocked and None not in blocked:
                    head = row
                    break
                blocked.add(key)
                if self.blocked is None:
                    self.blocked = {'event_id': row['event_id'], 'reason': 'unknown_dependency' if key is None else row['state']}
            if head is None:
                return False
            db.execute("UPDATE inbound_events SET state='processing',attempts=attempts+1,error=NULL,first_attempt_at=CASE WHEN attempts=0 THEN extract(epoch FROM clock_timestamp()) ELSE first_attempt_at END WHERE id=?",
                       (head['id'],))
            payload = db.execute('SELECT payload FROM inbound_mail WHERE source_key=?',
                                 (head['source_key'],)).fetchone()[0]
        attempt = head['attempts'] + 1
        from email_agent.durable.bridge import ModelBusy
        from email_agent.purchase.proposals import Manual
        result = None
        try:
            event = Event.from_dict(json.loads(payload))
            if head["intake_record"] and not self.intake:
                raise Manual("AgentRequired")
            result = self.intake.process(self, event, head) if self.intake else None
            with db:
                if self.intake:
                    ident = self.intake.commit(self, event, head, result)
                else:
                    ident = self.store._intake(db, event, self.staff, source_key=head['source_key'])
                saved = db.execute(
                    "UPDATE inbound_events SET state='succeeded',application_id=?,completed_at=extract(epoch FROM clock_timestamp()) "
                    "WHERE id=? AND state='processing' AND attempts=?",
                    (ident, head['id'], attempt),
                )
                if saved.rowcount != 1:
                    raise ValueError('Inbound attempt changed before business commit')
        except ModelBusy:
            # Busy review worker: contention does not consume the business retry budget.
            if not self.intake:
                raise
            with db:
                db.execute("UPDATE inbound_events SET state='retry', attempts=attempts-1,"
                           "next_attempt_at=? WHERE id=?", (time.time()+0.5, head['id']))
            return False
        except Manual as exc:
            with db:
                sender = parseaddr(event.metadata.get("from", ""))[1].casefold()
                info = json.dumps({"department": self.staff.get(sender)})
                audit = json.dumps(result[2], ensure_ascii=False) if result else None
                db.execute("""UPDATE inbound_events SET state='manual',error=?,
                           intake_record=COALESCE(?,intake_record,?) WHERE id=?
                           AND state='processing' AND attempts=?""", (str(exc), audit, info, head["id"], attempt))
            return True
        except Exception as exc:
            with db:
                self._retry(dict(head) | {'attempts': attempt}, type(exc).__name__)
            raise
        return True


def main(argv=None):
    from email_agent.config import AppConfig
    parser = argparse.ArgumentParser(description='Single serial PostgreSQL inbound business consumer')
    parser.add_argument('--env-file')
    parser.add_argument('--roster', type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--agent-intake', action='store_true', help='启用 V2 模型受理')
    mode.add_argument('--v2-intake', action='store_true', help='启用采购 V2 无前缀建单试验')
    parser.add_argument('--once', action='store_true')
    parser.add_argument('--max-attempts', type=int, default=3)
    parser.add_argument('--retry-delay', type=float, default=30)
    parser.add_argument('--retry-event', help='Manually authorize another attempt of a manual event')
    parser.add_argument('--actor', default='')
    parser.add_argument('--reason', default='')
    args = parser.parse_args(argv)
    cfg = AppConfig.from_env(args.env_file)
    staff = {address.strip().casefold(): department for address, department in
             json.loads(args.roster.read_text(encoding='utf-8'))['staff'].items()}
    directory = cfg.data_dir / 'procurement'
    directory.mkdir(parents=True, exist_ok=True)
    store = open_store(directory / 'applications.sqlite', model_review=True)
    store.v2_intake = args.v2_intake or args.agent_intake
    intake = None
    if args.agent_intake:
        from email_agent.purchase.receive import AgentIntake
        from email_agent.durable.provider import live_provider
        intake = AgentIntake(directory / "intake", live_provider())
    with consumer(store, staff, max_attempts=args.max_attempts, retry_delay=args.retry_delay,
                  intake=intake) as worker:
        if args.retry_event:
            worker.retry_manual(args.retry_event, args.actor, args.reason)
            return
        last_blocked = None
        while True:
            try:
                handled = worker.work_once()
                if store.v2_intake:
                    worker.check_deadlines(time.time())
            except Exception as exc:
                if args.once:
                    raise
                print('Inbound attempt failed: ' + type(exc).__name__, file=sys.stderr)
                # A dead session must exit; it no longer holds valid ownership.
                if worker.db.db.closed:
                    raise
                handled = False
            if args.once:
                return
            if worker.blocked != last_blocked:
                if worker.blocked:
                    print('Inbound blocked: ' + json.dumps(worker.blocked), file=sys.stderr)
                last_blocked = worker.blocked
            if not handled:
                time.sleep(1)


if __name__ == '__main__':
    main()
