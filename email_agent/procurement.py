"""Persist equipment applications from the purchasing mailbox."""

import json
import math
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from email.utils import make_msgid, parseaddr
from pathlib import Path

from email_agent.events import Event, EventType
from email_agent.procurement_conversation import record as record_conversation


_HOLD_PATCH = json.dumps({"_v2_hold": True})


def _delivery_report(meta, sender):
    mime = meta.get("content_type", "").partition(";")[0].strip().lower()
    return (
        mime in {"multipart/report", "message/delivery-status", "message/global-delivery-status"}
        or sender.partition("@")[0] in {"mailer-daemon", "postmaster"}
        or re.match(
            r"(?i)^\s*(?:退信|邮件退回|投递失败|无法送达|undeliverable|undelivered mail returned to sender"
            r"|delivery status notification|mail delivery failed)(?:$|[：: (（])",
            meta.get("subject", ""),
        )
    )


def _record_delivery_report(db, meta, source_key):
    """Untrusted transport evidence only. Never infer delivery state or consume quoted text."""
    mid = meta.get("message_id")
    if not source_key and not mid and not meta.get("uid"):
        return None
    key = source_key or ("mid:" + mid if mid else "uid:" + str(meta["uid"]))
    db.execute("BEGIN IMMEDIATE")
    existing = db.execute(
        "SELECT application_id FROM conversation_index WHERE source_type='delivery_report' AND source_key=?",
        (key,),
    ).fetchone()
    if existing:
        return existing[0]
    reply = meta.get("in_reply_to", "").strip()
    refs = set(meta.get("dsn_original_ids", []))
    if reply:
        refs.add(reply)
    ref = refs.pop() if len(refs) == 1 else ""
    ident = None
    if re.fullmatch(r"<[^<>\s]+>", ref):
        attempts = db.execute(
            """SELECT f.application_id FROM followup_attempts t JOIN followups f
               ON f.id=t.followup_id WHERE t.message_id=?
               UNION ALL SELECT application_id FROM notification_attempts WHERE message_id=?""",
            (ref, ref),
        ).fetchall()
        if len(attempts) == 1:
            ident = attempts[0][0]
    record_conversation(db, "delivery_report", key, ident, [ref] if ident else [])
    return ident


def equipment_fields(body: str) -> dict:
    """Read labelled lines from an employee's application email."""
    labels = {
        "采购对象": "item",
        "业务用途": "purpose",
        "规格": "spec",
        "数量": "quantity",
        "报价": "amount",
        "预计费用": "amount",
        "费用口径": "price_basis",
        "席位数": "seats",
        "订阅期限": "months",
        "计费周期": "billing_period",
    }
    fields = {}
    for line in body.splitlines():
        if line.startswith(">") or line.startswith("-----Original Message"):
            break
        parts = re.split(r"[:：]", line, maxsplit=1)
        if len(parts) != 2 or parts[0].strip() not in labels:
            continue
        key, value = labels[parts[0].strip()], parts[1].strip()
        if key == "months":
            value = value.removesuffix("个月")
        if key in {"quantity", "months", "seats"} and re.fullmatch(r"[0-9]{1,9}", value):
            value = int(value)
        elif key == "price_basis":
            value = {
                "单价": "unit",
                "每件单价": "unit",
                "总价": "total",
                "整批总价": "total",
                "每席": "per_seat",
                "全部席位": "all_seats",
            }.get(value, value)
        elif key == "billing_period":
            value = {"月": "monthly", "按月": "monthly", "季度": "quarterly", "年": "yearly"}.get(
                value, value
            )
        elif key == "amount":
            if value.endswith(("元/月", "元/年")):
                fields["billing_period"] = "monthly" if value.endswith("/月") else "yearly"
                value = value[:-2]
            value = value.removesuffix("元").strip()
        fields[key] = value
    fresh = "\n".join(re.split(r"^>|^-----Original Message", body, maxsplit=1, flags=re.M)[:1])
    price = re.search(r"(每席位|全部席位合计)每月\s*([0-9]+(?:\.[0-9]{1,2})?)\s*元", fresh)
    if price:
        fields.update(
            amount=price[2],
            billing_period="monthly",
            price_basis="per_seat" if price[1] == "每席位" else "all_seats",
        )
    seats = re.search(r"改(?:为|成)\s*([0-9]{1,9})\s*席", fresh)
    if seats:
        fields["seats"] = int(seats[1])
    return fields


def review_marker(raw, version):
    try:
        marker = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        marker = None
    if (
        not isinstance(marker, dict) or marker.get("executor") != "pi"
        or marker.get("input_version") != version
        or not all(isinstance(marker.get(k), str) and marker[k].strip() for k in ("execution", "owner"))
    ):
        raise ValueError("Invalid V2 review claim")
    return marker


class ProcurementStore:
    def __init__(self, path: Path, model_review=False, *, postgres=None, v2_intake=False):
        self.v2_intake = v2_intake
        self.model_review = model_review
        self.path = path
        self.postgres = postgres
        if postgres is not None:
            from email_agent.procurement_postgres import initialize

            initialize(postgres)
            return
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS conversation_index(
                    id INTEGER PRIMARY KEY, source_type TEXT NOT NULL, source_key TEXT NOT NULL,
                    application_id INTEGER REFERENCES applications(id), reply_ids TEXT NOT NULL DEFAULT '[]',
                    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(source_type,source_key)
                );
                CREATE TABLE IF NOT EXISTS original_mail(
                    mail_key TEXT PRIMARY KEY, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS outbound_aliases(
                    message_id TEXT PRIMARY KEY, application_id INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS review_jobs(
                    id INTEGER PRIMARY KEY, application_id INTEGER NOT NULL, version INTEGER NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending', error TEXT, result TEXT,
                    UNIQUE(application_id,version)
                );
                CREATE TABLE IF NOT EXISTS applications(
                    id INTEGER PRIMARY KEY,
                    inbound_key TEXT NOT NULL UNIQUE,
                    sender TEXT NOT NULL,
                    department TEXT NOT NULL,
                    materials TEXT NOT NULL,
                    review TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    decision TEXT,
                    decided_by TEXT,
                    decided_at TEXT,
                    notification_status TEXT
                );
                CREATE TABLE IF NOT EXISTS followups(
                    id INTEGER PRIMARY KEY, application_id INTEGER NOT NULL, version INTEGER NOT NULL,
                    kind TEXT NOT NULL, body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'draft',
                    sent_at REAL, due_at REAL, message_id TEXT, closed_at TEXT,
                    UNIQUE(application_id,version,kind)
                );
                CREATE TABLE IF NOT EXISTS followup_attempts(
                    id INTEGER PRIMARY KEY, followup_id INTEGER NOT NULL,
                    actor TEXT NOT NULL, recipient TEXT NOT NULL, body TEXT NOT NULL,
                    state TEXT NOT NULL, message_id TEXT, receipt TEXT,
                    wait_seconds REAL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    completed_at TEXT, verified_by TEXT, verification_note TEXT, verified_at TEXT
                );
                CREATE TABLE IF NOT EXISTS incoming_changes(
                    mail_key TEXT PRIMARY KEY, sender TEXT, department TEXT, patch TEXT,
                    candidates TEXT, applied_to INTEGER, body TEXT
                );
                CREATE TABLE IF NOT EXISTS revisions(
                    application_id INTEGER, version INTEGER, materials TEXT, review TEXT,
                    PRIMARY KEY(application_id,version)
                );
                CREATE TABLE IF NOT EXISTS notification_attempts(
                    id INTEGER PRIMARY KEY,
                    application_id INTEGER NOT NULL,
                    actor TEXT NOT NULL,
                    recipient TEXT NOT NULL,
                    body TEXT NOT NULL,
                    state TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    completed_at TEXT,
                    message_id TEXT,
                    receipt TEXT,
                    verified_by TEXT,
                    verification_note TEXT,
                    verified_at TEXT
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            if "category" not in {r[1] for r in db.execute("PRAGMA table_info(applications)")}:
                db.execute(
                    "ALTER TABLE applications ADD COLUMN category TEXT NOT NULL DEFAULT 'equipment'"
                )
            if "closed_at" not in {r[1] for r in db.execute("PRAGMA table_info(followups)")}:
                db.execute("ALTER TABLE followups ADD COLUMN closed_at TEXT")
            db.commit()
            # Preserve decisions created by earlier versions, including uncertain sends.
            with db:
                db.execute("BEGIN IMMEDIATE")
                for row in db.execute("""SELECT f.*,a.sender FROM followups f JOIN applications a ON a.id=f.application_id
                    WHERE f.state IN ('sent','failed','unknown') AND NOT EXISTS
                    (SELECT 1 FROM followup_attempts t WHERE t.followup_id=f.id)""").fetchall():
                    duration = (
                        row["due_at"] - row["sent_at"]
                        if row["due_at"] is not None and row["sent_at"] is not None
                        else None
                    )
                    db.execute(
                        """INSERT INTO followup_attempts
                        (followup_id,actor,recipient,body,state,message_id,wait_seconds)
                        VALUES(?,'migration',?,?,?,?,?)""",
                        (
                            row["id"],
                            row["sender"],
                            row["body"],
                            row["state"],
                            row["message_id"],
                            duration,
                        ),
                    )
                for row in db.execute("""SELECT * FROM applications WHERE decision IS NOT NULL
                    AND NOT EXISTS(SELECT 1 FROM notification_attempts WHERE application_id=applications.id)""").fetchall():
                    db.execute(
                        """INSERT INTO notification_attempts
                        (application_id,actor,recipient,body,state) VALUES(?,?,?,?,?)""",
                        (
                            row["id"],
                            row["decided_by"] or "migration",
                            row["sender"],
                            result_notice(dict(row)),
                            row["notification_status"] or "unknown",
                        ),
                    )

    def connect(self):
        if self.postgres is not None:
            from email_agent.procurement_pg_adapter import BusinessConnection

            return BusinessConnection(self.postgres)
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def delivery_lock(self, kind, ident):
        """Hold across claim/send/finish; process exit releases the OS lock.

        Retain lock files: unlinking one could let another process lock a different inode.
        Network send callers must use this scope so verification cannot race delivery.
        """
        if kind not in ("followup", "notification"):
            raise ValueError("无效发送类型")
        directory = self.path.resolve().parent / ".delivery-locks" / self.path.name
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / f"{kind}-{int(ident)}.lock").open("a+b") as handle:
            handle.seek(0, 2)
            if not handle.tell():
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise ValueError("该发送仍在进行，请等待结果后再核实或补发") from exc
            try:
                yield
            finally:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def intake(self, event: Event, staff: dict[str, str]) -> int | None:
        """Own a transaction for the direct mailbox compatibility path."""
        with closing(self.connect()) as db, db:
            return self._intake(db, event, staff)

    def _intake(self, db, event: Event, staff: dict[str, str], source_key=None) -> int | None:
        """Apply existing routing rules inside a caller-owned transaction."""
        from minihermes.ops.procurement import review_equipment, review_subscription

        if event.event_type != EventType.EMAIL_INBOUND:
            return None
        meta = event.metadata
        sender = parseaddr(meta.get("from", ""))[1].casefold()
        subject = meta.get("subject", "")
        if self.v2_intake and _delivery_report(meta, sender):
            return _record_delivery_report(db, meta, source_key)
        marker = meta.get("audit_message_id")
        if marker and meta.get("message_id"):
            outbound = db.execute(
                """SELECT application_id FROM followups WHERE message_id=?
                UNION ALL SELECT application_id FROM notification_attempts WHERE message_id=?
                UNION ALL SELECT f.application_id FROM followup_attempts t JOIN followups f
                ON f.id=t.followup_id WHERE t.message_id=? LIMIT 1""",
                (marker, marker, marker),
            ).fetchone()
            if outbound:
                db.execute(
                    "INSERT OR IGNORE INTO outbound_aliases VALUES(?,?)",
                    (meta["message_id"], outbound[0]),
                )
                record_conversation(db, 'alias', meta['message_id'], outbound[0], [marker])
                return None
        if sender not in staff:
            return None
        message_id = meta.get("message_id")
        if not message_id and not meta.get("uid"):
            raise ValueError("采购入站事件缺少 Message-ID 和邮箱 UID")
        key = source_key or ("mid:" + message_id if message_id else "uid:" + str(meta["uid"]))
        materials = equipment_fields(meta.get("email_thread", ""))
        department = staff[sender]
        refs = re.findall(
            r"<[^<>\s]+>", meta.get("references", "") + " " + meta.get("in_reply_to", "")
        )
        numbers = {int(n) for n in re.findall(r"申请\s*[#＃]\s*([0-9]{1,12})", subject)}
        category = (
            "equipment"
            if subject.startswith("设备采购申请")
            else "software"
            if subject.startswith("软件订阅申请")
            else None
        )
        db.execute("BEGIN IMMEDIATE")
        if source_key:
            legacy_key = "mid:" + message_id if message_id else "uid:" + str(meta["uid"])
            if db.execute('SELECT 1 FROM original_mail WHERE mail_key=?', (legacy_key,)).fetchone():
                # Legacy records have no mailbox scope. Do not guess that this
                # queued copy is a new request or silently merge another mailbox.
                raise ValueError('Legacy mail source requires explicit reconciliation')
        # Self-mail demos receive our own requests and result notifications too.
        if (
            message_id
            and db.execute(
                """SELECT 1 FROM followups WHERE message_id=?
            UNION ALL SELECT 1 FROM notification_attempts WHERE message_id=?
            UNION ALL SELECT 1 FROM followup_attempts WHERE message_id=? LIMIT 1""",
                (message_id, message_id, message_id),
            ).fetchone()
        ):
            return None
        db.execute(
            "INSERT OR IGNORE INTO original_mail VALUES(?,?)",
            (key, meta.get("email_thread", "")),
        )
        direct_refs = re.findall(r"<[^<>\s]+>", meta.get('in_reply_to', ''))
        record_conversation(db, 'mail', key, replies=direct_refs or refs)
        existing = db.execute(
            "SELECT id FROM applications WHERE inbound_key=?", (key,)
        ).fetchone()
        if existing:
            return existing[0]
        change = db.execute(
            "SELECT applied_to FROM incoming_changes WHERE mail_key=?", (key,)
        ).fetchone()
        if change:
            return change[0]
        record_only = False
        if self.v2_intake:
            from email_agent.purchase.facts import passive_reply

            automatic = (
                meta.get("auto_submitted", "").partition(";")[0].strip().casefold()
                in {"auto-replied", "auto-generated"}
                or re.match(r"(?i)^\s*(?:自动回复|automatic reply|auto-reply|out of office)\s*[:：]", subject)
            )
            if automatic and not (refs or numbers):
                return None
            record_only = automatic or passive_reply(meta.get("email_thread", ""))
        if self.v2_intake and not (category or refs or numbers):
            from email_agent.purchase.facts import new_request

            action = new_request(subject, meta.get("email_thread", ""))
            if action:
                category, materials = action.category, action.fields
        if category and not (refs or numbers):
            if self.v2_intake:
                from email_agent.purchase.facts import interpret
                materials = interpret(meta.get("email_thread", ""), category).fields
            review = (review_subscription if category == "software" else review_equipment)(
                materials
            )
            ident = db.execute(
                """INSERT INTO applications(inbound_key,sender,department,materials,review,category)
                VALUES(?,?,?,?,?,?)""",
                (key, sender, department, json.dumps(materials), json.dumps(review), category),
            ).lastrowid
            self._enqueue_review(db, ident)
            record_conversation(db, 'mail', key, ident)
            return ident
        rows = db.execute(
            "SELECT id,inbound_key FROM applications WHERE sender=? AND department=? AND decision IS NULL ORDER BY id",
            (sender, department),
        ).fetchall()
        ref_keys = {"mid:" + ref for ref in refs}
        if source_key:
            prefix = source_key.split(":", 1)[0] + ":"
            ref_keys.update(prefix + "mid:" + ref for ref in refs)
        matched = {r["id"] for r in rows if r["inbound_key"] in ref_keys}
        for reference in refs:
            alias = db.execute(
                """SELECT o.application_id FROM outbound_aliases o JOIN applications a
                ON a.id=o.application_id WHERE o.message_id=? AND a.sender=? AND a.department=?
                AND a.decision IS NULL""",
                (reference, sender, department),
            ).fetchone()
            if alias:
                matched.add(alias[0])
            outbound = db.execute(
                """SELECT f.application_id FROM followups f JOIN applications a
                ON a.id=f.application_id LEFT JOIN followup_attempts t ON t.followup_id=f.id
                WHERE (f.message_id=? OR t.message_id=?) AND a.sender=? AND a.department=?
                AND a.decision IS NULL""",
                (reference, reference, sender, department),
            ).fetchone()
            if outbound:
                matched.add(outbound[0])
        for mid in ref_keys:
            previous = db.execute(
                "SELECT applied_to FROM incoming_changes WHERE mail_key=? AND sender=? AND department=?",
                (mid, sender, department),
            ).fetchone()
            if previous and previous[0]:
                matched.add(previous[0])
        owned = {r["id"] for r in rows}
        if (numbers | matched) - owned:
            return None
        candidates = sorted((numbers | matched) & owned) if numbers or refs else sorted(owned)
        if not candidates:
            return None
        hold = False
        if self.v2_intake and not record_only:
            from email_agent.purchase.facts import (
                approval_on_hold, denied_amount, fresh, interpret, linked_scope,
            )

            body = meta.get("email_thread", "")
            if interpret(body).action == "scope":
                basis = None
                if len(candidates) == 1 and matched:
                    basis = linked_scope(db, candidates[0], key, body, direct_refs)
                record_only = basis is None
                if basis:
                    materials = {"price_basis": basis}
            else:
                # Defer interpretation until assignment establishes the category.
                materials = {"_v2_reply": True}
                current = fresh(body)
                hold = approval_on_hold(current)
                if len(candidates) == 1 and (numbers or matched):
                    category = db.execute(
                        "SELECT category FROM applications WHERE id=?", (candidates[0],)
                    ).fetchone()[0]
                    action = interpret(body, category)
                    hold = hold or (
                        action.action == "clarify" and not action.quote_conflict
                        and not denied_amount(current)
                    )
        patch = None if record_only else json.dumps(materials)
        db.execute(
            "INSERT INTO incoming_changes(mail_key,sender,department,patch,candidates,applied_to,body) VALUES(?,?,?,?,?,NULL,?)",
            (
                key,
                sender,
                department,
                # NULL means audit only. An empty object still requires review.
                _HOLD_PATCH if hold else patch,
                json.dumps(candidates),
                meta.get("email_thread", ""),
            ),
        )
        if not hold and len(candidates) == 1 and (numbers or matched):
            self._apply_change(db, key, candidates[0], department)
            return candidates[0]
        return None

    def _apply_change(self, db, key, ident, department):
        from minihermes.ops.procurement import review_equipment, review_subscription

        change = db.execute(
            "SELECT * FROM incoming_changes WHERE mail_key=? AND department=?", (key, department)
        ).fetchone()
        row = db.execute(
            "SELECT * FROM applications WHERE id=? AND department=?", (ident, department)
        ).fetchone()
        if (
            not change
            or not row
            or ident not in json.loads(change["candidates"])
            or row["sender"] != change["sender"]
        ):
            raise LookupError("未找到候选申请")
        if change["applied_to"] or row["decision"]:
            raise ValueError("补件已分配或申请已办结")
        db.execute("UPDATE incoming_changes SET applied_to=? WHERE mail_key=?", (ident, key))
        record_conversation(db, 'mail', key, ident)
        if change["patch"] is None:
            return
        if change["patch"] == _HOLD_PATCH:
            # Explicit manager acknowledgement only. No inferred edits or new review.
            db.execute("UPDATE incoming_changes SET patch=NULL WHERE mail_key=?", (key,))
            return
        patch = json.loads(change["patch"])
        previous = json.loads(row["review"])
        withdrawal = previous.get("withdrawal_requested", False)
        fields = json.loads(row["materials"])
        if patch.pop("_v2_reply", False):
            from email_agent.purchase.facts import QUOTE_FIELDS, denied_amount, fresh, interpret, stale_quote_fields

            action = interpret(change["body"], row["category"])
            if row["category"] == "software" and "amount" in action.fields:
                from email_agent.purchase.facts import replies_to_superseded_quote

                if replies_to_superseded_quote(db, ident, key, fields):
                    # Keep the entire stale reply in the audit trail only.
                    db.execute("UPDATE incoming_changes SET patch=NULL WHERE mail_key=?", (key,))
                    return
            if action.quote_conflict:
                for field in QUOTE_FIELDS:
                    fields.pop(field, None)
            elif denied_amount(fresh(change["body"])):
                fields.pop("amount", None)
                fields.pop("price_basis", None)
            elif action.action == "withdraw":
                withdrawal = True
            elif action.action != "update":
                db.execute("UPDATE incoming_changes SET patch=NULL WHERE mail_key=?", (key,))
                return
            patch = action.fields
            for field in stale_quote_fields(fields, patch):
                fields.pop(field, None)
            db.execute("UPDATE incoming_changes SET patch=? WHERE mail_key=?", (json.dumps(patch), key))
        fields.update(patch)
        review = previous
        if fields != json.loads(row["materials"]) or withdrawal:
            review = (review_subscription if row["category"] == "software" else review_equipment)(
                fields
            )
            if withdrawal:
                review["withdrawal_requested"] = True
        self.revise(db, row, fields, review)

    def revise(self, db, row, fields, review):
        """Close obsolete waits and enqueue one review in the caller's transaction."""
        ident = row["id"]
        db.execute(
            "UPDATE followups SET state='cancelled' WHERE application_id=? AND state='draft'",
            (ident,),
        )
        db.execute(
            "UPDATE followups SET closed_at=CURRENT_TIMESTAMP WHERE application_id=? AND closed_at IS NULL",
            (ident,),
        )
        db.execute(
            "INSERT INTO revisions VALUES(?,?,?,?)",
            (ident, row["version"], row["materials"], row["review"]),
        )
        db.execute(
            "UPDATE applications SET materials=?, review=?, version=version+1 WHERE id=?",
            (json.dumps(fields), json.dumps(review), ident),
        )
        self._enqueue_review(db, ident)

    def assign_change(self, key, ident, department):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._apply_change(db, key, ident, department)

    def followups(self, ident, department, now):
        """Materialize one request/reminder for the current reviewed version."""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM applications WHERE id=? AND department=?", (ident, department)
            ).fetchone()
            if not row:
                raise LookupError("未找到本部门申请")
            questions = json.loads(row["review"])["questions"]
            model_ready = (
                not self.model_review
                or db.execute(
                    """SELECT 1 FROM review_jobs
                WHERE application_id=? AND version=? AND state='completed'""",
                    (ident, row["version"]),
                ).fetchone()
            )
            if questions and not row["decision"] and model_ready and not json.loads(row["review"]).get("withdrawal_requested"):
                request_text = (
                    f"请补充采购申请 #{ident}（{json.loads(row['materials']).get('item') or '采购事项'}）的材料："
                    + " ".join(q["question"] for q in questions)
                )

                def draft(kind, body):
                    inserted = db.execute(
                        "INSERT OR IGNORE INTO followups(application_id,version,kind,body) VALUES(?,?,?,?)",
                        (ident, row["version"], kind, body),
                    )
                    draft_id = db.execute(
                        'SELECT id FROM followups WHERE application_id=? AND version=? AND kind=?',
                        (ident, row['version'], kind),
                    ).fetchone()[0]
                    if inserted.rowcount:
                        record_conversation(db, 'followup', draft_id, ident)

                draft("request", request_text)
                due = db.execute(
                    "SELECT 1 FROM followups WHERE application_id=? AND version=? AND kind='request' AND state='sent' AND closed_at IS NULL AND due_at<=?",
                    (ident, row["version"], now),
                ).fetchone()
                if due:
                    draft("reminder", "补件提醒：" + request_text)
            return [
                dict(r)
                | {
                    "attempts": [
                        dict(a)
                        for a in db.execute(
                            "SELECT * FROM followup_attempts WHERE followup_id=? ORDER BY id",
                            (r["id"],),
                        )
                    ]
                }
                for r in db.execute(
                    "SELECT * FROM followups WHERE application_id=? ORDER BY id", (ident,)
                )
            ]

    def materialize_due_followups(self, now):
        """Called by the mailbox runtime even when no manager has a page open."""
        with closing(self.connect()) as db:
            due = db.execute(
                """SELECT DISTINCT a.id,a.department FROM applications a JOIN followups f
                ON f.application_id=a.id AND f.version=a.version
                WHERE a.decision IS NULL AND f.kind='request' AND f.state='sent'
                AND f.closed_at IS NULL AND f.due_at<=?""",
                (now,),
            ).fetchall()
        for row in due:
            self.followups(row["id"], row["department"], now)

    def claim_followup(
        self,
        ident,
        department,
        draft_id,
        manager="legacy",
        expected_attempt=None,
        wait_seconds=172800,
    ):
        if not math.isfinite(wait_seconds) or wait_seconds <= 0:
            raise ValueError("无效等待时间")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if self.model_review:
                ready = db.execute(
                    """SELECT 1 FROM applications a JOIN review_jobs j
                    ON j.application_id=a.id AND j.version=a.version
                    WHERE a.id=? AND a.department=? AND j.state='completed'""",
                    (ident, department),
                ).fetchone()
                if not ready:
                    raise ValueError("本版本的模型审查尚未完成")
            previous = db.execute(
                "SELECT * FROM followup_attempts WHERE followup_id=? ORDER BY id DESC LIMIT 1",
                (draft_id,),
            ).fetchone()
            parent = db.execute("SELECT state FROM followups WHERE id=?", (draft_id,)).fetchone()
            if parent and parent["state"] == "failed":
                if (
                    not previous
                    or previous["state"] != "failed"
                    or previous["id"] != expected_attempt
                ):
                    raise ValueError("发送记录已变化，请重新核对")
            elif not parent or parent["state"] != "draft":
                raise ValueError("草稿已撤销、已发送或结果尚待核实")
            result = db.execute(
                """UPDATE followups SET state='unknown',message_id=? WHERE id=? AND application_id=? AND state IN ('draft','failed')
                AND closed_at IS NULL
                AND version=(SELECT version FROM applications WHERE id=? AND department=? AND decision IS NULL)""",
                (make_msgid(domain="audit-agent.local"), draft_id, ident, ident, department),
            )
            if not result.rowcount:
                raise ValueError("草稿已撤销、已发送或申请已更新")
            row = dict(db.execute("SELECT * FROM followups WHERE id=?", (draft_id,)).fetchone())
            recipient = db.execute(
                "SELECT sender FROM applications WHERE id=?", (ident,)
            ).fetchone()[0]
            attempt = db.execute(
                """INSERT INTO followup_attempts
                (followup_id,actor,recipient,body,state,message_id,wait_seconds)
                VALUES(?,?,?,?,'unknown',?,?)""",
                (draft_id, manager, recipient, row["body"], row["message_id"], wait_seconds),
            ).lastrowid
            record_conversation(db, 'followup_attempt', attempt, ident)
            return row | {"attempt_id": attempt}

    def finish_followup(
        self, draft_id, state, now, wait_seconds, message_id=None, *, attempt_id=None, receipt=None
    ):
        if state not in ("sent", "failed", "unknown") or wait_seconds <= 0:
            raise ValueError("无效的发送结果或等待时间")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            attempt = db.execute(
                "SELECT * FROM followup_attempts WHERE followup_id=? ORDER BY id DESC LIMIT 1",
                (draft_id,),
            ).fetchone()
            if (
                attempt_id is None
                and db.execute(
                    "SELECT COUNT(*) FROM followup_attempts WHERE followup_id=?", (draft_id,)
                ).fetchone()[0]
                > 1
            ):
                raise ValueError("重试结果必须关联发送记录")
            if (
                not attempt
                or attempt["state"] != "unknown"
                or attempt["verified_at"]
                or (attempt_id is not None and attempt["id"] != attempt_id)
            ):
                return
            db.execute(
                """UPDATE followup_attempts SET state=?,message_id=COALESCE(?,message_id),
                receipt=?,wait_seconds=?,completed_at=CURRENT_TIMESTAMP WHERE id=?""",
                (
                    state,
                    message_id,
                    json.dumps(receipt or {}, ensure_ascii=False),
                    wait_seconds,
                    attempt["id"],
                ),
            )
            db.execute(
                """UPDATE followups SET state=?,sent_at=?,due_at=?,message_id=COALESCE(?,message_id) WHERE id=? AND state='unknown'""",
                (
                    state,
                    now if state == "sent" else None,
                    now + wait_seconds if state == "sent" else None,
                    message_id,
                    draft_id,
                ),
            )

    def verify_followup(
        self, ident, department, draft_id, attempt_id, manager, delivered, note, now, sent_at=None
    ):
        if delivered not in ("yes", "no") or not note.strip():
            raise ValueError("请填写核实结果及依据")
        if delivered == "yes" and (
            sent_at is None or not math.isfinite(sent_at) or sent_at < 0 or sent_at > now
        ):
            raise ValueError("请填写经核实的实际发出时间")
        with self.delivery_lock("followup", draft_id), closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT f.* FROM followups f JOIN applications a ON a.id=f.application_id
                WHERE f.id=? AND a.id=? AND a.department=?""",
                (draft_id, ident, department),
            ).fetchone()
            if row is None:
                raise LookupError("未找到本部门补件记录")
            application = db.execute(
                "SELECT version,decision FROM applications WHERE id=?", (ident,)
            ).fetchone()
            if (
                row["closed_at"]
                or application["decision"]
                or application["version"] != row["version"]
            ):
                raise ValueError("原补件等待已结束或申请已更新")
            latest = db.execute(
                "SELECT * FROM followup_attempts WHERE followup_id=? ORDER BY id DESC LIMIT 1",
                (draft_id,),
            ).fetchone()
            if (
                not latest
                or latest["id"] != attempt_id
                or latest["state"] != "unknown"
                or row["state"] != "unknown"
            ):
                raise ValueError("发送记录已变化")
            if delivered == "yes" and (
                latest["wait_seconds"] is None or latest["wait_seconds"] <= 0
            ):
                raise ValueError("旧发送记录未保存等待时长，不能推算原截止；请保留待核实状态")
            state = "sent" if delivered == "yes" else "failed"
            db.execute(
                """UPDATE followup_attempts SET state=?,verified_by=?,verification_note=?,
                verified_at=CURRENT_TIMESTAMP WHERE id=?""",
                (state, manager, note.strip(), attempt_id),
            )
            db.execute(
                "UPDATE followups SET state=?,sent_at=?,due_at=? WHERE id=?",
                (
                    state,
                    sent_at if state == "sent" else None,
                    sent_at + latest["wait_seconds"] if state == "sent" else None,
                    draft_id,
                ),
            )

    def pending_intake(self, department):
        if not self.postgres:
            return []
        with closing(self.connect()) as db:
            rows = db.execute("""
                SELECT e.event_id,e.attempts,e.application_id,e.error,m.payload
                FROM inbound_events e JOIN inbound_mail m USING(source_key)
                WHERE e.state='manual' AND e.intake_record::jsonb->>'department'=?
                ORDER BY e.id""", (department,)).fetchall()
            return [dict(event_id=row["event_id"], attempts=row["attempts"],
                         ident=row["application_id"], error=row["error"],
                         body=json.loads(row["payload"])["metadata"].get("email_thread", ""))
                    for row in rows]

    def resolve_intake(self, department, manager, event_id, attempts, reason):
        """Explicitly acknowledge manual intake without accepting any model fields."""
        if not self.postgres or not manager or not reason.strip():
            raise ValueError("请说明人工核对依据")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            done = db.execute("""
                UPDATE inbound_events SET state='succeeded',
                    completed_at=extract(epoch FROM clock_timestamp())
                WHERE event_id=? AND attempts=? AND state='manual'
                AND intake_record::jsonb->>'department'=?""",
                (event_id, attempts, department))
            if done.rowcount != 1:
                raise ValueError("受理事项已变化或无权处理")
            db.execute("""INSERT INTO inbound_resolutions(event_id,actor,reason,previous_attempts)
                       VALUES(?,?,?,?)""",
                       (event_id, manager, "核对后不改材料：" + reason.strip(), attempts))

    @staticmethod
    def _pending_hold(db, row):
        return any(
            row["id"] in json.loads(change[0])
            for change in db.execute(
                """SELECT candidates FROM incoming_changes
                   WHERE department=? AND sender=? AND applied_to IS NULL AND patch=?""",
                (row["department"], row["sender"], _HOLD_PATCH),
            )
        )

    def pending_changes(self, department):
        with closing(self.connect()) as db:
            return [
                dict(r) | {"candidates": json.loads(r["candidates"]),
                           "hold": r["patch"] == _HOLD_PATCH}
                for r in db.execute(
                    "SELECT * FROM incoming_changes WHERE department=? AND applied_to IS NULL",
                    (department,),
                )
            ]

    def conversation(self, application_id: int, department: str) -> dict:
        """Read only: never materialize drafts or modify delivery states."""
        from email_agent.procurement_conversation import project

        with closing(self.connect()) as db:
            return project(db, application_id, department)

    def detail(self, application_id: int, department: str) -> dict:
        with closing(self.connect()) as db:
            return self._detail(db, application_id, department)

    def _detail(self, db, application_id, department, *, recorded=None):
        row = db.execute(
            "SELECT * FROM applications WHERE id=? AND department=?",
            (application_id, department),
        ).fetchone()
        if row is None:
            raise LookupError("未找到本部门申请")
        earlier = db.execute(
            """SELECT materials, review FROM revisions WHERE application_id=?
            ORDER BY (version IN (SELECT version FROM review_jobs
                WHERE application_id=? AND state='completed')) DESC, version DESC LIMIT 1""",
            (application_id, application_id),
        ).fetchone()
        history = db.execute(
            """SELECT id,category,materials,review,decision FROM applications
            WHERE department=? AND category=? AND decision IS NOT NULL AND id!=? ORDER BY id DESC LIMIT 10""",
            (department, row["category"], application_id),
        ).fetchall()
        versions = [
            dict(r)
            for r in db.execute(
                "SELECT version,materials,review FROM revisions WHERE application_id=? ORDER BY version",
                (application_id,),
            )
        ]
        original = db.execute(
            "SELECT body FROM original_mail WHERE mail_key=?", (row["inbound_key"],)
        ).fetchone()
        received = (
            [{"message_id": row["inbound_key"].removeprefix("mid:"), "body": original["body"]}]
            if original
            else []
        )
        for change in db.execute(
            "SELECT mail_key,body,patch FROM incoming_changes WHERE applied_to=? ORDER BY rowid",
            (application_id,),
        ):
            if recorded is not None and change["patch"] is None:
                recorded.add("mail:" + change["mail_key"])
                continue
            mail = {"message_id": change["mail_key"], "body": change["body"]}
            if recorded is not None:
                mail["basis"] = json.loads(change["patch"]).get("price_basis")
            received.append(mail)
        result = dict(row)
        for key in ("materials", "review"):
            result[key] = json.loads(result[key])
        versions.append(
            {"version": row["version"], "materials": row["materials"], "review": row["review"]}
        )
        result["versions"] = [
            entry
            | {"materials": json.loads(entry["materials"]), "review": json.loads(entry["review"])}
            for entry in versions
        ]
        result["mail_history"] = received
        result["cases"] = [
            {
                "id": h["id"],
                "category": h["category"],
                "purpose": json.loads(h["materials"]).get("purpose"),
                "total": json.loads(h["review"])["estimated_total_cny"],
                "decision": h["decision"],
            }
            for h in history
        ]
        result["changes"] = {}
        job = db.execute(
            "SELECT state,error FROM review_jobs WHERE application_id=? ORDER BY id DESC LIMIT 1",
            (application_id,),
        ).fetchone()
        result["model_review"] = dict(job) if job else None
        result["intake_pending"] = not row["decision"] and self._pending_hold(db, row)
        result["wait_alerts"] = []
        if self.postgres:
            from email_agent.purchase.receive import intake_pending

            result["intake_pending"] = result["intake_pending"] or intake_pending(db, row)
            result["wait_alerts"] = [
                dict(item) for item in db.execute(
                    """SELECT version,result::jsonb->'wait'->>'error' AS error
                       FROM review_jobs WHERE application_id=? AND state='completed'
                       AND result::jsonb->'wait'->>'state'='manual' ORDER BY id""",
                    (application_id,),
                )
            ]
        result["expired_reviews"] = []
        for expired in db.execute(
            "SELECT result FROM review_jobs WHERE application_id=? AND state='superseded' ORDER BY id",
            (application_id,),
        ):
            record = json.loads(expired["result"] or "{}")
            if record.get("execution") and record.get("review"):
                result["expired_reviews"].append(record)
        result["notification_attempts"] = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM notification_attempts WHERE application_id=? ORDER BY id",
                (application_id,),
            )
        ]
        if earlier:
            before = json.loads(earlier["materials"])
            after = result["materials"]
            result["changes"] = {
                k: (before.get(k), after.get(k))
                for k in sorted(before.keys() | after.keys())
                if before.get(k) != after.get(k)
            }
            old_total = json.loads(earlier["review"])["estimated_total_cny"]
            if old_total != result["review"]["estimated_total_cny"]:
                result["changes"]["预计总额"] = (old_total, result["review"]["estimated_total_cny"])
        return result

    def inbox(self, department: str) -> list[dict]:
        with closing(self.connect()) as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT id,sender,version,decision,notification_status FROM applications "
                    "WHERE department=? ORDER BY id DESC",
                    (department,),
                )
            ]

    def decide(
        self, application_id: int, department: str, manager: str, version: int, decision: str
    ) -> dict:
        """Persist the reviewed decision before the caller attempts delivery."""
        if decision not in {"approved", "rejected"}:
            raise ValueError("请选择批准或驳回")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM applications WHERE id=? AND department=?",
                (application_id, department),
            ).fetchone()
            if row is None:
                raise LookupError("未找到本部门申请")
            if row["version"] != version or row["decision"]:
                raise ValueError("申请已更新或已决定，请查看最新记录")
            if self.model_review:
                job = db.execute(
                    "SELECT state FROM review_jobs WHERE application_id=? AND version=?",
                    (application_id, version),
                ).fetchone()
                if not job or job["state"] != "completed":
                    raise ValueError("本版本的模型审查尚未完成，请先核对审查结果")
            if decision == "approved" and json.loads(row["review"]).get("withdrawal_requested"):
                raise ValueError("申请人请求撤回，请负责人核对")
            if decision == "approved" and self._pending_hold(db, row):
                raise ValueError("有来信待人工核对，请暂缓批准")
            if decision == "approved" and self.postgres:
                from email_agent.purchase.receive import intake_pending

                # Serialize the last check and decision with DurableInbox.put().
                db.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(current_database()),hashtext(?))",
                    ("ingress:" + self.postgres.schema,),
                )
                if intake_pending(db, row):
                    raise ValueError("有来信正在受理或待人工核对，请暂缓批准")
            if decision == "approved" and json.loads(row["review"]).get("execution_record"):
                # Older V2 reviews may already contain a mixed quote. Recheck the
                # actual price sources before accepting an outstanding decision.
                from email_agent.purchase.facts import conflicting_quote, fresh

                evidence = json.loads(row["review"]).get("evidence", {})
                if any(
                    conflicting_quote(fresh(evidence.get(key, "")))
                    for key in ("amount", "billing_period")
                ):
                    raise ValueError("材料中的报价冲突，请重新审查并核实")
            if decision == "approved" and json.loads(row["review"])["status"] != "ready_for_review":
                raise ValueError("材料尚待补齐")
            db.execute(
                """UPDATE applications SET decision=?, decided_by=?, decided_at=CURRENT_TIMESTAMP,
                          notification_status='pending' WHERE id=?""",
                (decision, manager, application_id),
            )
            decided = dict(row) | {"decision": decision}
            db.execute(
                "UPDATE followups SET state='cancelled',closed_at=CURRENT_TIMESTAMP WHERE application_id=? AND state='draft'",
                (application_id,),
            )
            db.execute(
                "UPDATE followups SET closed_at=CURRENT_TIMESTAMP WHERE application_id=? AND closed_at IS NULL",
                (application_id,),
            )
            notice_id = db.execute(
                """INSERT INTO notification_attempts
                (application_id,actor,recipient,body,state) VALUES(?,?,?,?,'pending')""",
                (application_id, manager, row["sender"], result_notice(decided)),
            ).lastrowid
            record_conversation(db, 'notification_attempt', notice_id, application_id)
        return self.detail(application_id, department)

    def _enqueue_review(self, db, ident):
        if self.model_review:
            db.execute(
                """INSERT OR IGNORE INTO review_jobs(application_id,version)
                SELECT id,version FROM applications WHERE id=?""",
                (ident,),
            )

    def request_recheck(self, ident, department, version):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM applications WHERE id=? AND department=?", (ident, department)
            ).fetchone()
            if row is None:
                raise LookupError("未找到本部门申请")
            job = db.execute(
                "SELECT state FROM review_jobs WHERE application_id=? AND version=?",
                (ident, version),
            ).fetchone()
            if (
                row["version"] != version
                or row["decision"]
                or not job
                or job["state"] not in ("completed", "failed")
            ):
                raise ValueError("申请已更新、已决定或仍在审查")
            db.execute(
                "INSERT INTO revisions VALUES(?,?,?,?)",
                (ident, version, row["materials"], row["review"]),
            )
            db.execute("UPDATE applications SET version=version+1 WHERE id=?", (ident,))
            self._enqueue_review(db, ident)

    def review_snapshot(self, application_id: int, department: str, *, omit_reply=None) -> dict:
        """One authorized database view; close it before any model/network call."""
        from email_agent.procurement_conversation import context, project

        with closing(self.connect()) as db:
            if self.postgres is not None:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            else:
                db.execute("BEGIN")
            recorded = set()
            snapshot = self._detail(db, application_id, department, recorded=recorded)
            view = project(db, application_id, department)
            if recorded:
                view["events"] = [
                    event for event in view["events"] if event["source"] not in recorded
                ]
            if omit_reply:
                # Filter before truncation so acknowledgements cannot evict evidence
                # or change the digest of an execution awaiting recovery.
                view["events"] = [
                    event for event in view["events"]
                    if event["direction"] != "inbound"
                    or event["source"] == f"mail:{snapshot['inbound_key']}"
                    or not omit_reply(event["body"])
                ]
            snapshot["conversation"] = context(view)
            snapshot["sources"] = [entry["body"] for entry in snapshot["mail_history"]]
        from minihermes.ops.procurement import review_equipment, review_subscription

        confirmed = {}
        for body in snapshot["sources"]:
            confirmed.update(equipment_fields(body))
        rule = review_subscription if snapshot["category"] == "software" else review_equipment
        snapshot["confirmed_materials"] = rule(confirmed)["materials"]
        from minihermes.ops.procurement_evidence import needs_reference

        if needs_reference(snapshot):
            snapshot["confirmed_materials"].pop("price_basis", None)
        return snapshot

    def finish_review(self, job, result=None, error=None, *, claim):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute(
                "SELECT result FROM review_jobs WHERE id=? AND application_id=? AND version=? AND state='running'",
                (job["id"], job["application_id"], job["version"]),
            ).fetchone()
            if not active:
                return
            marker = review_marker(claim, job["version"])
            if active["result"] != claim:
                return
            # Historical scripted comparisons have no durable execution or wait.
            durable = result is not None and ("execution" in result or "contract" in marker)
            if durable and result.get("execution") != marker["execution"]:
                raise ValueError("Mismatched review execution")
            row = db.execute(
                "SELECT * FROM applications WHERE id=?", (job["application_id"],)
            ).fetchone()
            if row["version"] != job["version"] or row["decision"]:
                state = "superseded"
                if durable:
                    result["result_version"] = None
                    result["review"]["execution_record"]["result_version"] = None
            elif error:
                state = "failed"
            else:
                state = "completed"
                if durable:
                    reason = "materials" if result["review"]["questions"] else "manager"
                    result["wait"] = {"state": "pending", "reason": reason}
                prior = json.loads(row["review"])
                if prior.get("intake"):
                    if result["materials"] != json.loads(row["materials"]):
                        raise ValueError("IntakeMaterialsChanged")
                    result["review"]["intake"] = prior["intake"]
                if prior.get("withdrawal_requested"):
                    result["review"]["withdrawal_requested"] = True
                    if durable:
                        result["wait"]["reason"] = "manager"
                db.execute(
                    "INSERT INTO revisions VALUES(?,?,?,?)",
                    (row["id"], row["version"], row["materials"], row["review"]),
                )
                db.execute(
                    "UPDATE applications SET materials=?,review=?,version=version+1 WHERE id=?",
                    (json.dumps(result["materials"]), json.dumps(result["review"]), row["id"]),
                )
                db.execute("UPDATE review_jobs SET version=version+1 WHERE id=?", (job["id"],))
                db.execute(
                    "UPDATE followups SET state='cancelled' WHERE application_id=? AND state='draft'",
                    (row["id"],),
                )
            db.execute(
                "UPDATE review_jobs SET state=?,result=?,error=? WHERE id=? AND state='running'",
                (
                    state,
                    json.dumps(result, ensure_ascii=False) if result else claim,
                    error,
                    job["id"],
                ),
            )

    def claim_notification(self, ident, department, manager, attempt_id):
        """Atomically claim the expected pending attempt or retry a confirmed failure."""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            application = db.execute(
                "SELECT * FROM applications WHERE id=? AND department=?", (ident, department)
            ).fetchone()
            if application is None:
                raise LookupError("未找到本部门申请")
            previous = db.execute(
                "SELECT * FROM notification_attempts WHERE application_id=? ORDER BY id DESC LIMIT 1",
                (ident,),
            ).fetchone()
            if (
                not previous
                or previous["id"] != attempt_id
                or previous["state"] not in ("pending", "failed")
            ):
                raise ValueError("发送记录已变化，请查看最新状态；待核实结果须先人工核实")
            if previous["state"] == "failed":
                attempt_id = db.execute(
                    """INSERT INTO notification_attempts
                    (application_id,actor,recipient,body,state) VALUES(?,?,?,?,'unknown')""",
                    (ident, manager, previous["recipient"], previous["body"]),
                ).lastrowid
            else:
                db.execute(
                    "UPDATE notification_attempts SET state='unknown' WHERE id=?", (attempt_id,)
                )
            db.execute(
                "UPDATE notification_attempts SET message_id=? WHERE id=?",
                (make_msgid(domain="audit-agent.local"), attempt_id),
            )
            db.execute("UPDATE applications SET notification_status='unknown' WHERE id=?", (ident,))
            record_conversation(db, 'notification_attempt', attempt_id, ident)
            return dict(
                db.execute(
                    "SELECT * FROM notification_attempts WHERE id=?", (attempt_id,)
                ).fetchone()
            )

    def finish_notification(self, attempt_id, state, receipt):
        if state not in ("sent", "failed", "unknown"):
            raise ValueError("无效发送结果")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            attempt = db.execute(
                "SELECT * FROM notification_attempts WHERE id=?", (attempt_id,)
            ).fetchone()
            if not attempt or attempt["state"] != "unknown" or attempt["verified_at"]:
                return
            db.execute(
                """UPDATE notification_attempts SET state=?,message_id=COALESCE(?,message_id),receipt=?,completed_at=CURRENT_TIMESTAMP
                WHERE id=?""",
                (
                    state,
                    receipt.get("message_id"),
                    json.dumps(receipt, ensure_ascii=False),
                    attempt_id,
                ),
            )
            db.execute(
                "UPDATE applications SET notification_status=? WHERE id=?",
                (state, attempt["application_id"]),
            )

    def verify_notification(self, ident, department, manager, attempt_id, delivered, note):
        if delivered not in ("yes", "no") or not note.strip():
            raise ValueError("请填写核实结果和依据")
        with self.delivery_lock("notification", ident), closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT id FROM applications WHERE id=? AND department=?", (ident, department)
            ).fetchone()
            if row is None:
                raise LookupError("未找到本部门申请")
            latest = db.execute(
                "SELECT * FROM notification_attempts WHERE application_id=? ORDER BY id DESC LIMIT 1",
                (ident,),
            ).fetchone()
            if not latest or latest["id"] != attempt_id or latest["state"] != "unknown":
                raise ValueError("发送记录已变化")
            state = "sent" if delivered == "yes" else "failed"
            db.execute(
                """UPDATE notification_attempts SET state=?,verified_by=?,verification_note=?,
                verified_at=CURRENT_TIMESTAMP WHERE id=?""",
                (state, manager, note.strip(), attempt_id),
            )
            db.execute("UPDATE applications SET notification_status=? WHERE id=?", (state, ident))


def result_notice(record):
    decision = {"approved": "批准", "rejected": "驳回"}[record["decision"]]
    materials = record["materials"]
    if isinstance(materials, str):
        materials = json.loads(materials)
    return f"您的采购申请 #{record['id']}（{materials.get('item') or '采购事项'}）已{decision}。"
