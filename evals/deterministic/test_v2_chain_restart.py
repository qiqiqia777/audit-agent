"""Restart ordering on scripted queue snapshots. No PostgreSQL or delivery."""

from types import SimpleNamespace

import pytest

from email_agent.procurement_consumer import Consumer
from evals.deterministic.test_procurement_dependency_scan import QueueDB, thread_rows


@pytest.mark.parametrize("length,all_references", [(28, True), (1100, False)])
def test_restart_releases_only_the_oldest_ready_reply(length, all_references):
    rows = thread_rows(length, all_references)
    db = QueueDB(rows)
    applied = []

    def intake(db, event, staff, source_key):
        applied.append(source_key)
        return 8 if source_key == rows[-1]['source_key'] else 7

    def restart():
        return Consumer(SimpleNamespace(_intake=intake), db, {"staff@example.invalid": "design"})

    assert restart().work_once()
    # QueueDB only records claims. Supply the committed snapshot at each restart.
    rows[-1].update(state="succeeded", attempts=1, application_id=8)
    assert not restart().work_once()
    rows[0]["next_attempt_at"] = 0
    assert restart().work_once()
    rows[0].update(state="succeeded", attempts=2, application_id=7)
    assert restart().work_once()
    assert db.claimed == [length + 1, 1, 2]
    assert applied == [rows[i]["source_key"] for i in (-1, 0, 1)]
