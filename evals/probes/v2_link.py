"""One controlled application, two isolated reviews. No automatic send retries."""
import argparse
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from functools import partial
import imaplib
import json
import os
import re
from pathlib import Path
import smtplib
import ssl
import subprocess
import tempfile
import time
import uuid

from dotenv import dotenv_values
from email_agent.config import AppConfig, SmtpConfig
from email_agent.procurement_web import smtp_delivery
from email_agent.sending.smtp import send_email
from email_agent.sending.whitelist import is_allowed
from email_agent.sources.imap_poller import ImapPoller
from evals.probes import v2_pair as pair
from evals.probes.v2_inbound import SingleMessage, search
from evals.probes.v2_receipt import read_matching, verify
from evals.probes.v2_trial import Trial, digest, inspect_trial
from minihermes.loop.models import OpenAICompatClient
from minihermes.ops.procurement_review import review_request

BODY = "采购对象：设计软件\n业务用途：虚构样稿校对\n席位数：5\n订阅期限：12个月\n报价：120\n计费周期：monthly\n费用口径：每席"
SUBJECT = "软件订阅申请"
ROOT = Path("data/procurement-acceptance/live-05")
BASE = "procurement-upgrade/v2-check.RvLopyKZ/approved.L1WoUFmd"


def log(path, **values):
    with path.open("a", encoding="utf8") as f:
        print(json.dumps(values), file=f, flush=True)
        os.fsync(f.fileno())
    print(values, flush=True)


class Account:
    def __init__(self):
        data = dotenv_values(os.environ["PROCUREMENT_TRIAL_MAIL_ENV"], interpolate=False)
        self.user = user = data["IMAP_USER"].strip().lower()
        if not is_allowed(user, [x.strip() for x in data["SEND_WHITELIST"].split(",") if x.strip()] or [user]):
            raise PermissionError
        self.smtp = SmtpConfig(data["SMTP_HOST"], int(data["SMTP_PORT"]), user, data["IMAP_PASSWORD"])
        self.host, self.port = data["IMAP_HOST"], int(data["IMAP_PORT"])
        self.ctx = ssl.create_default_context()

    @contextmanager
    def inbox(self):
        with imaplib.IMAP4_SSL(self.host, self.port, ssl_context=self.ctx, timeout=15) as box:
            box.login(self.user, self.smtp.password)
            yield box

    def application(self, tmp, base=ROOT, expected=BODY):
        journal = base / "inbound.json"
        if not journal.exists():
            tag = uuid.uuid4().hex
            with self.inbox() as box:
                if search(box, tag):
                    raise ValueError("collision")
            with journal.open("x") as f:
                json.dump(dict(tag=tag, body=digest(expected)), f)
                f.flush()
                os.fsync(f.fileno())
            send_email(host=self.smtp.host, port=self.smtp.port, user=self.user, password=self.smtp.password,
                       from_addr=self.user, to=self.user, subject=f"{SUBJECT} [{tag}]", body=expected,
                       message_id=f"<v2-{tag}@example.invalid>",
                       factory=partial(smtplib.SMTP_SSL, context=self.ctx))
            log(base / "events.jsonl", inbound="accepted")
        entry = json.loads(journal.read_text())
        assert entry["body"] == digest(expected)
        tag = entry["tag"]
        for delay in (2, 12, 25, 30):
            time.sleep(delay)
            with self.inbox() as box:
                ids = search(box, tag)
                if ids:
                    source = SingleMessage(box, tag, self.user, ids, expected_body=expected)
                    break
        else:
            raise TimeoutError
        messages = []

        class Sink:
            persist_before_cursor = True
            cursor_scope = "link05"

            def put(self, event):
                messages.append(event.metadata)

        poller = ImapPoller(Sink(), None, tmp, client_factory=lambda: nullcontext(source),
                            startup_time=datetime.now() - timedelta(days=2))
        assert poller.poll_once() == 1
        [meta] = messages
        assert meta["from"].lower() == self.user and tag in meta["subject"]
        body = meta["email_thread"].replace("\r\n", "\n").removesuffix("\n")
        assert body == expected
        log(base / "events.jsonl", inbound="verified", body=digest(body), tag=tag)
        return body


def model(path, version):
    data = dotenv_values(os.environ["PROCUREMENT_TRIAL_MODEL_ENV"], interpolate=False)
    assert data["DEEPSEEK_MODEL"] == pair.MODEL and data["DEEPSEEK_BASE_URL"] == pair.BASE
    client = OpenAICompatClient(data["DEEPSEEK_API_KEY"], pair.BASE, timeout=45)
    client._client = client._client.with_options(max_retries=0)
    count = 0

    def call(args):
        nonlocal count
        assert count < pair.BUDGET and args["model"] == pair.MODEL
        assert args.pop("max_completion_tokens") == 8192
        count += 1
        log(path, version=version, attempt=count)
        start = time.monotonic()
        response = client._client.chat.completions.create(
            **args, temperature=0, max_tokens=8192, extra_body={"thinking": {"type": "disabled"}}
        )
        log(path, version=version, tokens=response.usage.total_tokens,
            seconds=round(time.monotonic()-start, 3),
            tools=[t.function.name for t in response.choices[0].message.tool_calls or []])
        return response

    client._call = call
    return client


def review_v2(read, send, client):
    send({"model": pair.MODEL if client else None})
    for index in range(pair.BUDGET + 1):
        frame = read(("model", "reviewed"))
        if frame["stage"] == "reviewed":
            record = frame["record"]
            if client:
                assert record["model"] == pair.MODEL and record["calls"] == index
            send("ok")
            return
        if not client or index == pair.BUDGET:
            raise RuntimeError("Unexpected model request")
        reply = client._call(frame["args"]).choices[0].message
        send(reply.model_dump(include={"content", "tool_calls"}))


def review_v1(snapshot, client):
    if not client:
        from evals.deterministic.test_procurement_model_review import script
        fields = snapshot["confirmed_materials"]
        client = script(materials=fields, evidence=dict.fromkeys(fields, BODY),
                        clause_ids=["SW-1", "SW-2"], case_ids=[])
    return review_request(client, pair.MODEL, snapshot, max_iterations=pair.BUDGET)


def run(version, base, tmp, account, body, supplement=False):
    probe = "v2_link_pg.py"
    remote = os.getenv("PROCUREMENT_V2_TRIAL_DIR", BASE) if version == "v2" else BASE
    if not re.fullmatch(r"procurement-upgrade/[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*", remote) or ".." in remote:
        raise ValueError("Invalid trial directory")
    path = base / f"{version}.jsonl"
    events = base / "events.jsonl"
    trial = Trial(path, version)
    client = model(events, version) if account else None
    tree = "v2" if version == "v2" else "../v1"
    cmd = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
           "-o", "ExitOnForwardFailure=yes", "-L", "127.0.0.1:49286:127.0.0.1:49285",
           "--", os.environ["PROCUREMENT_TRIAL_SSH_HOST"], f"cd {remote} && export PROCUREMENT_PG_TEST_CONFIG=$HOME/procurement-postgres/client.json "
           f"&& probe=$PWD/probe/{probe} && cd {tree} && "
           'exec $HOME/procurement-upgrade/issue-67-fix/.venv/bin/python -u "$probe"']
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf8") as proc:
        def read(stage):
            line = proc.stdout.readline()
            if not line:
                raise RuntimeError(stage)
            msg = json.loads(line)
            assert msg["stage"] in (stage if isinstance(stage, tuple) else (stage,))
            return msg

        def send(value):
            print(json.dumps(value), file=proc.stdin, flush=True)

        ready = read("ready")
        assert ready["v2"] == (version == "v2")
        if version == "v2" and ready.get("worker_protocol") != 2:
            raise RuntimeError("Update the isolated Ubuntu V2 worker and probe before replay")
        send(dict(body=body, marker=trial.marker, subject=SUBJECT, supplement=supplement))
        snapshot = read("review")["snapshot"]
        assert snapshot["mail_history"][0]["body"] == body and not snapshot["cases"]
        if version == "v2":
            review_v2(read, send, client)
        else:
            send(review_v1(snapshot, client))
        if supplement:
            from evals.probes.v2_supplement import complete
            complete(tmp, base, account, trial, read, send)
        row = read("browser")["row"]
        assert row["version"] == (4 if supplement else 2) and row["review"]["estimated_total_cny"] == "7200.00"
        assert row["materials"] == dict(item="设计软件", purpose="虚构样稿校对", seats=5, months=12,
                                       amount="120", billing_period="monthly", price_basis="per_seat")
        trial.review(row)
        log(events, version=version, fields=len(row["materials"]), cited=len(row["review"]["evidence"]))
        chrome = ["node", str(Path(__file__).with_name("v2_browser.mjs")),
                  "http://127.0.0.1:49286/login", str(row["id"]), trial.total, "", "decision"]
        with subprocess.Popen(chrome) as browser:
            msg = read("deliver")
            if account:
                transport = smtp_delivery(AppConfig(tmp, 60, None, account.smtp, (account.user,)))

                def deliver(record, text):
                    return transport(dict(record, sender=account.user,
                                          mail_kind=f"处理结果 [虚构测试 {trial.tag}]"), text)
            else:
                def deliver(record, text):
                    return {"message_id": record["outbound_message_id"]}

            receipt = trial.deliver(msg["row"], msg["body"], deliver)
            send(receipt)
            read("delivered")
            assert browser.wait(timeout=45) == 0
            send("browser_ok")
        final = read("done")["row"]
        assert proc.wait(timeout=15) == 0
    log(events, version=version, postgres=True, chrome=True, foreign=404, duplicate=409,
        notifications=len(final["notification_attempts"]))
    if account:
        for delay in (2, 12, 25, 30):
            time.sleep(delay)
            with account.inbox() as box:
                if search(box, trial.tag):
                    read_matching(box, account.user, path)
                    break
        else:
            raise TimeoutError
    trial.verify(final, [(trial.marker, receipt["message_id"], msg["body"])])
    log(events, version=version, verified=True, live=bool(account))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live05", action="store_true")
    parser.add_argument("--verify-only", choices=["v1", "v2"])
    parser.add_argument("--resume-v2-05", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError
    if args.verify_only:
        account = Account()
        path = ROOT / f"{args.verify_only}.jsonl"
        with account.inbox() as box:
            verify(box, account.user, path, args.verify_only)
        log(ROOT / "events.jsonl", version=args.verify_only, verified=True, live=True, recovered=True)
        return
    if args.resume_v2_05 and not args.live05:
        raise ValueError
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        base = ROOT if args.live05 else tmp
        account = None
        body = BODY
        if args.live05:
            base.mkdir(exist_ok=True)
            if args.resume_v2_05:
                assert inspect_trial(base / "v1.jsonl", "v1") == "verified"
                assert not (base / "v2.jsonl").exists()
                assert (base / "inbound.json").exists()
            elif any(base.glob("v?.jsonl")):
                raise FileExistsError
            account = Account()
            body = account.application(tmp)
        for version in (("v2",) if args.resume_v2_05 else ("v1", "v2")):
            run(version, base, tmp, account, body)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        import traceback
        print(type(error).__name__, [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(error.__traceback__)])
        raise SystemExit(1) from None
