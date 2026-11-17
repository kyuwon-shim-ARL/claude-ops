"""What claude_ctb/hooks/claude_state_hook.py recorded for a pane, and whether it is a completion.

The screen cannot tell a finished turn from a pause: a pane with a live agent
panel repaints every few seconds and never settles, a tool transition looks
idle for a moment, and a turn that ended with background tasks still running
is woken up again by their <task-notification>. The Stop hook knows: it fires
once per finished turn and says whether background tasks or crons are left.

A completion is a Stop that left nothing pending (both lists present and
empty), followed by GRACE seconds with no newer Stop or prompt, during which
the screen never read WORKING. The last part matters: a Stop that a Stop hook
blocks (ralph, OMC persistent mode) is followed by a continuation that fires
no UserPromptSubmit, and that continuation may run far longer than GRACE
before its own Stop. Nothing in the hook file shows it -- only the screen
reading WORKING after the Stop does (as it also does for a prompt whose
UserPromptSubmit write was lost or landed out of order). stop_hook_active is
recorded for diagnostics only. A Stop with work pending is a pause; if the
pause outlasts CAP seconds with no new turn, it is announced once anyway, so a
long-lived background job cannot swallow the alert forever. A Stop whose lists
are absent (Claude could not reach its task registry) decides nothing: the
caller uses the screen.
"""

import glob
import json
import os
import re
from dataclasses import dataclass
from typing import Optional

# Same default as claude_state_hook.py, which runs without this package.
HOOK_DIR_DEFAULT = "~/.claude-ops/claude-hook-state"


# The screen reading WORKING this long after a Stop means work went on after it.
# Not small: the monitor's screen reading lags the real end of a turn. Live
# 2026-11-17 (claude_e2e28) it read WORKING 11 s after the Stop was written --
# polling interval plus the analyzer's own hold -- and a 3 s slack threw that
# real completion away. A blocked Stop's continuation that outlives the grace
# still reads WORKING well past this.
def supersede_slack_s() -> float:
    return float(os.environ.get("CTB_CLAUDE_SUPERSEDE_SLACK_S", "30"))

_CLAUDE_COMM = ("claude", "claude.exe")
_VERSION_COMM = re.compile(r"^\d+\.\d+\.\d+$")   # Claude Code sets its title to its version


def grace_s() -> float:
    return float(os.environ.get("CTB_CLAUDE_DONE_GRACE_S", "45"))


def cap_s() -> float:
    return float(os.environ.get("CTB_CLAUDE_PENDING_CAP_S", "1800"))


@dataclass(frozen=True)
class HookRecord:
    pid: int
    event: str                       # "UserPromptSubmit" | "Stop"
    t: float
    last_start_t: Optional[float]
    last_stop_t: Optional[float]
    stop_hook_active: bool           # diagnostics only; not part of the decision
    bg_present: bool
    bg_count: Optional[int]
    bg: tuple                        # ((type, description), ...)
    crons_present: bool
    crons_count: Optional[int]
    pending_since_t: Optional[float]

    @property
    def stopped(self) -> bool:
        """Is the last thing that happened a Stop?"""
        return self.event == "Stop" and self.last_stop_t is not None

    @property
    def stop_unknown(self) -> bool:
        """A Stop that cannot say whether work is pending."""
        return self.stopped and not (self.bg_present and self.crons_present)

    @property
    def pending(self) -> int:
        return (self.bg_count or 0) + (self.crons_count or 0)


def _num(v) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def read_record(path: str) -> Optional[HookRecord]:
    """The record in `path`, if well formed and written by the pid its name says."""
    try:
        with open(path) as f:
            rec = json.load(f)
        pid = rec["pid"]
        if (not isinstance(pid, int) or not path.endswith(".%d.json" % pid)
                or rec.get("event") not in ("UserPromptSubmit", "Stop")):
            return None
        bg = tuple((str(b.get("type", "")), str(b.get("description", "")))
                   for b in rec.get("bg") or () if isinstance(b, dict))
        bg_count, crons_count = rec.get("bg_count"), rec.get("crons_count")
        return HookRecord(
            pid=pid, event=rec["event"], t=float(rec["t"]),
            last_start_t=_num(rec.get("last_start_t")),
            last_stop_t=_num(rec.get("last_stop_t")),
            stop_hook_active=rec.get("stop_hook_active") is True,
            bg_present=rec.get("bg_present") is True,
            bg_count=bg_count if isinstance(bg_count, int) else None,
            bg=bg,
            crons_present=rec.get("crons_present") is True,
            crons_count=crons_count if isinstance(crons_count, int) else None,
            pending_since_t=_num(rec.get("pending_since_t")))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _stat(pid: int) -> Optional[list]:
    """Fields of /proc/<pid>/stat after the comm: [state, ppid, ...]."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            # "pid (comm) S ppid ...": comm may hold spaces, so split after the ")".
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


def _pane_claude_pid(pane_pid: int, pids) -> Optional[int]:
    """Which of `pids` (those with a hook file for the pane) is the pane's Claude.

    If the pane's process is Claude itself, only it: a nested `claude -p` it
    exec'd from a tool is its direct child. Otherwise the oldest live direct
    child of the pane's shell -- a nested Claude is younger than the one it
    runs under, and a Claude that has exited is not alive.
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


def find_current(panes, state_dir: Optional[str] = None) -> Optional[HookRecord]:
    """The record of the Claude running in one of `panes` [(pane_id, pane_pid), ...].

    The file name carries the pid that wrote it; see _pane_claude_pid for
    which pid counts. That leaves out a Claude that has exited (a restart
    starts a new file) and a nested `claude -p` run from a tool, whose hooks
    see the same $TMUX_PANE.
    """
    state_dir = os.path.expanduser(
        state_dir or os.environ.get("CTB_CLAUDE_HOOK_DIR") or HOOK_DIR_DEFAULT)
    best = None
    for pane_id, pane_pid in panes:
        pattern = os.path.join(state_dir, "%s.*.json" % re.sub(r"\W", "", pane_id))
        paths = {}
        for path in glob.glob(pattern):
            pid_part = os.path.basename(path).split(".")[1]
            if pid_part.isdigit():
                paths[int(pid_part)] = path
        pid = _pane_claude_pid(pane_pid, paths)
        rec = read_record(paths[pid]) if pid is not None else None
        if rec is not None and (best is None or rec.t > best.t):
            best = rec
    return best


def decide(rec: HookRecord, now: float, handled: dict,
           working_seen_at: Optional[float] = None):
    """("done" | "cap", key, note) if `rec` is an unannounced completion, else None.

    `handled` holds the keys already announced: {"stop_t": ..., "cap_t": ...}.
    `working_seen_at` is the last time the screen read WORKING; the caller has
    made sure it does not read WORKING now.
    """
    # stop_hook_active is not consulted: it only says an earlier Stop was
    # blocked and continued. A blocked Stop does not end the turn -- the
    # continuation ends in a later Stop -- so the grace already tells
    # "continued" from "done", and the last real Stop of a persistent-mode
    # (ralph) run carries the flag set.
    if not rec.stopped or rec.stop_unknown:
        return None
    if working_seen_at is not None and working_seen_at > rec.last_stop_t + supersede_slack_s():
        return None     # work went on after this Stop: a blocked Stop's continuation
    if not rec.pending:
        if now - rec.last_stop_t < grace_s() or handled.get("stop_t") == rec.last_stop_t:
            return None
        return "done", rec.last_stop_t, ""
    since = rec.pending_since_t or rec.last_stop_t
    if now - since < cap_s() or handled.get("cap_t") == since:
        return None
    parts = []
    if rec.bg_count:
        # Letters, digits and '-' only: this goes into a legacy-Markdown message.
        kinds = sorted({re.sub(r"[^A-Za-z0-9-]", "", k) for k, _ in rec.bg} - {""})
        parts.append("백그라운드 작업 %d개 실행 중" % rec.bg_count
                     + (" (%s)" % ", ".join(kinds) if kinds else ""))
    if rec.crons_count:
        parts.append("예약 작업 %d개" % rec.crons_count)
    note = "⏳ %s — %d분째 대기" % (" · ".join(parts), (now - since) // 60)
    return "cap", since, note
