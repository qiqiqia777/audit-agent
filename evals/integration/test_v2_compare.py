"""Run the same offline experiment against two distinct Python source trees."""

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


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_procurement_comparison(version, config, tmp_path):
    source = ROOT
    if version == "v1":
        source = tmp_path / "baseline"
        bundle = subprocess.check_output(
            ["git", "archive", "--format=zip", BASE, "email_agent", "minihermes", "evals"], cwd=ROOT
        )
        with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
            archive.extractall(source)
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
    report["source"] = (
        BASE
        if version == "v1"
        else subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    )
    validate_report(report)
    if directory := os.getenv("PROCUREMENT_COMPARE_REPORT_DIR"):
        dest = Path(directory)
        dest.mkdir(parents=True, exist_ok=True)
        (dest / f"{version}.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
        )
