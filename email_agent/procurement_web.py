"""Local approval portal. Manager records in the roster hold Werkzeug password hashes."""

import argparse
import hmac
import json
import os
import time
import secrets
import smtplib
from datetime import datetime
from pathlib import Path

from flask import Flask, abort, redirect, render_template_string, request, session, url_for
from werkzeug.security import check_password_hash

from email_agent.config import AppConfig
from email_agent.procurement import result_notice
from email_agent.procurement_storage import open_store
from email_agent.sending.smtp import send_email
from email_agent.sending.whitelist import is_allowed


DECISIONS = {"approved": "批准", "rejected": "驳回"}
STATES = {
    "pending": "待发送",
    "unknown": "发送结果待核实",
    "sent": "已发送",
    "failed": "通知发送失败",
    "draft": "待确认",
    "cancelled": "已撤销",
}
REVIEW_STATES = {
    "pending": "待处理",
    "running": "正在审查",
    "completed": "已完成",
    "failed": "未通过",
    "superseded": "已被新版本替代",
}


def notice(record, decision):
    return result_notice(record | {"decision": decision})


def create_app(store, managers, deliver, wait_seconds=48 * 3600):
    if wait_seconds <= 0:
        raise ValueError("补件等待时间须为正数")
    app = Flask(__name__)
    app.secret_key = secrets.token_bytes(32)
    app.config.update(SESSION_COOKIE_SAMESITE="Strict", MAX_CONTENT_LENGTH=8192)

    def page(title, template, **values):
        return render_template_string(
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>{{title}}</title><style>body{font-family:Inter,"Microsoft Yahei",sans-serif;color:#172332;background:#f7f8fa}'
            "main{max-width:960px;margin:2rem auto;padding:1.5rem;background:white;border-radius:12px}"
            "h1{font-size:1.7rem}h2{font-size:1.2rem;margin-top:2rem}dt{font-weight:600;margin-top:.6rem}"
            "button,input{font:inherit;margin:.4rem;padding:.6rem}button{cursor:pointer}button:disabled{cursor:default}"
            "pre{white-space:pre-wrap;overflow-wrap:anywhere;padding:1rem;background:#f2f4f7}details{margin:1rem 0}"
            "form{padding:.6rem;border:1px solid #dce2e8;border-radius:6px;margin:1rem 0}a{color:#155a9c}"
            "</style></head><body><main><h1>{{title}}</h1>" + template + "</main></body></html>",
            title=title,
            states=STATES,
            review_states=REVIEW_STATES,
            decisions=DECISIONS,
            **values,
        )

    @app.before_request
    def authorize():
        session.setdefault("csrf", secrets.token_urlsafe(32))
        if request.method == "POST" and not hmac.compare_digest(
            request.form.get("csrf", "").encode(), session["csrf"].encode()
        ):
            abort(403)
        if request.endpoint != "login" and session.get("manager") not in managers:
            return redirect(url_for("login"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            user = request.form.get("user", "")
            if user not in managers or not check_password_hash(
                managers[user]["password_hash"], request.form.get("password", "")
            ):
                abort(403)
            session.clear()
            session.update(manager=user, csrf=secrets.token_urlsafe(32))
            return redirect(url_for("inbox"))
        return page(
            "负责人登录",
            """<form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}">
            <label>账号 <input name="user" required></label><label>密码 <input type="password" name="password" required></label>
            <button>登录</button></form>""",
        )

    @app.get("/")
    def inbox():
        rows = store.inbox(managers[session["manager"]]["department"])
        return page(
            "部门采购申请",
            """{% for task in manual %}<form method="post" action="/resolve-intake">
            <h2>受理待核对{% if task.ident %} · 申请 #{{task.ident}}{% endif %}</h2>
            <p>{{task.error}} · {{task.body}}</p>
            <input type="hidden" name="csrf" value="{{session.csrf}}">
            <input type="hidden" name="event" value="{{task.event_id}}">
            <input type="hidden" name="attempts" value="{{task.attempts}}">
            <label>核对依据 <input name="reason" required></label>
            <button>已核对，不更改材料并解除本次等待</button></form>{% endfor %}
            <ul>{% for r in rows %}<li>
            <a href="{{url_for('detail', ident=r.id)}}">申请 #{{r.id}}</a> · {{r.sender}} ·
            {{decisions.get(r.decision,'待审批')}} {{states.get(r.notification_status,'')}}</li>
            {% else %}<li>暂无申请</li>{% endfor %}</ul>{% for change in changes %}<form method="post" action="/assign">
            <h2>{{'暂停批准，来信待核对' if change.hold else '补件归属待确认'}}</h2>
            <p>{{change.sender}} · {{change.body}}</p>
            <input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="key" value="{{change.mail_key}}">
            {% for id in change.candidates %}<p><a href="{{url_for('detail',ident=id)}}">查看候选申请 #{{id}}</a>
            <button name="ident" value="{{id}}">{% if change.hold %}已核对，不改材料，解除本次暂停并{% endif %}归入申请 #{{id}}</button></p>{% endfor %}</form>{% endfor %}""",
            rows=rows,
            manual=store.pending_intake(managers[session["manager"]]["department"]),
            changes=store.pending_changes(managers[session["manager"]]["department"]),
        )

    @app.post("/resolve-intake")
    def resolve_intake():
        manager = session["manager"]
        try:
            store.resolve_intake(managers[manager]["department"], manager, request.form["event"],
                                 int(request.form["attempts"]), request.form["reason"])
        except ValueError:
            abort(409)
        return redirect(url_for("inbox"))

    @app.post("/assign")
    def assign():
        try:
            store.assign_change(
                request.form["key"],
                int(request.form["ident"]),
                managers[session["manager"]]["department"],
            )
        except LookupError:
            abort(404)
        except ValueError:
            abort(409)
        return redirect(url_for("inbox"))

    @app.route("/requests/<int:ident>", methods=["GET", "POST"])
    def detail(ident):
        manager = session["manager"]
        dept = managers[manager]["department"]
        try:
            record = store.detail(ident, dept)
            if request.method == "POST":
                if "verify_followup" in request.form:
                    actual = request.form.get("sent_at", "").strip()
                    try:
                        sent_at = datetime.fromisoformat(actual).timestamp() if actual else None
                    except (OSError, OverflowError) as exc:
                        raise ValueError("请填写有效的实际发出时间") from exc
                    store.verify_followup(
                        ident,
                        dept,
                        int(request.form["verify_followup"]),
                        int(request.form["followup_attempt"]),
                        manager,
                        request.form.get("delivered"),
                        request.form.get("note", ""),
                        time.time(),
                        sent_at,
                    )
                    return redirect(url_for("detail", ident=ident))
                if "recheck" in request.form:
                    store.request_recheck(ident, dept, int(request.form["version"]))
                    return redirect(url_for("detail", ident=ident))
                if "followup" in request.form:
                    with store.delivery_lock("followup", int(request.form["followup"])):
                        expected = request.form.get("followup_attempt")
                        draft = store.claim_followup(
                            ident,
                            dept,
                            int(request.form["followup"]),
                            manager,
                            int(expected) if expected else None,
                            wait_seconds,
                        )
                        receipt = {}
                        try:
                            receipt = (
                                deliver(
                                    dict(
                                        record,
                                        mail_kind="补件",
                                        outbound_message_id=draft["message_id"],
                                    ),
                                    draft["body"],
                                )
                                or {}
                            )
                            status = "sent"
                        except (
                            smtplib.SMTPResponseException,
                            smtplib.SMTPRecipientsRefused,
                            PermissionError,
                        ) as exc:
                            receipt = {
                                "error_type": type(exc).__name__,
                                "smtp_code": getattr(exc, "smtp_code", None),
                            }
                            status = "failed"
                        except (OSError, smtplib.SMTPException) as exc:
                            receipt = {"error_type": type(exc).__name__}
                            status = "unknown"
                        store.finish_followup(
                            draft["id"],
                            status,
                            time.time(),
                            wait_seconds,
                            receipt.get("message_id"),
                            attempt_id=draft["attempt_id"],
                            receipt=receipt,
                        )
                        return redirect(url_for("detail", ident=ident))
                if "verify" in request.form:
                    store.verify_notification(
                        ident,
                        dept,
                        manager,
                        int(request.form["attempt"]),
                        request.form["verify"],
                        request.form.get("note", ""),
                    )
                    return redirect(url_for("detail", ident=ident))
                with store.delivery_lock("notification", ident):
                    if "retry" not in request.form:
                        choice = request.form.get("decision")
                        record = store.decide(
                            ident, dept, manager, int(request.form.get("version", "")), choice
                        )
                        attempt_id = record["notification_attempts"][-1]["id"]
                    else:
                        attempt_id = int(request.form["attempt"])
                    attempt = store.claim_notification(ident, dept, manager, attempt_id)
                    receipt = {}
                    try:
                        receipt = (
                            deliver(
                                record | {"outbound_message_id": attempt["message_id"]},
                                attempt["body"],
                            )
                            or {}
                        )
                        state = "sent"
                    except (
                        smtplib.SMTPResponseException,
                        smtplib.SMTPRecipientsRefused,
                        PermissionError,
                    ) as exc:
                        receipt = {
                            "error_type": type(exc).__name__,
                            "smtp_code": getattr(exc, "smtp_code", None),
                        }
                        state = "failed"
                    except (OSError, smtplib.SMTPException) as exc:
                        receipt = {"error_type": type(exc).__name__}
                        state = "unknown"
                    store.finish_notification(attempt["id"], state, receipt)
                    return redirect(url_for("detail", ident=ident))
        except LookupError:
            abort(404)
        except ValueError as exc:
            return page(
                "申请需要重新核对", '<p>{{reason}}</p><a href="">查看最新申请</a>', reason=str(exc)
            ), 409
        return page(
            f"采购申请 #{ident}",
            """<a href="/">部门申请</a><p>申请人 {{r.sender}} · 版本 {{r.version}}</p>
            <dl>{% for k,label in labels.items() if k in r.materials %}<dt>{{label}}</dt><dd>{{r.materials.get(k,'待补充')}}</dd>{% endfor %}</dl>
            {% if r.model_review %}<p>材料审查 {{review_states.get(r.model_review.state,'待核实')}}</p>
            {% if r.model_review.error %}<p>审查未完成，请核对材料和模型配置后重新审查。</p>{% endif %}
            {% if not r.decision and r.model_review.state in ['failed','completed'] %}<form method="post">
            <input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="version" value="{{r.version}}">
            <button name="recheck">重新审查当前材料</button></form>{% endif %}{% endif %}
            {% for alert in r.wait_alerts %}<p>版本 {{alert.version}} 的等待任务需人工核对（{{alert.error}}）。请勿重复审批或发送。</p>{% endfor %}
            {% for old in r.expired_reviews %}
            <details><summary>旧建议已失效 · 输入版本 {{old.input_version}}</summary>
            执行标识 {{old.execution}} · 未写入申请 · 预计总额 {{old.review.estimated_total_cny or '待核实'}} 元
            <p>{{old.review.model_summary}}</p></details>{% endfor %}
            {% if r.intake_pending %}<p>有来信正在受理或待人工核对，暂停批准。</p>{% endif %}
            {% if r.review.withdrawal_requested %}<p>申请人请求撤回，请负责人核对，暂停批准。</p>{% endif %}
            {% if r.review.execution_record %}{% set run=r.review.execution_record %}
            <p>{% if run.model %}模型审查 {{run.model}}{% else %}离线脚本审查{% endif %} · 执行标识 {{run.execution}} · 输入版本 {{run.input_version}} · 结果版本 {{run.result_version}} · 模型请求 {{run.calls}} 次</p>
            <p>工具顺序 {{run.tools|join(' → ')}}</p>{% endif %}
            {% if r.review.model_summary %}<h2>模型审查建议</h2><p>{{r.review.model_summary}}</p>
            {% for field,quote in r.review.evidence.items() %}<p>{{labels.get(field,field)}}原文依据：{{quote}}</p>{% endfor %}{% endif %}
            <p>预计总额 {{r.review.estimated_total_cny or '待核实'}} 元</p><h2>{{r.review.policy_version}}</h2>
            {% for k,v in r.review.clauses.items() %}<p>{{k}} · {{v}}</p>{% endfor %}
            {% for q in r.review.questions %}<p>{{q.question}}（{{q.clause}}）</p>{% endfor %}
            {% for draft in followups %}<p>{{draft.body}} · {{states.get(draft.state,draft.state)}} · 内容版本 {{draft.version}}</p>
            {% for a in draft.attempts %}<p>补件发送第 {{loop.index}} 次 · {{states[a.state]}} · 记录时间 {{a.created_at}} · 发送人 {{a.actor}}</p>
            <p>收件人 {{a.recipient}} · {{a.body}} · 邮件编号 {{a.message_id or '旧记录未保存'}}</p>
            {% if a.verified_by %}<p>核实人 {{a.verified_by}} · {{a.verification_note}} · {{a.verified_at}}</p>{% endif %}{% endfor %}
            {% if draft.state in ['failed','unknown'] and not draft.closed_at and draft.version==r.version and not r.decision %}
            {% set last=draft.attempts[-1] %}<form method="post">
            <input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="followup_attempt" value="{{last.id}}">
            {% if draft.state=='failed' %}<p>补发给 {{last.recipient}}：{{last.body}}</p>
            <button name="followup" value="{{draft.id}}">确认补发补件</button>
            {% else %}<h2>核实补件结果</h2><input type="hidden" name="verify_followup" value="{{draft.id}}">
            <label>核实依据 <input name="note" required></label>
            {% if last.wait_seconds %}<label>实际发出时间（本机时间，确认送达时必填） <input type="datetime-local" name="sent_at" step="1"></label>
            <button name="delivered" value="yes">确认补件已送达</button>
            {% else %}<p>旧记录未保存等待时长，不能推算原截止；如已送达，请保留待核实状态。</p>{% endif %}
            <button name="delivered" value="no">确认补件未送达，允许补发</button>{% endif %}</form>{% endif %}
            {% if draft.state=='draft' and not r.decision %}<form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}">
            <button name="followup" value="{{draft.id}}">{{'发送补件请求' if draft.kind=='request' else '确认发送催办'}}</button></form>{% endif %}{% endfor %}
            {% if r.changes %}<h2>材料变更</h2>{% for k,v in r.changes.items() %}<p>{{labels.get(k,k)}}：{{v[0]}} → {{v[1]}}</p>{% endfor %}{% endif %}
            {% if r.cases %}<h2>本部门已办结同类案例</h2>{% for c in r.cases %}<p><a href="{{url_for('detail',ident=c.id)}}">申请 #{{c.id}}</a> · {{'软件订阅' if c.category=='software' else '办公设备'}} · {{c.purpose}} · {{c.total}} 元 · {{decisions[c.decision]}}</p>{% endfor %}{% endif %}
            {% if r.decision %}<p>已{{decisions[r.decision]}} · {{r.decided_by}} · {{r.decided_at}} · {{states[r.notification_status]}}</p>
            {% set latest=r.notification_attempts[-1] %}
            <h2>发送记录</h2>{% for a in r.notification_attempts %}<p>第 {{loop.index}} 次 · {{states[a.state]}} · {{a.created_at}} · 内容版本 {{r.version}} · 发送人 {{a.actor}}</p>
            <p>收件人 {{a.recipient}} · {{a.body}}</p>
            {% if a.message_id %}<p>邮件编号 {{a.message_id}}</p>{% endif %}
            {% if a.verified_by %}<p>核实人 {{a.verified_by}} · {{a.verification_note}} · {{a.verified_at}}</p>{% endif %}{% endfor %}
            {% if latest.state in ['failed','pending'] %}<form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}">
            <input type="hidden" name="attempt" value="{{latest.id}}"><p>发送内容：{{latest.body}}</p><button name="retry">确认补发通知</button></form>
            {% elif latest.state=='unknown' %}<form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}">
            <input type="hidden" name="attempt" value="{{latest.id}}"><label>请先核对邮箱与发送记录，填写依据 <input name="note" required></label>
            <button name="verify" value="yes">确认已送达</button><button name="verify" value="no">确认未送达，允许补发</button></form>{% endif %}
            {% else %}{% for choice,body in previews.items() %}<form method="post">
            <p>发给 {{r.sender}}：{{body}}</p><input type="hidden" name="csrf" value="{{session.csrf}}">
            <input type="hidden" name="version" value="{{r.version}}"><button name="decision" value="{{choice}}"
            {% if (choice=='approved' and (r.review.questions or r.review.withdrawal_requested or r.intake_pending)) or (r.model_review and r.model_review.state!='completed') %}disabled{% endif %}>{{decisions[choice]}}并通知</button>
            </form>{% endfor %}{% endif %}
            <h2>材料版本历史</h2>{% for v in r.versions %}<details><summary>版本 {{v.version}} · 预计总额 {{v.review.estimated_total_cny or '待核实'}} 元</summary>
            <dl>{% for field,value in v.materials.items() %}<dt>{{labels.get(field,field)}}</dt><dd>{{value}}</dd>{% endfor %}</dl>
            <p>制度 {{v.review.policy_version}}</p>{% if v.review.model_summary %}<p>{{v.review.model_summary}}</p>{% endif %}</details>{% endfor %}
            <h2>收到的申请与补件</h2>{% for mail in r.mail_history %}<details><summary>邮件 {{loop.index}} · {{mail.message_id}}</summary>
            <pre>{{mail.body}}</pre></details>{% else %}<p>此旧记录未保存邮件原文</p>{% endfor %}""",
            r=record,
            followups=store.followups(ident, dept, time.time()),
            previews={c: notice(record, c) for c in DECISIONS},
            labels={
                "item": "采购对象",
                "purpose": "业务用途",
                "spec": "规格",
                "quantity": "数量",
                "amount": "报价",
                "seats": "席位数",
                "months": "订阅月数",
                "billing_period": "计费周期",
                "price_basis": "费用口径",
            },
        )

    return app


def smtp_delivery(cfg):
    from email_agent.procurement_conversation import inbound_message_id
    def deliver(record, body):
        smtp = cfg.smtp
        if smtp is None or not is_allowed(record["sender"], cfg.send_whitelist):
            raise PermissionError("请核对测试邮箱及发件白名单")
        reply = inbound_message_id(record['inbound_key'])
        receipt = send_email(
            host=smtp.host,
            port=smtp.port,
            user=smtp.user,
            password=smtp.password,
            from_addr=smtp.user,
            to=record["sender"],
            subject=f"采购申请 #{record['id']} {record.get('mail_kind', '处理结果')}",
            body=body,
            in_reply_to=reply,
            references=reply,
            message_id=record.get("outbound_message_id"),
        )
        return receipt | {'in_reply_to': reply, 'references': reply}

    return deliver


def main():
    parser = argparse.ArgumentParser(description="本机采购审批页面")
    parser.add_argument("--roster", required=True, type=Path)
    parser.add_argument("--env-file")
    parser.add_argument("--port", type=int, default=8091)
    args = parser.parse_args()
    cfg = AppConfig.from_env(args.env_file)
    roster = json.loads(args.roster.read_text(encoding="utf-8"))
    directory = cfg.data_dir / "procurement"
    directory.mkdir(parents=True, exist_ok=True)
    app = create_app(
        open_store(directory / "applications.sqlite", model_review=True),
        roster["managers"],
        smtp_delivery(cfg),
        wait_seconds=int(os.getenv("PROCUREMENT_WAIT_SECONDS", "172800")),
    )
    app.run(host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
