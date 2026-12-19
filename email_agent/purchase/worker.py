"""V2-01 offline runner. One owner across directories, one stable job identity."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import time
import uuid

from email_agent.durable.bridge import Interrupted, model_owner, invoke, digest
from email_agent.procurement_storage import open_store
from email_agent.purchase.facts import passive_reply
from email_agent.purchase.review import contract, accept
from email_agent.purchase.waits import reconcile


def claim(store):
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        job = db.execute("""SELECT * FROM review_jobs WHERE state IN ('pending','running')
                          ORDER BY id LIMIT 1""").fetchone()
        if not job:
            return None
        app = db.execute(
            "SELECT * FROM applications WHERE id=?", (job["application_id"],)
        ).fetchone()
        if job["state"] == "running":
            marker = json.loads(job["result"] or "{}")
            if marker.get("executor") != "pi":
                raise RuntimeError("Unresolved legacy review. Reconcile before cutover.")
        else:
            marker = dict(executor="pi", execution=uuid.uuid4().hex, input_version=job["version"])
        stale = bool(app["decision"] or job["version"] != app["version"])
        if stale and "contract" not in marker:
            db.execute("UPDATE review_jobs SET state='superseded' WHERE id=?", (job["id"],))
            return {"skip": True}
        marker["owner"] = uuid.uuid4().hex
        db.execute(
            "UPDATE review_jobs SET state='running',result=? WHERE id=?",
            (json.dumps(marker), job["id"]),
        )
        return dict(stale=stale, job=job, binding=marker, department=app["department"])


def run_once(store, directory, *, budget=6, scenario="normal", cut=""):
    if type(budget) is not int or not 1 <= budget <= 100:
        raise ValueError("Invalid budget")
    with model_owner(store.postgres) as owner:
        work = claim(store)
        if not work:
            return False
        if work.get("skip"):
            return True
        job, marker = work["job"], work["binding"]
        execution = marker["execution"]
        subject = job["application_id"]
        root = Path(directory).resolve()
        root.mkdir(exist_ok=True, parents=True)
        path = root / (execution + ".sqlite")
        if cut == "after_claim":
            raise Interrupted(cut)
        error = result = None
        try:
            # Only an expired execution can read history against the old policy.
            # Current results must still match today's authorized snapshot.
            if work["stale"]:
                spec = marker["contract"]
            else:
                snapshot = store.review_snapshot(
                    subject, work["department"], omit_reply=passive_reply
                )
                if snapshot["version"] != job["version"] or snapshot["decision"]:
                    raise ValueError("SnapshotChanged")
                frozen = marker.get("contract")
                if frozen:
                    # Ignore new cases, but never restore a case no longer authorized.
                    cases = frozen["reads"]["search_cases"]
                    if any(case not in snapshot["cases"] for case in cases):
                        raise ValueError("CaseUnavailable")
                    snapshot["cases"] = cases
                spec = contract(snapshot, scenario)
            fingerprint = digest([spec, budget, str(path), execution])
            if "digest" in marker:
                if marker["digest"] != fingerprint:
                    raise ValueError("ContractChanged")
                if not path.is_file():
                    raise ValueError("HistoryMissing")
            else:
                if path.exists() and path.stat().st_size:
                    raise ValueError("UnboundHistory")
                path.touch()
                previous = json.dumps(marker)
                marker.update(digest=fingerprint, contract=spec)
                with closing(store.connect()) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    bound = db.execute(
                        "UPDATE review_jobs SET result=? WHERE id=? AND state='running' AND result=? RETURNING id",
                        (json.dumps(marker), job["id"], previous),
                    ).fetchone()
                    if not bound:
                        raise Interrupted("ClaimLost")
            if cut == "before_submit":
                raise Interrupted(cut)
            receipt = invoke(
                "execute.mts",
                dict(
                    path=str(path),
                    execution=execution,
                    digest=fingerprint,
                    contract=spec,
                    budget=budget,
                    cut=cut,
                    historyOnly=work["stale"],
                ),
            )
            result = accept(spec, receipt, execution, budget)
        except ValueError as exc:
            error = str(exc) if str(exc).isascii() and str(exc).isalpha() else "InvalidResponse"
        if cut == "before_write":
            raise Interrupted(cut)
        owner.execute("SELECT 1")
        owner.commit()
        store.finish_review(job, result, error, claim=json.dumps(marker))
        if cut == "after_write":
            raise Interrupted(cut)
        return True


def main():
    parser = argparse.ArgumentParser(description="采购 V2 隔离脚本模型审查")
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--budget", type=int, default=6)
    parser.add_argument("--offline", action="store_true", required=True)
    args = parser.parse_args()
    from email_agent.config import AppConfig

    root = AppConfig.from_env(args.env_file).data_dir / "procurement"
    store = open_store(root / "applications.sqlite")
    if not store.postgres:
        parser.error("V2 requires PostgreSQL")
    while True:
        processed = run_once(store, root / "durable", budget=args.budget)
        advanced = reconcile(store, root / "durable")
        if args.once:
            return
        if not processed and not advanced:
            time.sleep(1)


if __name__ == "__main__":
    main()
