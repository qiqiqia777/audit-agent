"""Local-only human acceptance fixture. No provider, mailbox or operational database."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Timer

from werkzeug.security import generate_password_hash
from werkzeug.serving import WSGIRequestHandler, make_server

from email_agent.procurement import ProcurementStore
from email_agent.procurement_web import create_app
from email_agent.purchase.review import contract
from email_agent.purchase.worker import claim
from evals.integration.test_procurement_consumer import STAFF, mail
from evals.probes.v2_pair import durable


class DemoHandler(WSGIRequestHandler):
    # Bound idle connections, including browser preconnects.
    timeout = 15


def build_demo(folder):
    store = ProcurementStore(folder / "demo.sqlite", model_review=True, v2_intake=True)
    ident = store.intake(mail("<demo@test>"), STAFF)
    for index, amount in enumerate(("7200.00", "11520.00")):
        if index:
            edit = mail("<edit@test>", "改成8席", f"采购申请 #{ident}", reply="<demo@test>")
            if store.intake(edit, STAFF) != ident:
                raise RuntimeError("Wrong application")
        work = claim(store)
        marker = work["binding"]
        snapshot = store.review_snapshot(ident, work["department"])
        result = durable(folder, contract(snapshot), None, execution=marker["execution"])
        store.finish_review(work["job"], result, claim=json.dumps(marker))
        if store.detail(ident, "design")["review"]["estimated_total_cny"] != amount:
            raise RuntimeError("Unexpected fixture amount")
    managers = {"demo": dict(department="design", password_hash=generate_password_hash("demo"))}
    app = create_app(store, managers, lambda *_: {})
    app.config["SESSION_COOKIE_NAME"] = "procurement_demo"

    @app.after_request
    def banner(response):
        if response.mimetype == "text/html" and response.status_code == 200:
            label = "<main><strong>本机演练 · 虚构申请 · 通知仅模拟，不会发信</strong>"
            response.set_data(response.get_data(as_text=True).replace("<main>", label, 1))
        return response

    return app


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        with make_server(
            "127.0.0.1", 18762, build_demo(Path(temp)), threaded=True, request_handler=DemoHandler
        ) as server:
            timer = Timer(7200, server.shutdown)
            timer.daemon = True
            timer.start()
            server.serve_forever()
