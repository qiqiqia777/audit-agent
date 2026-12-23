"""Authorized, versioned intake for the existing durable inbound consumer."""

from email.utils import parseaddr
import json
from pathlib import Path
import re
import uuid

from email_agent.durable.bridge import digest, check_owner, model_owner
from email_agent.procurement import _delivery_report
from email_agent.procurement_conversation import record
from email_agent.purchase.facts import (
    RULES,
    fresh,
    replies_to_superseded_quote,
    stale_quote_fields,
)
from email_agent.purchase.intake import execute
from email_agent.purchase.proposals import Manual, WRITE


def _references(db, key, meta):
    """Find possible targets. A reference alone never authorizes a mutation."""
    ids = {int(n) for n in re.findall(r"申请\s*[#＃]\s*([0-9]{1,12})", meta.get("subject", ""))}
    direct = re.findall(r"<[^<>\s]+>", meta.get("in_reply_to", ""))
    refs = set(direct + re.findall(r"<[^<>\s]+>", meta.get("references", "")))
    unresolved = False
    prefix = key.split(":", 1)[0] + ":mid:"
    for ref in refs:
        rows = db.execute(
            """
            SELECT application_id FROM conversation_index
            WHERE (source_type='mail' AND source_key IN (?,?))
               OR (source_type='alias' AND source_key=?)
            UNION SELECT f.application_id FROM followups f JOIN followup_attempts t
              ON t.followup_id=f.id WHERE t.message_id=? AND t.state='sent'
            """,
            (prefix + ref, "mid:" + ref, ref, ref),
        ).fetchall()
        targets = {row[0] for row in rows if row[0] is not None}
        if len(targets) != 1:
            unresolved = True
        ids.update(targets)
    return ids, direct, unresolved


def intake_pending(db, application):
    """Protect a decision even before a received message has been claimed."""
    if application["decision"]:
        return False
    pending = db.execute(
        """SELECT e.application_id,e.source_key,m.payload
           FROM inbound_events e JOIN inbound_mail m USING(source_key)
           WHERE e.state!='succeeded' AND (e.application_id=? OR e.application_id IS NULL)""",
        (application["id"],),
    )
    for event in pending:
        if event["application_id"] is not None:
            return True
        meta = json.loads(event["payload"])["metadata"]
        if not isinstance(meta.get("from"), str):
            continue
        if parseaddr(meta["from"])[1].casefold() != application["sender"]:
            continue
        headers = {k: v for k, v in meta.items() if isinstance(v, str)}
        ids, _, _ = _references(db, event["source_key"], headers)
        if application["id"] in ids:
            return True
    return False


def _route(db, key, meta, sender, department):
    """A model can never select a target. Reject conflicting or unresolved references."""
    ids, direct, unresolved = _references(db, key, meta)
    if unresolved:
        raise Manual("UnresolvedReference")
    if len(ids) > 1:
        raise Manual("ConflictingReferences")
    if not ids:
        if re.match(r"(?i)^\s*(?:re|fw|fwd|回复|转发)\s*[:：]", meta["subject"]):
            raise Manual("MissingReference")
        return None, None
    row = db.execute(
        """SELECT * FROM applications WHERE id=? AND department=? AND sender=?
                      AND decision IS NULL""",
        (ids.pop(), department, sender),
    ).fetchone()
    if not row:
        raise Manual("UnavailableTarget")
    question = None
    if len(direct) == 1:
        attempts = db.execute(
            """
            SELECT t.id,t.body,f.version,f.closed_at,f.state,t.state AS sent,t.recipient
            FROM followup_attempts t JOIN followups f ON f.id=t.followup_id
            WHERE f.application_id=? AND t.message_id=?""",
            (row["id"], direct[0]),
        ).fetchall()
        if attempts:
            attempt = attempts[0]
            if (
                len(attempts) != 1
                or attempt["version"] != row["version"]
                or attempt["closed_at"]
                or attempt["recipient"] != sender
                or attempt["sent"] != "sent"
                or attempt["state"] != "sent"
            ):
                raise Manual("ExpiredQuestion")
            question = dict(
                id=attempt["id"],
                body=attempt["body"],
                fields=[q["field"] for q in json.loads(row["review"])["questions"]],
            )
    return row, question


def snapshot(db, key, meta, sender, department):
    row, question = _route(db, key, meta, sender, department)
    current, history = None, []
    if row:
        current = {k: row[k] for k in ("id", "category", "version")}
        current["materials"] = json.loads(row["materials"])
        history = [
            fresh(r[0])[:1000]
            for r in db.execute(
                """SELECT body FROM incoming_changes WHERE applied_to=? AND sender=?
            AND department=? AND patch IS NOT NULL ORDER BY arrival_id DESC LIMIT 5""",
                (row["id"], sender, department),
            ).fetchall()
        ][::-1]
    candidates = (
        []
        if row
        else [
            dict(r)
            for r in db.execute(
                """SELECT id,category,version FROM applications WHERE sender=? AND department=?
        AND decision IS NULL ORDER BY id DESC LIMIT 10""",
                (sender, department),
            ).fetchall()
        ]
    )
    body = fresh(meta.get("email_thread", ""))
    if not body or len(body) > 12000:
        raise Manual("CheckMailBody")
    context = dict(
        body=body,
        subject=meta["subject"],
        application=current,
        candidates=candidates,
        history=history,
        question=question,
    )
    return row, context


def _materials(row, proposal, key, context):
    current = json.loads(row["materials"]) if row else {}
    prior = json.loads(row["review"]) if row else {}
    previous = prior.get("intake", {})
    proof = previous.get("evidence", prior.get("evidence", {})).copy()
    sources = previous.get("sources", {}).copy()
    patch = proposal.fields
    for name in stale_quote_fields(current, patch):
        current.pop(name, None)
        proof.pop(name, None)
        sources.pop(name, None)
    current.update(patch)
    proof.update(proposal.evidence)
    sources.update(dict.fromkeys(patch, key))
    if proposal.question_id:
        for name in patch:
            proof[name] = context["question"]["body"] + "\n回复：" + proposal.evidence[name]
    if set(current) - proof.keys():
        raise Manual("MissingLegacyEvidence")
    report = RULES[proposal.category](current)
    if report["materials"] != current:
        raise Manual("MaterialMismatch")
    report["intake"] = dict(evidence=proof, sources=sources)
    if prior.get("withdrawal_requested"):
        report["withdrawal_requested"] = True
    return current, report


def apply(store, db, key, meta, sender, department, context, proposal):
    row, now = snapshot(db, key, meta, sender, department)
    if now != context:
        raise Manual("IntakeSnapshotChanged")
    ident = row["id"] if row else None
    if proposal.intent == "needs_clarification":
        raise Manual("ClarificationRequested")
    if not row and proposal.intent == "create_request" and context["candidates"]:
        # A threadless correction cannot silently replace or duplicate an open order.
        if re.search("改成|改为|调整|之前|原来|上次|更正", context["body"]):
            raise Manual("PossibleCorrection")
    if db.execute("SELECT 1 FROM original_mail WHERE mail_key=?", (key,)).fetchone():
        raise Manual("DuplicateSource")
    db.execute("INSERT INTO original_mail VALUES(?,?)", (key, meta["email_thread"]))
    refs = re.findall(r"<[^<>\s]+>", meta.get("in_reply_to") or meta.get("references", ""))
    record(db, "mail", key, ident, refs)
    if proposal.intent in WRITE:
        if (
            ident
            and "amount" in proposal.fields
            and replies_to_superseded_quote(db, ident, key, json.loads(row["materials"]))
        ):
            raise Manual("SupersededPrice")
        fields, report = _materials(row, proposal, key, context)
        if not row:
            ident = db.execute(
                """INSERT INTO applications(inbound_key,sender,department,materials,review,category)
                   VALUES(?,?,?,?,?,?)""",
                (
                    key,
                    sender,
                    department,
                    json.dumps(fields),
                    json.dumps(report),
                    proposal.category,
                ),
            ).lastrowid
            record(db, "mail", key, ident)
            store._enqueue_review(db, ident)
            return ident
    if row:
        change = proposal.intent in WRITE or proposal.intent == "request_withdrawal"
        db.execute(
            """INSERT INTO incoming_changes(mail_key,sender,department,patch,candidates,applied_to,body)
                    VALUES(?,?,?,?,?,?,?)""",
            (
                key,
                sender,
                department,
                json.dumps(proposal.fields) if change else None,
                json.dumps([ident]),
                ident,
                meta["email_thread"],
            ),
        )
        if change:
            if proposal.intent == "request_withdrawal":
                fields = json.loads(row["materials"])
                report = json.loads(row["review"])
                report["withdrawal_requested"] = True
            store.revise(db, row, fields, report)
    return ident


class AgentIntake:
    def __init__(self, directory, provider, budget=6):
        if type(budget) is not int or not 1 <= budget <= 12:
            raise ValueError("Invalid intake budget")
        self.directory = Path(directory).resolve()
        self.provider = provider
        self.budget = budget

    def process(self, worker, event, head):
        db = worker.db
        key = head["source_key"]
        meta = event.metadata
        sender = parseaddr(meta.get("from", ""))[1].casefold()
        department = worker.staff.get(sender)
        meta.setdefault("subject", "")
        automatic = meta.get("auto_submitted", "").split(";")[0].strip().lower() in (
            "auto-replied",
            "auto-generated",
        ) or re.match(
            r"(?i)^\s*(?:自动回复|automatic reply|auto-reply|out of office)\s*[:：]",
            meta["subject"],
        )
        if not department or automatic or _delivery_report(meta, sender):
            return None
        # A busy reviewer may still advance another candidate's version.
        # Only bind the first snapshot once this intake owns the model.
        with model_owner(worker.store.postgres) as owner:
            bound = self._bind(db, key, meta, sender, department, head)
            if bound is None:
                return None
            state, context = bound
            try:
                proposal, audit = execute(
                    context, self.provider, owner, self.directory, state["execution"], self.budget
                )
            except Manual:
                raise
            except ValueError as exc:
                code = str(exc)
                raise Manual(
                    code if code in ("BudgetExceeded", "ProviderFailed") else "InvalidExecution"
                ) from exc
            check_owner(owner)
        return (context, proposal, state | audit, sender, department)

    def _bind(self, db, key, meta, sender, department, head):
        with db:
            db.execute("BEGIN IMMEDIATE")
            if meta.get("audit_message_id"):
                marker = meta["audit_message_id"]
                if db.execute(
                    """SELECT 1 FROM notification_attempts WHERE message_id=?
                        UNION ALL SELECT 1 FROM followup_attempts WHERE message_id=?""",
                    (marker, marker),
                ).fetchone():
                    return None
                raise Manual("UnverifiedAlias")
            mid = meta.get("message_id")
            if (
                mid
                and db.execute(
                    """SELECT 1 FROM notification_attempts WHERE message_id=?
                        UNION ALL SELECT 1 FROM followup_attempts WHERE message_id=?""",
                    (mid, mid),
                ).fetchone()
            ):
                return None
            legacy = "mid:" + mid if mid else "uid:" + str(meta.get("uid"))
            if db.execute("SELECT 1 FROM original_mail WHERE mail_key=?", (legacy,)).fetchone():
                raise Manual("LegacySource")
            row, context = snapshot(db, key, meta, sender, department)
            binding = digest(
                [
                    key,
                    sender,
                    department,
                    context,
                    self.provider.model,
                    self.budget,
                    str(self.directory),
                ]
            )
            state = json.loads(head["intake_record"] or "{}")
            if state and not state.get("binding") and state == {"department": department}:
                # Operator retry of an unresolved reference before any execution existed.
                state = {}
            if state and state.get("binding") != binding:
                raise Manual("IntakeSnapshotChanged")
            if not state:
                state = dict(
                    binding=binding,
                    execution=uuid.uuid4().hex,
                    model=self.provider.model,
                    department=department,
                    version=row["version"] if row else None,
                )
                self.directory.mkdir(parents=True, exist_ok=True)
                (self.directory / (state["execution"] + ".sqlite")).touch(exist_ok=False)
                db.execute(
                    "UPDATE inbound_events SET intake_record=?,application_id=? WHERE id=?",
                    (json.dumps(state), row["id"] if row else None, head["id"]),
                )
            elif not (self.directory / (state["execution"] + ".sqlite")).is_file():
                raise Manual("IntakeHistoryMissing")
        return state, context

    def commit(self, worker, event, head, result):
        db = worker.db
        db.execute("BEGIN IMMEDIATE")
        if result is None:
            return worker.store._intake(db, event, worker.staff, source_key=head["source_key"])
        context, proposal, audit, sender, department = result
        ident = apply(
            worker.store,
            db,
            head["source_key"],
            event.metadata,
            sender,
            department,
            context,
            proposal,
        )
        if proposal.query:
            audit["status"] = dict(
                db.execute(
                    "SELECT version,decision FROM applications WHERE id=? AND department=? AND sender=?",
                    (ident, department, sender),
                ).fetchone()
            )
        db.execute(
            "UPDATE inbound_events SET intake_record=? WHERE id=?",
            (json.dumps(audit, ensure_ascii=False), head["id"]),
        )
        return ident
