def test_unprefixed_routing(tmp_path):
    from email_agent.procurement import ProcurementStore
    from evals.integration.test_procurement_consumer import STAFF, mail

    store = ProcurementStore(tmp_path / "test.sqlite", model_review=True, v2_intake=True)
    for i, body in enumerate(
        [
            "不想加三个账号",
            "想加三个账号吗？",
            "已购买三个账号",
            "购买账号审批到哪了",
            "改成8席",
            "收到",
        ]
    ):
        assert store.intake(mail(f"<{i}@test>", body, "讨论"), STAFF) is None
    assert not store.inbox("design")
    event = mail("<new@test>", "设计组下个月想加三个账号", "账号需求")
    ident = store.intake(event, STAFF)
    assert ident and store.intake(event, STAFF) == ident
    assert store.detail(ident, "design")["materials"] == {"seats": 3}


def test_passive_replies_preserve_wait_and_review(tmp_path):
    from email_agent.procurement import ProcurementStore
    from evals.integration.test_procurement_consumer import STAFF, mail

    store = ProcurementStore(tmp_path / "wait.sqlite", v2_intake=True)
    ident = store.intake(mail("<app@test>", "想加三个账号", "账号需求"), STAFF)
    [draft] = store.followups(ident, "design", 0)
    store.claim_followup(ident, "design", draft["id"])
    store.finish_followup(draft["id"], "sent", 100, 3600)
    before = store.detail(ident, "design")
    for i, body in enumerate(["收到", "明天给报价单", "审批到哪了？", "明天补。\n> 改成8席"]):
        event = mail(f"<ack{i}@test>", body, "Re: 账号需求", reply="<app@test>")
        assert store.intake(event, STAFF) == store.intake(event, STAFF) == ident
    auto = mail("<away@test>", "改成8席", "Automatic reply: 账号需求", reply="<app@test>")
    assert store.intake(auto, STAFF) == ident
    after = store.detail(ident, "design")
    assert after["version"] == before["version"]
    assert after["materials"] == before["materials"]
    assert len(after["mail_history"]) == len(before["mail_history"]) + 5
    [sent] = store.followups(ident, "design", 3699)
    assert sent["closed_at"] is None and sent["due_at"] == 3700
    assert len(store.followups(ident, "design", 3700)) == 2
    change = mail("<edit@test>", "改成8席，另外审批到哪了", "Re: 账号需求", reply="<ack0@test>")
    assert store.intake(change, STAFF) == ident
    assert store.detail(ident, "design")["version"] == before["version"] + 1


def test_acknowledgements_keep_bound_contract(tmp_path):
    from contextlib import closing

    from email_agent.procurement import ProcurementStore
    from email_agent.purchase.facts import passive_reply
    from email_agent.purchase.review import contract
    from evals.integration.test_procurement_consumer import STAFF, mail

    store = ProcurementStore(tmp_path / "review.sqlite", model_review=True, v2_intake=True)
    ident = store.intake(mail("<first@test>", "想加三个账号", "账号需求"), STAFF)

    def current():
        return contract(store.review_snapshot(ident, "design", omit_reply=passive_reply))

    bound = current()
    for i in range(22):
        store.intake(mail(f"<note{i}@test>", "收到", "回复", reply="<first@test>"), STAFF)
    assert current() == bound
    assert len(store.conversation(ident, "design")["events"]) == 23
    with closing(store.connect()) as db:
        assert db.execute("SELECT count(*) FROM review_jobs").fetchone()[0] == 1


def test_auto_replies_survive_manual_assignment_and_restart(tmp_path):
    from email_agent.procurement import ProcurementStore
    from email_agent.purchase.facts import passive_reply
    from email_agent.purchase.review import contract
    from evals.integration.test_procurement_consumer import STAFF, mail

    path = tmp_path / "auto.sqlite"
    store = ProcurementStore(path, model_review=True, v2_intake=True)
    first = store.intake(mail("<a@test>", "想加三个账号", "账号需求"), STAFF)
    second = store.intake(mail("<b@test>", "想加五个账号", "账号需求"), STAFF)

    def snapshot():
        return contract(store.review_snapshot(first, "design", omit_reply=passive_reply))

    before = snapshot()
    auto = mail("<auto@test>", "改成8席", "Re: 账号需求", reply="<a@test>")
    auto.metadata["auto_submitted"] = "Auto-Replied; owner=demo"
    assert store.intake(auto, STAFF) == first
    assert snapshot() == before
    conflict = mail("<ooo@test>", "撤回申请", f"自动回复：申请 #{second}", reply="<a@test>")
    assert store.intake(conflict, STAFF) is None
    [pending] = store.pending_changes("design")
    store = ProcurementStore(path, model_review=True)
    store.assign_change(pending["mail_key"], first, "design")
    assert snapshot() == before
    assert len(store.detail(first, "design")["mail_history"]) == 3
    store.v2_intake = True
    human = mail("<human@test>", "改成8席", "Re: 自动回复：申请", reply="<a@test>")
    human.metadata["auto_submitted"] = "no"
    assert store.intake(human, STAFF) == first
    assert snapshot() != before


def test_delivery_report_requires_one_outbound_attempt(tmp_path):
    from contextlib import closing

    from email_agent.procurement import ProcurementStore
    from evals.integration.test_procurement_consumer import STAFF, mail

    store = ProcurementStore(tmp_path / "dsn.sqlite", v2_intake=True)
    ident = store.intake(mail("<app@test>", "想加三个账号", "账号需求"), STAFF)
    [draft] = store.followups(ident, "design", 0)
    mid = store.claim_followup(ident, "design", draft["id"])["message_id"]
    store.finish_followup(draft["id"], "sent", 100, 3600)
    before = store.detail(ident, "design")
    fake = mail("<fake@test>", "改成8席", f"退信：申请 #{ident}", reply="<app@test>")
    assert store.intake(fake, STAFF) is None
    report = mail("<dsn@test>", "改成8席", "Report", reply=mid)
    report.metadata.update(
        {
            "from": "mailer@example.invalid",
            "content_type": 'multipart/report; report-type="delivery-status"',
        }
    )
    assert store.intake(report, STAFF) == store.intake(report, STAFF) == ident
    assert store.detail(ident, "design") == before
    [sent] = store.followups(ident, "design", 3699)
    assert sent["state"] == "sent" and sent["due_at"] == 3700 and sent["closed_at"] is None
    with closing(store.connect()) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM conversation_index WHERE source_type='delivery_report' AND application_id=?",
                (ident,),
            ).fetchone()[0]
            == 1
        )
    embedded = mail("<embedded@test>", "改成8席", "退信")
    embedded.metadata["dsn_original_ids"] = [mid]
    assert store.intake(embedded, STAFF) == ident
    conflict = mail("<conflict@test>", "改成8席", "退信", reply=mid)
    conflict.metadata["dsn_original_ids"] = ["<other@test>"]
    assert store.intake(conflict, STAFF) is None
    assert store.detail(ident, "design") == before


def test_status_questions_do_not_supply_facts(tmp_path):
    from email_agent.procurement import ProcurementStore
    from email_agent.purchase.facts import interpret, passive_reply
    from evals.integration.test_procurement_consumer import STAFF, mail

    store = ProcurementStore(tmp_path / "query.sqlite", v2_intake=True)
    ident = store.intake(mail("<request@test>", "想加三个账号", "账号需求"), STAFF)
    before = store.detail(ident, "design")
    for i, body in enumerate(
        [
            "请问 8 席的申请审批进度如何？",
            "审批结果出来了吗？",
            "我的申请审批到哪一步了？\n> 改成8席",
            "请问进度怎么样了？",
        ]
    ):
        event = mail(f"<query{i}@test>", body, "回复", reply="<request@test>")
        assert store.intake(event, STAFF) == ident
        after = store.detail(ident, "design")
        assert after["version"] == before["version"]
        assert after["materials"] == {"seats": 3}
        action = interpret(body, "software")
        assert action.query and not action.fields
    for body in [
        "撤回，审批进度如何？",
        "审批结果出来了吗？改成8席",
        "报价改成800元，审批到哪了？",
    ]:
        assert not passive_reply(body)


def test_trailing_status_question_is_separate_from_correction():
    from email_agent.purchase.facts import interpret

    for correction, expected in [
        ("报价800元", {"amount": "800"}),
        ("产品是 Figma", {"item": "Figma"}),
        ("改成8席", {"seats": 8}),
    ]:
        action = interpret(correction + "，另外审批结果出来了吗？", "software")
        assert action.query and action.fields == expected
    assert interpret("报价800元吗，另外审批到哪了？", "software").action == "clarify"


def test_leading_status_question_does_not_supply_seats_or_mask_price():
    from email_agent.purchase.facts import interpret

    for prefix in ["请问 8 席的申请审批进度如何？", "审批结果出来了吗，", "审批到哪了？\n"]:
        action = interpret(prefix + "报价800元", "software")
        assert action.query and action.fields == {"amount": "800"}
        assert interpret(prefix + "报价800元吗？", "software").action == "clarify"
    action = interpret("8席的申请审批进度如何？改成5席", "software")
    assert action.query and action.fields == {"seats": 5}


def test_mixed_status_reply_preserves_previous_seat_evidence():
    from email_agent.purchase.review import facts

    original = "想加三个账号"
    reply = "8席的申请审批进度如何？报价800元"
    materials, evidence = facts(
        {
            "category": "software",
            "mail_history": [{"body": original}, {"body": reply}],
        }
    )
    assert materials == {"seats": 3, "amount": "800"}
    assert evidence == {"seats": original, "amount": reply}


def test_uncertain_change_and_withdrawal(tmp_path):
    import pytest
    from email_agent.procurement import ProcurementStore
    from evals.integration.test_procurement_consumer import STAFF, mail

    store = ProcurementStore(tmp_path / "withdraw.sqlite", v2_intake=True)
    ident = store.intake(mail("<first@test>"), STAFF)
    for i, body in enumerate(["能改成 8 席吗？", "不是每席位每月120元吗？"]):
        store.intake(mail(f"<question{i}@test>", body, "回复", reply="<first@test>"), STAFF)
    row = store.detail(ident, "design")
    assert row["version"] == 1 and row["materials"]["seats"] == 5
    store.intake(mail("<withdraw@test>", "这笔先取消", "回复", reply="<first@test>"), STAFF)
    store.intake(mail("<edit@test>", "改成8席", "回复", reply="<first@test>"), STAFF)
    row = store.detail(ident, "design")
    assert row["review"]["withdrawal_requested"] and row["decision"] is None
    with pytest.raises(ValueError, match="撤回"):
        store.decide(ident, "design", "boss", row["version"], "approved")


def test_denied_price_cannot_be_restored_by_basis(tmp_path):
    from email_agent.procurement import ProcurementStore
    from email_agent.purchase.review import facts
    from evals.integration.test_procurement_consumer import STAFF, mail

    store = ProcurementStore(tmp_path / "prices.sqlite", v2_intake=True)
    ident = store.intake(mail("<first@test>"), STAFF)
    for i, body in enumerate(["不是每席位每月120元", "费用口径：每席"]):
        store.intake(mail(f"<edit{i}@test>", body, "回复", reply="<first@test>"), STAFF)
    assert "amount" not in store.detail(ident, "design")["materials"]
    fields, quotes = facts(store.review_snapshot(ident, "design"))
    assert "amount" not in fields and "amount" not in quotes


def test_recheck_keeps_withdrawal_on_http_page(tmp_path):
    from evals.legacy_review import claim_fixture
    from email_agent.procurement import ProcurementStore
    from email_agent.procurement_web import create_app
    from werkzeug.security import generate_password_hash
    from evals.integration.test_procurement_consumer import STAFF, mail

    store = ProcurementStore(tmp_path / "hold.sqlite", v2_intake=True, model_review=True)
    ident = store.intake(mail("<first@test>"), STAFF)
    store.intake(mail("<hold@test>", "这笔先取消", "回复", reply="<first@test>"), STAFF)
    assert claim_fixture(store)["skip"]
    work = claim_fixture(store)
    row = store.detail(ident, "design")
    proposal = row["review"].copy()
    proposal.pop("withdrawal_requested")
    store.finish_review(work["job"], dict(materials=row["materials"], review=proposal),
                        claim=work["marker"])
    sent = []
    client = create_app(
        store,
        {"boss": dict(department="design", password_hash=generate_password_hash("demo"))},
        lambda *a: sent.append(a),
    ).test_client()
    client.get("/login")
    with client.session_transaction() as session:
        csrf = session["csrf"]
    assert (
        client.post("/login", data=dict(user="boss", password="demo", csrf=csrf)).status_code == 302
    )
    path = f"/requests/{ident}"
    assert "申请人请求撤回" in client.get(path).text
    with client.session_transaction() as session:
        form = dict(csrf=session["csrf"], decision="approved", version=row["version"] + 1)
    assert client.post(path, data=form).status_code == 409
    assert not sent and store.detail(ident, "design")["decision"] is None


def test_subscription_item_from_explicit_request():
    from email_agent.purchase.facts import interpret

    sentence = "申请订阅设计软件用于出图，需要5个席位，订阅12个月，每席位每月120元。"
    action = interpret(sentence, "software")
    assert action.fields["item"] == "设计软件"
    assert action.fields["purpose"] == "出图"
    assert action.fields["amount"] == "120"
    assert interpret("申请订阅建模软件用于制图").fields["item"] == "建模软件"
    for body in (
        "不申请订阅设计软件用于出图",
        "申请订阅设计软件或绘图软件用于出图",
        "申请订阅设计软件用于出图，产品是其他软件",
        "申请订阅设计软件用于出图，申请订阅建模软件用于制图",
        "申请订阅设计软件用于出图吗？",
    ):
        assert "item" not in interpret(body, "software").fields
