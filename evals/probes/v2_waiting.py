"""Offline rule-only A/B waiting and restart probe for both procurement versions."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile


def phase(version, folder, stage):
    sys.path.insert(0, str(Path.cwd()))
    from email_agent.procurement import ProcurementStore
    from email_agent.procurement_web import create_app
    from evals.integration.test_procurement_consumer import BODY, STAFF, mail
    from werkzeug.security import generate_password_hash

    store = ProcurementStore(
        folder / "test.sqlite", **({"v2_intake": True} if version == "v2" else {})
    )
    sent = []
    on_delivery = None

    def deliver(row, body):
        sent.append((row["id"], row["sender"], row.get("mail_kind", "结果")))

        if on_delivery:
            on_delivery()

    managers = {"boss": dict(department="design", password_hash=generate_password_hash("demo"))}
    browser = stage.startswith("browser-")
    stage = stage.removeprefix("browser-")
    if browser:
        sys.path.insert(1, str(Path(__file__).parent))
        from v2_browser import run_browser

        managers["design"] = managers["boss"]
        managers["sales"] = dict(managers["boss"], department="sales")
    app = create_app(store, managers, deliver)
    client = app.test_client()
    client.get("/login")
    with client.session_transaction() as session:
        login = dict(user="boss", password="demo", csrf=session["csrf"])
    assert client.post("/login", data=login).status_code == 302

    def post(ident, **form):
        with client.session_transaction() as session:
            form["csrf"] = session["csrf"]
        return client.post(f"/requests/{ident}", data=form).status_code

    partial = stage.startswith("partial-")
    stage = stage.removeprefix("partial-")
    state = folder / "ids.json"
    if stage == "start":
        body = BODY.split("\n费用口径")[0]
        first = mail("<a@test>", body.replace("订阅期限：12个月\n", "") if partial else body)
        a = store.intake(first, STAFF)
        assert client.get(f"/requests/{a}").status_code == 200
        [draft] = store.followups(a, "design", 0)
        assert not sent and not draft["attempts"]
        if browser:
            run_browser(create_app(store, managers, deliver), a, draft["body"], mode="start")
        else:
            assert post(a, followup=draft["id"]) == 302
        [waiting] = store.followups(a, "design", 0)
        assert waiting["state"] == "sent" and waiting["message_id"]
        b = store.intake(mail("<b@test>"), STAFF)
        assert b and b != a
        form = dict(version=store.detail(b, "design")["version"], decision="approved")
        assert post(b, **form) == 302
        assert post(b, **form) == 409
        assert sent == [(a, first.metadata["from"], "补件"), (b, first.metadata["from"], "结果")]
        assert not store.detail(a, "design")["decision"]
        state.write_text(json.dumps([a, b, waiting["message_id"], waiting["body"]]))
        return

    a, b, mid, question = json.loads(state.read_text())
    [waiting] = store.followups(a, "design", 0)
    assert waiting["closed_at"] is None and waiting["body"] == question
    done = store.detail(b, "design")
    assert done["decision"] == "approved" and len(done["notification_attempts"]) == 1
    answer = mail("<answer@test>", "每席位每月120元", "回复", reply=mid)
    if stage in ("reply-first", "send-first"):
        due = waiting["due_at"]
        store.materialize_due_followups(due)
        _, reminder = store.followups(a, "design", due)
        assert reminder["kind"] == "reminder" and reminder["state"] == "draft"
        rid = reminder["id"]

        def receive():
            assert store.intake(answer, STAFF) == a

        if stage == "send-first":
            on_delivery = receive
            assert post(a, followup=rid) == 302
            assert sent == [(a, answer.metadata["from"], "补件")]
        else:
            receive()
            assert not sent
        assert post(a, followup=rid) == 409
        later = due + 10**7
        store.materialize_due_followups(later)
        original, final = store.followups(a, "design", later)
        assert original["closed_at"] and final["id"] == rid
        if stage == "send-first":
            assert final["state"] == "sent" and final["closed_at"]
            assert len(final["attempts"]) == len(sent) == 1
        else:
            assert final["state"] == "cancelled" and not final["attempts"] and not sent
        current = store.detail(a, "design")
        assert current["review"]["estimated_total_cny"] == "7200.00"
        assert not current["decision"] and store.detail(b, "design") == done
        print(version, stage, final["state"], len(sent), "mock reminders, stale POST 409")
        return
    assert store.intake(answer, STAFF) == a
    row = store.detail(a, "design")
    if partial:
        review = row["review"]
        assert review["status"] == "needs_clarification"
        assert review["estimated_total_cny"] is None
        assert review["materials"]["price_basis"] == "per_seat"
        [missing] = review["questions"]
        assert missing["field"] == "months"
        assert store.intake(answer, STAFF) == a and store.detail(a, "design") == row
        page = client.get(f"/requests/{a}")
        assert page.status_code == 200 and missing["question"] in page.text
        old, draft = store.followups(a, "design", 0)
        assert old["closed_at"] and old["body"] == question
        assert draft["state"] == "draft" and not draft["attempts"]
        assert draft["version"] == row["version"] and missing["question"] in draft["body"]
        assert post(a, version=row["version"], decision="approved") == 409
        assert not store.detail(a, "design")["decision"] and not sent
        assert store.detail(b, "design") == done
        if browser:
            run_browser(create_app(store, managers, deliver), a, missing["question"], mode="partial")
            assert not sent and store.detail(a, "design") == row
        print(version, "only months missing, replay unchanged, approval 409, no new delivery")
        return
    assert row["review"]["estimated_total_cny"] == "7200.00" and not row["decision"]
    [closed] = store.followups(a, "design", 0)
    assert closed["closed_at"] is not None and closed["body"] == question
    page = client.get(f"/requests/{a}")
    assert page.status_code == 200 and question in page.text
    assert answer.metadata["email_thread"] in page.text and "7200.00" in page.text
    assert store.detail(b, "design") == done and not sent
    if browser:
        run_browser(create_app(store, managers, deliver), a, "预计总额 7200.00", mode="resume")
        assert not sent and store.detail(a, "design") == row
    print(version, "A resumed 7200.00, B unchanged, 2 mock deliveries")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    if len(sys.argv) == 4:
        phase(sys.argv[1], Path(sys.argv[2]), sys.argv[3])
    else:
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory(dir=root / ".venv") as tmp:
            base = Path(tmp)
            archive = base / "v1.zip"
            subprocess.run(
                ["git", "archive", "-o", archive, "da1a8a9", "email_agent", "minihermes", "evals"],
                cwd=root,
                check=True,
            )
            with zipfile.ZipFile(archive) as files:
                files.extractall(base)
            scenarios = ("resume", "partial-resume")
            if len(sys.argv) == 1:
                scenarios += ("reply-first", "send-first")
            elif sys.argv[1:] != ["--browser"]:
                raise SystemExit("Expected --browser or no arguments")
            for version, cwd in [("v1", base), ("v2", root)]:
                for scenario in scenarios:
                    folder = base / (version + "-" + scenario)
                    folder.mkdir()
                    start = "partial-start" if scenario == "partial-resume" else "start"
                    for stage in (start, scenario):
                        if "--browser" in sys.argv:
                            stage = "browser-" + stage
                        subprocess.run(
                            [sys.executable, "-I", __file__, version, folder, stage],
                            cwd=cwd,
                            check=True,
                            timeout=85,
                        )
