"""Exercise the actual subprocess lifecycle without a database or model API."""

import shutil
import subprocess
from unittest.mock import Mock

import pytest

from email_agent.durable import bridge

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="requires Node")


@pytest.mark.parametrize("disconnect", [True, False])
def test_owner_during_node_call(tmp_path, monkeypatch, disconnect):
    monkeypatch.setattr(bridge, "__file__", str(tmp_path / "bridge.py"))
    (tmp_path / "probe.mts").write_text(
        'import { readFileSync } from "node:fs";\n'
        'const value = readFileSync(0, "utf8");\n'
        'setTimeout(() => process.stdout.write(value), 1500);',
        encoding="utf8",
    )
    owner = Mock()
    if disconnect:
        owner.execute.side_effect = [None, ConnectionError("lost")]
    launched = []
    popen = subprocess.Popen

    def start(*args, **kwargs):
        launched.append(popen(*args, **kwargs))
        return launched[-1]

    monkeypatch.setattr(subprocess, "Popen", start)
    payload = {"text": "虚构申请" * 10000}
    if disconnect:
        with pytest.raises(bridge.Interrupted, match="ModelOwnerLost"):
            bridge.invoke("probe.mts", payload, owner=owner)
        assert launched[0].returncode not in (None, 0)
    else:
        assert bridge.invoke("probe.mts", payload, owner=owner) == payload
        assert owner.commit.called
    owner.execute.assert_called_with("SELECT 1")
    assert len(launched) == 1


def test_lost_before_launch(monkeypatch):
    owner = Mock()
    owner.commit.side_effect = ConnectionError("lost")
    launch = Mock()
    monkeypatch.setattr(subprocess, "Popen", launch)
    with pytest.raises(bridge.Interrupted, match="ModelOwnerLost"):
        bridge.invoke("probe.mts", {}, owner=owner)
    launch.assert_not_called()


def test_lost_at_exit(tmp_path, monkeypatch):
    monkeypatch.setattr(bridge, "__file__", str(tmp_path / "bridge.py"))
    (tmp_path / "probe.mts").write_text(
        'import { readFileSync } from "node:fs"; process.stdout.write(readFileSync(0));',
        encoding="utf8",
    )
    # Force completion between checks, even on a slow test host.
    wait = bridge.wait
    monkeypatch.setattr(bridge, "wait", lambda jobs, timeout: wait(jobs, timeout=10))
    owner = Mock()
    owner.commit.side_effect = [None, ConnectionError("lost")]
    with pytest.raises(bridge.Interrupted, match="ModelOwnerLost"):
        bridge.invoke("probe.mts", {"ok": True}, owner=owner)
    assert owner.commit.call_count == 2
