"""Local pi execution. The job owner supplies a frozen, authorized contract."""

from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import ContextVar
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time

from email_agent.procurement_postgres import connect


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


_guard_fd = ContextVar("model_guard_fd", default=None)


class ModelBusy(BlockingIOError):
    """Another intake or review holds the lock. No job or model call was started."""


@contextmanager
def _local_guard(schema):
    # Linux abstract sockets survive in Node if Python dies or loses PostgreSQL.
    # The last close releases the name without filesystem cleanup.
    if sys.platform != "linux":
        yield
        return
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as guard:
        try:
            guard.bind("\0procurement.model." + schema)
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            raise ModelBusy("A model worker is already active locally") from exc
        token = _guard_fd.set(guard.fileno())
        try:
            yield
        finally:
            _guard_fd.reset(token)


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
            raise ModelBusy("A model worker is already active")
        with _local_guard(config.schema):
            yield owner


class Interrupted(RuntimeError):
    """A restart may resume the exact same request."""


def check_owner(owner):
    if owner is None:
        return  # Offline execution without a PostgreSQL session.
    try:
        owner.execute("SELECT 1")
        owner.commit()
    except Exception as exc:
        raise Interrupted("ModelOwnerLost") from exc


_RUNTIME_SECONDS = 40
_HARD_LIMIT = _RUNTIME_SECONDS + 5


def _exchange(process, data, provider, guarded, validate_tool):
    """Separate protocol frames from stderr and check ownership between calls."""
    def send(message):
        process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        process.stdin.flush()

    guarded(send, data)
    calls = 0
    # Validation is a local tool round trip, not another provider call.
    for _ in range(data["budget"] * 8 + 1):
        line = guarded(process.stdout.readline)
        if not line:
            return ""
        frame = json.loads(line)
        if "execution" in frame:
            return line
        if "validate" in frame and validate_tool is not None:
            guarded(send, validate_tool(frame["validate"]))
            continue
        if calls >= data["budget"]:
            raise ValueError("BudgetExceeded")
        calls += 1
        reply = guarded(provider, frame, data["contract"])
        guarded(send, reply)
    raise ValueError("MissingReceipt")


def invoke(script, data, *, owner=None, provider=None, validate_tool=None):
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node 22.20+ required")
    env = {k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP", "LANG") if k in os.environ}
    payload = json.dumps(data, ensure_ascii=False)
    check_owner(owner)
    fd = _guard_fd.get()
    command = [node, "--experimental-strip-types", str(Path(__file__).with_name(script))]
    limit = _RUNTIME_SECONDS
    if provider is not None:
        command.append("--model-pipe")
        limit += 35 * data["budget"]
    if fd is not None:
        # Linux alarm survives exec and parent death. Keep Node's PID and guard
        # intact so normal cancellation still kills the actual lock holder.
        command = [
            sys.executable, "-I", "-S", "-c",
            "import os,signal,sys; signal.signal(signal.SIGALRM,signal.SIG_DFL); "
            "signal.pthread_sigmask(signal.SIG_UNBLOCK,{signal.SIGALRM}); "
            "signal.alarm(int(sys.argv[1])); os.execv(sys.argv[2],sys.argv[2:])",
            str(_HARD_LIMIT + limit - _RUNTIME_SECONDS), *command,
        ]
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        encoding="utf8",
        env=env,
        pass_fds=() if fd is None else (fd,),
    ) as result, ThreadPoolExecutor(max_workers=1) as pool:
        # Handle subprocess I/O while the claiming thread checks its PG session.
        deadline = time.monotonic() + limit

        def guarded(fn, *args):
            if provider is not None:
                check_owner(owner)
            io = pool.submit(fn, *args)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Interrupted("RuntimeTimeout")
                interval = min(remaining, 0.5) if owner is not None else remaining
                if wait([io], timeout=interval).done:
                    return io.result()
                check_owner(owner)

        try:
            if provider is None:
                stdout, _ = guarded(result.communicate, payload)
            else:
                stdout = _exchange(result, data, provider, guarded, validate_tool)
                result.stdin.close()
                guarded(result.wait)
        finally:
            if result.poll() is None:
                result.kill()
                result.wait()
    check_owner(owner)
    if result.returncode == 72:
        raise ValueError("BudgetExceeded")
    if result.returncode:
        raise Interrupted(f"RuntimeExit{result.returncode}")
    return json.loads(stdout)
