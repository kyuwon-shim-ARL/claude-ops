"""
Web Dashboard Backend -- FastAPI + SSE

Self-contained dashboard server that polls tmux sessions directly.
Works in both hook-only mode and polling mode.
"""

import asyncio
import hashlib
import hmac as _hmac_mod
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import AsyncGenerator, Dict, Any, Optional, Literal
from pathlib import Path
from urllib.parse import quote
import markdown as _markdown
import bleach as _bleach

import filelock as _filelock
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse
from starlette.requests import ClientDisconnect
from starlette.middleware.sessions import SessionMiddleware

from .state_detector import SessionStateAnalyzer, SessionState
from . import push
from . import plan_state
from .ansi_style import parse_capture
from . import answer_source as _answer_source
from . import artifacts as _artifacts
from . import turns as _turns
from . import questions as _questions
from . import question_store as _question_store
from . import question_context as _question_context
from . import question_handoff as _question_handoff
from . import session_models as _session_models
from . import claude_menu as _claude_menu, claude_picker as _claude_picker, terminal_prompt as _terminal_prompt
from . import claude_permission as _claude_permission
from . import cli_controls as _cli_controls
from . import codex_approval as _codex_approval
from . import codex_menu as _codex_menu
from . import session_choices as _session_choices
from . import visualize as _visualize
from . import ten_seconds as _ten_seconds
from .math_source import read_blocks as _read_math_blocks
from . import claude_hook, claude_status
from .claude_hook import published as published_completions
from .cxa_status import dashboard as _cxa_warnings
from .codex_state import (HookState, answering_questions, combine, command_approval, hook_state_path, menu_footer,
                          new_queued_prompt, queued_questions, read_hook_state, title_state)
from .sessions import agent_of, get_all_claude_sessions, get_session_path, get_sessions_activity
from .context_usage import load_context_by_tmux_session
from .session_delete import check_delete_safety, delete_session
from . import session_restore as _restore
from .session_upload import (
    MAX_CONCURRENT as _UPLOAD_CONCURRENCY,
    MAX_FILE_BYTES as _UPLOAD_MAX,
    RECEIVE_TIMEOUT as _UPLOAD_TIMEOUT,
    UPLOAD_DIRNAME as _UPLOAD_DIRNAME,
    UploadError,
    _create_exclusive as _upload_create,
    open_upload_dir as _upload_open_dir,
    project_for as _upload_project,
    release as _upload_release,
    reserve as _upload_reserve,
    safe_name as _upload_safe_name,
    unlink_if_same as _upload_unlink,
    write_all as _upload_write,
)
from .session_create import (
    CreateError,
    claude_command,
    create_session,
    list_projects,
    list_worktrees,
    open_peer,
    session_workspace,
)
from .session_input import (
    ALLOWED_KEYS,
    MAX_PROMPT_BYTES as _MAX_PROMPT_BYTES,
    MAX_SHELL_LINE_BYTES as _MAX_SHELL_LINE_BYTES,
    is_shell_session,
    pane_command,
    is_claude_comm,
    is_codex_comm,
    pane_has_claude,
    pane_codex,
    pane_has_codex,
    send_interrupt,
    send_key,
    send_free_text,
    send_prompt,
    send_shell_line,
    session_exists,
    shell_sessions,
)
from .session_readiness import classify_readiness, free_text_row, is_shell
from . import brief as _brief
from . import stt as _stt
from . import stt_corpus as _stt_corpus
from .control_audit import RateLimiter as _RateLimiter
from .control_audit import limiter as _rate_limiter, record as _audit

import sys as _sys
# project-status is a sibling project on this machine, not a dependency of
# this package -- it's optional. On another machine (or without it checked
# out) the PI review gate just has nothing to show, it doesn't crash import.
_PSTATUS_DIR = os.path.expanduser(os.environ.get("CTB_PSTATUS_DIR", "~/projects/project-status"))
if _PSTATUS_DIR not in _sys.path:
    _sys.path.insert(0, _PSTATUS_DIR)
# Only scanner is needed now: the PI review gate reads plans and reports from
# the projects tree. The Projects tab that used to mount this package's router,
# static files and scan loop is gone.
try:
    from scanner import PROJECTS_ROOT as _SCANNER_PROJECTS_ROOT  # noqa: E402
    from scanner import find_rpt_artifact as _find_rpt_artifact  # noqa: E402
except ImportError:
    logging.getLogger(__name__).info(
        "project-status scanner not found at %s; PI review gate's rpt lookup disabled", _PSTATUS_DIR
    )
    _SCANNER_PROJECTS_ROOT = os.path.expanduser(os.environ.get("CTB_PROJECTS_ROOT") or "~/projects")

    def _find_rpt_artifact(project_path):  # noqa: ANN001
        return None

logger = logging.getLogger(__name__)

POLL_INTERVAL = 2  # seconds between state refreshes
# A kick (right after a tmux send) runs the poller at FAST_FLOOR cadence for
# FAST_WINDOW seconds, so idle->working shows up in ~1s instead of waiting
# out the full POLL_INTERVAL. No cap on kicks themselves: the shared control
# rate limiter and the control secret already bound how often one can land.
FAST_WINDOW = 3.0
FAST_FLOOR = 1.0
# Default stays 0.0.0.0 (reachable over Tailscale). Narrowing the listener is
# opt-in via CTB_BIND_HOST because this runs under systemd Restart=always:
# hard-binding to an interface that is not up yet at boot would loop forever.
# LAN exposure is closed by the firewall rules in deploy/firewall-8420.sh.
BIND_HOST = os.environ.get("CTB_BIND_HOST") or "0.0.0.0"
# Phones and the VSCode extension have 8420 baked in; move it only on a machine
# where that port is already someone else's.
BIND_PORT = int(os.environ.get("CTB_BIND_PORT") or 8420)


def _resolve_control_secret() -> str:
    """Shared secret guarding every mutating endpoint.

    CTB_FOCUS_SECRET is the former name and is still accepted so an existing
    deployment that only set the old variable does not silently lose writes.
    """
    return os.environ.get("CTB_CONTROL_SECRET") or os.environ.get("CTB_FOCUS_SECRET", "")


_CONTROL_SECRET = _resolve_control_secret()
_SESSION_NAME_RE = re.compile(r'^[a-zA-Z0-9_\-:.]{1,64}$')

# How long to wait before re-reading the pane to confirm a prompt landed.
# Long enough for the TUI to redraw, short enough not to stall the request.
_SEND_CONFIRM_DELAY = 0.4


def require_control_token(x_ctb_secret: str | None = Header(None)) -> None:
    """Fail-closed gate for endpoints that change state or drive a session.

    Read endpoints stay open: the dashboard is a monitor first, and the VSCode
    webview's portMapping proxy only forwards GET, so gating reads would break
    it. Writes are a different matter -- they reach live tmux sessions.

    With no secret configured we refuse writes (503) instead of allowing them.
    The previous behaviour was the opposite, and since the secret was never
    actually injected into the service environment, that meant wide-open
    control endpoints in production.
    """
    if not _CONTROL_SECRET:
        raise HTTPException(
            status_code=503,
            detail="Control endpoints are disabled: CTB_CONTROL_SECRET is not set",
        )
    if not x_ctb_secret or not secrets.compare_digest(x_ctb_secret, _CONTROL_SECRET):
        raise HTTPException(status_code=403, detail="Invalid or missing X-CTB-Secret")

# PI Review Gate
_REVIEW_SECRET = os.environ.get("CTB_REVIEW_SECRET", "")
_REVIEW_OVERLAY_DIR = os.path.expanduser(
    os.environ.get("CTB_REVIEW_OVERLAY_DIR", "~/.claude-ops")
)
_REVIEW_LOCK_TIMEOUT = int(os.environ.get("CTB_REVIEW_OVERLAY_LOCK_TIMEOUT", "10"))
_CTB_PROJECTS_ROOT = os.path.expanduser(os.environ.get("CTB_PROJECTS_ROOT") or _SCANNER_PROJECTS_ROOT)
_CTB_DEFAULT_REVIEWER_ID = os.environ.get("CTB_DEFAULT_REVIEWER_ID", "")

_REVIEW_ALLOWED_TAGS = frozenset({
    "p", "h1", "h2", "h3", "h4", "ul", "ol", "li",
    "strong", "em", "code", "pre", "blockquote", "br", "a",
})
_REVIEW_ALLOWED_ATTRS: dict = {"a": ["href", "title"]}


def _render_plan_html(md: str) -> str:
    html = _markdown.markdown(md, extensions=["fenced_code", "tables"])
    return _bleach.clean(html, tags=_REVIEW_ALLOWED_TAGS,
                         attributes=_REVIEW_ALLOWED_ATTRS, strip_comments=True)


def _extract_pi_summary_section(content: str) -> str | None:
    m = re.search(
        r'(^## PI Review Summary\s*\n.*?)(?=^##[^#]|\Z)',
        content,
        re.MULTILINE | re.DOTALL,
    )
    if not m:
        return None
    section = m.group(1).strip()
    if not section:
        return None
    # Require at least one content line beyond the heading itself
    body = re.sub(r'^## PI Review Summary\s*', '', section, flags=re.MULTILINE).strip()
    return section if body else None


def _load_latest_plan(project: str) -> dict[str, str | None]:
    try:
        root = Path(_CTB_PROJECTS_ROOT).resolve()
        project_path = (root / project).resolve()
        if not str(project_path).startswith(str(root) + "/"):
            return {"summary": None, "full": None}
        plans = list(project_path.glob(".omc/plans/*.md"))
        if not plans:
            return {"summary": None, "full": None}
        latest = sorted(plans, key=lambda p: p.stat().st_mtime, reverse=True)[0]
        content = latest.read_text()
        summary_md = _extract_pi_summary_section(content)
        return {
            "summary": _render_plan_html(summary_md) if summary_md else None,
            "full": _render_plan_html(content),
        }
    except Exception as e:
        logger.warning("plan load failed for %s: %s", project, e)
        return {"summary": None, "full": None}


def _load_rpt(project: str) -> str | None:
    try:
        root = Path(_CTB_PROJECTS_ROOT).resolve()
        project_path = (root / project).resolve()
        if not str(project_path).startswith(str(root) + "/"):
            return None
        rpt_path = _find_rpt_artifact(project_path)
        if not rpt_path:
            return None
        content = rpt_path.read_text()
        html = _markdown.markdown(content, extensions=["fenced_code", "tables"])
        return _bleach.clean(html, tags=_REVIEW_ALLOWED_TAGS, attributes=_REVIEW_ALLOWED_ATTRS, strip_comments=True)
    except Exception as e:
        logger.warning("rpt load failed for %s: %s", project, e)
        return None

if not _REVIEW_SECRET:
    logger.warning("CTB_REVIEW_SECRET not set — /review route will return 403")


class FocusRequest(BaseModel):
    session: str


class PinnedRequest(BaseModel):
    Q1: list[str] = []
    Q2: list[str] = []
    Q3: list[str] = []
    Q4: list[str] = []
    # The work queue: session names in the order they are to be dealt with.
    # Not a fifth quadrant -- a session can be queued and in any quadrant, or
    # in none -- so nothing that asks "is this pinned" may read it.
    queue: list[str] = []


# --- Session Poller (reuses SessionStateAnalyzer for accurate detection) ---

_cached_state: Dict[str, Any] = {"version": 1, "updated_at": 0, "sessions": [], "_hash": ""}

# The poller *publishes*: it installs the snapshot, bumps the revision and
# wakes every waiting stream at once. Each publish swaps in a fresh Event so
# waiters on the old one are released and later arrivals wait on the new one;
# a stream that was busy sending when polls landed compares the revision it
# last saw and does not wait at all. Created lazily so it binds to the loop
# that actually serves (module import happens before uvicorn's loop exists).
_state_rev: int = 0
_state_changed: Optional[asyncio.Event] = None
SSE_HEARTBEAT_SECONDS = 30  # resend even when unchanged: bounds staleness of unhashed fields
SLOW_POLL_WARN_MS = 1500


async def _publish_state(snapshot: Dict[str, Any], poll_ms: int) -> None:
    global _cached_state, _state_rev, _state_changed
    snapshot["published_at"] = time.time()
    snapshot["poll_ms"] = poll_ms
    _cached_state = snapshot
    _state_rev += 1
    waiters, _state_changed = _state_changed, asyncio.Event()
    if waiters is not None:
        waiters.set()


def _state_event() -> asyncio.Event:
    global _state_changed
    if _state_changed is None:
        _state_changed = asyncio.Event()
    return _state_changed


# Wakes the background poller immediately after a send, instead of it sitting
# out the rest of POLL_INTERVAL. Lazy for the same reason as _state_changed:
# module import happens before uvicorn's loop exists.
_poll_kick: Optional[asyncio.Event] = None
_fast_until: float = 0.0  # monotonic deadline; poller runs at FAST_FLOOR cadence until then
_hold_clear_pending: set = set()  # session names whose WORKING hold clears on the next poll


def _kick_event() -> asyncio.Event:
    global _poll_kick
    if _poll_kick is None:
        _poll_kick = asyncio.Event()
    return _poll_kick


def _kick_poller() -> None:
    """Call right after a tmux send succeeds. Wakes the poller now and keeps
    it at FAST_FLOOR cadence for FAST_WINDOW seconds -- long enough to catch
    the idle->working transition without running fast indefinitely."""
    global _fast_until
    _fast_until = max(_fast_until, time.monotonic() + FAST_WINDOW)
    _kick_event().set()


def _next_poll_delay(now: float, last_start: float, fast_until: float) -> float:
    """How long the poller should wait before starting its next poll.

    Inside the fast window: floored to FAST_FLOOR seconds after the *last*
    poll started (not after now), so a kick that lands mid-poll doesn't
    restart the clock. Outside it: the normal POLL_INTERVAL.
    """
    if now < fast_until:
        return max(0.0, last_start + FAST_FLOOR - now)
    return POLL_INTERVAL
# Not /tmp. This host sweeps it (`q /tmp ... 10d`), and pins are configuration,
# not scratch: they gate every completion alert, so losing them turns alerts off
# silently and permanently. That is exactly how "notifications used to come and
# then stopped" happened. Timestamps live here too, for the same reason —
# losing them resets every idle badge.
_STATE_DIR = os.path.expanduser(os.environ.get("CTB_STATE_DIR", "~/.claude-ops"))
_TS_PERSIST_PATH = os.path.join(_STATE_DIR, "session-timestamps.json")
_PINNED_PERSIST_PATH = os.path.join(_STATE_DIR, "pinned-sessions.json")
# Where both used to live. Read once so an upgrade does not drop live pins.
# Watched by the VSCode extension, which calls terminal.show() when it changes.
# Module level so a test can redirect it: as a local it could not be, and test
# runs really did move the user's editor by writing a session name into it --
# a file write, so nothing about the tmux guard could catch it.
#
# Per user, because several Linux users can share one server: a fixed /tmp name
# belongs to whoever created it first, and everyone else would either fail to
# write it or act on someone else's signal.
def _focus_signal_default() -> str:
    return os.path.join(_STATE_DIR, "focus-signal.json")


_FOCUS_SIGNAL_PATH = _focus_signal_default()
_LEGACY_PINNED_PATH = "/tmp/ctb-pinned-sessions.json"
_LEGACY_TS_PATH = "/tmp/ctb-session-timestamps.json"


def _legacy_is_mine(path: str) -> bool:
    """A /tmp file is only ours to trust if we created it: in a shared /tmp
    another user may have planted (or simply own) a file of the same name."""
    try:
        return os.stat(path).st_uid == os.getuid()
    except OSError:
        return False


def _read_pinned_file(path: str) -> Dict[str, Any] | None:
    try:
        with open(path) as f:
            data = json.load(f)
    except Exception:
        return None
    return data if all(k in data for k in ("Q1", "Q2", "Q3", "Q4")) else None


def _read_legacy_pinned(path: str) -> Dict[str, Any] | None:
    return _read_pinned_file(path) if _legacy_is_mine(path) else None


def _load_pinned() -> Dict[str, Any]:
    return (_read_pinned_file(_PINNED_PERSIST_PATH)
            or _read_legacy_pinned(_LEGACY_PINNED_PATH)
            or {"Q1": [], "Q2": [], "Q3": [], "Q4": []})


_pinned_state: Dict[str, Any] = _load_pinned()

def _load_timestamps() -> Dict[str, float]:
    """Load persisted session timestamps from disk (survives server restart)."""
    try:
        try:
            f = open(_TS_PERSIST_PATH)
        except FileNotFoundError:
            if not _legacy_is_mine(_LEGACY_TS_PATH):
                return {}
            f = open(_LEGACY_TS_PATH)
        with f:
            data = json.load(f)
        # Discard entries older than 24h to avoid stale data
        cutoff = time.time() - 86400
        return {k: v for k, v in data.items() if v > cutoff}
    except Exception:
        return {}

_prev_session_timestamps: Dict[str, float] = _load_timestamps()  # track per-session state change time
# Anything a pane printed before this moment happened while we were not
# watching; anything after it we saw happen. Used to tell a transition during
# an outage apart from a pane that simply keeps printing.
_PROCESS_START = time.time()
_completion_times: Dict[str, float] = {}  # track working->idle/waiting transitions
_state_analyzer = SessionStateAnalyzer()

# Hold timer: keep WORKING state for a few seconds after indicators disappear
_working_hold: Dict[str, float] = {}  # session_name -> last_seen_working_time
_screen_idle_since: Dict[str, float] = {}  # codex session -> when its screen began reading IDLE (hook backstop)
_working_since: Dict[str, float] = {}  # session_name -> time when WORKING state started (stall detection)
# codex session -> the current WORKING stretch was seen through the pane title.
# Consumed (popped) when the stretch ends, so one title-observed turn cannot
# vouch for the next, screen-only one.
_title_working: Dict[str, bool] = {}
# session -> where its current completion_at came from: "hook" | "title" | "screen".
# Lives beside _completion_times (same lifetime); the probe tuple stays 12 wide.
_completion_sources: Dict[str, str] = {}
# Claude sessions whose completions the Telegram monitor decides from Claude
# Code's hooks (#28); see claude_hook.py. The screen never pushes for those.
_claude_hook_managed: Dict[str, bool] = {}
_claude_hook_applied: Dict[str, float] = {}   # session -> last published stop_t taken over
_completion_notes: Dict[str, str] = {}        # session -> note of a published "cap" completion
# A spinner title that stopped moving is not a witness. _title_seen counts how
# many consecutive probes saw the exact same title; _title_stale holds the title
# string being ignored (until it changes); _title_since is when the current
# title-WORKING stretch began (a hook Stop after that overrules the title).
_title_seen: Dict[str, tuple] = {}
_title_stale: Dict[str, str] = {}
_title_since: Dict[str, float] = {}
_TITLE_FROZEN_PROBES = 3
_WORKING_HOLD_SECONDS = 8  # hold WORKING for 8s after last working indicator

# Hold timer: keep STUCK_AFTER_AGENT state stable — prevents sort position from
# dropping to idle(5) when detection misses a single poll cycle
_stuck_hold: Dict[str, float] = {}  # session_name -> last_seen_stuck_time
_STUCK_HOLD_SECONDS = 30  # hold STUCK_AFTER_AGENT for 30s after last detection
_FRESH_TTL = 300  # seconds to keep completed_at visible (5 minutes)

# T2: Persist last known prompt per session to avoid flickering
# Structure: {session_name: {"text": str, "timestamp": float}}
_last_known_prompt: Dict[str, Dict] = {}
_PROMPT_TTL = 60  # seconds to keep stale prompt visible

# T3: Persist last known working phase — show on idle cards after work completes


def _pane_runs_agent(name: str) -> bool:
    """Is Claude Code or Codex running under this session's pane?

    Asked for every session whatever its name: the shell-send guards only ever
    block, so a wider question is strictly safer (a claude_* shell that is
    really running codex must not get text typed into it either). Spelled as
    two calls so that tests can pin pane_has_claude alone.
    """
    return pane_has_claude(name) or pane_has_codex(name)


def _codex_hook_state(name: str) -> Optional[HookState]:
    """What the Codex hook last recorded for this session's pane, or None.

    None whenever there is nothing trustworthy to go on -- no hook installed,
    no pane, a file written by some other process -- and the screen decides.
    """
    try:
        pane = pane_codex(name)
        if not pane:
            return None
        return read_hook_state(hook_state_path(*pane))
    except Exception as e:  # noqa: BLE001 -- hooks are a refinement, never a dependency
        logger.warning("Codex hook state unreadable for %s: %s", name, e)
        return None


def _pane_title(name: str) -> Optional[str]:
    """tmux's #{pane_title} for the session's pane, or None if tmux cannot say."""
    try:
        r = subprocess.run(
            ["tmux", "display-message", "-p", "-t", name, "#{pane_title}"],
            capture_output=True, text=True, timeout=5,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    return r.stdout.rstrip("\n") if r.returncode == 0 else None


_claude_hook_decided: Dict[str, float] = {}   # session -> decided_at of the applied decision
_hook_stale_warned = False


def _claude_status(name: str):
    return claude_status.of(name)


def claude_hook_lookup(name: str):
    return claude_hook.lookup(name)


def _apply_published_completion(name: str, state: SessionState, now: float) -> None:
    """Take over a completion the monitor decided for a hook-managed Claude.

    The hook-based decision (a Stop with nothing pending, after a grace) is
    the only one that pushes for such a session; whatever the screen derived
    stays on the card but is marked "screen". Costs tmux/ps calls, so only
    asked when there is a completion or a published decision to look at.
    """
    global _hook_stale_warned
    pub = published_completions().get(name)
    fresh = (isinstance(pub, dict) and isinstance(pub.get("stop_t"), (int, float))
             and isinstance(pub.get("decided_at"), (int, float))
             and 0 <= now - pub["decided_at"] < _FRESH_TTL)
    if not fresh and name not in _completion_times:
        _claude_hook_managed.pop(name, None)
        return
    if not claude_hook.monitor_alive(now):
        # Nobody is deciding: the screen must keep pushing, or every Claude
        # push stops silently.
        if not _hook_stale_warned:
            logger.warning("Telegram monitor heartbeat is stale; Claude pushes fall back to the screen")
            _hook_stale_warned = True
        _claude_hook_managed[name] = False
        return
    _hook_stale_warned = False
    try:
        managed = claude_hook_lookup(name)
    except claude_hook.LookupFailed as e:
        # Unknown is not "unmanaged": keep what was known (a false screen push
        # or a missed hook push would both follow from guessing).
        logger.debug("Claude hook lookup failed for %s: %s", name, e)
        managed = None
        if not _claude_hook_managed.get(name):
            return
    else:
        _claude_hook_managed[name] = managed is not None
    if (managed is None or not fresh or pub.get("pid") != managed.pid
            or managed.t > pub["decided_at"]     # a newer prompt or Stop supersedes it
            or pub["stop_t"] <= _claude_hook_applied.get(name, 0)):
        return
    _claude_hook_applied[name] = pub["stop_t"]
    _claude_hook_decided[name] = pub["decided_at"]
    _completion_times[name] = pub["stop_t"]
    _completion_sources[name] = "hook"
    _completion_notes[name] = pub.get("note") or ""


def _probe_session(name: str) -> tuple:
    """Probe a single session's state and path (called in thread pool)."""
    path = get_session_path(name)
    raw_state = _state_analyzer.get_state(name, session_path=path)
    if (agent_of(name) == "codex"
            and raw_state in (SessionState.WORKING, SessionState.WAITING_INPUT)
            and is_shell(pane_command(name)) and not pane_has_codex(name)):
        # Codex died and left its last frame in the scrollback above a shell
        # prompt. The screen rules already refuse a frame with something under
        # its footer; this is the same check from the process side, for a pane
        # whose shell prompt has not been drawn yet.
        raw_state = SessionState.IDLE
    state_source = "screen"
    now = time.time()

    if agent_of(name) == "claude":
        reported = claude_status.combine(raw_state, _claude_status(name), now)
        if reported != raw_state:
            raw_state, state_source = reported, "status"

    if agent_of(name) == "codex" and raw_state != SessionState.WAITING_INPUT:
        # The pane title is a second witness for the stretch where the screen
        # has no status line (the streaming final answer). It can only promote
        # to WORKING/WAITING, and only while a Codex process is really in the
        # pane: a Codex that died mid-turn leaves its spinner title behind, and
        # trusting that would be the stuck-WORKING failure again.
        promoted = None
        if pane_has_codex(name):
            title = _pane_title(name) or ""
            promoted = title_state(title)
            if promoted == SessionState.WORKING:
                # A live spinner rotates; the same string probe after probe is
                # a Codex that stopped redrawing it (Esc, a hang), and trusting
                # it would hold WORKING forever.
                seen_title, seen_n = _title_seen.get(name, (None, 0))
                seen_n = seen_n + 1 if seen_title == title else 1
                _title_seen[name] = (title, seen_n)
                if _title_stale.get(name) not in (None, title):
                    _title_stale.pop(name, None)
                if seen_n >= _TITLE_FROZEN_PROBES:
                    _title_stale[name] = title
                if _title_stale.get(name) != title:
                    # A Stop after this stretch began means the turn is over
                    # whatever the title still says; and a title that outlived
                    # its Stop stays ignored until it changes.
                    hook = _codex_hook_state(name)
                    since = _title_since.setdefault(name, now)
                    if hook is not None and hook.completed and hook.last_stop_t >= since:
                        _title_stale[name] = title
                if _title_stale.get(name) == title:
                    promoted = None
                    _title_working.pop(name, None)
            elif name in _title_seen:
                _title_seen.pop(name, None)
            if promoted == SessionState.WAITING_INPUT and raw_state == SessionState.WORKING:
                # A live status line beats "Action Required": Codex sets it for a
                # subagent's queued question while the main turn keeps running
                # (live 2026-11-17 codex_proposal read "waiting" mid-turn). Once
                # the turn ends the screen is idle and the title still promotes.
                promoted = None
        if promoted is None:
            _title_since.pop(name, None)
        else:
            raw_state = promoted
            state_source = "title"
            if promoted == SessionState.WORKING:
                _title_working[name] = True
    state = raw_state

    if agent_of(name) == "codex" and state_source != "title":
        if raw_state == SessionState.IDLE:
            _screen_idle_since.setdefault(name, now)
            # Only an IDLE screen can be overruled, so only then is it worth
            # the tmux and ps calls to find the hook's file.
            hook = _codex_hook_state(name)
            state, state_source = combine(raw_state, hook, _screen_idle_since[name], now, name)
        else:
            _screen_idle_since.pop(name, None)

    if state_source == "hook":
        # The hook says when the turn really ended, so there is no gap to
        # bridge and nothing to hold. A completion is exactly a fresh Stop with
        # nothing started since; whatever the screen path recorded before the
        # hook took over is not to be trusted.
        _working_hold.pop(name, None)
        _title_working.pop(name, None)
        if state == SessionState.IDLE and hook.completed and now - hook.last_stop_t < _FRESH_TTL:
            _completion_times[name] = hook.last_stop_t
            _completion_sources[name] = "hook"
        else:
            _completion_times.pop(name, None)
            _completion_sources.pop(name, None)
    # Hold timer: if state was recently WORKING, keep it WORKING through brief gaps
    elif raw_state == SessionState.WORKING:
        _working_hold[name] = now
        # Clear previous completion so next completion can be detected
        _completion_times.pop(name, None)
        _completion_sources.pop(name, None)
    elif raw_state in (SessionState.IDLE, SessionState.WAITING_INPUT):
        held_since = _working_hold.get(name)
        if held_since is not None:
            elapsed = now - held_since
            # Was recently WORKING -> work just completed (IDLE or WAITING)
            if name not in _completion_times:
                _completion_times[name] = now
                # Only a stretch that ends IDLE is a finished turn. One that ends
                # at an approval/input request is mid-turn: not pushable, and the
                # title flag is kept for the turn's real end.
                if raw_state == SessionState.IDLE and _title_working.pop(name, False):
                    _completion_sources[name] = "title"
                else:
                    _completion_sources[name] = "screen"
                logger.info(f"Fresh completion: {name}")
            if raw_state == SessionState.IDLE and elapsed < _WORKING_HOLD_SECONDS:
                logger.debug(f"Hold WORKING for {name} ({elapsed:.1f}s < {_WORKING_HOLD_SECONDS}s)")
                state = SessionState.WORKING
            else:
                # .pop rather than del, defensively: the _hold_clear_pending
                # drain runs before any probe starts, so it cannot race this.
                _working_hold.pop(name, None)

    # Hold timer: keep STUCK_AFTER_AGENT stable through brief detection gaps
    if raw_state == SessionState.STUCK_AFTER_AGENT:
        _stuck_hold[name] = now
    elif state == SessionState.IDLE and name in _stuck_hold:
        elapsed = now - _stuck_hold[name]
        if elapsed < _STUCK_HOLD_SECONDS:
            logger.debug(f"Hold STUCK_AFTER_AGENT for {name} ({elapsed:.1f}s < {_STUCK_HOLD_SECONDS}s)")
            state = SessionState.STUCK_AFTER_AGENT
        else:
            _stuck_hold.pop(name, None)

    # Expire stale completion times
    completed_at = _completion_times.get(name)
    # A decision's clock is when it was made: its stop_t can be a half hour old
    # (a long pause announced anyway) or lag the grace.
    clock = (_claude_hook_decided.get(name, completed_at)
             if _completion_sources.get(name) == "hook" else completed_at)
    if completed_at and (now - clock) >= _FRESH_TTL:
        del _completion_times[name]
        _completion_sources.pop(name, None)

    if agent_of(name) == "claude":
        _apply_published_completion(name, state, now)

    # Stall detection: track when WORKING state started
    if state == SessionState.WORKING:
        if name not in _working_since:
            _working_since[name] = now
        working_since = _working_since[name]
    else:
        _working_since.pop(name, None)
        working_since = None

    if agent_of(name) == "codex":
        # Everything below reads Claude Code's screen furniture or its
        # per-project transcript; none of it exists for Codex (phase 1) --
        # except the context gauge, which Codex prints in its own footer.
        context_percent = _state_analyzer.extract_context_percent(
            _state_analyzer.get_screen_content(name, use_cache=True))
        return (name, state.value, path, context_percent, None, "", None, working_since,
                None, "", "", state_source)

    # Extract context percentage and last prompt from cached screen content
    screen_content = _state_analyzer.get_screen_content(name, use_cache=True)
    context_percent = _state_analyzer.extract_context_percent(screen_content)
    raw_prompt = _state_analyzer.extract_last_prompt(screen_content)

    # T2: Persist last known prompt — update on new detection, keep stale on miss
    now_ts = time.time()
    if raw_prompt:
        _last_known_prompt[name] = {"text": raw_prompt, "timestamp": now_ts}
        last_prompt = raw_prompt
    elif name in _last_known_prompt:
        # TTL 60s — after expiry, still show stale value (avoid flickering)
        last_prompt = _last_known_prompt[name]["text"]
    else:
        last_prompt = None

    work_context = _state_analyzer.extract_work_context(path)

    pending_count = _state_analyzer.extract_pending_task_count(screen_content)
    progress = _state_analyzer.extract_screen_progress(screen_content)
    last_reply = _state_analyzer.extract_last_reply(screen_content)
    recap = _state_analyzer.extract_recap(screen_content)

    return (name, state.value, path, context_percent, last_prompt, work_context,
            pending_count, working_since, progress, last_reply, recap, state_source)


# A completion notification arrives on a lock screen, where the reader has a
# couple of lines and no context. "wte 세션이 작업을 마쳤습니다" tells them which
# of fifteen pinned sessions rang and nothing about what happened. Everything
# worth saying is already computed for the card.
_TOOL_CALL_RE = re.compile(
    r"^(Bash|Read|Edit|Write|Grep|Glob|Task|WebFetch|WebSearch|TodoWrite|"
    r"NotebookEdit|MultiEdit)\s*\(")


def _one_line(text: str, limit: int) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[:limit - 1].rstrip() + "…"


def _completion_body(entry: Dict[str, Any]) -> str:
    """The ask, the outcome, and how much is left -- in a few lines."""
    lines = []

    prompt = _one_line(entry.get("last_prompt") or "", 70)
    if prompt:
        lines.append(f"❯ {prompt}")

    # Claude's own recap says what the session is about far better than the
    # first line of the last reply; fall back to the reply when absent.
    recap = _one_line(entry.get("recap") or "", 200)
    if recap:
        lines.append(f"※ {recap}")
    else:
        reply = _one_line(entry.get("last_reply") or "", 110)
        # A tool invocation is not an outcome; it is what the outcome was made of.
        if reply and not _TOOL_CALL_RE.match(reply):
            lines.append(f"● {reply}")

    extras = []
    progress = entry.get("progress")
    if isinstance(progress, (list, tuple)) and len(progress) == 2:
        extras.append(f"{progress[0]}/{progress[1]} 단계")
    pending = entry.get("pending_count")
    if pending:
        extras.append(f"할 일 {pending}개")
    context = entry.get("context_percent")
    # Only when it is close enough to matter for what to do next.
    if isinstance(context, int) and context >= 80:
        extras.append(f"ctx {context}%")
    if extras:
        lines.append(" · ".join(extras))
    # A long pause the monitor announced anyway says what is still running.
    note = _one_line(entry.get("completion_note") or "", 200)
    if note:
        lines.append(note)

    return "\n".join(lines) or "작업을 마쳤습니다"


# Which completion we have already pushed for, per session. Keyed by the
# completion timestamp so the next completion of the same session pushes again.
#
# On disk, because this used to live only in memory and the process restarts --
# for a deploy, for a crash, for a config change. Empty after a restart, the
# next poll saw completions it had already pushed for and pushed again, so a
# quiet afternoon of restarts arrived on the phone as a burst of duplicates for
# work that finished hours ago. Persisted, a restart is invisible here.
_PUSHED_PATH = os.path.join(_STATE_DIR, "pushed-completions.json")


def _load_pushed_completions() -> Dict[str, float]:
    try:
        with open(_PUSHED_PATH) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    # Written by us, but read defensively: a truncated write must not take the
    # whole poll loop down on the next start.
    return {k: v for k, v in data.items()
            if isinstance(k, str) and isinstance(v, (int, float))}


def _save_pushed_completions() -> None:
    """Best effort: a completion pushed twice is a nuisance, a crash is not."""
    try:
        os.makedirs(_STATE_DIR, exist_ok=True)
        tmp = _PUSHED_PATH + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(_pushed_completions, fh)
        os.replace(tmp, _PUSHED_PATH)
    except OSError as e:
        logger.warning("Could not persist pushed completions: %s", e)


_pushed_completions: Dict[str, float] = _load_pushed_completions()


# A draft left in a session's input box: the text, when it was first seen,
# and what we have already pushed about it. A push is worth one nag, not one
# per poll, so the text itself is the key -- edit it and the clock restarts.
_UNSENT_AFTER_S = 90.0
_unsent_seen: Dict[str, tuple] = {}
_unsent_pushed: Dict[str, str] = {}


def _push_unsent_drafts(session_list: list) -> None:
    """Push about typed-but-unsent text sitting in a session's input box.

    The failure this catches is silent by construction: a prompt is written,
    Enter is never pressed, and the session simply sits there looking idle.
    Only text the user typed counts -- Claude Code also draws *suggestions*
    in that same box, and pushing about those would be nagging someone about
    words they never wrote. box_is_ghost() tells the two apart by the dim
    attribute the suggestion is drawn with.

    Every session, and never raising, for the same reasons as _push_completions.
    """
    try:
        now = time.time()
        for entry in session_list:
            name = entry.get("name")
            # A shell session's box can hold a secret mid-typing; it is never
            # screen-scraped (see _poll_sessions) and must not be nagged about.
            if entry.get("shell"):
                continue
            box = _box_draft(name)
            if not box or box[1]:      # empty box, or a suggestion nobody typed
                _unsent_seen.pop(name, None)
                _unsent_pushed.pop(name, None)
                continue
            text = box[0]
            seen = _unsent_seen.get(name)
            if not seen or seen[0] != text:
                # Still being written. Start the clock over.
                _unsent_seen[name] = (text, now)
                _unsent_pushed.pop(name, None)
                continue
            waited = now - seen[1]
            if waited < _UNSENT_AFTER_S or _unsent_pushed.get(name) == text:
                continue
            _unsent_pushed[name] = text
            short = re.sub(r"^(?:claude|codex)[_-]", "", name)
            preview = " ".join(text.split())[:90]
            push.queue(
                "Unsent-draft", name, f"{int(waited // 60)}분째 전송되지 않았습니다 — {preview}",
                title=f"✏️ {short} · 미전송 입력",
            )
    except Exception as e:  # noqa: BLE001 -- a nag must never take polling down
        logger.warning("Unsent-draft push failed: %s", e)


_plans = plan_state.Watcher(os.path.join(_STATE_DIR, "plan-states.json"))
_PLAN_VERDICT_WAIT_S = 25.0


def _push_completions(session_list: list) -> None:
    """Push a finished session to every subscribed phone.

    Every session, pinned or not, matching the in-page alerts: the user works
    through them in queue order, so a silent one is a missed one. Nothing here
    may raise -- polling drives the whole UI, and a push service having a bad
    day must not take it down with it.
    """
    try:
        for entry in session_list:
            name = entry.get("name")
            completed_at = entry.get("completed_at")
            # A shell session has no "completion" worth reporting -- it never
            # runs _probe_session at all -- and a push would risk carrying
            # typed text anyway, so it is excluded on principle, not just
            # because completed_at is always unset here.
            if not completed_at or entry.get("shell"):
                continue
            # While Codex streams its final answer it draws no status line, so
            # a screen-read card says IDLE and "done" would go out mid-turn,
            # possibly several times in one. A hook's Stop is exact; without
            # one the card's completed_at is shown but never pushed. The pane
            # title is the second witness: a completion that ended a stretch
            # the title showed as working is as exact as a Stop.
            if entry.get("agent") == "codex":
                source = (entry["completion_source"] if "completion_source" in entry
                          else entry.get("state_source"))
                if source not in ("hook", "title"):
                    continue
            # A Claude whose completions the monitor decides from its hooks:
            # the screen mistakes a pause for background tasks for an end.
            # A request for input is the one screen completion that stays: the
            # monitor alerts it from the screen too and absorbs that turn's Stop,
            # so no "done" follows.
            if (entry.get("agent") == "claude" and entry.get("hook_managed")
                    and entry.get("completion_source") != "hook"
                    and entry.get("state") != SessionState.WAITING_INPUT.value):
                continue
            if _pushed_completions.get(name) == completed_at:
                continue
            plan = entry.get("plan") or {}
            # Asked for a plan and just finished: whether this is the plan is
            # being judged. A short wait gets the title right.
            if plan.get("state") == plan_state.PLANNING and time.time() - completed_at < _PLAN_VERDICT_WAIT_S:
                continue
            _pushed_completions[name] = completed_at
            _save_pushed_completions()
            if entry.get("waiting_id"):
                # Stopped to ask, not finished. _push_waiting announced it.
                continue
            short = re.sub(r"^(?:claude|codex)_", "", name)
            # "since" is when this plan was delivered; a later answer about it
            # is an ordinary completion.
            fresh_plan = (plan.get("state") == plan_state.READY
                          and abs(completed_at - (plan.get("since") or 0)) < 60)
            push.queue("Plan" if fresh_plan else "Completion", name, _completion_body(entry),
                       title=f"📋 {short} · 기획서 완료 · 수행 대기" if fresh_plan else f"✅ {short}")
    except Exception as e:
        logger.warning("Completion push failed: %s", e)


def _push_plan_reminders(session_list: list) -> None:
    """Once per plan that has waited 15 minutes without a reaction. Never raises."""
    try:
        for entry in session_list:
            name = entry["name"]
            if entry["state"] == SessionState.WORKING.value or entry.get("waiting_id"):
                continue
            if _plans.due(name, time.time()):
                short = re.sub(r"^(?:claude|codex)_", "", name)
                push.queue("Plan reminder", name, "기획서가 수행 지시를 기다립니다", title=f"⏰ {short} · 수행 대기 15분")
    except Exception as e:  # noqa: BLE001
        logger.warning("Plan reminder failed: %s", e)


def _codex_questions(name: str) -> int:
    """How many questions a Codex session has queued for the user (0 when none).

    Read from the screen the probe just captured. While the answer view is open
    the queue notice is gone, so its "k of n" total keeps the count.
    """
    screen = _state_analyzer.get_screen_content(name, use_cache=True) or ""
    lines = screen.rstrip().split("\n")
    answering = answering_questions(lines)
    return answering[1] if answering else queued_questions(lines)


# The question count we last pushed about, per session. Persisted like
# _pushed_completions: after a restart a steady count must not ring again.
_PUSHED_Q_PATH = os.path.join(_STATE_DIR, "pushed-questions.json")


def _load_pushed_questions() -> Dict[str, int]:
    try:
        with open(_PUSHED_Q_PATH) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, int)}


def _save_pushed_questions() -> None:
    try:
        os.makedirs(_STATE_DIR, exist_ok=True)
        tmp = _PUSHED_Q_PATH + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(_pushed_questions, fh)
        os.replace(tmp, _PUSHED_Q_PATH)
    except OSError as e:
        logger.warning("Could not persist pushed questions: %s", e)


_pushed_questions: Dict[str, int] = _load_pushed_questions()


def _push_questions(session_list: list) -> None:
    """Push when a Codex session's queued questions appear or increase.

    A steady count is not repeated; a fall (answered) is remembered, so the next
    rise pushes again. Never raises, like _push_completions.
    """
    try:
        changed = False
        for entry in session_list:
            name = entry.get("name")
            if "questions" not in entry:
                continue
            n = entry["questions"]
            last = _pushed_questions.get(name, 0)
            if n == last:
                continue
            changed = True
            if n:
                _pushed_questions[name] = n
            else:
                del _pushed_questions[name]
            if n > last:
                short = re.sub(r"^(?:claude|codex)_", "", name)
                push.queue("Question", name, f"질문 {n}개가 답을 기다립니다", title=f"❓ {short}")
        if changed:
            _save_pushed_questions()
    except Exception as e:  # noqa: BLE001
        logger.warning("Question push failed: %s", e)


def _permission_requests(names) -> dict:
    """{session: request} for Claude sessions whose own hook says they wait."""
    waiting = _claude_permission.records()
    if not waiting:
        return {}
    panes, found = {r["pane"] for r in waiting}, {}
    for name in names:
        if agent_of(name) != "claude":
            continue
        try:
            pane = _cli_controls.locate(name)
            if pane.pane not in panes:
                continue
            # Only the visible pane. History would show settled requests too.
            screen = _cli_controls.plain(_cli_controls.capture(pane.pane))
        except _answer_source.AnswerError:
            continue
        record = _claude_permission.current(pane.pane, pane.pid, screen,
                                            not _cli_controls._composer("claude", screen), waiting)
        if record:
            found[name] = record
    return found


def _waiting_request(name: str) -> tuple | None:
    """(id, summary) of what a waiting session asks, None if nobody was asked.

    A menu the person opened (/model, /usage, Codex's answer view) also reads as
    waiting, and ringing their phone about their own menu is noise. Codex's
    queued questions have their own push.
    """
    agent = agent_of(name)
    screen = _state_analyzer.get_screen_content(name, use_cache=True) or ""
    lines = screen.rstrip().split("\n")
    prompt = _terminal_prompt.parse(agent, screen)
    if agent == "codex":
        menu = _codex_menu.parse(screen)
        if menu and (menu["kind"] != "other" or (menu_footer(lines) or ("", ""))[1] == "select"):
            return None
        if not prompt and (approval := command_approval(lines)):
            text = approval.command or approval.reason
            return _turns._hash("approval", text), text or "실행 승인을 기다립니다"
        if not prompt and (answering_questions(lines) or queued_questions(lines)):
            return None
    elif _claude_menu.confirmation(screen) or _claude_menu.parse(screen):
        return None
    elif frame := _claude_picker.frame(screen):
        # Ticks change while it is being answered. Its headers do not.
        picker = _claude_picker.parse(screen)
        title = " ".join(row.removeprefix("│ ") for row in picker.title) if picker else ""
        return _turns._hash("ask", re.sub("[☐☒✔\\s]", "", frame.tabs)), title or "질문이 답을 기다립니다"
    if prompt:
        body = prompt.text.replace(prompt.title, "", 1) if prompt.title else prompt.text
        limit = f"⏱ {prompt.deadline} 뒤 자동 차단\n" if prompt.deadline else ""
        return _turns._hash(prompt.identity), f"{limit}{prompt.title}\n{_one_line(body, 200)}".strip()
    return "other", "터미널에서 입력을 기다립니다"


# What each waiting session was last announced for: [id, last time it was seen].
# On disk like the two records above, so a restart does not ring again.
_PUSHED_WAITING_PATH = os.path.join(_STATE_DIR, "pushed-waiting.json")
# One misread poll in the middle of a wait is not a new request.
_WAITING_GAP_S = 15.0


def _load_pushed_waiting() -> Dict[str, list]:
    try:
        with open(_PUSHED_WAITING_PATH) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, list) and len(v) == 2
            and isinstance(v[0], str) and isinstance(v[1], (int, float))}


_pushed_waiting: Dict[str, list] = _load_pushed_waiting()


def _push_waiting(session_list: list) -> None:
    """Push once when any session starts waiting for the user. Never raises."""
    try:
        now = time.time()
        changed = False
        for entry in session_list:
            name, uid = entry.get("name"), entry.get("waiting_id")
            seen = _pushed_waiting.get(name)
            if not uid:
                if seen and now - seen[1] >= _WAITING_GAP_S:
                    del _pushed_waiting[name]
                    changed = True
                continue
            if seen and seen[0] == uid:
                seen[1] = now
                continue
            _pushed_waiting[name] = [uid, now]
            changed = True
            short = re.sub(r"^(?:claude|codex)_", "", name)
            push.queue("Waiting", name, entry.get("waiting_text") or "", title=f"❓ {short} · 응답 대기")
        if changed:
            _atomic_json_write(_PUSHED_WAITING_PATH, _pushed_waiting)
    except Exception as e:  # noqa: BLE001
        logger.warning("Waiting push failed: %s", e)


def _content_hash(session_list: list) -> str:
    """What the stream compares to decide a push is worth sending.

    Every field a card paints is in here, in list order (order is the
    mtime sort, so a reorder is a visible change). last_activity is left
    out on purpose: it is tmux's activity epoch and ticks on every poll for
    any live session, which would turn every poll into a full push to every
    client. The heartbeat bounds how stale it can get instead.
    """
    content_key = json.dumps([
        (s["name"], s["state"], bool(s.get("completed_at")),
         s.get("context_percent"), s.get("last_prompt", ""), s.get("work_context", ""),
         s.get("recap", ""), s.get("progress"), s.get("last_reply", ""),
         s.get("pending_count"), s.get("working_since"), s.get("state_source"),
         s.get("questions", 0), s.get("waiting_id"), s.get("path"), s.get("shell"), s.get("cxa"),
         s.get("plan"))
        for s in session_list
    ], sort_keys=True)
    return hashlib.md5(content_key.encode()).hexdigest()[:8]


def _poll_sessions() -> Dict[str, Any]:
    """Poll all tmux sessions and return state dict using SessionStateAnalyzer."""
    global _prev_session_timestamps
    # Escape/C-c/interrupt queue a hold-clear instead of touching
    # _working_hold directly from the request handler -- drained here, right
    # before probing, so a poll already mid-flight (its _probe_session
    # threads already running) is unaffected and only a poll that *starts*
    # after the request lands consumes it. The drain itself can't race with
    # this same function's probes -- it runs to completion, single-threaded,
    # before the ThreadPoolExecutor below is created -- but a request
    # handler can add to the set at any moment, including while this while
    # loop is running; .pop() in a loop (not a frozen copy) picks up
    # anything added before the set empties instead of losing it, and the
    # .pop(name, None) on _working_hold is defensive against
    # _probe_session's own reader/writer for the same key.
    while _hold_clear_pending:
        name = _hold_clear_pending.pop()
        _working_hold.pop(name, None)

    sessions = get_all_claude_sessions()
    now = time.time()
    activity_map = get_sessions_activity()

    # A session killed mid-stretch and recreated under the same name must not
    # inherit the old one's title flags (a screen-only completion would then
    # read as title-observed and be pushed).
    live = set(sessions)
    for d in (_title_working, _completion_sources, _title_since, _title_stale, _title_seen,
              _claude_hook_managed, _claude_hook_applied, _completion_notes,
              _claude_hook_decided):
        for gone in [n for n in d if n not in live]:
            d.pop(gone, None)

    try:
        by_tmux = load_context_by_tmux_session()
    except Exception:
        by_tmux = {}

    # A bash-only session (session_create.launch_shell_session) is never
    # probed: _probe_session reads the screen into last_prompt/last_reply/
    # recap, and those land in the SSE snapshot, the completion-push body and
    # _last_known_prompt -- any one of which would carry a typed secret
    # somewhere it must never go. One tmux call covers every session; see
    # session_input.shell_sessions.
    shell_names = shell_sessions(sessions)
    probeable = [name for name in sessions if name not in shell_names]

    # Parallel probe: ~1-2s instead of ~30s for 26 sessions
    with ThreadPoolExecutor(max_workers=8) as pool:
        report = pool.submit(_cxa_warnings) if any(agent_of(n) == "codex" for n in probeable) else None
        probed = dict(zip(probeable, pool.map(_probe_session, probeable)))
        cxa = report.result() if report else {}

    # Blank, idle placeholder for a shell session -- same tuple shape as
    # _probe_session so the loop below treats every session uniformly. Built
    # per-name, in `sessions` order, so the mtime sort _content_hash relies
    # on is preserved rather than pushing every shell session to the end.
    def _shell_placeholder(name: str) -> tuple:
        return (name, SessionState.IDLE.value, get_session_path(name), None, None, "",
                None, None, None, "", "", "screen")

    results = [probed[name] if name in probed else _shell_placeholder(name)
               for name in sessions]

    reported = _permission_requests(probeable)
    session_list = []
    for (name, state_val, path, context_percent, last_prompt, work_context,
         pending_count, working_since, progress, last_reply, recap, state_source) in results:
        if name in reported and state_val != SessionState.WAITING_INPUT.value:
            state_val, state_source = SessionState.WAITING_INPUT.value, "hook"
        ctx_from_file = by_tmux.get(name)
        context_percent = ctx_from_file if ctx_from_file is not None else context_percent
        # Only update timestamp when state actually changes
        prev_ts = _prev_session_timestamps.get(name, 0)
        prev_state = None
        for s in _cached_state.get("sessions", []):
            if s["name"] == name:
                prev_state = s.get("state")
                break
        if prev_ts == 0:
            # Never seen this session. It predates us, so the poll time would
            # claim it just changed state; the pane's last activity is the
            # closest thing we have to when the current state began.
            prev_ts = activity_map.get(name) or now
            _prev_session_timestamps[name] = prev_ts
        elif prev_state is None:
            # First poll of a fresh process: _cached_state is in-memory only, so
            # there is nothing to compare against. Treating that as a state
            # change is what reset every idle badge to zero on each restart, so
            # the persisted timestamp stands by default.
            # It can still be out of date — the session may have moved on while
            # we were down. Output after the moment we recorded means something
            # happened since, and it is the only record of when.
            # Two limits on trusting it, because output is not proof of a state
            # change: a WORKING pane prints continuously, so its activity is
            # always ~now and would erase how long it has been running; and a
            # settled pane can still print (a repainting footer, a stray
            # `tail -f`), so only output from before we started counts —
            # anything since is chatter we watched happen without the state
            # moving, and adopting it would put the badge back at zero.
            activity = activity_map.get(name) or 0
            if (state_val != SessionState.WORKING.value
                    and prev_ts < activity <= _PROCESS_START):
                prev_ts = activity
                _prev_session_timestamps[name] = prev_ts
        elif prev_state != state_val:
            _prev_session_timestamps[name] = now
            prev_ts = now

        entry = {
            "name": name,
            "state": state_val,
            "path": path,
            "updated_at": prev_ts,
            "completed_at": _completion_times.get(name),
            "context_percent": context_percent,  # null when unavailable (frontend hides gauge)
            "last_prompt": last_prompt or "",     # always string (frontend shows placeholder)
            "work_context": work_context or "",   # always string (frontend shows placeholder)
            "progress": list(progress) if progress else None,  # [n, m] from [Stage n/m]
            "last_reply": last_reply or "",
            "recap": recap or "",                 # Claude Code's own session recap (preferred summary)
            "pending_count": pending_count,       # null=no TodoWrite, 0=all done, N=pending tasks
            "working_since": working_since,       # epoch float when WORKING started, null otherwise
            "last_activity": activity_map.get(name, 0),  # tmux session_activity epoch (staleness filter)
            "shell": name in shell_names,  # bash-only session -- never screen-scraped
            "agent": "bash" if name in shell_names else agent_of(name),
            "state_source": state_source,  # "screen" | "hook" | "title" | "status" -- how the state was read
            # How completed_at came about. A Codex completion is pushed (here and by
            # the Telegram monitor) only from a "hook" or a "title"-observed stretch:
            # a screen-only one can fire mid-turn while the final answer streams.
            "completion_source": (_completion_sources.get(name)
                                  if _completion_times.get(name) else None),
            "hook_managed": _claude_hook_managed.get(name, False),
            "completion_note": (_completion_notes.get(name, "")
                                if _completion_sources.get(name) == "hook" else ""),
        }
        if entry["agent"] == "codex":
            entry["questions"] = _codex_questions(name)
            if name in cxa:
                entry["cxa"] = cxa[name]
        if plan := _plans.view(name, state_val):
            entry["plan"] = plan
        if state_val == SessionState.WAITING_INPUT.value and name not in shell_names:
            request = _waiting_request(name)
            if name in reported and request and request[0] == "other":
                record = reported[name]
                request = record["id"], _claude_permission.title(record) + "\n" + _one_line(
                    _claude_permission.text(record), 200)
            if request:
                entry["waiting_id"], entry["waiting_text"] = request
        session_list.append(entry)

    _push_waiting(session_list)
    # The board polls ids. What is being asked goes to the phone only.
    for entry in session_list:
        entry.pop("waiting_text", None)
    _push_completions(session_list)
    _push_plan_reminders(session_list)
    _push_questions(session_list)
    _push_unsent_drafts(session_list)

    content_hash = _content_hash(session_list)

    # Clean up timestamps and prompt cache for removed sessions
    active_names = {s["name"] for s in session_list}
    _prev_session_timestamps = {k: v for k, v in _prev_session_timestamps.items() if k in active_names}
    # An empty listing is how a failed `tmux list-sessions` looks (sessions.py
    # swallows the error); forgetting every push on it would re-send them all
    # on the next good poll.
    for gone in (set(_pushed_completions) - active_names) if active_names else ():
        del _pushed_completions[gone]
    for gone in (set(_pushed_waiting) - active_names) if active_names else ():
        del _pushed_waiting[gone]
    for gone in (set(_pushed_questions) - active_names) if active_names else ():
        del _pushed_questions[gone]
    for gone in set(_screen_idle_since) - active_names:
        del _screen_idle_since[gone]
    for gone in set(_unsent_seen) - active_names:
        del _unsent_seen[gone]
    for gone in set(_unsent_pushed) - active_names:
        del _unsent_pushed[gone]
    for gone in set(_last_known_prompt) - active_names:
        del _last_known_prompt[gone]

    # Persist timestamps to disk so they survive server restarts.
    # Written to a temporary file and renamed: a crash partway through a plain
    # write leaves truncated JSON, _load_timestamps() swallows the parse error
    # and returns {}, and every badge resets to zero — the failure this whole
    # mechanism exists to prevent.
    try:
        tmp_dir = os.path.dirname(_TS_PERSIST_PATH) or "."
        os.makedirs(tmp_dir, mode=0o700, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=tmp_dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(_prev_session_timestamps, f)
            os.replace(tmp_path, _TS_PERSIST_PATH)
        except Exception:
            os.unlink(tmp_path)
            raise
    except Exception:
        pass

    return {
        "version": 1,
        "updated_at": now,
        "sessions": session_list,
        "_hash": content_hash,
    }


# --- PI Review Gate helpers ---

def _atomic_json_write(path: str, data: dict) -> bool:
    """Write JSON to path atomically via write-then-rename. Returns False on error."""
    dir_ = os.path.dirname(path) or "."
    os.makedirs(dir_, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dir_, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False


def _verify_review_sig(card: str, focus: str, rv: str, exp: str, project: str, sig: str) -> bool:
    msg = "|".join([card, focus, rv, str(exp), project]).encode()
    expected = _hmac_mod.new(_REVIEW_SECRET.encode(), msg, hashlib.sha256).hexdigest()
    return secrets.compare_digest(expected, sig)


def _read_consumed_links(path: str) -> dict:
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return {"links": {}}


def _write_consumed_links(path: str, data: dict) -> bool:
    return _atomic_json_write(path, data)


def _write_overlay_link_access(card: str, rv: str, overlay_path: str) -> bool:
    """Append link_accessed entry to ticket review_history. Returns False if write fails."""
    try:
        with open(overlay_path) as f:
            data = json.load(f)
    except Exception:
        return True  # no overlay to update — not a write failure

    tickets = data.get("tickets", {})
    ticket = tickets.get(card)
    if ticket is None:
        return True  # unknown ticket — not a write failure

    history = ticket.setdefault("review_history", [])
    history.append({"action": "link_accessed", "reviewer": rv, "ts": datetime.now(timezone.utc).isoformat()})
    ticket["review_history"] = history[-50:]
    tickets[card] = ticket
    data["tickets"] = tickets

    return _atomic_json_write(overlay_path, data)


def _get_review_tickets() -> list:
    overlay_path = os.path.join(_REVIEW_OVERLAY_DIR, "ticket-overlay.json")
    try:
        with open(overlay_path) as f:
            data = json.load(f)
    except Exception:
        return []
    return [
        {"id": tid, "review_state": t.get("review_state", ""), "updated_at": t.get("updated_at", "")}
        for tid, t in data.get("tickets", {}).items()
        if t.get("review_state") == "needs_pi_review"
    ]


async def _purge_consumed_loop() -> None:
    """Hourly purge of consumed-links.json entries older than 7 days."""
    while True:
        await asyncio.sleep(3600)
        try:
            consumed_path = os.path.join(_REVIEW_OVERLAY_DIR, "consumed-links.json")
            lock_path = os.path.join(_REVIEW_OVERLAY_DIR, "overlay.lock")
            cutoff = datetime.now(timezone.utc) - timedelta(days=7)
            with _filelock.FileLock(lock_path, timeout=_REVIEW_LOCK_TIMEOUT):
                data = _read_consumed_links(consumed_path)
                links = data.get("links", {})
                pruned = {}
                for k, entry in links.items():
                    try:
                        ts = datetime.fromisoformat(entry.get("consumed_at", ""))
                        if ts.tzinfo is None:
                            ts = ts.replace(tzinfo=timezone.utc)
                        if ts >= cutoff:
                            pruned[k] = entry
                    except Exception:
                        pass
                if len(pruned) < len(links):
                    data["links"] = pruned
                    _write_consumed_links(consumed_path, data)
        except Exception as e:
            logger.warning("purge_consumed_loop error: %s", e)


async def _background_poller():
    """Background task that polls sessions every POLL_INTERVAL seconds,
    or faster for a few seconds after a kick (see _kick_poller)."""
    logger.info("Background poller started")
    while True:
        kick_event = _kick_event()
        kick_event.clear()
        last_start = time.monotonic()
        try:
            loop = asyncio.get_running_loop()
            snapshot = await loop.run_in_executor(None, _poll_sessions)
            poll_ms = int((time.monotonic() - last_start) * 1000)
            await _publish_state(snapshot, poll_ms)
            if poll_ms > SLOW_POLL_WARN_MS:
                logger.warning("Slow poll: %dms for %d sessions (pushes and persistence included)",
                               poll_ms, len(snapshot.get("sessions", [])))
            logger.debug(f"Polled {len(snapshot.get('sessions', []))} sessions in {poll_ms}ms")
        except Exception as e:
            logger.warning(f"Poller error: {e}", exc_info=True)

        delay = _next_poll_delay(time.monotonic(), last_start, _fast_until)
        try:
            await asyncio.wait_for(kick_event.wait(), timeout=delay)
        except asyncio.TimeoutError:
            continue
        # Woken early by a kick: sleep out whatever floor remains instead of
        # looping back to wait on the event again (it may still be set,
        # which would otherwise spin with no delay at all).
        remaining = _next_poll_delay(time.monotonic(), last_start, _fast_until)
        if remaining > 0:
            await asyncio.sleep(remaining)


# --- FastAPI App ---

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start background poller on startup, cancel on shutdown."""
    logger.info(f"Dashboard server starting on {BIND_HOST}:{BIND_PORT}")
    if not _CONTROL_SECRET:
        logger.warning(
            "CTB_CONTROL_SECRET not set -- mutating endpoints are DISABLED (503). "
            "Set it in .env; the systemd unit injects it via EnvironmentFile."
        )

    # Haiku rate-limiting semaphore: max 5 concurrent calls
    app.state.haiku_semaphore = asyncio.Semaphore(5)
    app.state.startup_ready = asyncio.Event()
    app.state.degraded = False

    # OAuth2 startup check (graceful)
    try:
        import google.auth.transport.requests as _gtr  # noqa: PLC0415
        import google.oauth2.credentials as _gcreds  # noqa: PLC0415
        _token_path = os.path.expanduser("~/.config/gcloud/application_default_credentials.json")
        if os.path.exists(_token_path):
            with open(_token_path) as _f:
                _cred_data = json.load(_f)
            _creds = _gcreds.Credentials(token=None, **{k: _cred_data[k] for k in ("client_id","client_secret","refresh_token","token_uri") if k in _cred_data})
            _creds.refresh(_gtr.Request())
            logger.info("OAuth2 startup check PASSED")
        else:
            logger.info("OAuth2 credentials not found, skipping startup check")
    except Exception as _e:
        logger.warning("OAuth2 startup check FAILED: %s — dashboard continues in degraded mode", _e)
        app.state.degraded = True

    app.state.startup_ready.set()

    _plans.start(lambda: _cached_state.get("sessions", []))
    task = asyncio.create_task(_background_poller())
    purge_task = asyncio.create_task(_purge_consumed_loop())
    app.state.purge_consumed_task = purge_task
    yield
    task.cancel()
    purge_task.cancel()
    for t in (task, purge_task):
        try:
            await t
        except asyncio.CancelledError:
            pass
    logger.info("Dashboard server shutting down")


app = FastAPI(
    title="CTB Dashboard",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
    expose_headers=["X-CTB-Pages", "X-CTB-Links", "X-CTB-Snapshot"],
)
_SESSION_SECRET_KEY = os.environ.get("SESSION_SECRET_KEY") or secrets.token_hex(32)
app.add_middleware(SessionMiddleware, secret_key=_SESSION_SECRET_KEY, max_age=72 * 3600)

# Serve static files (HTML frontend)
static_dir = os.path.join(os.path.dirname(__file__), "static")
if os.path.isdir(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.middleware("http")
async def _revalidate_static(request: Request, call_next):
    """Stop the browser reusing a copy of anything that moves.

    StaticFiles sends an ETag and Last-Modified but no Cache-Control, and a
    response with neither Cache-Control nor Expires is heuristically cached:
    the browser invents a freshness lifetime and serves the old file without
    asking. The dashboard's JS is the app itself, so a phone can keep running
    a previous deploy indefinitely -- which is exactly what a stale console
    looks like. 'no-cache' does not mean 'do not store': the copy is kept and
    revalidated, so an unchanged file still costs one 304.
    """
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    elif request.url.path.startswith("/api/"):
        # Live state, and none of it carried a Cache-Control, an ETag or an
        # Expires. A response with no freshness information at all is
        # heuristically cacheable -- the browser invents a lifetime and serves
        # the old body without asking -- which is the same trap this function
        # was written for, one directory over.
        #
        # On a phone that showed up as the importance of a session reading
        # wrong, and as a change to it lasting a few seconds and then coming
        # back: the board re-reads /api/pinned every ten seconds and adopts
        # what it gets, so a cached body undid the write that had just
        # succeeded. no-store rather than no-cache because there is nothing
        # here worth revalidating -- every one of these answers is a snapshot
        # of something that has probably already changed.
        response.headers["Cache-Control"] = "no-store"
    return response


def _asset_version() -> str:
    """Newest mtime across the served JS, as a cache-busting query value.

    Belt and braces with the header above: a URL that changes on deploy cannot
    be answered from any cache, including a service worker's, whatever the
    headers say.
    """
    newest = 0.0
    js_dir = os.path.join(static_dir, "js")
    if os.path.isdir(js_dir):
        for entry in os.scandir(js_dir):
            if entry.name.endswith(".js"):
                newest = max(newest, entry.stat().st_mtime)
    return str(int(newest))

_templates_dir = os.path.join(os.path.dirname(__file__), "templates")
templates = Jinja2Templates(directory=_templates_dir)

# Project-status integration (Phase C)


@app.get("/dev/cards")
async def dev_cards(request: Request):
    return templates.TemplateResponse(request, "dev_cards.html", {"csp_nonce": secrets.token_hex(16)})


@app.get("/")
async def root(request: Request):
    """Serve dashboard HTML via Jinja2 template with CSP nonce."""
    nonce = secrets.token_hex(16)
    # Allow existing inline scripts (tailwind config, main app JS) via 'unsafe-inline'.
    # Alpine uses @alpinejs/csp (eval-free build) so no 'unsafe-eval' needed.
    # A report's own CSP blocks resource loading. The enclosing page must
    # also prevent the sandbox from navigating its frame to an external site.
    csp = (
        f"script-src 'self' 'unsafe-inline' 'nonce-{nonce}' "
        "https://cdn.tailwindcss.com https://cdn.jsdelivr.net "
        "https://fonts.googleapis.com; object-src 'none'; frame-src 'self'"
    )
    response = templates.TemplateResponse(
        request,
        "index.html",
        {
            "csp_nonce": nonce,
            "dashboard_url": os.environ.get("CTB_DASHBOARD_URL", ""),
            "asset_v": _asset_version(),
        },
    )
    response.headers["Content-Security-Policy"] = csp
    # Dashboard HTML embeds its JS inline; never let a browser serve a stale
    # copy after a deploy (otherwise new client code silently 404s new routes).
    response.headers["Cache-Control"] = "no-store"
    return response


async def get_haiku_semaphore(request: Request) -> asyncio.Semaphore:
    return request.app.state.haiku_semaphore


@app.get("/api/sessions")
async def get_sessions():
    """REST endpoint: current session state snapshot."""
    return _cached_state


async def _session_event_generator(
    clock=time.monotonic, heartbeat: float = SSE_HEARTBEAT_SECONDS,
) -> AsyncGenerator[dict, None]:
    """Yield the snapshot when its content changes, or every `heartbeat`s regardless.

    Waits on the publish event rather than sleeping a fixed interval, so a
    change reaches the browser as soon as the poll that saw it lands. The
    heartbeat is a deadline, not a counter: it is the latest *published*
    snapshot within `heartbeat` seconds for a client that is keeping up. It
    says nothing about a stalled poller or a backed-up connection.
    """
    last_hash = ""
    seen = -1
    next_beat = clock() + heartbeat
    while True:
        if _state_rev == seen:
            try:
                await asyncio.wait_for(_state_event().wait(), max(0.0, next_beat - clock()))
            except asyncio.TimeoutError:
                pass
        seen = _state_rev
        snapshot = _cached_state
        now = clock()
        current_hash = snapshot.get("_hash", "")
        if (current_hash and current_hash != last_hash) or now >= next_beat:
            last_hash = current_hash
            next_beat = now + heartbeat
            yield {"event": "sessions", "data": json.dumps(snapshot, ensure_ascii=False)}


@app.get("/api/sessions/stream")
async def session_stream():
    """SSE endpoint: real-time session state updates."""
    return EventSourceResponse(_session_event_generator())


# The console deepens this on demand as the reader scrolls back. Bounded so a
# crafted request cannot ask tmux for an unbounded capture and ship it back.
_MAX_LOG_LINES = 5000


# tmux keeps a pane at the width of whatever client last attached, and a
# session nobody ever attached to sits at the 80-column default. That width --
# not the browser's -- is what breaks the console's lines, and it is why they
# come out ragged: the sessions here are anywhere between 80 and 159 columns.
# capture-pane -J rejoins tmux's own soft wraps, but Claude's TUI hard-wraps its
# output at the pane width itself, and those breaks are real newlines that
# nothing downstream can undo.
#
# So widen the pane instead, and only when nobody is watching it in a terminal.
# resize-window flips the window to a manual size, which would leave a later
# attach mis-fitted, so the option is handed straight back: the new width holds
# while the session is detached, and the next client to attach re-fits it.
#
# Only what tmux draws from here on is wide -- scrollback keeps the wrapping it
# was written with.
_MIN_FIT_COLS = 80
_MAX_FIT_COLS = 400


def _fit_pane(name: str, cols: int) -> None:
    cols = max(_MIN_FIT_COLS, min(_MAX_FIT_COLS, cols))
    try:
        probe = subprocess.run(
            ["tmux", "display", "-p", "-t", name,
             "#{session_attached} #{window_width} #{window_height}"],
            capture_output=True, text=True, timeout=5,
        )
        if probe.returncode != 0:
            return
        attached, width, height = probe.stdout.split()
        if attached != "0" or int(width) >= cols:
            return
        subprocess.run(
            ["tmux", "resize-window", "-t", name, "-x", str(cols), "-y", height],
            capture_output=True, text=True, timeout=5,
        )
        _PANE_COLS.pop(name, None)
        subprocess.run(
            ["tmux", "set", "-w", "-t", name, "-u", "window-size"],
            capture_output=True, text=True, timeout=5,
        )
    except (subprocess.TimeoutExpired, ValueError):
        return


# The width changes only when something resizes the pane, and the console polls
# every 2 seconds -- so ask tmux once and reuse the answer for a while. The
# probe is cheap (~4ms) but it is a blocking subprocess inside an async handler,
# and it was doubling the per-poll cost of the endpoint for a number that
# rarely moves.
#
# Rarely, not never, and not only through us: a terminal attaching or a
# resize-window from a shell never passes through _fit_pane, so an entry kept
# for the life of the process would be permanently wrong. The direction that
# matters is cached < actual -- every row that happens to be exactly the
# remembered width then reads as cut at the margin, and its links are dropped
# or joined to the row below. A short life keeps nearly all of the saved
# probes and lets a stale width heal on its own, the way it did before there
# was a cache at all.
_PANE_COLS_TTL = 10.0
_PANE_COLS: dict[str, tuple[int, float]] = {}


_SGR_RE = re.compile(r"\x1b\[[0-9;]*m")
_DIM_RE = re.compile(r"\x1b\[(?:[0-9;]*;)?2(?:;[0-9;]*)?m")
_BOX_RE = re.compile(r"^[\s\u00a0]*\u276f[\s\u00a0]*(.*)$")


def box_is_ghost(raw_lines: list[str]) -> bool | None:
    """Whether the text in Claude Code's input box is a ghost suggestion.

    Claude Code draws a suggested prompt in the box as dim text (SGR 2); a
    Tab makes it real, and typed text is never dim. Plain capture-pane drops
    the attribute, so the two look identical to the client -- this reads the
    escape-coded capture and answers for the last box line. None when there
    is no box with text in it.
    """
    for raw in reversed(raw_lines):
        plain = _SGR_RE.sub("", raw)
        m = _BOX_RE.match(plain)
        if not m:
            continue
        text = m.group(1).rstrip()
        if not text:
            return None
        # Dim opened before the first character of the text, and not reset
        # in between: the escapes after the ❯ and before that character.
        head = raw[: raw.index(text[0], raw.index("\u276f"))]
        after_prompt = head[head.index("\u276f"):]
        return bool(_DIM_RE.search(after_prompt))
    return None


def box_draft(raw_lines: list[str]) -> tuple | None:
    """The text in Claude Code's input box and whether it is a suggestion.

    -> (text, ghost) for a box with something in it, else None. The escape
    codes carry the answer, so both come off the one capture; see
    box_is_ghost() for how a suggestion is told from typed text.
    """
    for raw in reversed(raw_lines):
        plain = _SGR_RE.sub("", raw)
        m = _BOX_RE.match(plain)
        if not m:
            continue
        text = m.group(1).rstrip()
        if not text:
            return None
        return text, bool(box_is_ghost([raw]))
    return None


def _box_draft(name: str) -> tuple | None:
    try:
        r = subprocess.run(
            ["tmux", "capture-pane", "-t", name, "-p", "-e", "-S-15"],
            capture_output=True, text=True, timeout=5,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if r.returncode != 0:
        return None
    return box_draft(r.stdout.split("\n"))


def _box_ghost(name: str) -> bool | None:
    try:
        r = subprocess.run(
            ["tmux", "capture-pane", "-t", name, "-p", "-e", "-S-15"],
            capture_output=True, text=True, timeout=5,
        )
    except subprocess.TimeoutExpired:
        return None
    if r.returncode != 0:
        return None
    return box_is_ghost(r.stdout.split("\n"))


def _pane_cols(name: str) -> int:
    """The pane's width, so the console can tell a wrapped line from a whole one.

    -J rejoins tmux's own wrapping and trims the trailing padding with it, so
    from the text alone every line looks deliberately ended -- a log line that
    happens to finish with a URL is indistinguishable from the first half of a
    wrapped one. The width is the difference: only a row filled to the last
    column can have been cut there.

    pane_width, not window_width: capture-pane captures a pane, and a window
    split vertically holds panes half its width. Asking for the window's width
    there reports roughly double the columns the text was wrapped at, so no
    line ever matches and the console silently stops rejoining anything.

    0 when tmux will not say, which the console reads as "do not guess".
    """
    cached = _PANE_COLS.get(name)
    if cached is not None and time.monotonic() - cached[1] < _PANE_COLS_TTL:
        return cached[0]
    try:
        probe = subprocess.run(
            ["tmux", "display", "-p", "-t", name, "#{pane_width}"],
            capture_output=True, text=True, timeout=5,
        )
        if probe.returncode != 0:
            return 0
        cols = int(probe.stdout.strip() or 0)
    except (subprocess.TimeoutExpired, ValueError):
        return 0
    _PANE_COLS[name] = (cols, time.monotonic())
    return cols


@app.get("/api/sessions/{name}/answer")
async def get_session_answer(name: str):
    """The agent's last answer as markdown + sanitized html, from its transcript."""
    if not _SESSION_NAME_RE.match(name):
        raise HTTPException(status_code=422, detail="Invalid session name")
    agent = _answer_source.agent_of(name)
    if agent is None:
        return JSONResponse({"error": "Claude/Codex 세션이 아닙니다"}, status_code=409)

    def work():
        ans = _answer_source.get_answer(name, agent)
        return {"agent": ans.agent, "markdown": ans.markdown,
                "html": _answer_source.render_html(ans.markdown),
                "streaming": ans.streaming, "source": ans.source}
    try:
        return await asyncio.get_running_loop().run_in_executor(None, work)
    except _answer_source.AnswerError as e:
        return JSONResponse({"error": e.message}, status_code=e.status)


class TenSecondsRecord(BaseModel):
    run: str = Field(pattern=r"^[A-Za-z0-9_\-]{1,40}$")
    session: str = Field(pattern=r"^[a-zA-Z0-9_\-:.]{1,64}$")
    lasted_s: int = Field(ge=0, le=10)
    completed: bool
    note: str = Field(default="", max_length=2000)


@app.post("/api/ten-seconds", dependencies=[Depends(require_control_token)])
async def post_ten_seconds(rec: TenSecondsRecord, request: Request):
    """Append one 10초만 record. The audit line carries the note's length only."""
    client = request.client.host if request.client else None
    await asyncio.get_running_loop().run_in_executor(
        None, _ten_seconds.append, rec.model_dump())
    _audit("ten_seconds", rec.session, client, True,
           f"{rec.lasted_s}s|note{len(rec.note)}chars")
    return {"ok": True}


@app.get("/api/ten-seconds", dependencies=[Depends(require_control_token)])
async def get_ten_seconds(limit: int = 50):
    """Recent runs, newest first. Private, so it needs the token even to read."""
    limit = max(1, min(500, limit))
    return await asyncio.get_running_loop().run_in_executor(
        None, _ten_seconds.recent, limit)


@app.get("/api/sessions/{name}/visualizations")
async def list_session_visualizations(name: str):
    """Codex `visualize{...}` references in this session's rollout, oldest first."""
    if not _SESSION_NAME_RE.match(name):
        raise HTTPException(status_code=422, detail="Invalid session name")
    if _answer_source.agent_of(name) != "codex":
        raise HTTPException(status_code=404, detail="Codex 세션이 아닙니다")
    try:
        return await asyncio.get_running_loop().run_in_executor(
            None, _visualize.list_visualizations, name)
    except _answer_source.AnswerError as e:
        return JSONResponse({"detail": e.message}, status_code=e.status)


@app.get("/api/sessions/{name}/visualizations/{vid}")
async def get_session_visualization(name: str, vid: str):
    """One referenced fragment, rendered into a standalone page.

    The id is looked up in the session's own rollout; no path comes from the
    client. The sandbox header is repeated here so even opening this URL
    directly gives the page no access to the dashboard's origin.
    """
    if not _SESSION_NAME_RE.match(name):
        raise HTTPException(status_code=422, detail="Invalid session name")
    if _answer_source.agent_of(name) != "codex":
        raise HTTPException(status_code=404, detail="Codex 세션이 아닙니다")

    def work():
        with open(_visualize.render(name, vid), encoding="utf-8") as fh:
            return fh.read()
    try:
        html = await asyncio.get_running_loop().run_in_executor(None, work)
    except _answer_source.AnswerError as e:
        return JSONResponse({"detail": e.message}, status_code=e.status)
    return HTMLResponse(html, headers={"Content-Security-Policy": "sandbox allow-scripts"})


@app.get("/api/sessions/{name}/log")
async def get_session_log(name: str, lines: int = 50, fit: int = 0, since: str = ""):
    """Return recent tmux pane output for a session.

    fit: columns the console can show. Sent when a session is opened, not on
    every poll -- a resize is a repaint for the program in the pane.
    """
    if not _SESSION_NAME_RE.match(name):
        raise HTTPException(status_code=422, detail="Invalid session name")
    lines = max(1, min(_MAX_LOG_LINES, lines))
    if fit:
        _fit_pane(name, fit)
    try:
        result = subprocess.run(
            # -J joins pane-width-wrapped lines back into their original form.
            # Without it, a copied block inherits artificial line breaks at
            # whatever width the tmux pane happened to be.
            # -e keeps the agents' own styling; parse_capture() derives the
            # plain text (identical to a plain capture) and the style runs.
            ["tmux", "capture-pane", "-t", name, "-p", "-J", "-e", f"-S-{lines}"],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode != 0:
            raise HTTPException(status_code=404, detail="Session not found")
        ghost = _box_ghost(name)
        # A fingerprint of what the client would paint. The console polls
        # every two seconds and most polls find the pane unchanged; with
        # `since` set to the last fingerprint it gets a short answer and
        # skips the repaint instead of rebuilding forty lines for nothing.
        # Over the escape-coded capture, so a pane whose text is unchanged
        # but whose styling moved (dim to bright, a colour change) is still a
        # change: the client paints styles now. Taken before parsing, so an
        # unchanged pane costs no parse.
        digest = hashlib.sha1(
            f"{ghost}\n{result.stdout}".encode("utf-8", "surrogateescape")
        ).hexdigest()[:16]
        if since and since == digest:
            return {"session": name, "unchanged": True, "hash": digest}
        plain, styles, palette = parse_capture(result.stdout)
        return {
            "session": name, "log": plain, "cols": _pane_cols(name),
            # Ghost or typed: the client cannot tell from the plain capture.
            "ghost": ghost, "hash": digest,
            "styles": styles, "palette": palette,
        }
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="tmux timeout")


@app.get("/api/sessions/{name}/math")
async def get_session_math(name: str):
    """Display-math TeX of a Claude session, from its transcript. The pane
    text is lossy (markdown escapes eaten), so the console renders from this."""
    if not _SESSION_NAME_RE.match(name):
        raise HTTPException(status_code=422, detail="Invalid session name")
    loop = asyncio.get_event_loop()
    cwd = await loop.run_in_executor(None, get_session_path, name)
    return await loop.run_in_executor(None, _read_math_blocks, cwd)


class PromptRequest(BaseModel):
    text: str
    # True routes the text straight into a bash-only session's pane (see
    # session_create.launch_shell_session) instead of through the Claude
    # readiness gate below. That gate has nothing to read in a shell session
    # -- there is no Claude UI, so no state to classify -- and the refusal it
    # would otherwise produce ("shell") is exactly the pane this mode is for.
    shell: bool = False


# The foreground commands a shell-mode send is allowed to reach, beyond the
# plain shells is_shell() already recognises -- the point of this mode is
# typing secrets at exactly these prompts (a sudo password, an ssh/mysql/
# psql login, a gpg passphrase, a REPL). A deny-list was tried first and
# rejected: it named interactive risk tools like `vim`/`less`/`tmux` instead
# of the thing actually being guarded against (reaching Claude), so it let
# through anything unanticipated and blocked ordinary tools nobody intended
# to block. This is deliberately an allow-list instead: unknown or
# unanticipated is refused, by name, rather than guessed at.
_SHELL_PROMPT_ALLOWED_EXTRA = frozenset({
    "sudo", "su", "ssh", "passwd", "gpg", "mysql", "psql", "sqlite3",
    "python", "python3",
})


def _shell_command_allowed(cmd: str | None) -> bool:
    if cmd is None:
        return False
    base = cmd.strip().lstrip("-").lower()
    # tmux can report the interpreter leading an SSH wrapper's process
    # group as python3.12 even when it was launched with python3.
    return (is_shell(cmd) or base in _SHELL_PROMPT_ALLOWED_EXTRA
            or re.fullmatch(r"python3\.[0-9]+", base) is not None)


async def _shell_prompt(name: str, req: "PromptRequest", client: str | None) -> Dict[str, Any]:
    """The `shell=True` half of session_prompt: type raw text into a
    bash-only pane, refusing only when the text could reach something other
    than the narrow set of prompts this mode exists for.

    No readiness gate, no mode characters, no multi-line paste -- a shell
    session is for typing exactly what was given, the way a terminal would.
    What is refused is deliberately an allow-list (see
    _SHELL_PROMPT_ALLOWED_EXTRA) rather than a list of things to block: a
    pane running claude, or a foreground command tmux could not identify, or
    simply a command this mode was never meant to reach, is refused by name
    rather than guessed at.
    """
    def _refuse(reason: str, message: str) -> Response:
        _audit("prompt", name, client, False, reason)
        return Response(
            content=json.dumps(
                {"session": name, "status": "refused", "reason": reason, "message": message},
                ensure_ascii=False,
            ),
            status_code=409,
            media_type="application/json",
        )

    loop = asyncio.get_running_loop()
    cmd = await loop.run_in_executor(None, pane_command, name)
    if cmd is None:
        return _refuse(
            "unknown_pane",
            "현재 포그라운드 명령을 확인할 수 없어 전송을 막았습니다.",
        )
    if not _shell_command_allowed(cmd):
        return _refuse(
            "command_not_allowed",
            f"현재 실행 중인 '{cmd}'에는 셸 입력을 보낼 수 없습니다. 터미널에서 직접 입력하세요.",
        )
    # A command on the allow-list can still be Claude itself, sharing a
    # process group with the bash that launched it -- tmux then reports the
    # group leader ('bash'), not 'claude'. Same quirk session_readiness
    # guards against on the ordinary path.
    if await loop.run_in_executor(None, _pane_runs_agent, name):
        return _refuse(
            "claude_running",
            "이 창에서 Claude 또는 Codex가 실행 중이라 셸 입력을 차단했습니다.",
        )

    # A single line only: send_shell_line types exactly what it is given and
    # presses Enter once, so a second line would either be silently dropped
    # or run as a second command the caller never saw. One trailing line
    # ending is accepted and stripped -- a textarea or `echo` commonly adds
    # one -- but anything after that is a real second line.
    text = req.text
    if text.endswith("\r\n"):
        text = text[:-2]
    elif text.endswith("\n"):
        text = text[:-1]
    if not text or "\n" in text or "\r" in text:
        _audit("prompt", name, client, False, "invalid_text")
        raise HTTPException(status_code=422, detail="Shell text must be a single line")
    # Lower than the prompt cap the caller already passed -- see
    # MAX_SHELL_LINE_BYTES for why this path has its own.
    size = len(text.encode("utf-8"))
    if size > _MAX_SHELL_LINE_BYTES:
        _audit("prompt", name, client, False, "too_long")
        raise HTTPException(
            status_code=413,
            detail=f"Shell text too long: {size} bytes (limit {_MAX_SHELL_LINE_BYTES})",
        )
    # Control characters (other than the trailing line ending already
    # stripped above) have no business in a line that is typed, not pasted
    # -- send-keys -l would type them as raw bytes into the pane.
    if any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in text):
        _audit("prompt", name, client, False, "invalid_text")
        raise HTTPException(status_code=422, detail="Shell text must not contain control characters")

    analyzer = _state_analyzer
    before = await loop.run_in_executor(
        None, lambda: analyzer.get_screen_content(name, use_cache=False)
    )
    try:
        await loop.run_in_executor(None, send_shell_line, name, text)
    except RuntimeError as e:
        _audit("prompt", name, client, False, "tmux_failed")
        raise HTTPException(status_code=502, detail=str(e))

    # The `before` capture above is now stale -- without this, the poller
    # could read it back out of cache instead of what tmux shows now.
    analyzer.invalidate(name)
    _kick_poller()

    await asyncio.sleep(_SEND_CONFIRM_DELAY)
    after = await loop.run_in_executor(
        None, lambda: analyzer.get_screen_content(name, use_cache=False)
    )
    confirmed = bool(after) and after != before
    _audit("prompt", name, client, True, "shell")
    return {
        "session": name,
        "status": "sent",
        "confirmed": confirmed,
        "submitted": True,
    }


_structured_input: set[str] = set()
_manual_writers: dict[str, int] = {}


async def _manual_input(name: str):
    """Don't interleave a model picker or a batch of answers with hand-typed input."""
    if name in _structured_input:
        raise HTTPException(status_code=409, detail="이 세션에 입력을 보내고 있습니다.")
    _manual_writers[name] = _manual_writers.get(name, 0) + 1
    try:
        yield
    finally:
        _manual_writers[name] -= 1
        if not _manual_writers[name]:
            del _manual_writers[name]


@app.post("/api/sessions/{name}/prompt", dependencies=[Depends(require_control_token), Depends(_manual_input)])
async def session_prompt(name: str, req: PromptRequest, request: Request):
    """Type a prompt into a session and submit it."""
    client = request.client.host if request.client else None
    if not _SESSION_NAME_RE.match(name):
        _audit("prompt", name, client, False, "invalid_name")
        raise HTTPException(status_code=422, detail="Invalid session name")

    if not _rate_limiter.allow():
        _audit("prompt", name, client, False, "rate_limited")
        raise HTTPException(status_code=429, detail="Too many control requests")

    loop = asyncio.get_running_loop()
    if not await loop.run_in_executor(None, session_exists, name):
        _audit("prompt", name, client, False, "no_session")
        raise HTTPException(status_code=404, detail="Session not found")

    # Same limit send_prompt enforces below -- see MAX_PROMPT_BYTES in
    # session_input.py for why it's this value and why it's byte-based.
    # Checked here too so the rejection is a clean 413 instead of the
    # ValueError send_prompt would otherwise raise from inside the executor.
    size = len(req.text.encode("utf-8"))
    if size > _MAX_PROMPT_BYTES:
        _audit("prompt", name, client, False, "too_long")
        raise HTTPException(
            status_code=413,
            detail=f"Text too long: {size} bytes (limit {_MAX_PROMPT_BYTES})",
        )

    if req.shell:
        return await _shell_prompt(name, req, client)

    # Refuse rather than send blind: on a phone the screen is not visible, and
    # tmux send-keys succeeds even when a shell or a permission prompt would
    # swallow the text.
    analyzer = _state_analyzer
    state = await loop.run_in_executor(
        None, lambda: analyzer.get_state(name, None, False)
    )
    before = await loop.run_in_executor(
        None, lambda: analyzer.get_screen_content(name, use_cache=False)
    )
    cmd = await loop.run_in_executor(None, pane_command, name)
    # Only worth the process walk when the reported command looks like a shell,
    # which is the only case where it changes the answer.
    claude_running = False
    if is_shell(cmd):
        claude_running = await loop.run_in_executor(None, _pane_runs_agent, name)
    can_send, reason, message = classify_readiness(
        state, before, cmd, claude_running, req.text
    )
    if not can_send:
        _audit("prompt", name, client, False, reason)
        return Response(
            content=json.dumps(
                {
                    "session": name,
                    "status": "refused",
                    "reason": reason,
                    "state": state.value,
                    "message": message,
                },
                ensure_ascii=False,
            ),
            status_code=409,
            media_type="application/json",
        )

    via_field = reason == "free_text"
    try:
        if via_field:
            # An AskUserQuestion chooser: the text answers it through its
            # "Type something." field instead of going to the input box.
            row, focused = free_text_row(before)
            submitted = await loop.run_in_executor(
                None, send_free_text, name, req.text, row, focused)
        else:
            submitted = await loop.run_in_executor(None, send_prompt, name, req.text)
    except ValueError as e:
        _audit("prompt", name, client, False, "invalid_text")
        raise HTTPException(status_code=422, detail=str(e))
    except RuntimeError as e:
        _audit("prompt", name, client, False, "tmux_failed")
        raise HTTPException(status_code=502, detail=str(e))

    # Same reason as _shell_prompt: `before` is now stale.
    analyzer.invalidate(name)
    _kick_poller()

    # Confirm something actually changed on screen. tmux reports success for a
    # send that landed nowhere, so this is the only evidence we have.
    await asyncio.sleep(_SEND_CONFIRM_DELAY)
    after = await loop.run_in_executor(
        None, lambda: analyzer.get_screen_content(name, use_cache=False)
    )
    confirmed = bool(after) and after != before
    if not confirmed:
        logger.warning("prompt to %s produced no screen change", name)
    # submitted is the stronger fact: the text left the input box. A screen
    # that changed only because the text appeared in the box is not a send.
    reason = None if submitted is not False else "left_in_box"
    if reason is None and not confirmed:
        reason = "unconfirmed"
    if via_field:
        reason = f"free_text|{reason}" if reason else "free_text"
    _audit("prompt", name, client, True, reason)
    result = {
        "session": name,
        "status": "sent",
        "state": state.value,
        "confirmed": confirmed,
        "submitted": submitted is not False,
    }
    if via_field:
        result["answer_field"] = True
    elif submitted is not False and name.startswith("codex_") and new_queued_prompt(before, after, req.text):
        result["queued"] = True
    return result


class KeyRequest(BaseModel):
    key: str
    # Which gesture sent it -- 'pad', 'empty:keydown', 'empty:beforeinput:…'.
    # Recorded only: a phone was sending Enters nobody pressed, and the audit
    # line is how the event behind them gets named.
    via: str | None = None


@app.post("/api/sessions/{name}/key", dependencies=[Depends(require_control_token), Depends(_manual_input)])
async def session_key(name: str, req: KeyRequest, request: Request):
    """Send one allowlisted key -- how a phone answers Claude's prompts.

    No readiness gate here on purpose: the state this is most needed in is
    exactly the one send_prompt refuses (WAITING_INPUT). Safety comes from the
    allowlist instead: without it, arbitrary key sequences would let this
    endpoint type into a bare shell that classify_readiness would have
    refused as a target for send_prompt.
    """
    client = request.client.host if request.client else None
    if not _SESSION_NAME_RE.match(name):
        _audit("key", name, client, False, "invalid_name")
        raise HTTPException(status_code=422, detail="Invalid session name")

    # Checked at the boundary, before dispatching anywhere. send_key repeats the
    # check as defence in depth, but the endpoint must not depend on it.
    if req.key not in ALLOWED_KEYS:
        _audit("key", name, client, False, "key_not_allowed")
        raise HTTPException(
            status_code=422,
            detail=f"Key not allowed. Allowed: {sorted(ALLOWED_KEYS)}",
        )

    if not _rate_limiter.allow():
        _audit("key", name, client, False, "rate_limited")
        raise HTTPException(status_code=429, detail="Too many control requests")

    loop = asyncio.get_running_loop()
    if not await loop.run_in_executor(None, session_exists, name):
        _audit("key", name, client, False, "no_session")
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        await loop.run_in_executor(None, send_key, name, req.key)
    except ValueError:
        _audit("key", name, client, False, "key_not_allowed")
        raise HTTPException(
            status_code=422,
            detail=f"Key not allowed. Allowed: {sorted(ALLOWED_KEYS)}",
        )
    except RuntimeError as e:
        _audit("key", name, client, False, "tmux_failed")
        raise HTTPException(status_code=502, detail=str(e))
    _state_analyzer.invalidate(name)
    if req.key in ("Escape", "C-c"):
        # These two can end a WORKING turn; clear the hold so the next poll
        # is free to show IDLE instead of riding out _WORKING_HOLD_SECONDS.
        # If work is actually still going, the next raw WORKING re-sets it.
        _hold_clear_pending.add(name)
    _kick_poller()
    via = (req.via or "")[:40]
    _audit("key", name, client, True, f"{req.key}|{via}" if via else req.key)
    return {"session": name, "status": "sent", "key": req.key}


@app.post("/api/sessions/{name}/interrupt", dependencies=[Depends(require_control_token)])
async def session_interrupt(name: str, request: Request):
    """Send ESC to stop whatever the session is doing (the bot's /stop)."""
    client = request.client.host if request.client else None
    if not _SESSION_NAME_RE.match(name):
        _audit("interrupt", name, client, False, "invalid_name")
        raise HTTPException(status_code=422, detail="Invalid session name")

    loop = asyncio.get_running_loop()
    if not await loop.run_in_executor(None, session_exists, name):
        _audit("interrupt", name, client, False, "no_session")
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        await loop.run_in_executor(None, send_interrupt, name)
    except RuntimeError as e:
        _audit("interrupt", name, client, False, "tmux_failed")
        raise HTTPException(status_code=502, detail=str(e))
    _state_analyzer.invalidate(name)
    _hold_clear_pending.add(name)  # same reasoning as Escape/C-c in session_key
    _kick_poller()
    _audit("interrupt", name, client, True)
    return {"session": name, "status": "interrupted"}


class DeleteRequest(BaseModel):
    force: bool = False
    allow_worktree: bool = True


# --- file upload: something for the session to work on -------------------------

# Its own budget. An upload is one request that can carry 25 MB, so letting it
# share the control limiter would mean a photo burst from a phone eating the
# allowance that stops a session doing damage.
_upload_limiter = _RateLimiter(
    max_events=int(os.environ.get("CTB_UPLOAD_RATE_MAX", "60")),
    window=float(os.environ.get("CTB_UPLOAD_RATE_WINDOW", "60")),
)


# A counter, not a semaphore. Nobody waits: over the cap the answer is "busy,
# try again", which is what a phone should be told anyway. That also sidesteps
# the semaphore's cancellation corner -- a permit granted to an acquire that is
# being cancelled can be lost, and a lost permit lowers the cap permanently.
# The event loop is single-threaded, so this needs no lock.
_upload_inflight = 0


@app.post("/api/sessions/{name}/upload", dependencies=[Depends(require_control_token)])
async def session_upload(name: str, request: Request, filename: str = ""):
    """One file, raw in the body, into the session project's upload folder.

    Raw body rather than multipart, for one reason that matters: FastAPI parses
    a declared multipart form BEFORE the route's dependencies run, so the
    control token would be checked only after an unauthenticated caller had
    already spooled their payload to disk. Reading the stream by hand here
    happens after the token, after the rate limit, and after the session is
    known -- and the ceiling below counts bytes actually received, which is the
    only number a caller cannot lie about.
    """
    client = request.client.host if request.client else None
    if not _SESSION_NAME_RE.match(name) or ":" in name:
        # ':' is legal in the shared session-name pattern but is also tmux
        # target syntax -- 'sess:1.0' names another pane, whose directory is
        # not the one the user is looking at.
        _audit("upload", name, client, False, "invalid_name")
        raise HTTPException(status_code=422, detail="Invalid session name")

    if not _upload_limiter.allow():
        _audit("upload", name, client, False, "rate_limited")
        raise HTTPException(status_code=429, detail="Too many uploads")

    # The rate limiter counts starts; this counts the ones still running, which
    # is what actually bounds the descriptors held open by slow senders.
    global _upload_inflight
    if _upload_inflight >= _UPLOAD_CONCURRENCY:
        _audit("upload", name, client, False, "busy")
        raise HTTPException(
            status_code=503, detail="다른 업로드가 진행 중입니다. 잠시 후 다시 시도하세요."
        )
    _upload_inflight += 1
    try:
        return await _do_upload(name, request, filename, client)
    finally:
        _upload_inflight -= 1


async def _do_upload(name: str, request: Request, filename: str, client):
    loop = asyncio.get_running_loop()
    # The two calls that genuinely block are tmux subprocesses, and both happen
    # before anything is held. Everything after this point is local-filesystem
    # syscalls run inline, on purpose -- see below.
    if not await loop.run_in_executor(None, session_exists, name):
        _audit("upload", name, client, False, "no_session")
        raise HTTPException(status_code=404, detail="Session not found")
    session_path = await loop.run_in_executor(None, get_session_path, name)

    safe = _upload_safe_name(filename)

    # From here to the end there is exactly one await that holds resources --
    # the body read -- and every resource is owned by a `finally` before it.
    #
    # The filesystem work is deliberately NOT in an executor. Cancelling
    # run_in_executor does not stop the worker thread, which opens two holes
    # that no amount of bookkeeping closes: a descriptor created by a worker
    # whose await is never resumed is leaked with nothing holding it, and a
    # cleanup that runs while the worker is still going closes descriptors out
    # from under it. These are os.open/os.write/os.unlink on a local disk,
    # measured in microseconds; the thread was never buying anything.
    try:
        root, project = _upload_project(session_path)
        dir_fd = _upload_open_dir(root, project)
    except UploadError as e:
        _audit("upload", name, client, False, e.code)
        raise HTTPException(status_code=e.status, detail=e.message)

    try:
        try:
            budget, key = _upload_reserve(dir_fd, _UPLOAD_MAX)
        except UploadError as e:
            _audit("upload", name, client, False, e.code)
            raise HTTPException(status_code=e.status, detail=e.message)

        try:
            try:
                fd, stored = _upload_create(dir_fd, safe)
            except UploadError as e:
                _audit("upload", name, client, False, e.code)
                raise HTTPException(status_code=e.status, detail=e.message)

            written = 0
            kept = False
            failure = None

            async def read_body():
                nonlocal written, kept, failure
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > budget:
                        # A budget below the per-file ceiling was cut by the
                        # folder quota; blaming the file sent the user looking
                        # at its name instead of at a full .ctb-uploads.
                        if budget < _UPLOAD_MAX:
                            failure = ("dir_full", 507,
                                       f"{_UPLOAD_DIRNAME} 가 가득 찼습니다 "
                                       f"(남은 공간 {budget // (1024 * 1024)}MB). "
                                       "정리한 뒤 다시 시도하세요.")
                        else:
                            failure = ("too_large", 413,
                                       f"파일이 너무 큽니다 (한도 {budget // (1024 * 1024)}MB)")
                        return
                    _upload_write(fd, chunk)
                if written == 0:
                    failure = ("empty", 400, "빈 파일입니다")
                else:
                    kept = True

            try:
                # Around the whole read, not inside the loop. A deadline
                # checked per chunk never fires for the classic slowloris,
                # which sends the headers and then nothing at all: the
                # `async for` is parked awaiting a first chunk that never
                # comes, and the check sits on the far side of that await
                # holding two descriptors.
                await asyncio.wait_for(read_body(), _UPLOAD_TIMEOUT)
            except asyncio.TimeoutError:
                failure = ("timeout", 408, "업로드가 너무 오래 걸립니다")
            except ClientDisconnect:
                failure = ("disconnected", 499, "전송이 끊겼습니다")
            except UploadError as e:
                failure = (e.code, e.status, e.message)
            finally:
                # Anything that is not a complete file is removed, whatever
                # ended it -- a return above, a disconnect, ENOSPC, the receive
                # deadline, or the cancellation that arrives as BaseException
                # and would walk straight past an `except`. A partial file is
                # worse than no file: the user hands its path to Claude and
                # gets a confident answer about half of one.
                try:
                    if not kept:
                        _upload_unlink(dir_fd, stored, fd)
                finally:
                    os.close(fd)

            if failure is not None:
                code, status, message = failure
                _audit("upload", name, client, False, code)
                raise HTTPException(status_code=status, detail=message)
        finally:
            _upload_release(key, budget)
    finally:
        os.close(dir_fd)

    path = str(root / project / _UPLOAD_DIRNAME / stored)
    _audit("upload", name, client, True, f"{written}B")
    return {
        "session": name,
        "name": stored,
        "path": path,
        "dir": str(root / project / _UPLOAD_DIRNAME),
        "bytes": written,
    }


@app.get("/api/sessions/{name}/delete-check")
async def session_delete_check(name: str):
    """Report whether a session is safe to delete (git commit/push/merge state)."""
    if not _SESSION_NAME_RE.match(name):
        raise HTTPException(status_code=422, detail="Invalid session name")
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, check_delete_safety, name)


@app.post("/api/sessions/{name}/delete", dependencies=[Depends(require_control_token)])
async def session_delete(name: str, req: DeleteRequest, request: Request):
    """Delete a session. Blocks unsafe deletes unless force=True."""
    if not _SESSION_NAME_RE.match(name):
        raise HTTPException(status_code=422, detail="Invalid session name")
    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(
        None, _delete_and_remember, name, req.force, req.allow_worktree)
    _audit(
        "delete", name, request.client.host if request.client else None,
        result.get("status") == "deleted",
        result.get("status"),
    )
    if result.get("status") == "blocked":
        return Response(
            content=json.dumps(result, ensure_ascii=False),
            status_code=409,
            media_type="application/json",
        )
    return result


_CLOSED_HISTORY_PATH = _restore.history_path(_STATE_DIR)


def _delete_and_remember(name: str, force: bool, allow_worktree: bool = True) -> dict:
    """What restore needs is read while the session is alive, so it is taken
    before the kill and kept only if the delete went through."""
    entry = _restore.describe(name)
    result = delete_session(name, force, allow_worktree)
    if result.get("trashed_to"):
        # Where the worktree went and where it came from, so restore can move
        # it back rather than make a fresh one at the same path.
        entry["trashed_to"] = result["trashed_to"]
        entry["trashed_from"] = result.get("trashed_from")
    if result.get("status") == "deleted" and entry.get("path"):
        try:
            _restore.record(_CLOSED_HISTORY_PATH, entry)
        except OSError as e:
            logger.warning("closed-session history not written: %s", e)
    return result


@app.get("/api/sessions/closed")
async def sessions_closed():
    """Recently closed sessions, newest first -- what Ctrl+Shift+Q would bring back."""
    return {"closed": _restore.peek(_CLOSED_HISTORY_PATH)}


@app.post("/api/sessions/restore", dependencies=[Depends(require_control_token)])
async def sessions_restore(request: Request):
    """Bring back the most recent closed session. One per call, like a
    browser reopening the last closed tab; 404 when nothing is left."""
    client = request.client.host if request.client else None
    if not _rate_limiter.allow():
        _audit("restore", "-", client, False, "rate_limited")
        raise HTTPException(status_code=429, detail="Too many control requests")
    loop = asyncio.get_running_loop()
    try:
        out = await loop.run_in_executor(
            None, _restore.restore_last, _CLOSED_HISTORY_PATH, get_all_claude_sessions)
    except CreateError as e:
        _audit("restore", "-", client, False, e.code)
        raise HTTPException(status_code=502, detail=e.message)
    if out is None:
        _audit("restore", "-", client, False, "nothing_to_restore")
        raise HTTPException(status_code=404, detail="복원할 세션이 없습니다")
    _audit("restore", out["session"], client, True, out.get("status"))
    return out


# The project/worktree reads run git, and unlike every write they are not
# behind the control token (the VSCode webview proxy only forwards GET). Their
# own budget, not the control one: a read flood must not be able to starve the
# ability to stop a session that is doing damage.
_project_read_limiter = _RateLimiter(
    max_events=int(os.environ.get("CTB_PROJECT_READ_RATE_MAX", "120")),
    window=float(os.environ.get("CTB_PROJECT_READ_RATE_WINDOW", "60")),
)


class CreateSessionRequest(BaseModel):
    project: str | None = None
    new_project: str | None = None
    worktree: str | None = None
    git_init: bool = True
    # A bash-only session (session_create.launch_shell_session) instead of a
    # Claude one -- for secrets that must never reach Claude.
    shell: bool = False
    # Which agent the session runs: Claude (default) or Codex.
    agent: Literal["claude", "codex"] = "claude"


@app.get("/api/projects")
async def api_projects():
    """Project folders available to start a session in."""
    if not _project_read_limiter.allow():
        raise HTTPException(status_code=429, detail="Too many requests")
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, list_projects)


@app.get("/api/projects/{name}/worktrees")
async def api_project_worktrees(name: str):
    """Worktrees of one project (the .claude/worktrees convention)."""
    if not _project_read_limiter.allow():
        raise HTTPException(status_code=429, detail="Too many requests")
    loop = asyncio.get_running_loop()
    try:
        return await loop.run_in_executor(None, list_worktrees, name)
    except CreateError as e:
        raise HTTPException(status_code=404 if e.code == "no_project" else 422,
                            detail=e.message)


def _workspace_error(exc: CreateError) -> HTTPException:
    status = {"no_session": 404, "bad_request": 422, "tmux_failed": 502}.get(exc.code, 409)
    return HTTPException(status_code=status, detail=exc.message)


# Console reads carry the control token, and one session switch makes about
# five of them. Sharing the budget above refused them after some twenty
# switches a minute across every open tab.
_private_read_limiter = _RateLimiter(max_events=900, window=60)


async def _private_read(read):
    if not _private_read_limiter.allow():
        raise HTTPException(status_code=429, detail="잠시 후 다시 시도하세요")
    try:
        return await asyncio.to_thread(read)
    except CreateError as exc:
        raise _workspace_error(exc)
    except _answer_source.AnswerError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message)


def _awaits_input(name: str) -> bool:
    """The strip's "입력 대기", re-read now so an answered prompt clears at once."""
    state = _state_analyzer.get_state(name, None, False)
    if state == SessionState.WAITING_INPUT:
        return True
    # A Codex title can announce a prompt whose screen no rule recognizes.
    return (state != SessionState.WORKING and agent_of(name) == "codex"
            and title_state(_pane_title(name) or "") == SessionState.WAITING_INPUT)


@app.get("/api/sessions/{name}/controls", dependencies=[Depends(require_control_token)])
async def session_controls(name: str):
    return await _private_read(lambda: _session_models.describe(name, lambda: _awaits_input(name)))


async def _session_action(name, request, action, operation, body):
    client = request.client.host if request.client else None
    if not _rate_limiter.allow():
        _audit(action, name, client, False, "rate_limited")
        raise HTTPException(status_code=429, detail="잠시 후 다시 시도하세요.")
    if name in _structured_input or name in _manual_writers:
        _audit(action, name, client, False, "busy")
        raise HTTPException(status_code=409, detail="이 세션에 다른 입력을 보내고 있습니다.")
    _structured_input.add(name)
    try:
        result = await asyncio.to_thread(operation, name, body, lambda: _state_analyzer.get_state(name, None, False))
    except _answer_source.AnswerError as exc:
        _audit(action, name, client, False, str(exc.status))
        raise HTTPException(status_code=exc.status, detail=exc.message)
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired):
        _audit(action, name, client, False, "input_failed")
        raise HTTPException(status_code=502, detail="입력 결과를 확인할 수 없습니다. 터미널을 확인하세요.")
    finally:
        _structured_input.discard(name)
        _state_analyzer.invalidate(name)
        _kick_poller()
    _audit(action, name, client, True, result["status"])
    return result


@app.post("/api/sessions/{name}/model", dependencies=[Depends(require_control_token)])
async def update_session_model(name: str, body: _session_models.ModelChange, request: Request):
    return await _session_action(name, request, "model", _session_models.change, body)


@app.post("/api/sessions/{name}/model-menu", dependencies=[Depends(require_control_token)])
async def choose_session_model(name: str, body: _codex_menu.MenuAction, request: Request):
    choose = _codex_menu.choose if agent_of(name) == "codex" else _session_models.choose_menu
    return await _session_action(name, request, "model_menu", choose, body)


@app.post("/api/sessions/{name}/answer-choice", dependencies=[Depends(require_control_token)])
async def answer_choice(name: str, body: _session_choices.Answers, request: Request):
    return await _session_action(name, request, "answer_choice", _session_choices.answer, body)


@app.post("/api/sessions/{name}/command-approval", dependencies=[Depends(require_control_token)])
async def decide_command(name: str, body: _codex_approval.Decision, request: Request):
    return await _session_action(name, request, "command_approval", _codex_approval.decide, body)


@app.post("/api/sessions/{name}/terminal-choice", dependencies=[Depends(require_control_token)])
async def pick_terminal_option(name: str, body: _terminal_prompt.Pick, request: Request):
    return await _session_action(name, request, "terminal_choice", _terminal_prompt.choose, body)


@app.post("/api/sessions/{name}/terminal-key", dependencies=[Depends(require_control_token)])
async def press_terminal_key(name: str, body: _terminal_prompt.Key, request: Request):
    return await _session_action(name, request, "terminal_key", _terminal_prompt.press_key, body)


@app.post("/api/sessions/{name}/handoff", dependencies=[Depends(require_control_token)])
async def handoff_questions(name: str, body: _question_handoff.Handoff, request: Request):
    return await _session_action(name, request, "handoff", _question_handoff.send, body)


@app.get("/api/sessions/{name}/turns", dependencies=[Depends(require_control_token)])
async def list_turns(name: str, since: str = "", copy: str | None = None, latest: bool = False):
    def read():
        if copy is not None:
            return _turns.selected_answers(name, copy)
        listing = _turns.listing(name, since, live=True, latest=latest,
                                 annotate=lambda turns: _question_store.annotate(_STATE_DIR, name, turns))
        if not listing.get("unchanged"):
            listing.update(_questions.model_options())
        if last := listing.get("latest"):
            listing["latest"] = _with_result_files(name, last, last["id"])
        return listing

    return await _private_read(read)


def _answer_scope(name, turn, data):
    """Only a saved final reply can authorize attachments beyond the project."""
    if (turn and data.get("id") == turn and data.get("status") == "answered" and data.get("answer")
            and data.get("question_session") and data.get("version")):
        return name, data["question_session"], data["version"]
    return None


def _with_result_files(name: str, data: dict, turn=""):
    html = data.get("html", "")
    if "<a " not in html:
        return data
    try:
        root = session_workspace(name)
    except CreateError:
        return data  # The answer remains readable when its project is unavailable.
    issues = {}
    scope = _answer_scope(name, turn, data)
    files = _artifacts.library(root, _STATE_DIR).answer_links(html, turn if scope else "", issues, scope=scope)
    return {**data, "files": files, "file_issues": issues}


@app.get("/api/sessions/{name}/turns/{uid}", dependencies=[Depends(require_control_token)])
async def read_turn(name: str, uid: str):
    return await _private_read(lambda: _with_result_files(name, _turns.detail(name, uid), uid))


_question_limiter = _RateLimiter(max_events=10, window=60)


@app.post("/api/question-search", dependencies=[Depends(require_control_token)])
async def search_questions(body: _question_store.Search):
    # A private read. Search terms must not appear in URLs or access logs.
    return await _private_read(lambda: _question_store.search(_STATE_DIR, body))


@app.get("/api/sessions/{name}/turns/{uid}/questions/{entry}", dependencies=[Depends(require_control_token)])
async def preview_exchange(name: str, uid: str, entry: int, archived: bool = False):
    if not 0 < entry < 2**63:
        raise HTTPException(status_code=422, detail="문답 번호를 확인하세요.")
    return await _private_read(lambda: _question_store.exchange(_STATE_DIR, name, uid, entry, archived))


def _question_page(name, uid, *, before=0, change=None):
    if change:
        _turns.context(name, uid, change.version)
    else:
        _turns.require_turn(name, uid)
    page = _question_store.page(_STATE_DIR, name, uid, before=before, change=change)
    page["items"] = [_with_result_files(name, {**row, "html": _turns.render(row["answer"])})
                     for row in page["items"]]
    return page


@app.get("/api/sessions/{name}/turns/{uid}/questions", dependencies=[Depends(require_control_token)])
async def read_questions(name: str, uid: str, before: int = Query(0, ge=0, le=2**63 - 1)):
    return await _private_read(lambda: _question_page(name, uid, before=before))


@app.post("/api/sessions/{name}/turns/{uid}/questions", dependencies=[Depends(require_control_token)])
async def manage_questions(name: str, uid: str, body: _question_store.HistoryChange, request: Request):
    client = request.client.host if request.client else None
    try:
        result = await _private_read(lambda: _question_page(name, uid, change=body))
    except HTTPException as exc:
        _audit("question_history", name, client, False, str(exc.status_code))
        raise
    _audit("question_history", name, client, True, body.action)
    return result


@app.post("/api/sessions/{name}/turns/{uid}/context", dependencies=[Depends(require_control_token)])
async def preview_context(name: str, uid: str, body: _question_context.Preview):
    return await _private_read(lambda: _question_context.preview(_STATE_DIR, name, uid, body))


@app.post("/api/sessions/{name}/turns/{uid}/context/search", dependencies=[Depends(require_control_token)])
async def context_search(name: str, uid: str, body: _question_context.Search):
    return await _private_read(lambda: _question_context.search(_STATE_DIR, name, uid, body))


@app.get("/api/sessions/{name}/turns/{uid}/context/status/{token}", dependencies=[Depends(require_control_token)])
async def question_status(name: str, uid: str, token: str):
    return await _private_read(lambda: _question_context.status(_STATE_DIR, name, uid, token))


@app.get("/api/sessions/{name}/turns/{uid}/context/source/{entry}/{code}",
         dependencies=[Depends(require_control_token)])
async def question_reference(name: str, uid: str, entry: int, code: str):
    if not 0 < entry < 2**63:
        raise HTTPException(status_code=422, detail="문답 번호를 확인하세요.")
    return await _private_read(lambda: _question_context.source(_STATE_DIR, name, uid, entry, code))


def _answer_question(name, uid, body):
    if body.context is not None:
        if body.purpose != "question" or body.history:
            raise _answer_source.AnswerError(422, "문답 본문 대신 선택한 원문 번호를 사용하세요.")
        _questions.validate(body)
        result = _question_context.run(_STATE_DIR, name, uid, body,
                                       lambda req, data: _questions.generate(req, data, name))
        return _with_result_files(name, result)
    # Finish persisting in the same worker, even if the client navigates away.
    result = _questions.ask(name, uid, body)
    if body.purpose == "question":
        try:
            record = _question_store.record(_STATE_DIR, name, uid, body, result["answer"])
            result.update(record, saved=True)
        except _answer_source.AnswerError:
            # The model already answered. Don't lose or rerun a paid call.
            result["saved"] = False
    return _with_result_files(name, result)


@app.post("/api/sessions/{name}/turns/{uid}/question", dependencies=[Depends(require_control_token)])
async def result_question(name: str, uid: str, body: _questions.Question, request: Request):
    client = request.client.host if request.client else None
    headers = getattr(request, "headers", {})
    browser = any(headers.get(k) for k in ("sec-fetch-mode", "origin", "referer")) or (
        headers.get("user-agent", "").startswith("Mozilla/")
    )
    if browser and body.context is None and (body.purpose == "question" or body.history):
        # An open old tab would resend a cached conversation after archive/restore.
        raise HTTPException(status_code=409, detail="전송 방식이 변경되었습니다. 초안을 보관하고 새로고침하세요.")
    if not _question_limiter.allow():
        _audit("result_question", name, client, False, "rate_limited")
        raise HTTPException(status_code=429, detail="잠시 후 다시 시도하세요.")
    try:
        result = await asyncio.to_thread(_answer_question, name, uid, body)
    except _answer_source.AnswerError as exc:
        _audit("result_question", name, client, False, str(exc.status))
        raise HTTPException(status_code=exc.status, detail=exc.message)
    _audit("result_question", name, client, True, body.provider if result.get("saved", True) else "history_unavailable")
    return result


async def _artifact_read(name: str, read):
    return await _private_read(lambda: read(_artifacts.library(session_workspace(name), _STATE_DIR)))


def _artifact_answer(name, turn):
    if not turn:
        return {}
    data = _turns.detail(name, turn)
    scope = _answer_scope(name, turn, data)
    if not scope:
        raise _answer_source.AnswerError(404, "해당 답변에서 자료를 확인할 수 없습니다.")
    return {"turn": turn, "html": data["html"], "scope": scope}


@app.get("/api/sessions/{name}/artifacts", dependencies=[Depends(require_control_token)])
async def list_artifacts(name: str, since: str = ""):
    return await _artifact_read(name, lambda lib: lib.listing(since))


@app.get("/api/sessions/{name}/artifacts/{uid}/history", dependencies=[Depends(require_control_token)])
async def artifact_versions(name: str, uid: str):
    return await _artifact_read(name, lambda lib: lib.versions(uid))


@app.get("/api/sessions/{name}/artifacts/{uid}/link", dependencies=[Depends(require_control_token)])
async def follow_artifact_link(name: str, uid: str, href: str = Query(max_length=4096), turn: str = ""):
    return await _artifact_read(name, lambda lib: lib.follow(uid, href, **_artifact_answer(name, turn)))


@app.get("/api/sessions/{name}/artifacts/{uid}/download", dependencies=[Depends(require_control_token)])
async def download_artifact(name: str, uid: str, revision: str = "", turn: str = ""):
    def read(lib):
        return lib.download(uid, revision, **_artifact_answer(name, turn))

    filename, content = await _artifact_read(name, read)
    return Response(content, media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe=""),
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox; default-src 'none'",
    })


@app.get("/api/sessions/{name}/artifacts/{uid}", dependencies=[Depends(require_control_token)])
async def artifact_preview(name: str, uid: str, revision: str = "", page: int = Query(1, ge=1, le=1_000_000),
                           sheet: str = Query("", max_length=128), turn: str = ""):
    def read(lib):
        return lib.preview(uid, revision, page, sheet, **_artifact_answer(name, turn))

    media, content, saved, pages = await _artifact_read(name, read)
    snapshot = "none" if turn or saved is None else "ok" if saved else "failed"
    headers = {"X-Content-Type-Options": "nosniff", "X-CTB-Snapshot": snapshot}
    if pages:
        headers["X-CTB-Pages"] = str(pages[0])
        if pages[1] != "[]":
            headers["X-CTB-Links"] = pages[1]
    if media == "application/json":
        return JSONResponse(content, headers=headers)
    headers["Content-Security-Policy"] = (
        "sandbox allow-scripts" if media == "text/html" else "sandbox; default-src 'none'; style-src 'unsafe-inline'")
    return Response(content, media_type=media, headers=headers)


@app.post("/api/sessions/{name}/peer", dependencies=[Depends(require_control_token)])
async def api_open_peer(name: str, request: Request):
    client = request.client.host if request.client else None
    if not _rate_limiter.allow():
        _audit("peer", name, client, False, "rate_limited")
        raise HTTPException(status_code=429, detail="Too many control requests")
    try:
        result = await asyncio.to_thread(open_peer, name)
    except CreateError as exc:
        _audit("peer", name, client, False, exc.code)
        raise _workspace_error(exc)
    except Exception:
        _audit("peer", name, client, False, "error")
        logger.exception("peer launch failed")
        raise HTTPException(status_code=502, detail="세션을 열지 못했습니다")
    _audit("peer", result["session"], client, True, result["status"])
    return result


@app.post("/api/sessions/create", dependencies=[Depends(require_control_token)])
async def api_create_session(req: CreateSessionRequest, request: Request):
    """Start a Claude session: existing project, new project, or a worktree.

    Behind the control token like every other write -- this one creates
    directories and git branches on the host, so it is the furthest-reaching
    write the dashboard has.
    """
    client = request.client.host if request.client else None
    if not _rate_limiter.allow():
        _audit("create", req.project or req.new_project or "?", client, False, "rate_limited")
        raise HTTPException(status_code=429, detail="Too many control requests")

    loop = asyncio.get_running_loop()
    try:
        result = await loop.run_in_executor(
            None,
            lambda: create_session(
                project=req.project,
                new_project=req.new_project,
                worktree=req.worktree,
                git_init=req.git_init,
                shell=req.shell,
                agent=req.agent,
            ),
        )
    except CreateError as e:
        _audit("create", req.project or req.new_project or "?", client, False, e.code)
        status = {
            "no_project": 404,
            "project_exists": 409,
            "bad_request": 400,
            "invalid_project": 422,
            "invalid_worktree": 422,
            "not_git": 409,
            "name_taken": 409,
        }.get(e.code, 502)
        raise HTTPException(status_code=status, detail=e.message)
    except Exception as e:
        logger.exception("session create failed")
        _audit("create", req.project or req.new_project or "?", client, False, "error")
        raise HTTPException(status_code=500, detail=str(e))

    _audit("create", result["session"], client, True, result["status"])
    return result


_TICKET_LINKS_PATH = os.path.expanduser("~/.claude-ops/session-ticket-links.json")
_BADGE_TTL = 30  # seconds


@app.get("/api/session-ticket-links")
async def session_ticket_links(response: Response):
    """Return session→ticket mapping for badge overlay on session grid."""
    try:
        with open(_TICKET_LINKS_PATH) as f:
            links = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        links = {}
    response.headers["X-Server-Time"] = str(int(time.time()))
    response.headers["X-Badge-TTL"] = str(_BADGE_TTL)
    return {"links": links, "ttl": _BADGE_TTL}


@app.get("/sw.js")
async def service_worker():
    """The worker must be served from the root.

    A worker's scope defaults to the directory it is served from, so at
    /static/sw.js it governed /static/ and nothing controlled the app at /.
    navigator.serviceWorker.ready waits for an active worker in the page's own
    scope, so it never settled: push registration timed out at its first step
    and the app-shell caching never took effect either.
    """
    path = os.path.join(os.path.dirname(__file__), "static", "sw.js")
    with open(path) as f:
        body = f.read()
    return Response(
        content=body,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/api/push/public-key")
async def push_public_key():
    """The applicationServerKey. Public by definition — a browser needs it
    before it has anything to authenticate with."""
    return {"key": push.public_key()}


@app.post("/api/push/subscribe", dependencies=[Depends(require_control_token)])
async def push_subscribe(sub: dict, request: Request):
    # The endpoint is a URL this server POSTs to on every completion, so it is
    # checked here, at the boundary, rather than deeper in. Every real push
    # service is https; anything else is someone pointing our outbound requests
    # at a target of their choosing.
    # Audited: without this a phone that never manages to subscribe is
    # indistinguishable from one that never tried, which is a diagnosis by
    # guesswork every time notifications are quiet.
    client = request.client.host if request.client else None
    endpoint = (sub or {}).get("endpoint")
    if not isinstance(endpoint, str) or not endpoint.startswith("https://"):
        _audit("push_subscribe", "-", client, False, "bad_endpoint")
        raise HTTPException(status_code=422, detail="endpoint must be an https URL")
    try:
        push.add_subscription(sub)
    except ValueError as e:
        _audit("push_subscribe", "-", client, False, "invalid")
        raise HTTPException(status_code=422, detail=str(e))
    _audit("push_subscribe", "-", client, True)
    logger.info("Push subscription registered (%d total)", len(push.subscriptions()))
    return {"status": "subscribed"}


@app.post("/api/push/report", dependencies=[Depends(require_control_token)])
async def push_report(body: dict, request: Request):
    """Where a phone's push registration stopped.

    Registration fails inside the browser, before anything reaches this server,
    so without this the only channel is asking the user to read a label back —
    which took four rounds and still did not name the step.
    """
    client = request.client.host if request.client else None
    stage = str((body or {}).get("stage", ""))[:80]
    error = str((body or {}).get("error", ""))[:300]
    _audit("push_report", stage or "-", client, False, error or "unknown")
    logger.warning("Push registration failed on a client: stage=%r error=%r", stage, error)
    return {"status": "recorded"}


@app.post("/api/push/unsubscribe", dependencies=[Depends(require_control_token)])
async def push_unsubscribe(body: dict):
    endpoint = (body or {}).get("endpoint")
    if not endpoint:
        raise HTTPException(status_code=422, detail="endpoint is required")
    push.remove_subscription(endpoint)
    return {"status": "unsubscribed"}


# --- speech to text ----------------------------------------------------------

# The console stops recording at STT_MAX_MS; two minutes of the highest
# bitrate a phone browser produces is under four megabytes, so anything past
# this did not come from the console at its own limits.
_STT_MAX_BYTES = 4 * 1024 * 1024
_STT_SCREEN_LINES = 40

# The spend cap, in seconds of audio per day. The size limit bounds one clip
# and the rate limiter bounds requests per minute; neither bounds the bill,
# which is charged by the minute of audio. A mic left on, a page left open,
# or a client that is not this console all end at the same wall.
def _stt_daily_seconds() -> float:
    """systemd does not strip inline comments from EnvironmentFile values, so
    `CTB_STT_DAILY_SECONDS=1800  # 30분` arrives with the comment attached. A
    ValueError here would run at import and, under Restart=always, loop the
    service instead of starting it."""
    raw = os.environ.get("CTB_STT_DAILY_SECONDS", "1800")
    try:
        return float(str(raw).split("#")[0].strip())
    except ValueError:
        logger.warning("CTB_STT_DAILY_SECONDS is not a number (%r); using 1800", raw)
        return 1800.0


# The longest clip the console can produce is STT_MAX_MS; anything past this
# was not recorded by it, and is refused before a byte reaches the biller.
_STT_MAX_SECONDS = 150.0


def _clip_seconds(audio: bytes, mime: str) -> float | None:
    """How long this clip actually is, or None if it cannot be told.

    Size is not a proxy: four megabytes is two minutes of AAC or half an hour
    of low-bitrate Opus, and a spend guard has to tell those apart. ffprobe
    reads the container header, so it costs milliseconds and no decoding.
    Absent ffprobe the caller falls back to the size limit alone.
    """
    ext = _stt.extension_for(mime)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=f".{ext}", delete=False) as fh:
            fh.write(audio)
            tmp_path = fh.name
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", tmp_path],
            capture_output=True, text=True, timeout=5,
        )
        if r.returncode != 0:
            return None
        return float(r.stdout.strip())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


_STT_DAILY_SECONDS = _stt_daily_seconds()
_STT_USAGE_PATH = os.path.join(_STATE_DIR, "stt-usage.json")
_stt_usage_lock = threading.Lock()
# The file is the record across restarts; this is the guard for when the file
# cannot be written. Without it an unwritable state directory turns the budget
# into a no-op that announces itself only in a log line (see _stt_usage_add).
_stt_spent = {"day": "", "seconds": 0.0}


def _stt_usage_today() -> tuple:
    """(day, seconds) spent today, the higher of the file and what this
    process has counted since it started.

    A missing or junk file reads as zero -- losing the count across a restart
    is a smaller failure than refusing to transcribe. An *unwritable* file is
    a different matter: taking it as zero every time would silently retire the
    budget, so the in-process total is consulted alongside it.
    """
    day = time.strftime("%Y-%m-%d", time.gmtime())
    spent = _stt_spent["seconds"] if _stt_spent["day"] == day else 0.0
    try:
        with open(_STT_USAGE_PATH, encoding="utf-8") as fh:
            saved = json.load(fh)
        if saved.get("day") == day:
            spent = max(spent, float(saved.get("seconds") or 0.0))
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return day, spent


def _stt_usage_add(seconds: float) -> float:
    """Add to today's total and return it. Never raises."""
    with _stt_usage_lock:
        day, spent = _stt_usage_today()
        spent += max(0.0, seconds)
        # In memory first: this is what keeps the cap standing when the write
        # below is the thing that is broken.
        _stt_spent["day"] = day
        _stt_spent["seconds"] = spent
        try:
            os.makedirs(os.path.dirname(_STT_USAGE_PATH), exist_ok=True)
            # Whole-file replace: a reader is not holding the lock, and a
            # truncated file would read as zero and let a clip past the cap.
            tmp = _STT_USAGE_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"day": day, "seconds": round(spent, 1)}, fh)
            os.replace(tmp, _STT_USAGE_PATH)
        except OSError as e:
            logger.warning("stt usage write failed: %s", e)
        return spent


def _screen_lines_for_stt(name: str) -> list[str]:
    """The last screen of the session, for the terms the model should hear."""
    try:
        result = subprocess.run(
            ["tmux", "capture-pane", "-t", name, "-p", "-J", f"-S-{_STT_SCREEN_LINES}"],
            capture_output=True, text=True, timeout=3,
        )
    except (subprocess.TimeoutExpired, OSError):
        return []
    return result.stdout.splitlines() if result.returncode == 0 else []


_BRIEF_SCREEN_LINES = 80


def _screen_for_brief(name: str) -> str:
    """The last screen of the session, as the text the briefing is made from."""
    try:
        result = subprocess.run(
            ["tmux", "capture-pane", "-t", name, "-p", "-J", f"-S-{_BRIEF_SCREEN_LINES}"],
            capture_output=True, text=True, timeout=3,
        )
    except (subprocess.TimeoutExpired, OSError):
        return ""
    return result.stdout if result.returncode == 0 else ""


# One headless claude at a time: each holds a default-executor thread for up
# to brief.TIMEOUT_S, and nobody needs two briefings at once.
_brief_gate = asyncio.Semaphore(1)


def _pane_is_agent(name: str) -> bool:
    """Is the pane positively running Claude Code or Codex? Fails closed: a tmux
    error, a bare shell, or any other program (a node REPL, vim, a mysql prompt)
    is "no" -- this gate guards what leaves the machine, so not knowing must not
    read as permission. The pane command names the agent when it is the
    foreground process; otherwise (shim, shell wrapper) the process tree must.
    """
    cmd = pane_command(name)
    if cmd is None:
        return False
    cmd = cmd.strip().lstrip("-").lower()
    if is_claude_comm(cmd) or is_codex_comm(cmd):
        return True
    # Only a shell or the npm shim can be hiding an agent below it; mysql, vim
    # and the like are in front, and the tree must not vouch for them.
    if is_shell(cmd) or cmd == "node":
        return _pane_runs_agent(name)
    return False


@app.post("/api/sessions/{name}/brief", dependencies=[Depends(require_control_token)])
async def session_brief(name: str, request: Request):
    """A few spoken sentences about what the session did and whether it is
    waiting on the user. Token-gated like /api/stt: it spends subscription
    quota and ships screen content to Anthropic. Nothing is typed anywhere."""
    client = request.client.host if request.client else None
    if not _SESSION_NAME_RE.match(name):
        _audit("brief", name, client, False, "invalid_name")
        raise HTTPException(status_code=422, detail="Invalid session name")
    if not _rate_limiter.allow():
        _audit("brief", name, client, False, "rate_limited")
        raise HTTPException(status_code=429, detail="Too many control requests")
    loop = asyncio.get_running_loop()
    # Same reasoning as the STT hint path: a bash-only session's screen can
    # hold a password or an API key mid-typing, and this one leaves the machine.
    if await loop.run_in_executor(None, is_shell_session, name):
        _audit("brief", name, client, False, "shell_session")
        raise HTTPException(status_code=422,
                            detail="Briefing is not available for shell sessions")
    # The mark only catches sessions this dashboard created; a bash started by
    # hand is unmarked, so the pane itself must be positively an agent.
    if not await loop.run_in_executor(None, _pane_is_agent, name):
        _audit("brief", name, client, False, "not_claude_pane")
        raise HTTPException(status_code=422,
                            detail="Briefing is only available for Claude and Codex sessions")
    if _brief_gate.locked():
        _audit("brief", name, client, False, "busy")
        raise HTTPException(status_code=429, detail="brief already running")
    async with _brief_gate:
        screen = await loop.run_in_executor(None, _screen_for_brief, name)
        if not screen.strip():
            _audit("brief", name, client, False, "no_screen")
            raise HTTPException(status_code=404, detail="Session screen is unavailable")
        try:
            text = await loop.run_in_executor(None, _brief.summarize, screen)
        except _brief.BriefError as e:
            # The CLI's stderr can echo prompt/screen fragments; keep it here.
            logger.warning("brief for %s failed: %s", name, e)
            _audit("brief", name, client, False, "upstream")
            raise HTTPException(status_code=502, detail="briefing failed")
    _audit("brief", name, client, True, f"{len(text)}chars")
    return {"text": text}


@app.get("/api/stt/config")
async def stt_config():
    """Whether the mic button has anything to talk to. Open, like every read."""
    return {"enabled": _stt.enabled(), "model": _stt.MODEL}


def _refresh_glossary_if_stale() -> None:
    """Once a day, from what the user has typed to sessions and what is in
    ~/projects. Runs in the executor on the way to a transcription; a failure
    leaves the old file in place."""
    if not _stt_corpus.glossary_is_stale():
        return
    try:
        n = _stt_corpus.rebuild_glossary()
        logger.info("stt glossary rebuilt: %d terms", n)
    except Exception as e:  # noqa: BLE001 -- a hint list must never block a clip
        logger.warning("stt glossary rebuild failed: %s", e)


@app.post("/api/stt", dependencies=[Depends(require_control_token)])
async def stt_transcribe(request: Request, session: str = "", hints: int = 1):
    """One recorded clip in, its words out. Nothing is typed anywhere: the
    console puts the text into its input box as a draft and the user's Enter
    is what sends it. The clip goes to OpenAI with a prompt naming the
    session, its branch, the identifiers on its screen and the user's
    glossary, which is what makes mixed Korean/English come out right."""
    t_entry = time.perf_counter()
    client = request.client.host if request.client else None
    if session and not _SESSION_NAME_RE.match(session):
        _audit("stt", session, client, False, "invalid_name")
        raise HTTPException(status_code=422, detail="Invalid session name")
    if not _stt.enabled():
        raise HTTPException(status_code=503, detail="STT disabled: OPENAI_API_KEY is not set")
    if not _rate_limiter.allow():
        _audit("stt", session, client, False, "rate_limited")
        raise HTTPException(status_code=429, detail="Too many control requests")
    _, spent = _stt_usage_today()
    left = _STT_DAILY_SECONDS - spent
    if left <= 0:
        _audit("stt", session, client, False, f"daily_cap_{int(spent)}s")
        raise HTTPException(
            status_code=429,
            detail=(f"Daily speech budget spent ({int(spent)}s of "
                    f"{int(_STT_DAILY_SECONDS)}s). Resets at 00:00 UTC."),
        )
    audio = await request.body()
    t_body = time.perf_counter()
    if not audio:
        raise HTTPException(status_code=400, detail="Empty clip")
    if len(audio) > _STT_MAX_BYTES:
        _audit("stt", session, client, False, "too_large")
        raise HTTPException(status_code=413, detail="Clip too large")
    mime = request.headers.get("content-type", "") or "audio/webm"

    loop = asyncio.get_running_loop()
    # A gate on what is already spent bounds the NEXT clip at zero; it does not
    # bound this one. Four megabytes is two minutes of AAC or half an hour of
    # low-bitrate Opus, so the length is measured rather than inferred from it.
    allowed = min(_STT_MAX_SECONDS, left)
    duration = await loop.run_in_executor(None, _clip_seconds, audio, mime)
    t_probe = time.perf_counter()
    if duration is not None and duration > allowed:
        _audit("stt", session, client, False, f"too_long_{int(duration)}s")
        raise HTTPException(
            status_code=413 if duration > _STT_MAX_SECONDS else 429,
            detail=(f"Clip is {int(duration)}s; the limit right now is "
                    f"{int(allowed)}s ({int(left)}s of budget left today)."),
        )
    if hints:
        await loop.run_in_executor(None, _refresh_glossary_if_stale)
        # A bash-only session's screen can hold a password or an API key
        # mid-typing. screen_terms() feeds the literal screen content to
        # OpenAI as a transcription hint, so for a shell session this skips
        # straight to [] -- session_terms(session) (just the session's own
        # name) still applies, which is harmless.
        is_shell = session and await loop.run_in_executor(None, is_shell_session, session)
        lines = (await loop.run_in_executor(None, _screen_lines_for_stt, session)
                  if session and not is_shell else [])
        prompt = _stt.build_prompt(session, lines, _stt.read_glossary())
    else:
        # The lab's A/B: the same clip with no terms, to see what the hints buy.
        prompt = ""
    t_hints = time.perf_counter()
    try:
        result = await loop.run_in_executor(None, _stt.transcribe, audio, mime, prompt)
    except _stt.TranscribeError as e:
        _audit("stt", session, client, False, f"upstream_{e.status}")
        raise HTTPException(status_code=502, detail=f"transcription failed ({e.status}): {e}")
    # The transcriber bills by the minute of audio and reports what it
    # counted, so the meter is its number, not ours.
    spent = _stt_usage_add(float(result.get("seconds") or 0.0))
    _audit("stt", session, client, True, f"{result.get('seconds')}s/{int(spent)}s")
    result = dict(result)
    result["spent_today"] = round(spent, 1)
    result["daily_limit"] = _STT_DAILY_SECONDS
    # Where our share of the wait went, so the phone can subtract it from its
    # round trip and see what the upload cost. "body" starts at handler entry,
    # which is after the headers: a slow upload shows up here, not as wire time.
    t_end = time.perf_counter()
    result["server_ms"] = {
        "body": round((t_body - t_entry) * 1000),
        "probe": round((t_probe - t_body) * 1000),
        "hints": round((t_hints - t_probe) * 1000),
        "transcribe": round((t_end - t_hints) * 1000),
        "total": round((t_end - t_entry) * 1000),
    }
    return result


# What the phone measured around one press of the mic, appended for later
# reading. Its own limiter: one of these follows every clip, so sharing the
# control budget would halve the clips a person can send.
_stt_timing_limiter = _RateLimiter(max_events=60, window=60.0)
_STT_TIMING_MAX_BODY = 2048
_STT_TIMING_MAX_MS = 600_000
_STT_TIMING_LOG_MAX = 5 * 1024 * 1024
_stt_timing_full_warned = False
_STT_TIMING_FIELDS = (
    "mic_open_ms", "speak_ms", "finalize_ms", "request_ms", "upload_ms",
    "srv_body_ms", "srv_probe_ms", "srv_hints_ms", "srv_transcribe_ms", "srv_total_ms",
)


def _append_stt_timing(rec: dict) -> None:
    """Blocking append; never raises. Stops once the log is past its cap."""
    global _stt_timing_full_warned
    try:
        os.makedirs(_STATE_DIR, exist_ok=True)
        path = os.path.join(_STATE_DIR, "stt-timing.log")
        if os.path.exists(path) and os.path.getsize(path) > _STT_TIMING_LOG_MAX:
            if not _stt_timing_full_warned:
                _stt_timing_full_warned = True
                logger.warning("stt timing log is past %d bytes; no longer appending",
                               _STT_TIMING_LOG_MAX)
            return
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except (OSError, ValueError) as e:
        logger.warning("stt timing log write failed: %s", e)


@app.post("/api/stt/timing", dependencies=[Depends(require_control_token)], status_code=204)
async def stt_timing(request: Request):
    """Append the client's per-phase timings to stt-timing.log. Only known
    fields survive, numbers are clamped; a write failure is swallowed -- this
    is a diagnostic and must never turn a good transcription into an error."""
    if not _stt_timing_limiter.allow():
        raise HTTPException(status_code=429, detail="Too many timing reports")
    if int(request.headers.get("content-length") or 0) > _STT_TIMING_MAX_BODY:
        raise HTTPException(status_code=413, detail="Timing report too large")
    raw = await request.body()
    if len(raw) > _STT_TIMING_MAX_BODY:
        raise HTTPException(status_code=413, detail="Timing report too large")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Expected a JSON object")

    def num(v, hi):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
            return None
        return min(max(v, 0), hi)

    rec = {"ts": datetime.now(timezone.utc).isoformat()}
    for k in _STT_TIMING_FIELDS:
        v = num(data.get(k), _STT_TIMING_MAX_MS)
        if v is not None:
            rec[k] = v
    v = num(data.get("bytes"), _STT_MAX_BYTES * 16)
    if v is not None:
        rec["bytes"] = v
    if isinstance(data.get("mime"), str):
        rec["mime"] = data["mime"][:64]
    for k in ("standalone", "hidden", "first_grant"):
        if isinstance(data.get(k), bool):
            rec[k] = data[k]
    if isinstance(data.get("outcome"), str):
        rec["outcome"] = data["outcome"][:24]
    await asyncio.get_running_loop().run_in_executor(None, _append_stt_timing, rec)
    return Response(status_code=204)


# --- the STT lab: read a sentence, record it, score it, learn from it -----------

@app.get("/stt-lab")
async def stt_lab_page():
    from fastapi.responses import FileResponse  # noqa: PLC0415
    return FileResponse(os.path.join(static_dir, "stt-lab.html"), media_type="text/html")


@app.get("/api/stt/eval/set")
async def stt_eval_set():
    loop = asyncio.get_running_loop()
    names = await loop.run_in_executor(None, lambda: sorted(get_all_claude_sessions()))
    return await loop.run_in_executor(None, _stt_corpus.load_or_build_eval_set,
                                      _stt_corpus.EVAL_SET_PATH, names)


@app.get("/api/stt/eval/results")
async def stt_eval_results():
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _stt_eval_stats)


def _stt_eval_stats() -> dict:
    return _stt_corpus.aggregate(_stt_corpus.RESULTS_PATH, len(_stt.read_glossary()))


class SttEvalRequest(BaseModel):
    id: str
    ref: str
    hyp: str
    engine: str = "gpt"
    hints: bool = True
    seconds: float | None = None
    category: str = ""


@app.post("/api/stt/eval", dependencies=[Depends(require_control_token)])
async def stt_eval(req: SttEvalRequest, request: Request):
    """Score one reading and keep it. Terms the model missed go straight into
    the glossary's learned section, so the next clip already has them."""
    if req.engine not in ("gpt", "ios"):
        raise HTTPException(status_code=422, detail="engine must be gpt or ios")
    score = _stt_corpus.cer(req.ref, req.hyp)
    missed = _stt_corpus.missed_terms(req.ref, req.hyp)
    loop = asyncio.get_running_loop()

    def _persist() -> dict:
        _stt_corpus.append_result(_stt_corpus.RESULTS_PATH, {
            "id": req.id, "ref": req.ref, "hyp": req.hyp, "engine": req.engine,
            "hints": req.hints, "seconds": req.seconds, "category": req.category,
            "cer": round(score, 4), "missed": missed,
        })
        if missed and req.engine == "gpt" and req.hints:
            _stt_corpus.promote_learned(missed)
        return _stt_eval_stats()

    stats = await loop.run_in_executor(None, _persist)
    client = request.client.host if request.client else None
    _audit("stt_eval", req.id, client, True, f"{req.engine} cer={score:.3f}")
    return {"cer": round(score, 4), "missed": missed, "stats": stats}


@app.post("/api/stt/eval/rebuild", dependencies=[Depends(require_control_token)])
async def stt_eval_rebuild(request: Request):
    loop = asyncio.get_running_loop()

    def _rebuild() -> dict:
        prompts = list(_stt_corpus.iter_user_prompts())
        g = _stt_corpus.rebuild_glossary(prompts=prompts)
        names = sorted(get_all_claude_sessions())
        data = _stt_corpus.load_or_build_eval_set(_stt_corpus.EVAL_SET_PATH, names, rebuild=True)
        return {"glossary_size": g, "set_size": len(data["items"]), "source_prompts": len(prompts)}

    out = await loop.run_in_executor(None, _rebuild)
    client = request.client.host if request.client else None
    _audit("stt_rebuild", "-", client, True, f"g={out['glossary_size']}")
    return out


@app.get("/api/pinned")
async def get_pinned():
    # A pin file from before the queue existed has no key for it; answer with
    # an empty one so every reader sees the same shape.
    return {"queue": [], **_pinned_state}


@app.post("/api/pinned", dependencies=[Depends(require_control_token)])
async def post_pinned(req: PinnedRequest):
    global _pinned_state
    new_state = req.model_dump()
    # A tab loaded before the queue existed posts the quadrants alone. Taking
    # that as "the queue is empty" would wipe it on that tab's every pin
    # change, so a set that does not mention the queue leaves it as it was.
    if "queue" not in req.model_fields_set:
        new_state["queue"] = list((_pinned_state or {}).get("queue") or [])
    _pinned_state = new_state
    _atomic_json_write(_PINNED_PERSIST_PATH, _pinned_state)
    return _pinned_state


@app.get("/api/health")
async def health(request: Request):
    """Health check endpoint."""
    degraded = getattr(request.app.state, "degraded", False)
    return {
        "status": "degraded" if degraded else "ok",
        "degraded": degraded,
        "sessions_count": len(_cached_state.get("sessions", [])),
        "last_updated": _cached_state.get("updated_at", 0),
    }


# Which tmux client to move -- and, far more importantly, which ones to leave
# alone.
#
# This used to switch EVERY attached client to the requested session. The
# comment defending it was about reconnects: a VSCode SSH terminal comes back
# with a new client name, so "the most recent client" could be a stale one.
# The cure was worse than the disease. Every VSCode terminal is its own tmux
# client on its own session, so one tap on a card in the browser dragged all of
# them onto that session at once -- and a terminal's VSCode tab keeps the name
# it was created with, so the tab still labelled 'omc-research-skills' now
# showed 'ops'. Observed with five clients sitting on the same session, each
# with the same client_last_session, having started on five different ones.
#
# So: if a client is already on that session, there is nothing to switch -- the
# terminal exists, and step 1 has already raised the window. Otherwise move the
# single most recently used client, which is by definition a live one, so the
# reconnect case the old loop was worried about still works.
_ALREADY_THERE = object()


def _pick_client(list_clients_output: str, session: str):
    """Return _ALREADY_THERE, a client name to switch, or None if no clients."""
    best = None
    best_activity = -1
    for line in list_clients_output.splitlines():
        parts = line.split("\t")
        if len(parts) < 2 or not parts[0].strip():
            continue
        name, current = parts[0].strip(), parts[1].strip()
        if current == session:
            return _ALREADY_THERE
        try:
            activity = int(parts[2]) if len(parts) > 2 else 0
        except ValueError:
            activity = 0
        if activity > best_activity:
            best, best_activity = name, activity
    return best


def _start_claude_if_absent(session: str) -> bool:
    """Bring Claude up in a session whose pane has nothing running. -> started?

    Never for a codex* session: what would be typed or respawned here is the
    Claude launch command (with skip-permissions), and a codex card focused
    while Codex is down, or while its pane reads 'bash', must not become one.
    Nor over an agent that is running under a shell the pane command hides.
    """
    if agent_of(session) == "codex":
        return False
    _SHELL_CMDS = {"bash", "zsh", "sh", "fish", "dash", "ksh", "tcsh"}
    try:
        pane_info_result = subprocess.run(
            ["tmux", "display-message", "-p", "-t", session,
             "#{pane_dead} #{pane_current_command} #{pane_pid} #{pane_current_path}"],
            capture_output=True, text=True, timeout=3,
        )
        parts = pane_info_result.stdout.strip().split(None, 3)
        pane_dead = parts[0] if parts else "0"
        pane_cmd = parts[1] if len(parts) > 1 else ""
        pane_path = parts[3] if len(parts) > 3 else ""

        if pane_dead == "1":
            # remain-on-exit으로 pane이 죽어있는 경우 → respawn with claude wrapper
            cmd = claude_command(Path(pane_path))
            subprocess.run(
                ["tmux", "respawn-pane", "-k", "-t", session,
                 f"bash --login -c '{cmd}; exec bash --login'"],
                capture_output=True, timeout=5,
            )
            return True
        if pane_cmd in _SHELL_CMDS:
            # bash-wrapper 세션은 pane_cmd가 "bash"여도 에이전트가 자식으로 실행 중일 수 있음.
            if not _pane_runs_agent(session):
                subprocess.run(
                    ["tmux", "send-keys", "-t", session,
                     claude_command(Path(pane_path)), "Enter"],
                    capture_output=True, timeout=3,
                )
                return True
    except Exception:
        pass
    return False


@app.post("/api/focus-session", dependencies=[Depends(require_control_token)])
async def focus_session(req: FocusRequest, request: Request):
    """Switch the host's tmux client to the requested session.

    Auth is handled by require_control_token; the old inline check only fired
    when the secret happened to be set, which is exactly the fail-open bug.
    """
    # Validate session name
    if not _SESSION_NAME_RE.match(req.session):
        raise HTTPException(status_code=422, detail="Invalid session name")

    # 1. Activate VSCode window via xdotool (brings VSCode to foreground + keyboard focus)
    window_ok = False
    try:
        result = subprocess.run(
            # --classname "code" filters out extension host / helper windows
            # so wids[0] is the actual editor window, not a background process window
            ["xdotool", "search", "--classname", "code", "--name", "Visual Studio Code"],
            capture_output=True, text=True, timeout=3,
        )
        wids = [w for w in result.stdout.strip().split('\n') if w.strip()]
        if not wids:
            # Fallback: name-only search (older xdotool or different WM)
            result = subprocess.run(
                ["xdotool", "search", "--name", "Visual Studio Code"],
                capture_output=True, text=True, timeout=3,
            )
            wids = [w for w in result.stdout.strip().split('\n') if w.strip()]
        if wids:
            wid = wids[0]
            # --sync waits for WM to process activate before returning,
            # preventing the race where keyboard focus transfer is incomplete
            subprocess.run(
                ["xdotool", "windowactivate", "--sync", wid],
                capture_output=True, timeout=3,
            )
            # windowactivate raises the window; windowfocus explicitly moves
            # X11 keyboard focus to it. Without this step, some WM configurations
            # raise the window visually but leave keyboard input routed elsewhere,
            # causing Ctrl+C / Esc / arrow keys to stop working after focus switch.
            subprocess.run(
                ["xdotool", "windowfocus", "--sync", wid],
                capture_output=True, timeout=3,
            )
            window_ok = True
    except Exception:
        pass  # xdotool not available or no X11 display — non-fatal

    # 2. Try tmux switch-client for direct terminal focus -- for ONE client.
    tmux_ok = False
    try:
        clients_result = subprocess.run(
            ["tmux", "list-clients", "-F",
             "#{client_name}\t#{client_session}\t#{client_activity}"],
            capture_output=True, text=True, timeout=3,
        )
        rows = clients_result.stdout
        target = _pick_client(rows, req.session)
        if target is _ALREADY_THERE:
            tmux_ok = True
        elif target:
            r = subprocess.run(
                ["tmux", "switch-client", "-c", target, "-t", req.session],
                capture_output=True, timeout=3,
            )
            tmux_ok = r.returncode == 0
        else:
            # Fallback: no explicit client list (e.g. running headless), try default
            result = subprocess.run(
                ["tmux", "switch-client", "-t", req.session],
                capture_output=True, timeout=3,
            )
            tmux_ok = result.returncode == 0
    except Exception:
        pass  # No attached client or tmux not available

    # 3. If Claude Code is not running in the session pane, start it. Which
    #    command brings it up depends on the directory: attach when the
    #    daemon holds its conversation in the background, else --continue.
    claude_started = _start_claude_if_absent(req.session)

    # 4. Write focus signal for VSCode extension (file-based IPC)
    # The extension watches this file and calls terminal.show() + focus to switch tabs
    _write_focus_signal(req.session)

    # Audited at the end, with the outcome: switch-client moves the terminal out
    # from under whoever is at it, and there was no record of who asked or
    # whether it landed.
    _audit("focus_session", req.session,
           request.client.host if request.client else None, tmux_ok,
           None if tmux_ok else "no_switch")
    return {"status": "focused", "session": req.session, "tmux_switched": tmux_ok, "window_activated": window_ok, "claude_started": claude_started}


@app.get("/api/project/{name}/review-link")
async def review_link(
    name: str,
    request: Request,
    rv: str = "",
    ttl: int = 72 * 3600,
):
    """Generate a HMAC-signed /review deep-link for a project."""
    if request.headers.get("X-Requested-With") != "XMLHttpRequest":
        raise HTTPException(status_code=403, detail="XHR only")
    if not _REVIEW_SECRET:
        raise HTTPException(status_code=503, detail="Review gate not configured")
    if not re.match(r"^[a-zA-Z0-9_-]+$", name):
        raise HTTPException(status_code=400, detail="Invalid project name")
    root = Path(_CTB_PROJECTS_ROOT).resolve()
    project_path = (root / name).resolve()
    if not str(project_path).startswith(str(root) + "/") or not project_path.is_dir():
        raise HTTPException(status_code=404, detail="Project not found")
    reviewer = rv or _CTB_DEFAULT_REVIEWER_ID
    if not reviewer:
        raise HTTPException(status_code=400, detail="Reviewer ID required")
    exp = int(time.time()) + min(ttl, 7 * 24 * 3600)
    sig = _hmac_mod.new(
        _REVIEW_SECRET.encode(),
        "|".join(["", "", reviewer, str(exp), name]).encode(),
        hashlib.sha256,
    ).hexdigest()
    url = f"/review?card=&focus=&rv={reviewer}&exp={exp}&project={name}&sig={sig}"
    return {"url": url, "expires_at": exp, "project": name}


@app.get("/review")
async def review_gate(
    request: Request,
    card: str = "",
    focus: str = "",
    rv: str = "",
    exp: str = "",
    project: str = "",
    sig: str = "",
):
    """PI Review Gate — HMAC deep-link or session-cookie auth."""
    if not _REVIEW_SECRET:
        raise HTTPException(status_code=403, detail="Review gate not configured")

    # Session bypass: already authenticated reviewer
    if not sig and request.session.get("reviewer_id"):
        tickets = _get_review_tickets()
        return templates.TemplateResponse(
            request,
            "review.html",
            {"tickets": tickets, "reviewer_id": request.session["reviewer_id"],
             "plan_summary_html": "", "plan_full_html": "", "rpt_html": "", "project_name": ""},
        )

    if not (rv and exp and sig):
        raise HTTPException(status_code=403, detail="Missing required parameters")

    try:
        exp_int = int(exp)
    except ValueError:
        raise HTTPException(status_code=403, detail="Invalid expiry")

    if not _verify_review_sig(card, focus, rv, exp, project, sig):
        raise HTTPException(status_code=403, detail="Invalid signature")

    if time.time() > exp_int:
        raise HTTPException(status_code=403, detail="Link expired")

    consumed_path = os.path.join(_REVIEW_OVERLAY_DIR, "consumed-links.json")
    overlay_path = os.path.join(_REVIEW_OVERLAY_DIR, "ticket-overlay.json")
    lock_path = os.path.join(_REVIEW_OVERLAY_DIR, "overlay.lock")

    with _filelock.FileLock(lock_path, timeout=_REVIEW_LOCK_TIMEOUT):
        cl_data = _read_consumed_links(consumed_path)
        links = cl_data.setdefault("links", {})
        link_status = links.get(sig, {}).get("status")

        if link_status == "consumed":
            raise HTTPException(status_code=403, detail="Link already used")
        # "write-failed" → allow one retry (fall through)

        links[sig] = {"status": "consumed", "consumed_at": datetime.now(timezone.utc).isoformat()}
        if not _write_consumed_links(consumed_path, cl_data):
            raise HTTPException(status_code=503, detail="Service unavailable")

        # M14: reject links issued before the current review cycle started
        if card:
            try:
                with open(overlay_path) as _f:
                    _ov = json.load(_f)
                _since = _ov.get("tickets", {}).get(card, {}).get("needs_review_since")
                if _since:
                    _since_ts = datetime.fromisoformat(_since)
                    if _since_ts.tzinfo is None:
                        _since_ts = _since_ts.replace(tzinfo=timezone.utc)
                    _link_iat = datetime.fromtimestamp(exp_int - 72 * 3600, tz=timezone.utc)
                    if _link_iat < _since_ts:
                        raise HTTPException(status_code=403, detail="Link predates current review cycle")
            except HTTPException:
                raise
            except Exception:
                pass  # overlay unreadable — allow through

        if card and not _write_overlay_link_access(card, rv, overlay_path):
            # Rollback: mark as write-failed so next attempt can retry
            links[sig]["status"] = "write-failed"
            if not _write_consumed_links(consumed_path, cl_data):
                logger.error("Rollback write failed for sig %s — link permanently consumed", sig[:8])
            raise HTTPException(status_code=503, detail="Overlay write failed")

    request.session["reviewer_id"] = rv
    tickets = _get_review_tickets()
    plan = _load_latest_plan(project)
    plan_summary_html = plan["summary"] or ""
    plan_full_html = plan["full"] or ""
    rpt_html = _load_rpt(project) or ""
    response = templates.TemplateResponse(
        request,
        "review.html",
        {"tickets": tickets, "reviewer_id": rv,
         "plan_summary_html": plan_summary_html, "plan_full_html": plan_full_html,
         "rpt_html": rpt_html, "project_name": project},
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def _write_focus_signal(session: str) -> None:
    try:
        os.makedirs(os.path.dirname(_FOCUS_SIGNAL_PATH), mode=0o700, exist_ok=True)
        with open(_FOCUS_SIGNAL_PATH, "w") as f:
            json.dump({"session": session, "ts": time.time()}, f)
    except Exception as e:
        logger.warning(f"Failed to write focus signal: {e}")


def _pid_uid(pid: int) -> int | None:
    try:
        return os.stat(f"/proc/{pid}").st_uid
    except OSError:
        return None


def _cmdline(pid: int) -> str:
    """The process's command line, or "" if it cannot be read."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        import subprocess
        try:
            return subprocess.run(["ps", "-o", "args=", "-p", str(pid)],
                                  capture_output=True, text=True, timeout=5).stdout
        except Exception:
            return ""


def _kill_previous_on_port(port: int):
    """Take the port back from a previous dashboard to avoid EADDRINUSE.

    Only a LISTENING process that is itself ctb-dashboard. Plain
    `lsof -ti :PORT` also lists every client connected to the port -- a
    browser, or tailscaled proxying `tailscale serve` here -- and those were
    SIGKILLed too. Anything else holding the port is left alone: uvicorn then
    fails with EADDRINUSE, which says what is wrong instead of killing it.
    """
    import subprocess
    try:
        result = subprocess.run(
            ["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"],
            capture_output=True, text=True, timeout=5,
        )
    except Exception:
        return  # lsof not found
    my_pid = os.getpid()
    for pid_str in result.stdout.split():
        if not pid_str.isdigit() or int(pid_str) == my_pid:
            continue
        pid = int(pid_str)
        owner = _pid_uid(pid)
        if owner is not None and owner != os.getuid():
            logger.warning(f"Port {port} is held by PID {pid} of another user (uid {owner}); leaving it")
            continue
        cmd = _cmdline(pid)
        if "ctb-dashboard" not in cmd and "ctb_dashboard" not in cmd:
            logger.warning(f"Port {port} is held by PID {pid} ({cmd.strip() or 'unknown'}); not a dashboard, leaving it")
            continue
        try:
            os.kill(pid, 9)
            logger.info(f"Killed previous dashboard process (PID {pid}) on port {port}")
        except OSError:
            pass


def _address_assignable(host: str) -> bool:
    """Is `host` an address we can actually bind to on this machine?

    Probes with port 0 so a busy 8420 never masquerades as a bad address.
    """
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, 0))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def resolve_bind_host(requested: str | None, probe=_address_assignable) -> str:
    """Resolve the listen address, degrading to 0.0.0.0 rather than failing.

    Under systemd Restart=always a bind failure is not a crash, it is an
    infinite restart loop with the dashboard permanently down. A tailscale IP
    that is not up yet at boot (or changed after a re-login) must therefore
    fall back to the wildcard, loudly, instead of taking the service with it.
    """
    if not requested or requested == "0.0.0.0":
        return "0.0.0.0"
    if probe(requested):
        return requested
    logger.warning(
        "CTB_BIND_HOST=%s is not assignable on this host; falling back to "
        "0.0.0.0. LAN exposure is then only closed by the firewall rules "
        "(deploy/firewall-8420.sh) -- verify they are active.",
        requested,
    )
    return "0.0.0.0"


def port_in_use_message(port: int) -> str:
    return (
        f"포트 {port} 가 이미 사용 중입니다 (다른 사용자의 대시보드일 수 있음). / "
        f"Port {port} is already in use (possibly another user's dashboard). "
        f"Set a different CTB_BIND_PORT in your .env (and re-run deploy/install-dashboard.sh); "
        f"the port is not changed automatically because phones bookmark the URL."
    )


def _port_is_free(host: str, port: int) -> bool:
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


# EX_CONFIG: the unit sets RestartPreventExitStatus=78 so a taken port does not
# become a restart loop.
EXIT_PORT_IN_USE = 78


def run_server(host: str = BIND_HOST, port: int = BIND_PORT):
    """Run the dashboard server (blocking). Auto-kills previous instance."""
    import uvicorn

    # Check tmux is available
    if not shutil.which("tmux"):
        print("ERROR: tmux is required but not found in PATH.")
        print("Install tmux first: apt install tmux / brew install tmux")
        raise SystemExit(1)

    _kill_previous_on_port(port)
    bind = resolve_bind_host(host)
    if not _port_is_free(bind, port):
        logger.error(port_in_use_message(port))
        print(port_in_use_message(port), file=_sys.stderr)
        raise SystemExit(EXIT_PORT_IN_USE)
    uvicorn.run(app, host=bind, port=port, log_level="info")


if __name__ == "__main__":
    run_server()
