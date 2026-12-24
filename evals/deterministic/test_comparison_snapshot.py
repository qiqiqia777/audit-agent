"""Offline checks for pinned comparison inputs and archive separation."""

import json
from types import SimpleNamespace

import pytest

from evals.integration import test_v2_compare as compare


def test_line_endings_and_missing_input(tmp_path):
    path = tmp_path / "sample.py"
    path.write_bytes(b"abc\r\n")
    original = compare.fingerprint(tmp_path, [path.name])
    path.write_bytes(b"abc\n")
    assert compare.fingerprint(tmp_path, [path.name]) == original
    with pytest.raises(ValueError, match="Missing"):
        compare.fingerprint(tmp_path, ["missing.py"])


@pytest.mark.parametrize("actual", [{}, {"a": "2"}, {"a": "1", "extra": "3"}])
def test_reject_drift(monkeypatch, actual):
    monkeypatch.setattr(compare, "current_inputs", lambda: actual)
    with pytest.raises(ValueError, match="drift"):
        compare.verify_snapshot({"a": "1"})


@pytest.mark.parametrize("drift", [True, False])
def test_archive_after_second_check_only(tmp_path, monkeypatch, drift):
    expected = json.loads(compare.SNAPSHOT.read_text(encoding="utf8"))
    monkeypatch.setattr(compare, "current_inputs", lambda: expected)
    ident = compare.verify_snapshot(expected)
    monkeypatch.setenv("PROCUREMENT_COMPARE_SNAPSHOT", ident)
    monkeypatch.setenv("PROCUREMENT_COMPARE_REPORT_DIR", str(tmp_path))
    monkeypatch.setenv("PROCUREMENT_PG_TEST_CONFIG", "unused")
    monkeypatch.setattr(compare, "validate_report", lambda report: None)

    def child(*args, **kwargs):
        (tmp_path / "observations.json").write_text("{}")
        if drift:
            monkeypatch.setattr(compare, "current_inputs", lambda: {})

    monkeypatch.setattr(compare.subprocess, "run", child)
    config = SimpleNamespace(schema="unused")
    output = tmp_path / ident / "v2.json"
    if drift:
        with pytest.raises(ValueError, match="drift"):
            compare.test_procurement_comparison("v2", config, tmp_path)
        assert not output.exists()
    else:
        compare.test_procurement_comparison("v2", config, tmp_path)
        assert json.loads(output.read_text()) == {"snapshot": ident, "source": f"sha256:{ident}"}
    assert not (tmp_path / "v2.json").exists()
