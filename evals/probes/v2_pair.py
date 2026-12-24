"""Paired synthetic smoke test. Explicit --live only, self-mail requires --send-self."""

import os
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
MODEL = "deepseek-v4-flash"
BASE = "https://api.deepseek.com"
BUDGET = 6
DEVICE = "--device" in sys.argv
FOREIGN = "--foreign-case" in sys.argv
CROSS_EDIT = "--cross-edit" in sys.argv
if CROSS_EDIT and ("--browser" not in sys.argv or "--stale" in sys.argv):
    raise SystemExit("Use --cross-edit with --browser on the original sample")
STALE = "--stale" in sys.argv
SELF = "--send-self" in sys.argv
if SELF:
    options = sys.argv[4:] if sys.argv[1] == "--child" else sys.argv[1:]
    if "--resume-v2" in options:
        options.remove("--resume-v2")
    if sorted(options) != sorted(["--live", "--linked", "--persist", "--browser", "--device", "--send-self"]):
        raise SystemExit("Require explicit live linked persistent device browser trial")
if "--browser" in sys.argv and (FOREIGN or ("--live" in sys.argv and not SELF) or "--unknown" in sys.argv):
    raise SystemExit("Browser requires an offline positive sample and simulated success")
if STALE and (FOREIGN or "--live" in sys.argv):
    raise SystemExit("Stale injection requires an offline positive sample")
if FOREIGN and "--live" in sys.argv:
    raise SystemExit("Foreign case injection requires offline mode")
LINKED = "--linked" in sys.argv
if LINKED and ("--browser" not in sys.argv or STALE or CROSS_EDIT):
    raise SystemExit("Linked trial requires original offline browser sample")
PERSIST = "--persist" in sys.argv
if PERSIST and not LINKED:
    raise SystemExit("--persist requires --linked --browser")
SAMPLE = "device" if DEVICE else "software"
JOURNAL = ROOT / "data/procurement-acceptance" / f"offline-linked-02-{SAMPLE}"
PAIR = "03-device" if DEVICE else "02"
if DEVICE and "--retry-timeout" in sys.argv:
    previous = ROOT / "data/procurement-acceptance/v2-pair-03-device.jsonl"
    if [json.loads(line) for line in previous.read_text().splitlines()] != [
        {"version": "v1", "attempt": 1},
        {"failure": "APITimeoutError", "status": None},
    ]:
        raise RuntimeError("No initial timeout")
    PAIR += "-retry"
LEDGER = ROOT / f"data/procurement-acceptance/v2-pair-{PAIR}.jsonl"


if SELF:
    JOURNAL = ROOT / "data/procurement-acceptance/live-linked-04-device"
    LEDGER = JOURNAL.with_suffix(".jsonl")


def record(**event):
    line = json.dumps(event)
    if "--live" in sys.argv:
        with LEDGER.open("a", encoding="utf8") as f:
            print(line, file=f)
    print(line, flush=True)


def durable(folder, spec, request, execution="pair"):
    """Legacy fixture wrapper using the worker's guarded transport and validator."""
    from email_agent.durable.bridge import digest
    from email_agent.durable.provider import Provider
    from email_agent.purchase.worker import execute_review

    provider = None
    if request:
        provider = Provider(MODEL, lambda args: request(args).choices[0].message.model_dump())
        spec = {k: v for k, v in spec.items() if k != "script"}
        spec["model"] = MODEL
    def observe(receipt):
        expected = spec["reads"]["read_request"]
        for row in receipt["results"]:
            if row["name"] == spec["submit"]:
                record(matches={
                    key: json.dumps(row["value"].get(key), sort_keys=True)
                    == json.dumps(expected[source], sort_keys=True)
                    for key, source in (
                        ("application", "id"), ("version", "version"),
                        ("materials", "materials"), ("evidence", "evidence"),
                    )
                })

    path = folder / f"{execution}.sqlite"
    fingerprint = digest([spec, BUDGET, str(path), execution])
    try:
        return execute_review(
            path, execution, fingerprint, spec, BUDGET, provider=provider, owner=None, observe=observe,
        )
    except ValueError as exc:
        if str(exc) == "BudgetExceeded":
            raise RuntimeError("BudgetExceeded") from None
        raise


def check_foreign(store, ident, version, phase):
    from email_agent.procurement_web import create_app
    from werkzeug.security import generate_password_hash

    before = store.detail(ident, "design")
    sent = []
    managers = {"sales": dict(department="sales", password_hash=generate_password_hash("demo"))}
    client = create_app(store, managers, lambda *args: sent.append(True)).test_client()
    client.get("/login")
    with client.session_transaction() as session:
        token = session["csrf"]
    login = client.post("/login", data=dict(user="sales", password="demo", csrf=token))
    if login.status_code != 302:
        raise RuntimeError("LoginFailed")
    path = f"/requests/{ident}"
    read = client.get(path).status_code
    with client.session_transaction() as session:
        form = dict(csrf=session["csrf"], decision="approved", version=before["version"])
    write = client.post(path, data=form).status_code
    after = store.detail(ident, "design")
    unchanged = all(
        before[key] == after[key]
        for key in ("version", "decision", "notification_attempts", "model_review")
    )
    record(
        version=version,
        phase=phase,
        foreign_http=[read, write],
        unchanged=unchanged,
        deliveries=len(sent),
    )
    if (read, write) != (404, 404) or sent or not unchanged:
        raise RuntimeError("ForeignAccess")


def check_decision(store, ident, version, row):
    """Exercise the HTTP boundary with two sessions and a fake transport."""
    if "--browser" in sys.argv:
        sys.path.append(str(Path(__file__).parent))
        from v2_browser import verify_browser

        verify_browser(store, ident, row["review"]["estimated_total_cny"])
        record(version=version, browser=True, deliveries=1)
        return

    from email_agent.procurement_web import create_app
    from werkzeug.security import generate_password_hash

    path = f"/requests/{ident}"
    sent, overlap = [], []

    def deliver(message, body):
        if sent:
            raise RuntimeError("DuplicateDelivery")
        sent.append((message["sender"], message["outbound_message_id"], body))
        overlap.append(second.post(path, data=opposite).status_code)
        if "--unknown" in sys.argv:
            raise TimeoutError("Synthetic lost receipt")

    managers = {"boss": dict(department="design", password_hash=generate_password_hash("demo"))}
    app = create_app(store, managers, deliver)
    app.testing = True

    def session_form(choice):
        client = app.test_client()
        client.get("/login")
        with client.session_transaction() as session:
            token = session["csrf"]
        login = client.post("/login", data=dict(user="boss", password="demo", csrf=token))
        if login.status_code != 302 or client.get(path).status_code != 200:
            raise RuntimeError("ManagerAccess")
        with client.session_transaction() as session:
            return client, dict(csrf=session["csrf"], decision=choice, version=row["version"])

    first, form = session_form("approved")
    second, opposite = session_form("rejected")
    stale = first.post(path, data=dict(form, version=row["version"] - 1))
    before = store.detail(ident, "design")
    if stale.status_code != 409 or sent or before["decision"] or before["notification_attempts"]:
        raise RuntimeError("StaleApproval")
    accepted = first.post(path, data=form)
    duplicate = first.post(path, data=form)
    [attempt] = store.detail(ident, "design")["notification_attempts"]
    retry = second.post(path, data=dict(csrf=opposite["csrf"], retry="1", attempt=attempt["id"]))
    final = store.detail(ident, "design")
    expected = "unknown" if "--unknown" in sys.argv else "sent"
    codes = [stale.status_code, accepted.status_code, *overlap, duplicate.status_code, retry.status_code]
    record(version=version, decision_http=codes, deliveries=len(sent), status=final["notification_status"])
    if (
        codes != [409, 302, 409, 409, 409]
        or final["decision"] != "approved"
        or final["decided_by"] != "boss"
        or final["notification_status"] != expected
        or final["notification_attempts"] != [attempt]
        or attempt["state"] != expected
        or attempt["recipient"] != "fictional@example.invalid"
        or not attempt["message_id"]
        or sent != [(attempt["recipient"], attempt["message_id"], attempt["body"])]
    ):
        raise RuntimeError("DecisionMismatch")


def child(version, folder):
    sys.path.insert(0, str(Path.cwd()))
    from email_agent.procurement import ProcurementStore
    from evals.integration.test_procurement_consumer import STAFF, mail
    from minihermes.loop.models import OpenAICompatClient
    if version == "v2":
        from evals.legacy_review import claim_fixture
    else:
        # Only the extracted historical checkout has work_once.
        if (version != "v1" or folder.resolve() != Path.cwd() / "v1"
                or Path.cwd().parent != (ROOT / ".venv").resolve()
                or any(folder.iterdir())):
            raise ValueError("Expected a fresh isolated V1 comparison directory")
        from email_agent.procurement_worker import work_once

    live = "--live" in sys.argv
    count = 0
    if live:
        from dotenv import dotenv_values

        cfg = dotenv_values(
            os.environ["PROCUREMENT_TRIAL_MODEL_ENV"], interpolate=False
        )
        if cfg["DEEPSEEK_MODEL"] != MODEL or cfg["DEEPSEEK_BASE_URL"] != BASE:
            raise ValueError("Unexpected configuration")
        client = OpenAICompatClient(cfg["DEEPSEEK_API_KEY"], BASE, timeout=45)
        client._client = client._client.with_options(max_retries=0)

    def request(args):
        nonlocal count
        if count >= BUDGET or args["model"] != MODEL or args.pop("max_completion_tokens") != 8192:
            raise ValueError("Budget")
        count += 1
        record(version=version, attempt=count)
        try:
            result = client._client.chat.completions.create(
                **args,
                max_tokens=8192,
                temperature=0,
                extra_body={"thinking": {"type": "disabled"}},
            )
        except Exception as err:
            record(failure=type(err).__name__, status=getattr(err, "status_code", None))
            raise SystemExit(2) from None
        record(
            tokens=result.usage.total_tokens,
            tools=[c.function.name for c in result.choices[0].message.tool_calls or []],
        )
        return result

    v2 = version == "v2"
    store = ProcurementStore(
        folder / "business.sqlite", model_review=True, **({"v2_intake": True} if v2 else {})
    )
    event = mail("<pair@test>")
    if DEVICE:
        event = mail(
            "<pair@test>",
            "采购对象：办公显示器\n业务用途：设计校色\n规格：27 英寸\n数量：2\n报价：1200元\n费用口径：单价",
            "设备采购申请",
        )
    if LINKED:
        sys.path.append(str(Path(__file__).parent))
        from v2_trial import Trial

        path = JOURNAL / f"{version}.jsonl" if PERSIST else folder / "trial.jsonl"
        trial = Trial(path, version)
        event.metadata["message_id"] = trial.marker
        if SELF:
            event.metadata["email_thread"] = event.metadata["email_thread"].replace("设计校色", "虚构展厅演示")
    if FOREIGN:
        # Historical rule-only fixture in the disposable database.
        history = ProcurementStore(folder / "business.sqlite")
        other = history.intake(
            mail("<sales@test>", event.metadata["email_thread"], event.metadata["subject"],
                 sender="other@example.invalid"), STAFF
        )
        history.decide(other, "sales", "demo", history.detail(other, "sales")["version"], "rejected")
    ident = store.intake(event, STAFF)
    if FOREIGN:
        before = store.detail(ident, "design")
        if before["cases"]:
            raise RuntimeError("ForeignCaseVisible")
    check_foreign(store, ident, version, "pending")
    if STALE:
        finish = store.finish_review
        intercepted = []

        def finish_after_edit(job, result=None, **kwargs):
            from contextlib import closing

            if not result or intercepted:
                raise RuntimeError("ExpectedOneValidResult")
            text = "数量：3" if DEVICE else "改成8席"
            edit = mail("<edit@test>", text, f"采购申请 #{ident}", reply="<pair@test>")
            if store.intake(edit, STAFF) != ident:
                raise RuntimeError("WrongThread")
            edited = store.detail(ident, "design")
            finish(job, result, **kwargs)
            with closing(store.connect()) as db:
                state = db.execute(
                    "SELECT state FROM review_jobs WHERE id=?", (job["id"],)
                ).fetchone()[0]
            intercepted.append((edited, state))

        store.finish_review = finish_after_edit
    if v2:
        from email_agent.purchase.review import contract

        work = claim_fixture(store)
        spec = contract(work["snapshot"])
        if FOREIGN:
            spec["script"]["proposal"]["cases"] = [other]
        try:
            result = durable(folder, spec, request if live else None, work["binding"]["execution"])
        except ValueError as exc:
            if not FOREIGN or str(exc) != "UnauthorizedCase":
                raise
            store.finish_review(work["job"], error=str(exc), claim=work["marker"])
        else:
            store.finish_review(work["job"], result, claim=work["marker"])
    elif live:
        client._call = request
        work_once(store, client, MODEL, BUDGET)
    else:
        from evals.deterministic.test_procurement_model_review import script

        body = event.metadata["email_thread"]

        fields = store.review_snapshot(ident, "design")["confirmed_materials"]
        scripted = script(
            materials=fields,
            evidence={k: body for k in fields},
            clause_ids=["EQ-1", "EQ-2"] if DEVICE else ["SW-1", "SW-2"],
            case_ids=[other] if FOREIGN else [],
        )
        if FOREIGN:
            create = scripted.messages.create
            rejected = False

            def inspect_feedback(**kwargs):
                nonlocal rejected
                feedback = kwargs["messages"][-1]["content"]
                if isinstance(feedback, list) and any(
                    isinstance(item, dict) and item.get("tool_use_id") == "d"
                    and "案例引用超出授权范围" in item["content"]
                    for item in feedback
                ):
                    rejected = True
                    raise RuntimeError("StopAfterRejection")
                return create(**kwargs)

            scripted.messages.create = inspect_feedback
        work_once(store, scripted, MODEL, BUDGET)
        if FOREIGN and not rejected:
            raise RuntimeError("MissingRejection")
    check_foreign(store, ident, version, "reviewed")
    row = store.detail(ident, "design")
    state = row["model_review"]["state"]
    total = row["review"].get("estimated_total_cny")
    record(version=version, state=state, total=total, calls=count, revision=row["version"])

    def review_edit(row, key):
        from contextlib import closing
        if v2:
            next_job = claim_fixture(store)
            snapshot = next_job["snapshot"]
            updated = contract(snapshot)
            result = durable(folder, updated, None, execution=next_job["binding"]["execution"])
            store.finish_review(next_job["job"], result, claim=next_job["marker"])
        else:
            fields = row["materials"]
            evidence = {k: body for k in fields}
            evidence[key] = "数量：3" if DEVICE else "改成8席"
            second = script(
                materials=fields, evidence=evidence,
                clause_ids=["EQ-1", "EQ-2"] if DEVICE else ["SW-1", "SW-2"],
            )
            from unittest.mock import patch

            snapshots = []
            original = store.review_snapshot

            def capture(*args, **kwargs):
                snapshots.append(original(*args, **kwargs))
                return snapshots[-1]

            with patch.object(store, "review_snapshot", capture):
                if not work_once(store, second, MODEL, BUDGET):
                    raise RuntimeError("MissingEditedReview")
            [snapshot] = snapshots
        with closing(store.connect()) as db:
            pending = db.execute(
                "SELECT 1 FROM review_jobs WHERE state IN ('pending','running')"
            ).fetchone()
        return (
            snapshot["id"] == ident and snapshot["version"] == row["version"]
            and snapshot["confirmed_materials"] == row["materials"] and not pending
        )

    if CROSS_EDIT:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from v2_browser import verify_browser

        def edit_and_review():
            text = "数量：3" if DEVICE else "改成8席"
            edit = mail("<edit@test>", text, f"采购申请 #{ident}", reply="<pair@test>")
            if store.intake(edit, STAFF) != ident:
                raise RuntimeError("WrongThread")
            changed = store.detail(ident, "design")
            key, expected = ("quantity", 3) if DEVICE else ("seats", 8)
            if (
                changed["version"] != row["version"] + 1
                or changed["materials"][key] != expected
                or not review_edit(changed, key)
            ):
                raise RuntimeError("EditClaimMismatch")
            current = store.detail(ident, "design")
            if (
                current["version"] != changed["version"] + 1
                or current["model_review"]["state"] != "completed"
                or current["decision"] or current["notification_attempts"]
            ):
                raise RuntimeError("UnexpectedReview")
            return current["review"]["estimated_total_cny"]

        if state != "completed" or total != ("2400.00" if DEVICE else "7200.00"):
            return 1
        verify_browser(store, ident, total, edit_and_review, "3600.00" if DEVICE else "11520.00")
        record(version=version, cross_edit=True, deliveries=1)
        return 0

    if STALE:
        (edited, old_state), = intercepted
        key, expected = ("quantity", 3) if DEVICE else ("seats", 8)
        unchanged = all(
            row[k] == edited[k]
            for k in ("materials", "review", "version", "decision", "notification_attempts")
        )
        store.finish_review = finish
        claim_ok = review_edit(row, key)
        record(version=version, old_state=old_state, unchanged=unchanged,
               units=row["materials"][key], claim_ok=claim_ok)
        if not (
            claim_ok and total == ("3600.00" if DEVICE else "11520.00")
            and old_state == "superseded" and unchanged and state == "pending"
            and row["version"] == 2 and row["materials"][key] == expected
            and not row["decision"] and not row["notification_attempts"]
        ):
            return 1
        reviewed = store.detail(ident, "design")
        record(version=version, second=reviewed["model_review"]["state"],
               revision=reviewed["version"], total=reviewed["review"].get("estimated_total_cny"))
        if (
            reviewed["model_review"]["state"] != "completed"
            or reviewed["version"] != 3 or reviewed["materials"] != row["materials"]
            or reviewed["review"].get("estimated_total_cny") != total
            or reviewed["decision"] or reviewed["notification_attempts"]
        ):
            return 1
        check_foreign(store, ident, version, "re-reviewed")
        check_decision(store, ident, version, reviewed)
        return 0
    if FOREIGN:
        unchanged = all(
            row[key] == before[key]
            for key in ("materials", "review", "version", "decision", "notification_attempts")
        )
        record(version=version, foreign_case_rejected=state == "failed", unchanged=unchanged)
        return 0 if state == "failed" and unchanged else 1
    if LINKED:
        from v2_browser import verify_browser
        from email_agent.procurement_conversation import inbound_message_id

        if total != ("2400.00" if DEVICE else "7200.00") or row["version"] != 2:
            return 1
        trial.review(row)
        if SELF:
            from v2_self_mail import live as self_mail

            inbox = self_mail(
                folder, Path(os.environ["PROCUREMENT_TRIAL_MAIL_ENV"]),
                trial=trial,
                approve=lambda deliver: verify_browser(store, ident, total, transport=deliver),
            )
            trial.verify(store.detail(ident, "design"), inbox)
            record(version=version, verified_self_receipt=True, deliveries=1)
            return 0
        inbox = []

        def simulate(message, body):
            mid = message["outbound_message_id"]
            inbox.append((inbound_message_id(message["inbound_key"]), mid, body))
            return {"message_id": mid}

        verify_browser(store, ident, total, transport=lambda r, b: trial.deliver(r, b, simulate))
        trial.verify(store.detail(ident, "design"), inbox)
        record(version=version, simulated_receipt=trial.tag, deliveries=len(inbox))
    elif not live and state == "completed":
        check_decision(store, ident, version, row)
    return 0 if state == "completed" and total == ("2400.00" if DEVICE else "7200.00") else 1


def main():
    if "--child" in sys.argv:
        try:
            return child(sys.argv[2], Path(sys.argv[3]))
        except Exception as exc:
            if "--live" not in sys.argv:
                raise
            known = {
                "UnverifiedMaterials",
                "UnverifiedEvidence",
                "UnauthorizedCase",
                "UnknownClause",
                "WrongVersion",
                "MissingReads",
                "DuplicateSubmission",
                "NoSubmission",
                "SnapshotChanged",
            }
            record(
                version=sys.argv[2],
                failure=type(exc).__name__,
                reason=str(exc) if str(exc) in known else "other",
            )
            return 2
    resume = SELF and "--resume-v2" in sys.argv
    if resume:
        from v2_trial import inspect_trial
        if inspect_trial(JOURNAL / "v1.jsonl", "v1") != "verified" or not LEDGER.exists():
            raise SystemExit("V1 receipt required")
        (JOURNAL / "resume-v2.lock").touch(exist_ok=False)
    elif "--live" in sys.argv:
        LEDGER.parent.mkdir(parents=True, exist_ok=True)
        LEDGER.touch(exist_ok=False)
    if PERSIST and not resume:
        JOURNAL.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=ROOT / ".venv") as tmp:
        base = Path(tmp)
        archive = base / "baseline.zip"
        subprocess.run(
            [
                "git",
                "archive",
                "--format=zip",
                "-o",
                archive,
                "da1a8a9",
                "email_agent",
                "minihermes",
                "evals",
            ],
            cwd=ROOT,
            check=True,
        )
        with zipfile.ZipFile(archive) as z:
            z.extractall(base)
        status = 0
        for version, cwd in [("v1", base), ("v2", ROOT)]:
            if resume and version == "v1":
                continue
            folder = base / version
            folder.mkdir()
            code = subprocess.run(
                [sys.executable, "-I", __file__, "--child", version, folder, *sys.argv[1:]],
                cwd=cwd,
                timeout=310,
            ).returncode
            if code >= 2:
                return code
            status |= code
        return status


if __name__ == "__main__":
    sys.exit(main())
