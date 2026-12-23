"""Isolated browser check for the two procurement implementations."""

from pathlib import Path
import subprocess
from threading import Thread

from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server


def verify_browser(store, ident, total, edit=None, expected="", transport=None):
    from email_agent.procurement_web import create_app

    sent = []
    managers = {
        dept: dict(department=dept, password_hash=generate_password_hash("demo"))
        for dept in ("design", "sales")
    }
    def deliver(row, body):
        sent.append(row["id"])
        if transport:
            return transport(row, body)

    app = create_app(store, managers, deliver)

    if edit:
        @app.post("/fixture/edit")
        def revise():
            nonlocal edit
            from flask import request

            if not edit or request.headers.get("X-Fixture") != "pair-offline":
                return "", 403
            change, edit = edit, None
            return change()

    snapshots = []
    if transport is None:
        from flask import request

        @app.after_request
        def check_decision(response):
            if request.method == "POST" and request.path == f"/requests/{ident}":
                current = store.detail(ident, "design")
                snapshots.append((response.status_code, {
                    key: current[key] for key in (
                        "version", "decision", "decided_by", "decided_at",
                        "notification_status", "notification_attempts",
                    )
                }))
            return response

    run_browser(app, ident, total, expected, "duplicates" if transport is None else "decision")
    if transport is None:
        statuses = ([409] if expected else []) + [302, 409, 409]
        if [status for status, _ in snapshots] != statuses:
            raise RuntimeError("UnexpectedDecisionSequence")
        saved = snapshots[-3][1]
        if any(state != saved for _, state in snapshots[-2:]):
            raise RuntimeError("DuplicateChangedDecision")
    row = store.detail(ident, "design")
    if (
        edit is not None or row["review"]["estimated_total_cny"] != (expected or total)
        or sent != [ident] or row["decision"] != "approved" or row["decided_by"] != "design"
        or row["notification_status"] != "sent" or len(row["notification_attempts"]) != 1
    ):
        raise RuntimeError("BrowserDecisionMismatch")


def run_browser(app, ident, total, expected="", mode="decision"):
    @app.after_request
    def mark(response):
        response.headers["X-Procurement-Fixture"] = "pair-offline"
        return response

    with make_server("127.0.0.1", 0, app) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            subprocess.run(
                ["node", Path(__file__).with_suffix(".mjs"),
                 f"http://127.0.0.1:{server.server_port}/login", str(ident), total, expected, mode],
                check=True, timeout=65,
            )
        finally:
            server.shutdown()
            thread.join()
