"""V1 comparison fixtures only."""

import json
import re
from pathlib import Path
from tempfile import gettempdir

from email_agent.purchase.worker import claim
from minihermes.ops.procurement_review import review_request


def claim_fixture(store):
    """Use the V2 ownership protocol even for scripted snapshot comparisons."""
    pg = store.postgres
    if pg is not None and (
        pg.database != "procurement_test"
        or not re.fullmatch(r"test_issue5[78]_[a-f0-9]{32}", pg.schema)
    ):
        raise ValueError("Expected an isolated test schema")
    work = claim(store)
    if not work or work.get("skip"):
        return work
    job = work["job"] = dict(work["job"])
    work["marker"] = json.dumps(work["binding"])
    snapshot = store.review_snapshot(job["application_id"], work["department"])
    if snapshot["version"] != job["version"]:
        store.finish_review(job, error="SnapshotVersionChanged", claim=work["marker"])
        return {"skip": True}
    work["snapshot"] = snapshot
    return work


def work_once(store, client, model, max_iterations=6):
    if store.v2_intake or (
        store.postgres is None and not store.path.resolve().is_relative_to(Path(gettempdir()).resolve())
    ):
        raise ValueError("Expected an isolated V1 fixture")
    work = claim_fixture(store)
    if work is None:
        return False
    if work.get("skip"):
        return True
    try:
        result = review_request(client, model, work["snapshot"], max_iterations=max_iterations)
    except Exception as exc:
        # Persist an actionable category, never provider error bodies or credentials.
        store.finish_review(work["job"], error=type(exc).__name__, claim=work["marker"])
    else:
        store.finish_review(work["job"], result, claim=work["marker"])
    return True
