"""Codex lifecycle hook: records what a Codex pane is doing, for the dashboard.

Codex runs this once per registered event (deploy/codex-hooks.json), as
`/usr/bin/python3 -I -S <this file>`, and WAITS for it -- so it is stdlib-only
(-S means no site-packages, and the package is not importable), prints
nothing, and exits 0 whatever happens. A hook that fails or hangs stalls the
agent, which is a worse outcome than a missing state file: the dashboard falls
back to reading the screen.

State is one small JSON file per tmux pane and Codex process,
`<pane>.<codex pid>.json` ($TMUX_PANE: hooks inherit the pane's environment).
The pid in the name is what ties a file to the process running in the pane
now, and keeps a nested `codex exec` or a daemon from clobbering the session
around it. Codex runs hooks concurrently -- two events
have been seen 3.9ms apart -- so each update is a locked read-modify-write, and
a turn that already ended is remembered: PostToolUse of an interrupted turn
can arrive after its Interrupt, and honouring it would pin the pane on
"working" with nothing left to clear it.
"""

import fcntl
import json
import os
import re
import sys
import tempfile
import time

# Kept in step with codex_state.HOOK_DIR_DEFAULT; this file cannot import it.
_DEFAULT_DIR = "~/.claude-ops/codex-hook-state"
_STATE = {
    "UserPromptSubmit": "working", "PreToolUse": "working", "PostToolUse": "working",
    "PermissionRequest": "waiting",
    "Stop": "idle", "Interrupt": "idle", "SessionStart": "idle",
}
_ENDING = ("Stop", "Interrupt")
_REMEMBER_TURNS = 8
_CODEX_COMM = ("codex", "codex-x86_64-un")   # as the kernel cuts the musl build's name
_LOCK_WAIT_S = 0.2
_SWEEP_AFTER_S = 86400


def _codex_pid() -> int:
    """Pid of the Codex process this hook belongs to.

    Codex runs the command through a shell (`... || true`), so the direct
    parent is that shell; the Codex binary is the nearest ancestor named
    codex. Falls back to the direct parent when none is found.
    """
    parent = os.getppid()
    pid = parent
    for _ in range(4):
        try:
            with open(f"/proc/{pid}/comm") as f:
                if f.read().strip() in _CODEX_COMM:
                    return pid
            with open(f"/proc/{pid}/stat") as f:
                # "pid (comm) S ppid ...": comm may hold spaces, so split after the ")".
                pid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
        if pid <= 1:
            break
    return parent


def _lock(lock) -> bool:
    """Take the lock, giving up after a moment: Codex waits for this process."""
    deadline = time.monotonic() + _LOCK_WAIT_S
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)


def _sweep(state_dir: str) -> None:
    """Remove state files over a day old whose Codex is gone."""
    cutoff = time.time() - _SWEEP_AFTER_S
    for entry in os.scandir(state_dir):
        parts = entry.name.split(".")
        if len(parts) != 3 or parts[2] not in ("json", "lock") or not parts[1].isdigit():
            continue
        try:
            if entry.stat().st_mtime >= cutoff:
                continue
            os.kill(int(parts[1]), 0)
        except ProcessLookupError:
            try:
                os.unlink(entry.path)
            except OSError:
                pass
        except OSError:
            continue


def _update(data: dict, pane: str) -> None:
    event = data.get("hook_event_name")
    state_dir = os.path.expanduser(os.environ.get("CTB_CODEX_HOOK_DIR") or _DEFAULT_DIR)
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    pid = _codex_pid()
    key = "%s.%d" % (re.sub(r"\W", "", pane), pid)
    path = os.path.join(state_dir, key + ".json")

    with open(os.path.join(state_dir, key + ".lock"), "a") as lock:
        if not _lock(lock):
            return
        if event == "SessionStart":
            _sweep(state_dir)
        if event == "SessionEnd":
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            return
        state = _STATE.get(event)
        if state is None:
            return
        try:
            with open(path) as f:
                prev = json.load(f)
            if not isinstance(prev, dict):
                prev = {}
        except (OSError, ValueError):
            prev = {}

        turn_id = data.get("turn_id")
        ended = [t for t in prev.get("ended_turns", []) if isinstance(t, str)]
        if state != "idle" and (not turn_id or turn_id in ended):
            return
        if event in _ENDING and turn_id and turn_id not in ended:
            ended.append(turn_id)

        now = time.time()
        record = {
            "state": state, "event": event, "turn_id": turn_id,
            "session_id": data.get("session_id"),
            # Same pid as the file name: the Codex that wrote this.
            "pid": pid, "t": now,
            "ended_turns": ended[-_REMEMBER_TURNS:],
            # Only Stop is a completion; an Interrupt is the user cutting a
            # turn short. last_work_t tells a completion from a later new turn.
            "last_stop_t": now if event == "Stop" else prev.get("last_stop_t"),
            "last_work_t": now if state != "idle" else prev.get("last_work_t"),
        }
        fd, tmp = tempfile.mkstemp(dir=state_dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(record, f)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def main() -> None:
    try:
        pane = os.environ.get("TMUX_PANE")
        data = json.load(sys.stdin)
        if pane and isinstance(data, dict):
            _update(data, pane)
    except BaseException:  # noqa: BLE001 -- see the module docstring
        pass
    sys.exit(0)


if __name__ == "__main__":
    main()
