"""Read-only queue snapshot; no payload, mail address or connection secret output."""
import argparse
import json
from pathlib import Path

from email_agent.procurement_postgres import PostgresConfig, connect, schema_version


def queue_metrics(config, *, limit=100):
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError('limit must be an integer from 1 to 1000')
    with connect(config) as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        if schema_version(db) < 5:
            raise ValueError('Queue timing requires schema version 5; initialize separately')
        now = float(db.execute('SELECT extract(epoch FROM transaction_timestamp())').fetchone()[0])
        rows = db.execute('SELECT state,count(*),sum(attempts),sum(greatest(attempts-1,0)) '
                          'FROM inbound_events GROUP BY state').fetchall()
        states = dict.fromkeys(('pending', 'processing', 'succeeded', 'retry', 'manual'), 0)
        attempts = retries = 0
        for state, count, tried, repeated in rows:
            states[state] = count
            attempts += tried
            retries += repeated
        # received_at is the existing UTC server receive timestamp (second precision).
        base = """SELECT *,extract(epoch FROM (received_at::timestamp AT TIME ZONE 'UTC'))::float8 AS received
                  FROM inbound_events"""
        oldest, anomalies = db.execute(
            'SELECT min(received) FILTER(WHERE state <> \'succeeded\'),'
            'count(*) FILTER(WHERE received > %s OR first_attempt_at < received OR completed_at < first_attempt_at) '
            'FROM (' + base + ') q', (now,)).fetchone()
        samples = db.execute('SELECT event_id,state,attempts,received,first_attempt_at,completed_at '
                             'FROM (' + base + ") q ORDER BY (state='succeeded'),id LIMIT %s", (limit,)).fetchall()
        events = []
        for ident, state, count, received, first, completed in samples:
            # Already-succeeded legacy events have unknown wait, not lifetime age.
            end_wait = first if first is not None else now if state != 'succeeded' and count == 0 else None
            events.append({'event_id': ident, 'state': state, 'attempts': count,
                           'retries': max(0, count - 1), 'received_at_epoch': received,
                           'first_attempt_at': first, 'completed_at': completed,
                           'wait_seconds': None if end_wait is None else max(0, end_wait - received),
                           'age_seconds': None if state == 'succeeded' else max(0, now - received)})
        total = sum(states.values())
        return {'observed_at_epoch': now, 'states': states, 'total': total,
                'unfinished': total - states['succeeded'], 'attempts': attempts, 'retries': retries,
                'oldest_unfinished_age_seconds': None if oldest is None else max(0, now - oldest),
                'clock_anomalies': anomalies, 'events': events,
                'events_returned': len(events), 'events_truncated': total > len(events)}


def main(argv=None):
    parser = argparse.ArgumentParser(description='Read-only PostgreSQL inbound queue metrics')
    parser.add_argument('--config', type=Path, required=True, help='Private PostgresConfig JSON')
    parser.add_argument('--limit', type=int, default=100)
    args = parser.parse_args(argv)
    config = PostgresConfig(**json.loads(args.config.read_text(encoding='utf-8')))
    print(json.dumps(queue_metrics(config, limit=args.limit), sort_keys=True))


if __name__ == '__main__':
    main()
