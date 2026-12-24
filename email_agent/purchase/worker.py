"""V2 procurement runner. One owner across directories, one stable job identity."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import time
import uuid

from email_agent.durable.bridge import Interrupted, ModelBusy, model_owner, invoke, digest
from email_agent.procurement import review_marker
from email_agent.procurement_storage import open_store
from email_agent.purchase.facts import passive_reply
from email_agent.purchase.review import SUBMIT, contract, accept
from email_agent.purchase.waits import reconcile


def _running_marker(job):
    try:
        return review_marker(job["result"], job["version"])
    except ValueError:
        raise RuntimeError(
            f"Unresolved legacy review {job['id']}. Reconcile before cutover."
        ) from None


def claim(store, model=None):
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        job = db.execute("""SELECT * FROM review_jobs WHERE state IN ('pending','running')
                          ORDER BY id LIMIT 1""").fetchone()
        if not job:
            return None
        # A retried pending job can precede an unfinished legacy review.
        for other in db.execute(
            "SELECT id, version, result FROM review_jobs WHERE state='running' AND id>?", (job["id"],)
        ).fetchall():
            _running_marker(other)
        app = db.execute(
            "SELECT * FROM applications WHERE id=?", (job["application_id"],)
        ).fetchone()
        if job["state"] == "running":
            marker = _running_marker(job)
        else:
            marker = dict(executor="pi", execution=uuid.uuid4().hex, input_version=job["version"])
        stale = bool(app["decision"] or job["version"] != app["version"])
        if stale and "contract" not in marker:
            db.execute("UPDATE review_jobs SET state='superseded' WHERE id=?", (job["id"],))
            return {"skip": True}
        if job["state"] == "running" and marker.get("model") != model:
            raise RuntimeError("Resume with the original review provider")
        if model is not None:
            marker["model"] = model
        marker["owner"] = uuid.uuid4().hex
        db.execute(
            "UPDATE review_jobs SET state='running',result=? WHERE id=?",
            (json.dumps(marker), job["id"]),
        )
        return dict(stale=stale, job=job, binding=marker, department=app["department"])


def execute_review(
    path, execution, fingerprint, spec, budget, *, provider, owner, cut="", history_only=False,
    observe=None,
):
    """Shared transport and business validation, including isolated replay fixtures."""
    if provider is None:
        if "script" not in spec or "model" in spec:
            raise ValueError("MissingProvider")
    elif "script" in spec or spec.get("model") != provider.model:
        raise ValueError("ProviderMismatch")
    receipt = invoke(
        "execute.mts",
        dict(
            path=str(path), execution=execution, digest=fingerprint, contract=spec,
            budget=budget, cut=cut, historyOnly=history_only,
        ),
        owner=owner,
        **({"provider": provider} if provider is not None else {}),
    )
    if observe is not None:
        observe(receipt)
    return accept(spec, receipt, execution, budget)


def run_once(store, directory, *, budget=6, scenario="normal", cut="", provider=None):
    if type(budget) is not int or not 1 <= budget <= 100:
        raise ValueError("Invalid budget")
    if provider is None and store.postgres and store.postgres.database != "procurement_test":
        raise ValueError("Offline worker requires procurement_test")
    if provider is not None and (scenario != "normal" or not provider.model):
        raise ValueError("Invalid model configuration")
    with model_owner(store.postgres) as owner:
        work = claim(store, provider.model if provider else None)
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
                if provider is not None:
                    spec.pop("script")
                    spec["model"] = provider.model
                # Rebuild the known pre-upgrade contract from authorized data.
                # The original digest must still match every field and binding.
                if frozen and "digest" in marker:
                    legacy = "提交建议和逐字段证据，不能审批或发信"
                    submit = next(tool for tool in spec["tools"] if tool["name"] == SUBMIT)
                    if any(
                        tool["name"] == SUBMIT and tool["description"] == legacy
                        for tool in frozen["tools"]
                    ):
                        submit["description"] = legacy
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
            result = execute_review(
                path, execution, fingerprint, spec, budget, provider=provider, owner=owner,
                cut=cut, history_only=work["stale"],
            )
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
    parser = argparse.ArgumentParser(description="采购 V2 材料审查")
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--budget", type=int, default=6)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline", action="store_true", help="仅限 procurement_test")
    mode.add_argument("--live", action="store_true", help="通过 Python 调用 DeepSeek")
    args = parser.parse_args()
    from email_agent.config import AppConfig
    from email_agent.durable.provider import live_provider

    root = AppConfig.from_env(args.env_file).data_dir / "procurement"

    provider = live_provider() if args.live else None
    store = open_store(root / "applications.sqlite", offline=args.offline, require_postgres=True)
    while True:
        try:
            processed = run_once(store, root / "durable", budget=args.budget, provider=provider)
        except ModelBusy:
            if args.once:
                raise
            # Intake may hold the model lock. Wait handoffs are independent.
            processed = False
        advanced = reconcile(store, root / "durable")
        if args.once:
            return
        if not processed and not advanced:
            time.sleep(1)


if __name__ == "__main__":
    main()
