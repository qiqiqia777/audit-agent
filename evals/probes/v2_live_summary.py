"""Read-only rollup, never replays paid calls or mail. No addresses or message bodies."""
import json
from pathlib import Path
from hashlib import sha256

from evals.probes.v2_trial import inspect_trial

ROOT = Path("data/procurement-acceptance")


def summarize(sample):
    base = ROOT / ("live-" + sample)
    source = base / "events.jsonl"
    events = list(map(json.loads, source.read_bytes().splitlines()))
    original = json.loads((base / "inbound.json").read_bytes())
    seen = [e for e in events if e.get("inbound") == "verified"]
    assert seen and all((e["tag"], e["body"]) == (original["tag"], original["body"]) for e in seen)
    assert sum(e.get("inbound") == "accepted" for e in events) == 1
    runs = {}
    for version in (["v1", "v2"] if sample == "05" else ["v2"]):
        path = base / (version + ".jsonl")
        assert inspect_trial(path, version) == "verified"
        journal = list(map(json.loads, path.read_bytes().splitlines()))
        assert journal[1]["total"] == "7200.00"
        selected = [e for e in events if e.get("version") == version]
        [link] = [e for e in selected if e.get("postgres") and e.get("chrome")]
        assert (link["foreign"], link["duplicate"], link["notifications"]) == (404, 409, 1)
        [counts] = [e for e in selected if "fields" in e]
        assert counts["fields"] == counts["cited"] == 7
        assert sum(bool(e.get("verified") and e.get("live")) for e in selected) == 1
        runs[version] = dict(revision=journal[1]["revision"], total=journal[1]["total"],
                             fields=7, evidence=7, notification="verified", foreign=404,
                             duplicate=409, journal_sha256=sha256(path.read_bytes()).hexdigest())
    if sample == "06":
        assert [e["stage"] for e in events if "stage" in e] == [
            "followup_reserved", "waiting", "followup_verified", "reply_reserved", "reply_verified"]
    rounds = {}
    for key in (["v1", "v2"] if sample == "05" else ["v2", "v2-reply"]):
        rows = [e for e in events if e.get("version") == key]
        calls = [e for e in rows if "tokens" in e]
        assert 1 <= len(calls) <= 6
        assert [e["attempt"] for e in rows if "attempt" in e] == list(range(1, len(calls)+1))
        rounds[key] = dict(calls=len(calls), tokens=sum(e["tokens"] for e in calls),
                           api_seconds=round(sum(e["seconds"] for e in calls), 3),
                           tools=[e["tools"] for e in calls])
    return dict(events_sha256=sha256(source.read_bytes()).hexdigest(), runs=runs, rounds=rounds)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError
    print(json.dumps({s: summarize(s) for s in ("05", "06")}, indent=2))
