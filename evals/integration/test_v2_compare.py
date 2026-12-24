"""Run the same offline experiment against two distinct Python source trees."""

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

from evals.integration.test_procurement_postgres import config as config
from evals.probes.procurement_score import validate_report

ROOT = Path(__file__).resolve().parents[2]
BASE = "da1a8a9979d460d0c2caaf8ad1bbf1e136645a23"


V2 = "8bc27373aeb2c0fe96d3d2d2471b164efcc7de53"
INPUTS = [
    "email_agent",
    "minihermes",
    "evals/helpers.py",
    "evals/deterministic/test_procurement_model_review.py",
    "evals/integration/test_procurement_consumer.py",
    "evals/deterministic/test_procurement_dependency_scan.py",
    "evals/deterministic/test_imap_poller.py",
]


def verify_inputs():
    # Node resolves installed dependencies relative to execute.mts. Refuse drift
    # in the working tree rather than copying an untracked node_modules bundle.
    subprocess.run(
        ["git", "diff", "--exit-code", "--quiet", V2, "--", *INPUTS], cwd=ROOT, check=True
    )
    assert not subprocess.check_output(
        ["git", "ls-files", "--others", "--exclude-standard", "--", *INPUTS], cwd=ROOT
    )


SNAPSHOT = Path(__file__).with_name("procurement_inputs.json")
SCOPE = [
    *INPUTS,
    "evals/__init__.py",
    "evals/probes/procurement_compare.py",
    "evals/probes/procurement_score.py",
    "evals/integration/test_procurement_postgres.py",
    "evals/integration/test_v2_compare.py",
]


def fingerprint(root, paths):
    result = {}
    for name in sorted(paths):
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Missing or linked input: {name}")
        data = path.read_bytes().replace(b"\r\n", b"\n")
        result[name] = hashlib.sha256(data).hexdigest()
    return result


def current_inputs():
    if subprocess.check_output(
        ["git", "ls-files", "--others", "--exclude-standard", "--", *SCOPE], cwd=ROOT
    ):
        raise ValueError("Untracked comparison input")
    paths = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--", *SCOPE],
        cwd=ROOT,
    ).decode().split("\0")
    return fingerprint(ROOT, filter(None, paths))


def verify_snapshot(expected):
    actual = current_inputs()
    changed = sorted(k for k in actual.keys() | expected.keys() if actual.get(k) != expected.get(k))
    if changed:
        raise ValueError(f"Comparison input drift: {changed}")
    return hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest()


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_procurement_comparison(version, config, tmp_path):
    snapshot = os.getenv("PROCUREMENT_COMPARE_SNAPSHOT")
    if snapshot is not None:
        expected = json.loads(SNAPSHOT.read_text(encoding="utf8"))
        if verify_snapshot(expected) != snapshot:
            raise ValueError("Incorrect comparison snapshot ID")
    source = ROOT
    if version == "v1":
        source = tmp_path / "baseline"
        bundle = subprocess.check_output(
            ["git", "archive", "--format=zip", BASE, "email_agent", "minihermes", "evals"], cwd=ROOT
        )
        with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
            archive.extractall(source)
    elif snapshot is None:
        verify_inputs()
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHON_DOTENV_DISABLED": "1",
        "MINIHERMES_HOME": str(tmp_path / "home"),
    }
    env["PROCUREMENT_PG_TEST_CONFIG"] = str(Path(env["PROCUREMENT_PG_TEST_CONFIG"]).resolve())
    output = tmp_path / "observations.json"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "evals/probes/procurement_compare.py"),
            version,
            config.schema,
            str(output),
        ],
        cwd=source,
        env=env,
        check=True,
        timeout=600,
    )
    report = json.loads(output.read_text(encoding="utf8"))
    if snapshot is not None:
        verify_snapshot(expected)
        report["snapshot"] = snapshot
    elif version == "v2":
        verify_inputs()
    report["source"] = BASE if version == "v1" else (f"sha256:{snapshot}" if snapshot else V2)
    validate_report(report)
    if directory := os.getenv("PROCUREMENT_COMPARE_REPORT_DIR"):
        dest = Path(directory)
        if snapshot:
            dest = dest / snapshot
        dest.mkdir(parents=True, exist_ok=True)
        (dest / f"{version}.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
        )
