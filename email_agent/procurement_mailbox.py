"""Purchasing mailbox command. Commit each inbound application before advancing IMAP."""

import argparse
import json
import logging
import threading
import time
from pathlib import Path

from email_agent.config import AppConfig
from email_agent.procurement_storage import open_store
from email_agent.sources.imap_poller import ImapPoller


class ProcurementInbox:
    def __init__(self, store, staff):
        self.store = store
        self.staff = staff

    def put(self, event):
        self.store.intake(event, self.staff)


def maintain_followups(store, stop):
    while not stop.is_set():
        try:
            store.materialize_due_followups(time.time())
        except Exception as exc:
            logging.getLogger(__name__).error("催办检查失败：%s", type(exc).__name__)
        stop.wait(1)


def main(argv=None):
    parser = argparse.ArgumentParser(description="采购邮箱入站服务")
    parser.add_argument(
        "--roster", required=True, type=Path, help="JSON 名册，staff 为员工邮箱到部门的映射"
    )
    parser.add_argument("--env-file")
    parser.add_argument('--durable-ingress', action='store_true',
                        help='仅持久化入站邮件和事件；需要显式 PostgreSQL 配置')
    parser.add_argument("--once", action="store_true", help="执行一次同步")
    args = parser.parse_args(argv)
    cfg = AppConfig.from_env(args.env_file)
    if cfg.imap is None:
        parser.error("缺少采购邮箱的 IMAP 配置")
    roster = json.loads(args.roster.read_text(encoding="utf-8"))
    staff = {mailbox.strip().casefold(): dept for mailbox, dept in roster["staff"].items()}
    directory = cfg.data_dir / "procurement"
    directory.mkdir(parents=True, exist_ok=True)
    if args.durable_ingress:
        from email_agent.procurement_ingress import DurableInbox
        store = open_store(directory / 'applications.sqlite', model_review=True)
        if store.postgres is None:
            parser.error('--durable-ingress requires PROCUREMENT_POSTGRES_CONFIG')
        poller = ImapPoller(DurableInbox(store.postgres, cfg.imap), cfg.imap, directory,
                            poll_interval=cfg.poll_interval_seconds)
        if args.once:
            poller.poll_once()
        else:
            try:
                poller.run()
            except KeyboardInterrupt:
                poller.stop()
        return
    inbox = ProcurementInbox(
        open_store(directory / "applications.sqlite", model_review=True), staff
    )
    poller = ImapPoller(inbox, cfg.imap, directory, poll_interval=cfg.poll_interval_seconds)
    if args.once:
        poller.poll_once()
        inbox.store.materialize_due_followups(time.time())
    else:
        stop = threading.Event()
        maintenance = threading.Thread(
            target=maintain_followups,
            args=(inbox.store, stop),
            daemon=True,
            name="procurement-followups",
        )
        maintenance.start()
        try:
            poller.run()
        except KeyboardInterrupt:
            poller.stop()
        finally:
            stop.set()
            maintenance.join(timeout=5)


if __name__ == "__main__":
    main()
