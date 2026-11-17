"""Claude Code lifecycle hook: records turn starts and stops, for the Telegram monitor.

Registered for UserPromptSubmit and Stop in ~/.claude/settings.json (see
deploy/install-claude-state-hook.sh), as
`/usr/bin/python3 -I -S <copy of this file> || true` with "async": true. It is
stdlib-only (-S: no site-packages), prints nothing and exits 0 whatever
happens: a Stop hook that exits 2 BLOCKS the stop and Claude keeps going, and
anything printed could be read as a decision.

State is one small JSON file per tmux pane and Claude process,
`<pane>.<claude pid>.json` ($TMUX_PANE: hooks inherit the pane's environment),
under ~/.claude-ops/claude-hook-state. The pid in the name ties a file to the
Claude running in the pane now: a restarted Claude writes a new file, and a
nested `claude -p` started from a tool writes its own, which the monitor does
not take for the pane's (its parent is not the pane's shell). Same design as
ctb-dashboard's codex_hook.py.

What the monitor needs from it: when the last turn started and why (a person,
or a background-task wake-up), and whether the last Stop left background tasks
or crons behind -- a Stop with work still pending is a pause, not a completion.
"""

import fcntl
import json
import os
import re
import sys
import tempfile
import time

# Kept in step with claude_ctb/monitoring/claude_hook_state.py; this file cannot import it.
_DEFAULT_DIR = "~/.claude-ops/claude-hook-state"
_CLAUDE_COMM = ("claude", "claude.exe")
_VERSION_COMM = re.compile(r"^\d+\.\d+\.\d+$")   # Claude Code sets its title to its version
_SHELLS = ("sh", "bash", "dash", "zsh")
_LOCK_WAIT_S = 0.2
_SWEEP_AFTER_S = 86400
_BG_KEEP = 5
_DESC_MAX = 80

# Prompts Claude Code submits on its own. <task-notification> is a background
# task finishing (measured); the others are tags it uses for peer-session,
# channel and scheduled messages (not measured -- anything else counts as human).
_TASK_NOTIFICATION = re.compile(r"^\s*<task-notification>")
_OTHER_AUTO = re.compile(
    r"^\s*<(?:channel|teammate-message|cross-session-message|peer-message"
    r"|scheduled-task|cron|loop)\b")


def _comm(pid: int) -> str:
    with open(f"/proc/{pid}/comm") as f:
        return f.read().strip()


def _ppid(pid: int) -> int:
    with open(f"/proc/{pid}/stat") as f:
        # "pid (comm) S ppid ...": comm may hold spaces, so split after the ")".
        return int(f.read().rsplit(")", 1)[1].split()[1])


def _claude_pid() -> int:
    """Pid of the Claude Code process this hook belongs to.

    Claude runs the command through a shell (`... || true`), so it is the
    parent or the grandparent. Only those two are looked at: further up is
    the pane's shell, or -- for a hook of a nested Claude -- the outer Claude.
    Without a Claude-named one, the shell's parent (or the parent, if it is
    not a shell) is taken.
    """
    parent = os.getppid()
    chain = [parent]
    try:
        chain.append(_ppid(parent))
    except (OSError, ValueError, IndexError):
        pass
    comms = {}
    for pid in chain:
        try:
            comms[pid] = _comm(pid)
        except OSError:
            continue
        if comms[pid] in _CLAUDE_COMM or _VERSION_COMM.match(comms[pid]):
            return pid
    if comms.get(parent) in _SHELLS and len(chain) > 1:
        return chain[1]
    return parent


def _origin(prompt) -> str:
    if not isinstance(prompt, str):
        return "human"
    if _TASK_NOTIFICATION.match(prompt):
        return "task-notification"
    if _OTHER_AUTO.match(prompt):
        return "other-auto"
    return "human"


def _lock(lock) -> bool:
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
    """Remove state files over a day old whose Claude is gone, and stale temp files."""
    cutoff = time.time() - _SWEEP_AFTER_S
    for entry in os.scandir(state_dir):
        if entry.name.endswith(".tmp"):
            # Left by a hook killed by its timeout between mkstemp and replace.
            try:
                if entry.stat().st_mtime < cutoff:
                    os.unlink(entry.path)
            except OSError:
                pass
            continue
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


def _tasks(value):
    """(present, count, brief list) for background_tasks / session_crons."""
    if not isinstance(value, list):
        return False, None, []
    brief = []
    for task in value[:_BG_KEEP]:
        if isinstance(task, dict):
            brief.append({"type": str(task.get("type") or "")[:20],
                          "description": str(task.get("description") or "")[:_DESC_MAX]})
    return True, len(value), brief


def _update(data: dict, pane: str) -> None:
    event = data.get("hook_event_name")
    if event not in ("UserPromptSubmit", "Stop"):
        return
    state_dir = os.path.expanduser(os.environ.get("CTB_CLAUDE_HOOK_DIR") or _DEFAULT_DIR)
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    pid = _claude_pid()
    key = "%s.%d" % (re.sub(r"\W", "", pane), pid)
    path = os.path.join(state_dir, key + ".json")

    with open(os.path.join(state_dir, key + ".lock"), "a") as lock:
        if not _lock(lock):
            return
        try:
            with open(path) as f:
                prev = json.load(f)
            if not isinstance(prev, dict):
                prev = {}
        except (OSError, ValueError):
            prev = {}
            _sweep(state_dir)   # a new file: a good moment to drop dead ones

        now = time.time()
        rec = dict(prev)
        rec.update({"pid": pid, "event": event, "t": now,
                    "session_id": data.get("session_id")})
        for k in ("last_start_t", "start_origin", "last_human_t", "last_stop_t",
                  "pending_since_t"):
            rec.setdefault(k, None)

        if event == "UserPromptSubmit":
            origin = _origin(data.get("prompt"))
            rec["last_start_t"] = now
            rec["start_origin"] = origin
            if origin == "human":
                rec["last_human_t"] = now
                rec["pending_since_t"] = None
        else:
            bg_present, bg_count, bg = _tasks(data.get("background_tasks"))
            crons_present, crons_count, _ = _tasks(data.get("session_crons"))
            rec.update({
                "last_stop_t": now,
                "stop_hook_active": data.get("stop_hook_active") is True,
                "bg_present": bg_present, "bg_count": bg_count, "bg": bg,
                "crons_present": crons_present, "crons_count": crons_count,
            })
            if bg_present and crons_present:
                if bg_count or crons_count:
                    rec["pending_since_t"] = rec["pending_since_t"] or now
                else:
                    rec["pending_since_t"] = None

        fd, tmp = tempfile.mkstemp(dir=state_dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(rec, f)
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
        if pane:
            data = json.load(sys.stdin)
            if isinstance(data, dict):
                _update(data, pane)
    except BaseException:  # noqa: BLE001 -- see the module docstring
        pass
    sys.exit(0)


if __name__ == "__main__":
    main()
