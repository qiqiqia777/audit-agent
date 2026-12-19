"""Local pi execution. The job owner supplies a frozen, authorized contract."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

from email_agent.procurement_postgres import connect


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


@contextmanager
def model_owner(config):
    if not config:
        raise ValueError("V2 requires PostgreSQL")
    with connect(config) as owner:
        locked = owner.execute(
            "SELECT pg_try_advisory_lock(hashtext(current_database()),hashtext(%s))",
            ("model:" + config.schema,),
        ).fetchone()[0]
        owner.commit()
        if not locked:
            raise BlockingIOError("A model worker is already active")
        yield owner


class Interrupted(RuntimeError):
    """A restart may resume the exact same request."""


def invoke(script, data):
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node 22.20+ required")
    env = {k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP", "LANG") if k in os.environ}
    try:
        result = subprocess.run(
            [node, "--experimental-strip-types", str(Path(__file__).with_name(script))],
            input=json.dumps(data, ensure_ascii=False),
            encoding="utf8",
            capture_output=True,
            env=env,
            timeout=40,
        )
    except subprocess.TimeoutExpired as exc:
        raise Interrupted("RuntimeTimeout") from exc
    if result.returncode == 72:
        raise ValueError("BudgetExceeded")
    if result.returncode:
        raise Interrupted(f"RuntimeExit{result.returncode}")
    return json.loads(result.stdout)
