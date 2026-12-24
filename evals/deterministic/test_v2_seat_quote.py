import pytest

from email_agent.procurement import ProcurementStore
from email_agent.purchase.review import facts
from evals.integration.test_procurement_consumer import STAFF, mail


@pytest.mark.parametrize(
    "scope, edit, total",
    [
        ("全部席位合计", "改成8席", None),
        ("全部席位合计", "改成5席", "1440.00"),
        ("每席位", "改成8席", "11520.00"),
        ("全部席位合计", "改成8席，全部席位合计每月120元", "1440.00"),
    ],
)
def test_seat_revision(tmp_path, scope, edit, total):
    store = ProcurementStore(tmp_path / "seat.sqlite", v2_intake=True)
    body = f"申请订阅星云软件用于制图，5席，期限12个月，{scope}每月120元"
    ident = store.intake(mail("<start@test>", body, "软件订阅申请"), STAFF)
    before = store.detail(ident, "design")
    initial = "1440.00" if scope == "全部席位合计" else "7200.00"
    assert before["review"]["estimated_total_cny"] == initial
    store.intake(mail("<edit@test>", edit, "回复", reply="<start@test>"), STAFF)
    row = store.detail(ident, "design")
    fields, proof = facts(store.review_snapshot(ident, "design"))
    assert row["materials"] == fields
    assert row["review"]["estimated_total_cny"] == total
    if total is None:
        assert not {"amount", "price_basis"}.intersection(set(fields) | set(proof))
        assert row["review"]["status"] == "needs_clarification"
    else:
        assert proof["amount"] == proof["price_basis"] == (edit if "元" in edit else body)
    assert row["decision"] is None and not row["notification_attempts"]
