"""The state Claude Code itself reports for each running session.

It keeps ~/.claude/sessions/<pid>.json up to date: `busy` during a turn,
`waiting` at a dialog, `shell` when the turn is over but a background command
runs on and will wake it, `idle` otherwise. Unlike the screen this does not
depend on wording or layout. Measured with 2.1.354; a version without it
leaves the screen to decide.
"""

import json
import os
import subprocess
import threading
import time

from . import claude_hook
from .state_detector import SessionState

# A dev server never ends, so a background command counts as work for as long
# as the Telegram monitor holds its completion (claude_hook_state.py).
SHELL_CAP_S = float(os.environ.get("CTB_CLAUDE_PENDING_CAP_S", "1800"))
# The report and the screen change at slightly different moments.
SETTLE_S = 3.0
_KEEP_S = 1.0
_lock = threading.Lock()
_table: tuple = (0.0, {})


def _read():
    """{session: (status, since)} for the Claude in each session's active pane."""
    listing = subprocess.run(
        ["tmux", "list-panes", "-a", "-F", "#{window_active}#{pane_active} #{pane_id} #{pane_pid} #{session_name}"],
        capture_output=True, text=True, timeout=5).stdout
    folder = os.path.join(os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"), "sessions")
    reports: dict = {}
    for name in os.listdir(folder):
        try:
            with open(os.path.join(folder, name)) as fh:
                row = json.load(fh)
            pid = row["pid"]
            # The start tick tells a leftover file from a reused pid.
            if claude_hook._stat(pid)[19] == str(row["procStart"]):
                entry = (row["status"], row["statusUpdatedAt"] / 1000)
                reports.setdefault(row["tmux"].rsplit(".", 1)[1], {})[pid] = entry
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
            continue
    found = {}
    for line in listing.splitlines():
        active, pane, pane_pid, name = line.split(" ", 3)
        mine = reports.get(pane)
        if active == "11" and mine:
            # Not a `claude -p` some tool started in the same pane.
            pid = claude_hook._managed_pid(int(pane_pid), mine)
            if pid:
                found[name] = mine[pid]
    return found


def of(name):
    """(status, since) for this session, or None. One reading serves a whole poll."""
    global _table
    with _lock:
        if time.monotonic() - _table[0] > _KEEP_S:
            try:
                table = _read()
            except (OSError, ValueError, subprocess.SubprocessError):
                table = {}
            _table = (time.monotonic(), table)
        return _table[1].get(name)


def combine(screen, report, now):
    """The session's state from both witnesses."""
    if not report or screen not in (SessionState.IDLE, SessionState.WORKING, SessionState.WAITING_INPUT):
        return screen
    status, since = report
    if status == "waiting":
        return SessionState.WAITING_INPUT if now - since >= SETTLE_S else screen
    if screen == SessionState.WAITING_INPUT:
        return screen        # a dialog is up, for instance a background agent's
    if status == "busy" or status == "shell" and now - since < SHELL_CAP_S:
        return SessionState.WORKING
    if status in ("idle", "shell") and now - since >= SETTLE_S:
        return SessionState.IDLE
    return screen
