"""Compare redacted historical review summaries to fresh offline Chrome runs."""

import json
from pathlib import Path
import subprocess
import sys

PAIR = Path(__file__).with_name("v2_pair.py")
DATA = PAIR.parents[2] / "data/procurement-acceptance"


def reconcile(history, replay):
    results = []
    events = iter(history)
    for version in ("v1", "v2"):
        tokens = calls = submissions = 0
        while True:
            event = next(events, {})
            if "state" in event and version == "v1":
                break
            if "matches" in event and version == "v2":
                if event["matches"] != dict(application=True, version=True, materials=True, evidence=True):
                    raise ValueError("unverified submission")
                event = next(events, {})
                break
            calls += 1
            if event != dict(version=version, attempt=calls) or calls > 6:
                raise ValueError("unexpected attempt or incomplete history")
            response = next(events, {})
            tokens += response["tokens"]
            submissions += response["tools"].count("submit_review")
        if (event.get("version") != version or event.get("calls") != calls
                or event.get("state") != "completed" or submissions != 1):
            raise ValueError("incomplete review")
        rows = [row for row in replay if row.get("version") == version]
        [review] = [row for row in rows if "state" in row]
        [decision] = [row for row in rows if "browser" in row]
        if any(review[key] != event[key] for key in ("state", "revision", "total")):
            raise ValueError("summary mismatch")
        if decision != dict(version=version, browser=True, deliveries=1):
            raise ValueError("missing browser confirmation or extra delivery")
        results.append(dict(version=version, historical_calls=calls, historical_tokens=tokens,
                            total=event["total"], revision=event["revision"], simulated_deliveries=1))
    if list(events):
        raise ValueError("unexpected trailing history")
    return results


if __name__ == "__main__":
    for sample, flags in [("02", []), ("03-device-retry", ["--device"])]:
        path = DATA / f"v2-pair-{sample}.jsonl"
        history = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
        run = subprocess.run([sys.executable, PAIR, "--browser", *flags], check=True,
                             stdout=subprocess.PIPE, timeout=300)
        replay = [json.loads(line) for line in run.stdout.splitlines() if line.startswith(b"{")]
        print(sample, reconcile(history, replay))
