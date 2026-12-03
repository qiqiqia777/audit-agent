"""One PostgreSQL inbound consumer. No model or SMTP calls in this process."""
import argparse
import json
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path

from email_agent.events import Event
from email_agent.procurement_storage import open_store


class ConsumerBusy(ValueError):
    """Another consumer owns this database/schema or this object is in use."""


@contextmanager
def consumer(store, staff):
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
        worker = Consumer(store, db, dict(staff))
        try:
            yield worker
        finally:
            worker.active = False
            db.db.rollback()
            # close() releases the session lock, including on exceptions/process exit.


class Consumer:
    def __init__(self, store, db, staff):
        self.store, self.db, self.staff = store, db, staff
        self.active = True
        self._processing = threading.Lock()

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
            head = db.execute(
                "SELECT * FROM inbound_events WHERE state <> 'succeeded' ORDER BY id LIMIT 1"
            ).fetchone()
            if head is None or head['state'] != 'pending':
                return False  # Interrupted processing/retry is conservatively blocked; #66.
            db.execute("UPDATE inbound_events SET state='processing',attempts=attempts+1,error=NULL WHERE id=?",
                       (head['id'],))
            payload = db.execute('SELECT payload FROM inbound_mail WHERE source_key=?',
                                 (head['source_key'],)).fetchone()[0]
        attempt = head['attempts'] + 1
        try:
            with db:
                ident = self.store._intake(db, Event.from_dict(json.loads(payload)), self.staff,
                                          source_key=head['source_key'])
                saved = db.execute(
                    "UPDATE inbound_events SET state='succeeded',application_id=? "
                    "WHERE id=? AND state='processing' AND attempts=?",
                    (ident, head['id'], attempt),
                )
                if saved.rowcount != 1:
                    raise ValueError('Inbound attempt changed before business commit')
        except Exception as exc:
            # Business transaction has rolled back. A deliberate subsequent call may
            # retry the same head; scheduling/backoff/orphan recovery belongs to #66.
            with db:
                db.execute("UPDATE inbound_events SET state='pending',error=? "
                           "WHERE id=? AND state='processing' AND attempts=?",
                           (type(exc).__name__, head['id'], attempt))
            raise
        return True


def main(argv=None):
    from email_agent.config import AppConfig
    parser = argparse.ArgumentParser(description='Single serial PostgreSQL inbound business consumer')
    parser.add_argument('--env-file')
    parser.add_argument('--roster', type=Path, required=True)
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args(argv)
    cfg = AppConfig.from_env(args.env_file)
    staff = {address.strip().casefold(): department for address, department in
             json.loads(args.roster.read_text(encoding='utf-8'))['staff'].items()}
    directory = cfg.data_dir / 'procurement'
    directory.mkdir(parents=True, exist_ok=True)
    store = open_store(directory / 'applications.sqlite', model_review=True)
    with consumer(store, staff) as worker:
        while True:
            handled = worker.work_once()
            if args.once:
                return
            if not handled:
                time.sleep(1)


if __name__ == '__main__':
    main()
