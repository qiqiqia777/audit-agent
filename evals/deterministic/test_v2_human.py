"""Exercise disposable manager demos without touching the live human session."""

import re

import pytest

from evals.probes.v2_human import build_demo


@pytest.mark.parametrize("decision,label", [("approved", "批准"), ("rejected", "驳回")])
def test_demo_history_and_final_notice(tmp_path, decision, label):
    client = build_demo(tmp_path).test_client()

    def field(html, name):
        return re.search(rf'name="{name}" value="([^"]+)"', html)[1]

    login = client.get("/login").text
    inbox = client.post(
        "/login",
        data=dict(user="demo", password="demo", csrf=field(login, "csrf")),
        follow_redirects=True,
    ).text
    assert "待审批" in inbox
    path = re.search(r'href="(/requests/\d+)"', inbox)[1]
    detail = client.get(path).text
    assert "改成8席" in detail
    for version, total in enumerate(["7200.00"] * 2 + ["11520.00"] * 2, 1):
        assert f"版本 {version} · 预计总额 {total} 元" in detail
    assert re.search(r"<p>制度 [^<]+</p>", detail)
    assert field(detail, "version") == "4"
    data = dict(csrf=field(detail, "csrf"), decision=decision, version="4")
    assert client.post(path, data=dict(data, version="2")).status_code == 409
    assert client.post(path, data=data).status_code == 302
    assert client.post(path, data=data).status_code == 409
    final = client.get(path).text
    assert 'name="decision"' not in final
    assert "第 1 次" in final and "第 2 次" not in final
    for page in (final, client.get("/").text):
        assert "通知仅模拟，不会发信" in page
        assert label in page and "已发送" in page


def test_demo_requires_v2_claim(tmp_path, monkeypatch):
    from email_agent.procurement import ProcurementStore

    finish = ProcurementStore.finish_review
    claims = []

    def checked_finish(self, *args, claim=None, **kwargs):
        import json

        marker = json.loads(claim)
        assert marker["executor"] == "pi" and marker["owner"]
        claims.append(marker["execution"])
        return finish(self, *args, claim=claim, **kwargs)

    monkeypatch.setattr(ProcurementStore, "finish_review", checked_finish)
    build_demo(tmp_path)
    assert len(set(claims)) == len(claims) == 2
