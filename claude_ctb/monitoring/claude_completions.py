"""The completions the monitor decided, for the dashboard's phone push (#28).

The monitor decides when a Claude finished (claude_hook_state.decide); the
dashboard pushes to phones but must not re-derive that. So the decision is
published here, at decision time and whatever becomes of the Telegram message:
{session: {"stop_t", "kind": "done"|"cap", "note", "decided_at", "pid", "pane"}}.
stop_t is the decided key (the Stop's time; for a "cap", when the pause began),
so the reader can dedupe on it. ctb-dashboard has its own reader and cannot
import this module; keep the two in step.
"""

import fcntl
import json
import logging
import os
import tempfile
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

DEFAULT_PATH = "~/.claude-ops/claude-completions.json"
_PRUNE_AFTER_S = 86400
_lock = threading.Lock()     # one thread per session publishes


def completions_path() -> str:
    return os.path.expanduser(os.environ.get("CTB_CLAUDE_COMPLETIONS_FILE") or DEFAULT_PATH)


def alive_path() -> str:
    return completions_path() + ".alive"


def touch_alive() -> None:
    """Heartbeat, once per discovery cycle: the dashboard defers to the monitor's
    decisions only while this is fresh, else a dead monitor would silence every
    Claude push. Never raises."""
    path = alive_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a"):
            os.utime(path, None)
    except OSError as e:
        logger.debug(f"Could not touch the monitor heartbeat: {e}")


def publish(session: str, kind: str, stop_t: float, note: str, pid: int,
            pane: str, now: Optional[float] = None) -> None:
    """Record a decided completion. Idempotent for the same (kind, stop_t): the
    decision repeats every poll until it is announced, and decided_at is when
    it was first made. Never raises -- Telegram must not depend on it."""
    now = time.time() if now is None else now
    path = completions_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # The thread lock covers this process; the file lock a second monitor
        # (a stray manual one) racing the same read-modify-write.
        with _lock, open(path + ".lock", "a") as lock_f:
            fcntl.flock(lock_f, fcntl.LOCK_EX)
            try:
                _store(path, {"stop_t": stop_t, "kind": kind, "note": note,
                              "decided_at": now, "pid": pid, "pane": pane}, session, now)
            finally:
                fcntl.flock(lock_f, fcntl.LOCK_UN)
    except (OSError, ValueError, TypeError) as e:
        logger.warning(f"Could not publish Claude completion for {session}: {e}")


def _store(path: str, entry: dict, session: str, now: float) -> None:
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    old = data.get(session)
    if isinstance(old, dict) and old.get("kind") == entry["kind"] and old.get("stop_t") == entry["stop_t"]:
        return
    data[session] = entry
    data = {k: v for k, v in data.items()
            if isinstance(v, dict) and now - (v.get("decided_at") or 0) < _PRUNE_AFTER_S}
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)
