"""Claude completions the Telegram monitor decided from Claude Code's hooks (#28).

The monitor (claude_ctb) decides when a Claude really finished -- a Stop with
nothing pending, a grace with no newer event -- and publishes that decision to
a small file. The dashboard pushes phones from it instead of re-deriving the
decision from the screen, which mistakes a pause for background tasks for an
end and misses real ends. This package cannot import claude_ctb, so the file
format (claude_ctb/monitoring/claude_completions.py) and the hook-file naming
(claude_hook_state.py) are mirrored here.
"""

import json
import os
import re
from typing import Optional

from .session_input import _pane_query

_COMPLETIONS_DEFAULT = "~/.claude-ops/claude-completions.json"
_HOOK_DIR_DEFAULT = "~/.claude-ops/claude-hook-state"
_CLAUDE_COMM = ("claude", "claude.exe")
_VERSION_COMM = re.compile(r"^\d+\.\d+\.\d+$")   # Claude Code sets its title to its version


def _completions_path() -> str:
    return os.path.expanduser(os.environ.get("CTB_CLAUDE_COMPLETIONS_FILE") or _COMPLETIONS_DEFAULT)


_cache: tuple = (None, None, {})     # (path, mtime_ns, data)


def published() -> dict:
    """{session: entry} the monitor published; {} when absent or unreadable.
    Reloaded only when the file changes."""
    global _cache
    path = _completions_path()
    try:
        st = os.stat(path)
        mtime = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if _cache[0] == path and _cache[1] == mtime:
        return _cache[2]
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    data = data if isinstance(data, dict) else {}
    _cache = (path, mtime, data)
    return data


def _stat(pid: int) -> Optional[list]:
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None


def _is_claude(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/comm") as f:
            comm = f.read().strip()
    except OSError:
        return False
    return comm in _CLAUDE_COMM or bool(_VERSION_COMM.match(comm))


def _managed_pid(pane_pid: int, pids) -> Optional[int]:
    """Which of `pids` (those with a hook file for the pane) is the pane's Claude.

    Mirrors claude_hook_state._pane_claude_pid: the pane's own process if that
    is Claude, else the oldest live direct child of the pane's shell. That
    leaves out an exited Claude and a nested `claude -p` run from a tool.
    """
    if _is_claude(pane_pid):
        return pane_pid if pane_pid in pids else None
    best = None
    for pid in pids:
        fields = _stat(pid)
        try:
            if fields is None or int(fields[1]) != pane_pid:
                continue
            started = int(fields[19])
        except (ValueError, IndexError):
            continue
        if best is None or started < best[0]:
            best = (started, pid)
    return best[1] if best else None


def hook_pid(name: str) -> Optional[int]:
    """Pid of the Claude in this session's pane whose hook decides its completions.

    None when no usable hook file belongs to the Claude running there now, or a
    last Stop that could not say whether work is pending (the monitor then reads
    the screen too, so the dashboard must as well).
    """
    info = (_pane_query(name, "#{pane_id} #{pane_pid}") or "").split()
    if len(info) != 2 or not info[1].isdigit():
        return None
    hook_dir = os.path.expanduser(os.environ.get("CTB_CLAUDE_HOOK_DIR") or _HOOK_DIR_DEFAULT)
    prefix = re.sub(r"\W", "", info[0])
    paths = {}
    try:
        for fname in os.listdir(hook_dir):
            parts = fname.split(".")
            if len(parts) == 3 and parts[0] == prefix and parts[1].isdigit() and parts[2] == "json":
                paths[int(parts[1])] = os.path.join(hook_dir, fname)
    except OSError:
        return None
    pid = _managed_pid(int(info[1]), paths)
    if pid is None:
        return None
    try:
        with open(paths[pid]) as f:
            rec = json.load(f)
        if rec["event"] == "Stop" and not (rec.get("bg_present") is True
                                           and rec.get("crons_present") is True):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return pid
