"""Score frozen fictional P1-01 trials. Optional SSH replay has no live provider."""

import os
import argparse
from contextlib import nullcontext
from hashlib import sha256
import json
from pathlib import Path
import subprocess

from email_agent.purchase.intake import INSTRUCTIONS, SUBMIT

PROBES = Path(__file__).resolve().parent
LOGS = PROBES.parents[1] / "data/procurement-acceptance"
FROZEN = {
    "holdout": "abd173c68a0389cfc2f2169ed609a8ea7cd82b0a83f82ba17efb51c2bce79d9f",
    "followup": "9e2dae36b24a1ea50c794c738d9fa0d3dd798de8f8b7123123bca2ce6902cac1",
}
LOG_HASH = "f39885fcfce462258e0eb73c4538fb8aa948e81967ba7a4b44afefe514718fe8"


def replay(proc, index, body, replies):
    # Case 13 uses case 7's open question fixture. Never send labels or logs.
    print(json.dumps([7 if index == 13 else index, body]), file=proc.stdin, flush=True)
    for call, reply in enumerate(replies):
        args = json.loads(proc.stdout.readline())["request"]
        assert args["messages"][0] == dict(role="system", content=INSTRUCTIONS)
        allowed = {t["function"]["name"] for t in args["tools"]}
        tools = []
        for j, tool in enumerate(reply["tools"]):
            fn = tool["function"]
            assert fn["name"] in allowed
            tools.append(dict(id=f"fixture-{call}-{j}", type="function", function=fn))
        print(json.dumps(dict(content="", tool_calls=tools)), file=proc.stdin, flush=True)
    return json.loads(proc.stdout.readline())["result"]


def score(case, replies, result):
    body, intent, expected = case
    proposals = [
        json.loads(tool["function"]["arguments"])
        for reply in replies
        for tool in reply["tools"]
        if tool["function"]["name"] == SUBMIT
    ]
    last = proposals[-1]
    raw = {field["name"]: field["value"] for field in last["fields"]}
    ok = result["state"] == "succeeded"
    accepted = result["proposal"] if ok else None
    if accepted:
        assert accepted == last and accepted["intent_quote"] in body
    fields = accepted["fields"] if accepted else []
    materials = result.get("materials", {})
    written = {f["name"]: materials[f["name"]] for f in fields}
    for field in fields:
        assert field["source"] == "current" and field["quote"] and field["quote"] in body
        assert str(written[field["name"]]) == field["value"]
    return dict(
        calls=len(replies),
        tokens=sum(r["tokens"] for r in replies),
        intent=int(last["intent"] == intent),
        keys=len(expected),
        raw=sum(raw.get(k) == str(v) for k, v in expected.items()),
        written=sum(written.get(k) == v for k, v in expected.items()),
        evidence=len(fields),
        success=int(ok),
        manual=int(not ok),
        budget=int(result["error"] == "BudgetExceeded"),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--replay", action="store_true", help="Use the authorized Ubuntu test fixture"
    )
    options = parser.parse_args()
    cases = []
    for name, digest in FROZEN.items():
        data = (PROBES / f"intake_{name}.json").read_bytes()
        assert sha256(data).hexdigest() == digest
        cases.extend(json.loads(data))
    logs = [(LOGS / f"p101-{i:02}.jsonl").read_bytes() for i in range(1, len(cases) + 1)]
    assert sha256(b"".join(logs)).hexdigest() == LOG_HASH
    command = (
        "cd ~/procurement-upgrade/v2-check.RvLopyKZ/candidate.S9wcR6nR/intake.qgXig02C/v2 && "
        "PYTHONPATH=$PWD:$PWD/../../v2 PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 "
        "PROCUREMENT_PG_TEST_CONFIG=~/procurement-postgres/client.json "
        "~/procurement-upgrade/issue-67-fix/.venv/bin/python -u evals/probes/agent_intake_trial.py"
    )
    session = (
        subprocess.Popen(
            ["ssh", "-T", "-o", "BatchMode=yes", "--", os.environ["PROCUREMENT_TRIAL_SSH_HOST"], command],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf8",
        )
        if options.replay
        else nullcontext()
    )
    rows = []
    with session as proc:
        for i, (case, log) in enumerate(zip(cases, logs, strict=True), 1):
            frames = list(map(json.loads, log.splitlines()))
            replies = frames[1:-1:2]
            assert frames[:-1:2] == [{"call": j + 1} for j in range(len(replies))]
            original = frames[-1]["result"]
            if proc:
                actual = replay(proc, i, case[0], replies)
                assert actual == original, ("Replay mismatch", i, actual)
            row = score(case, replies, original)
            print(
                i,
                original["error"] or "OK",
                row["raw"],
                row["written"],
                row["keys"],
                row["evidence"],
                flush=True,
            )
            rows.append(row)
        if proc:
            print("done", file=proc.stdin, flush=True)
            assert proc.wait(timeout=20) == 0
    for name, group in (("holdout", rows[:10]), ("followup", rows[10:])):
        print(name, {k: sum(row[k] for row in group) for k in group[0]})
    print("PG replays matched:", len(rows) if options.replay else 0)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    main()
