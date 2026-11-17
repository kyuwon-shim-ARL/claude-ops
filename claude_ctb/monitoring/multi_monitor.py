"""
Multi-Session Monitor for Claude Code

Monitors all Claude sessions simultaneously and sends notifications
when any session completes work.
"""

import glob
import os
import re
import json
import time
import logging
import threading
import subprocess
import hashlib
import urllib.request
from datetime import datetime, timezone
from typing import Dict, Set, Tuple, Optional
from ..config import ClaudeOpsConfig
from ..session_manager import session_manager
from ..utils.session_state import SessionStateAnalyzer, SessionState
from ..utils.notification_debugger import get_debugger, NotificationEvent
from ..utils.task_completion_detector import task_detector, TaskCompletion, AlertPriority
from ..utils.session_reconnect import SessionReconnectionState  # T027: Reconnection tracking
from ..utils.overload_retry import OverloadRetryState, _FALLBACK_PROMPT  # 529 overloaded auto-retry
from ..utils.state_persistence import PersistedSessionState  # T028: Restart state persistence
from ..utils.progress_tracker import read_active_skill, parse_screen_progress, detect_stall as detect_progress_stall, SkillProgress
from ..telegram.notifier import SmartNotifier
from ..utils.dashboard_link import deeplink_line
from . import claude_completions, claude_hook_state
from .completion_event_system import (
    CompletionEventBus, CompletionEventType, CompletionEvent,
    CompletionTimeRecorder
)
from ..telegram.message_queue import message_queue
from ..web_dashboard.shared_state import SharedSessionState
# Import improved tracker with state-based completion detection
try:
    from ..utils.wait_time_tracker_v2 import migrate_to_v2
    wait_tracker = migrate_to_v2()  # Auto-migrate on import
except ImportError:
    # Fallback to original tracker
    from ..utils.wait_time_tracker import wait_tracker

logger = logging.getLogger(__name__)


def _is_screen_progress_current(
    file_progress: Optional[SkillProgress],
    screen_content: str,
) -> bool:
    """screen_content가 현재 런의 것임을 검증.

    file_progress=None 또는 screen_content 공백: True 반환 (보수적 허용).
    그 외: file_progress.skill이 screen_content에 포함되어야 함.
    False 반환 시 screen_progress 무시, file_progress fallback 사용.
    """
    if not file_progress or not screen_content.strip():
        return True
    return file_progress.skill in screen_content


# pane_current_command of an agent pane: claude, or codex (its npm shim shows as node).
_AGENT_PANE_COMMANDS = ("claude", "claude.exe", "node", "codex", "codex-x86_64-un")


def is_pane_being_viewed(session_name: str) -> bool:
    """Is a person looking at this session's agent right now?

    True iff a tmux client is attached to the session, the agent's pane is the
    active pane of the active window, and that client typed or scrolled within
    CTB_VIEWED_ACTIVITY_S seconds (default 120). A completion announced to
    someone watching it happen is noise; herdr suppresses these too.

    The agent's pane is named explicitly. Asking tmux about the session itself
    answers for whichever pane is active, so it would read "active" however
    the person had moved on -- typing in another window of the same session
    would mute the agent. The agent pane is the one running claude/codex, else
    the session's first pane.

    Any doubt answers False -- a tmux error, an unparsable field, no client --
    because wrongly staying silent loses a completion, while wrongly speaking
    costs one redundant message.
    """
    try:
        limit = float(os.environ.get("CTB_VIEWED_ACTIVITY_S", "120"))
        # "=name" is an exact match; a bare name would also match a prefix.
        clients = subprocess.run(
            ["tmux", "list-clients", "-t", f"={session_name}", "-F", "#{client_activity}"],
            capture_output=True, text=True, timeout=5)
        if clients.returncode != 0:
            return False
        now = time.time()
        if not any(now - float(line) <= limit
                   for line in clients.stdout.split() if line.strip()):
            return False
        listing = subprocess.run(
            ["tmux", "list-panes", "-s", "-t", f"={session_name}", "-F",
             "#{window_index}\t#{pane_index}\t#{window_active}\t#{pane_active}"
             "\t#{pane_current_command}"],
            capture_output=True, text=True, timeout=5)
        if listing.returncode != 0:
            return False
        rows = sorted((int(w), int(p), wa, pa, cmd) for w, p, wa, pa, cmd in
                      (line.split("\t") for line in listing.stdout.splitlines() if line))
        agents = [r for r in rows if r[4] in _AGENT_PANE_COMMANDS]
        if not (agents or rows):
            return False
        _, _, window_active, pane_active, _ = (agents or rows)[0]
        return window_active == "1" and pane_active == "1"
    except (subprocess.SubprocessError, OSError, ValueError):
        return False


class MultiSessionMonitor:
    """Monitor multiple Claude Code sessions simultaneously"""

    _HOOK_EVENT_TTL = 30.0       # hook 이벤트 유효 기간 (초)
    _HOOK_EVENT_GC_TTL = 90.0    # hook 이벤트 GC 기간 (초)

    def __init__(self, config: ClaudeOpsConfig = None):
        self.config = config or ClaudeOpsConfig()
        self.notifier = SmartNotifier(self.config)
        self.state_analyzer = SessionStateAnalyzer()  # Unified state detection
        self.tracker = wait_tracker  # Use global wait time tracker
        self.debugger = get_debugger()  # NEW: Debug tracking

        # e006: Shared session state for web dashboard consumers
        self.shared_state = SharedSessionState()

        # Initialize event-based completion system
        self.event_bus = CompletionEventBus()
        self.completion_recorder = CompletionTimeRecorder(self.tracker)
        self.event_bus.subscribe(self.completion_recorder.on_completion_event)

        # Simplified state tracking
        self.last_screen_hash: Dict[str, str] = {}      # session -> screen_content_hash
        self.notification_sent: Dict[str, bool] = {}    # session -> notification_sent_flag
        self.last_state: Dict[str, SessionState] = {}   # session -> last_known_state
        self.last_notification_time: Dict[str, float] = {}  # session -> last_notification_timestamp
        self.active_threads: Dict[str, threading.Thread] = {}  # session_name -> thread
        self.thread_lock = threading.Lock()  # Thread-safe operations
        self.running = False
        self.timeout_seconds = 45  # 45-second timeout for work completion

        # Activity tracking for proper state management
        self.last_activity_time: Dict[str, float] = {}  # session -> last_activity_timestamp

        # Screen change tracking for race condition prevention
        # Tracks when screen last changed to detect tool-transition micro-gaps
        self.last_screen_change_time: Dict[str, float] = {}  # session -> timestamp

        # Context limit auto-restart cooldown (prevent re-detection from residual scroll buffer)
        self._context_limit_restart_time: Dict[str, float] = {}  # session -> restart_timestamp

        # T027: Session reconnection tracking
        self.reconnection_states: Dict[str, SessionReconnectionState] = {}  # session -> reconnection_state
        # 529 overloaded auto-retry
        self.overload_retry_states: Dict[str, OverloadRetryState] = {}     # session -> retry_state
        # stuck-after-agent auto-nudge: tracks last send time per session
        self._stuck_nudge_sent_at: Dict[str, float] = {}  # session -> timestamp
        # stuck-after-agent detection cooldown: avoid JSONL disk I/O every loop
        self._stuck_check_at: Dict[str, float] = {}       # session -> last check timestamp
        self._stuck_check_interval = 10.0                 # recheck at most every 10s
        # stuck-ca auto-nudge: detects /ca stalled in EXECUTING state
        self._ca_nudge_sent_at: Dict[str, float] = {}     # session -> timestamp
        self._ca_check_at: Dict[str, float] = {}          # session -> last check timestamp

        # working-stall detection: WORKING 상태가 너무 오래 지속될 때 알림
        # 3-Phase 에스컬레이션: nudge(×3) → Escape(×1) → 수동 요청
        # C-c는 MCP tool call 등 정상적인 장기 작업을 죽일 수 있어 opt-in으로 변경.
        # STALL_ENABLE_CTRLC=1 환경변수로 활성화.
        self._working_since: Dict[str, float] = {}        # session -> WORKING 진입 시간
        self._pending_completion: Dict[str, float] = {}   # session -> 안정성 대기 중인 완료 후보 시각
        self._work_seen: Dict[str, bool] = {}             # session -> 마지막 알림 이후 WORKING을 목격했는가
        self._stall_notified_at: Dict[str, float] = {}    # session -> 마지막 stall 알림 시간
        self._stall_nudge_count: Dict[str, int] = {}      # session -> 텍스트 nudge 횟수 (Phase 1)
        self._stall_escape_count: Dict[str, int] = {}     # session -> Escape 인터럽트 횟수 (Phase 2)
        self._stall_ctrlc_count: Dict[str, int] = {}      # session -> C-c 인터럽트 횟수 (Phase 3, opt-in)
        self._stall_threshold: float = float(os.getenv("STALL_THRESHOLD_SECONDS", "600"))  # 기본 10분
        self._stall_notify_cooldown: float = 300.0        # Phase 1 쿨다운 (5분)
        self._stall_interrupt_cooldown: float = 60.0      # Phase 2-3 쿨다운 (1분, 빠른 에스컬레이션)
        self._stall_max_nudges: int = 3                   # 최대 텍스트 nudge 횟수
        # Notify-only mode (auto_intervene=off) cannot fix a stuck session, so it
        # must not re-alert forever. Cap alerts per WORKING episode; counter resets
        # when the session leaves WORKING. Tunable via STALL_MAX_NOTIFY (default 2).
        self._stall_max_notify: int = int(os.getenv("STALL_MAX_NOTIFY", "2"))
        self._stall_max_escapes: int = 1                  # 최대 Escape 횟수
        # C-c는 기본 비활성(0). STALL_ENABLE_CTRLC=1 이면 2회 허용.
        self._stall_max_ctrlc: int = 2 if os.getenv("STALL_ENABLE_CTRLC") == "1" else 0
        self._post_ctrlc_at: Dict[str, float] = {}        # session -> C-c 전송 시각 (post-C-c resume용)
        self._stall_ctrlc_resume_timeout: float = 120.0   # WAITING 전환 대기 최대 시간

        # error auto-resume: auto-send "이어서 진행해줘" after Error Detected
        self._error_detected_at: Dict[str, float] = {}    # session -> when error was detected
        self._error_auto_resume_count: Dict[str, int] = {} # session -> resume attempt count

        # M13: Ticket-driven nudge suppression (e023)
        # Advisory dedup: session당 1회만 "티켓 완료" 알림 전송. 재시작 시 초기화는 설계 의도.
        self._ticket_done_notified: Dict[str, bool] = {}  # session -> notified flag

        # Progress stall detection: multi-stage skill이 중간에 멈췄을 때 감지
        # 3단계 에스컬레이션: nudge(×2) → Telegram(×1) → 침묵
        self._progress_nudge_count: Dict[str, int] = {}      # session -> nudge 횟수
        self._progress_nudge_sent_at: Dict[str, float] = {}  # session -> 마지막 nudge 시각
        self._progress_telegram_sent: Dict[str, bool] = {}   # session -> Telegram 알림 발송 여부
        self._progress_last_stage: Dict[str, int] = {}       # session -> 마지막 확인한 stage_num (리셋 감지용)
        self._progress_check_interval: float = 15.0          # 파일 I/O 빈도 제한 (15초)
        self._progress_check_at: Dict[str, float] = {}       # session -> 마지막 체크 시각

        # T028: State persistence directory
        import tempfile
        self.state_dir = os.path.join(tempfile.gettempdir(), "claude-ops-state")
        os.makedirs(self.state_dir, exist_ok=True)

        # Codex sessions are polled from the dashboard's snapshot, not screen-scraped.
        # session -> {"completed_at": last completion announced, "waiting": alerted this stretch}
        self._codex_alerts: Dict[str, dict] = {}
        self._codex_warned_at = 0.0
        self._load_codex_alerts()

        # Claude completions decided by the Stop hook (#28).
        # session -> {"stop_t": last Stop announced, "cap_t": last pause announced}
        self._claude_hook_alerts: Dict[str, dict] = {}
        self._claude_hook_note: Dict[str, str] = {}   # session -> extra line for the next alert
        # session -> (key, value) to mark announced once the message has gone out
        self._claude_hook_unsent: Dict[str, tuple] = {}
        # session -> (claude pid, alert time): a waiting/error alert that came
        # before its turn's Stop was written; that Stop is already announced.
        self._claude_hook_absorb: Dict[str, tuple] = {}
        self._claude_working_seen_at: Dict[str, float] = {}   # last poll the screen read WORKING
        self._claude_nonworking_since: Dict[str, float] = {}  # screen non-WORKING since
        self._claude_hook_seen: Set[str] = set()              # sessions evaluated by this process
        self._started_at = time.time()
        self._claude_hook_lock = threading.Lock()
        self._load_claude_hook_alerts()

    def discover_sessions(self) -> Set[str]:
        """Discover all active Claude sessions.

        Bash-only sessions (ctb-dashboard's @ctb_shell marker, used for
        typing passwords/API keys from the dashboard console) are excluded
        by session_manager.get_all_claude_sessions() itself -- a completion
        notification carries screen text, so that exclusion lives in the one
        place every caller (this monitor, the bot's /summary, /board, ...)
        shares, rather than being repeated here.
        """
        return set(session_manager.get_all_claude_sessions())

    def get_monitoring_status(self) -> Dict[str, any]:
        """
        Get monitoring session health status (T049).

        Returns:
            Status dict with session_count, uptime, last_check_time, is_active
        """
        try:
            # Get all Claude sessions
            sessions = self.discover_sessions()
            session_count = len(sessions)

            # Check if monitoring is active (has active threads)
            is_active = self.running and len(self.active_threads) > 0

            # Get current time
            current_time = time.time()

            return {
                "session_count": session_count,
                "is_active": is_active,
                "active_threads": len(self.active_threads),
                "last_check_time": current_time,
                "sessions": list(sessions)
            }
        except Exception as e:
            logger.error(f"Failed to get monitoring status: {e}")
            return {
                "session_count": 0,
                "is_active": False,
                "active_threads": 0,
                "last_check_time": time.time(),
                "sessions": [],
                "error": str(e)
            }
    
    def get_status_file_for_session(self, session_name: str) -> str:
        """Get status file path for a session"""
        return session_manager.get_status_file_for_session(session_name)

    def get_state_file_path(self, session_name: str) -> str:
        """Get persisted state file path for a session (T028)"""
        return os.path.join(self.state_dir, f"{session_name}.json")

    def load_persisted_state(self, session_name: str) -> Optional[PersistedSessionState]:
        """Load persisted state from disk (T028)"""
        try:
            filepath = self.get_state_file_path(session_name)
            return PersistedSessionState.load(filepath)
        except FileNotFoundError:
            return None
        except Exception as e:
            logger.warning(f"Failed to load persisted state for {session_name}: {e}")
            return None

    def save_persisted_state(self, session_name: str, screen_hash: str, state: SessionState, notification_sent: bool):
        """Save persisted state to disk (T028)"""
        try:
            persisted = PersistedSessionState(
                session_name=session_name,
                screen_hash=screen_hash,
                last_state=state.value,
                notification_sent=notification_sent
            )
            filepath = self.get_state_file_path(session_name)
            persisted.save(filepath)
            logger.debug(f"Saved persisted state for {session_name}")
        except Exception as e:
            logger.warning(f"Failed to save persisted state for {session_name}: {e}")
    
    def get_session_state(self, session_name: str) -> SessionState:
        """Get current session state using unified analyzer"""
        # 알림용이므로 현재 화면만 기반으로 상태 판단
        return self.state_analyzer.get_state_for_notification(session_name)
    
    def get_screen_content_hash(self, session_name: str) -> str:
        """Get hash of current screen content for change detection"""
        try:
            result = subprocess.run(
                f"tmux capture-pane -t {session_name} -p",
                shell=True,
                capture_output=True,
                text=True,
                timeout=5
            )
            
            if result.returncode != 0:
                return ""
                
            # Create hash of screen content
            content = result.stdout.strip()
            return hashlib.md5(content.encode()).hexdigest()
            
        except Exception as e:
            logger.debug(f"Failed to get screen content hash for {session_name}: {e}")
            return ""
    
    def has_screen_changed(self, session_name: str) -> bool:
        """Check if screen content has changed since last check"""
        current_hash = self.get_screen_content_hash(session_name)
        
        if not current_hash:
            return False
            
        last_hash = self.last_screen_hash.get(session_name, "")
        
        if current_hash != last_hash:
            self.last_screen_hash[session_name] = current_hash
            # NOTE: Don't reset wait time on screen change anymore!
            # Screen changes happen AFTER work completion too (output being displayed)
            # Wait time should only be reset when WORKING state is detected (line 223)
            # Reset activity tracking only
            now = time.time()
            self.last_activity_time[session_name] = now
            self.last_screen_change_time[session_name] = now
            return True
            
        return False
    
    def is_waiting_for_input(self, session_name: str) -> bool:
        """Check if session is waiting for user input (using unified analyzer)"""
        return self.state_analyzer.is_waiting_for_input(session_name)
    
    def is_working(self, session_name: str) -> bool:
        """Check if session is working (using unified analyzer)"""
        return self.state_analyzer.is_working(session_name)

    def should_send_completion_notification(self, session_name: str) -> Tuple[bool, Optional[TaskCompletion]]:
        """Enhanced notification detection with task-specific completion support"""
        current_state = self.get_session_state(session_name)
        previous_state = self.last_state.get(session_name, SessionState.UNKNOWN)
        current_time = time.time()
        
        # Log state change for debugging
        if previous_state != current_state:
            self.debugger.log_state_change(
                session_name, previous_state, current_state,
                "State transition detected"
            )
        
        # Update last known state
        self.last_state[session_name] = current_state
        
        # Reset notification flag if currently working
        if current_state == SessionState.WORKING:
            # Always re-arm: a genuinely new WORKING episode means whatever was
            # notified before is done and gone, so notification_sent must not
            # keep blocking the next completion. Rate limiting is still
            # enforced independently by the cooldown guard below, and any
            # completion held in _pending_completion is popped right below
            # (WORKING means the hold is stale), so re-arming here cannot
            # cause a duplicate notification for the same completion.
            self.notification_sent[session_name] = False
            if previous_state != SessionState.WORKING:
                self.tracker.reset_session(session_name)
                # working-stall: WORKING 진입 시간 기록
                self._working_since[session_name] = current_time
            elif session_name not in self._working_since:
                # 모니터 재시작 후 persisted state가 WORKING이면 previous_state도 WORKING이라
                # 위 분기가 실행되지 않아 _working_since가 초기화되지 않는 버그 수정.
                # 이 경우 재시작 시점을 기준으로 타이머 시작.
                self._working_since[session_name] = current_time
            # Work resumed, so any completion we were holding is stale. This is not
            # redundant with branch 1: if the session later passes through SCHEDULED on its
            # way to a terminal state, previous_state is no longer WORKING and the ending
            # lands on the deferred branch, which would otherwise release the stale hold.
            self._pending_completion.pop(session_name, None)
            # Evidence that there is real work behind any later heuristic completion.
            self._work_seen[session_name] = True
            # For the hook path (#28): work after a Stop supersedes it, and a
            # waiting/error alert followed by more work did not end the turn.
            self._claude_working_seen_at[session_name] = current_time
            self._claude_nonworking_since.pop(session_name, None)
            self._claude_hook_absorb.pop(session_name, None)
            return False, None
        else:
            self._claude_nonworking_since.setdefault(session_name, current_time)
            # working-stall: WORKING 이탈 시 추적 제거
            self._working_since.pop(session_name, None)
            self._stall_notified_at.pop(session_name, None)
            self._stall_nudge_count.pop(session_name, None)
            self._stall_escape_count.pop(session_name, None)
            self._stall_ctrlc_count.pop(session_name, None)
            self._post_ctrlc_at.pop(session_name, None)

        # 0. Context limit detected (highest priority - requires immediate action)
        # CRITICAL: Check BEFORE notification_sent guard because context limit
        # requires auto-restart regardless of whether a regular completion
        # notification was already sent. Without this, the sequence
        # WORKING→IDLE(notified)→CONTEXT_LIMIT would be permanently blocked.
        restart_cooldown = 60
        last_restart = self._context_limit_restart_time.get(session_name, 0)
        if current_state == SessionState.CONTEXT_LIMIT and previous_state != SessionState.CONTEXT_LIMIT and (current_time - last_restart) > restart_cooldown:
            self.notification_sent[session_name] = True
            self.last_notification_time[session_name] = current_time
            # This return notifies, so it closes the work episode like any other notification.
            self._work_seen[session_name] = False
            self._pending_completion.pop(session_name, None)
            logger.info(f"📢 Notification: {session_name} - Context limit reached - session needs restart")
            self.debugger.log_notification(
                session_name, NotificationEvent.SENT,
                "Context limit reached - session needs restart", current_state
            )
            # NOTE: Event bus CompletionEvent is intentionally NOT emitted here.
            # CONTEXT_LIMIT is handled via send_context_limit_notification() which
            # triggers auto-restart, not the regular completion event pipeline.
            return True, None

        # Context-limit cooldown expiry re-arm fallback:
        # If a context-limit restart happened and the cooldown has since expired,
        # clear notification_sent so the next completion can fire normally.
        if last_restart > 0 and (current_time - last_restart) > restart_cooldown:
            if self.notification_sent.get(session_name, False):
                self.notification_sent[session_name] = False
                logger.debug(f"Re-armed notification for {session_name} after context-limit cooldown expired")

        # A Claude whose Stop hook is installed: completions come from the hook,
        # not the screen (#28). A request for input (the transition into
        # WAITING_INPUT) and CONTEXT_LIMIT stay with the screen logic below.
        hook = self._current_claude_hook(session_name, current_time)
        hook_mode = hook is not None and not hook.stop_unknown
        waiting_transition = (current_state == SessionState.WAITING_INPUT
                              and previous_state not in (SessionState.WAITING_INPUT,
                                                         SessionState.UNKNOWN))
        # The screen must have stayed non-WORKING a moment -- by time, not by the
        # pane hash, which a live timer never lets settle.
        settled = (current_time - self._claude_nonworking_since.get(session_name, current_time)
                   >= self.config.check_interval * 2)
        if hook_mode:
            self._absorb_stop(session_name, hook)
        if (hook_mode and settled and not waiting_transition
                and current_state != SessionState.CONTEXT_LIMIT):
            due = claude_hook_state.decide(
                hook, current_time, self._claude_hook_alerts.get(session_name, {}),
                self._claude_working_seen_at.get(session_name))
            if due:
                return self._hook_completion(session_name, due, previous_state,
                                             current_state, current_time, hook)

        # Is this call itself a completion transition? If the cooldown guard below
        # returns early, this must still be recorded in _pending_completion —
        # otherwise a completion that lands inside the cooldown window is lost
        # forever instead of being deferred, since previous_state is already
        # consumed (set to current_state) at the top of this method and will not
        # be WORKING again on the next poll. Branch 3 releases the hold once the
        # cooldown has elapsed and the screen has settled, as long as the
        # session is still non-WORKING at that time.
        # CONTEXT_LIMIT is excluded: _auto_restart_session force-sets
        # last_state=WORKING right after restarting (to block notifications
        # during its own cooldown), so a residual/stale CONTEXT_LIMIT screen on
        # the next poll would otherwise read as a genuine WORKING->CONTEXT_LIMIT
        # completion and get held — and later released by branch 3, which calls
        # send_context_limit_notification again, looping the auto-restart.
        is_completion_transition = (
            previous_state == SessionState.WORKING
            and current_state not in (SessionState.WORKING, SessionState.SCHEDULED,
                                       SessionState.CONTEXT_LIMIT)
        )

        # Enhanced duplicate prevention (does not apply to CONTEXT_LIMIT above).
        # Do NOT record a hold here: with always-re-arm (see above), the only way
        # to reach this guard on a completion transition is the fake WORKING
        # state _auto_restart_session sets, and holding that would feed the
        # context-limit restart loop. A hold is instead recorded only in the
        # cooldown guard below, which is reached on genuine completions.
        if self.notification_sent.get(session_name, False):
            return False, None

        # Prevent rapid successive notifications (configurable cooldown, default 180s)
        last_notification_time = self.last_notification_time.get(session_name, 0)
        if current_time - last_notification_time < self.config.notification_cooldown:
            logger.debug(f"Notification cooldown active for {session_name}")
            if is_completion_transition:
                self._pending_completion[session_name] = current_time
            return False, None

        # Check for task-specific completions
        screen_content = self.state_analyzer.get_current_screen_only(session_name)
        task_completion = None
        if screen_content:
            task_completion = task_detector.detect_completion(screen_content)

        # RACE CONDITION GUARD: If screen was changing very recently,
        # we might be in a tool-transition micro-gap where "esc to interrupt"
        # briefly disappeared. Require screen stability before notifying.
        last_change = self.last_screen_change_time.get(session_name, 0)
        screen_stable_duration = current_time - last_change if last_change else float('inf')
        # Require at least 2 poll intervals (6s) of screen stability
        # to avoid false alarms during rapid tool transitions
        min_stability = self.config.check_interval * 2  # default: 6 seconds

        # Reasons for notification
        notification_reason = ""
        should_notify = False

        # 1. Original triggers: WORKING->completed or any->WAITING_INPUT
        #
        # NOTE: `task_completion` (screen-text scraping) deliberately does NOT originate a
        # notification. It used to, and it was the single largest source of false alarms:
        # over 2026-09-13..15, 37 of 68 notifications came from it, including seven idle
        # sessions firing "Test Execution Finished" within 16 minutes because their panes
        # still displayed old pytest output. The detector greps the last 20 screen lines for
        # bare substrings ("Traceback", "Timeout", "All tests passed", ...), so any pane that
        # merely DISPLAYS such text qualifies — no state transition required. It also bought
        # nothing in return: the sender discards task_completion and sends the standard
        # completion message anyway (see send_work_completion_notification below).
        # It is still computed, because the delivery path uses its priority for the emoji.
        if previous_state == SessionState.WORKING and current_state not in (SessionState.WORKING, SessionState.SCHEDULED):
            # RACE CONDITION FIX: During tool transitions, Claude briefly shows no
            # working indicators. Require screen stability to confirm real completion.
            # SCHEDULED is treated as still-working (e.g. PIU-v2 running cron tasks)
            if screen_stable_duration >= min_stability:
                should_notify = True
                notification_reason = f"Work completed (WORKING → {current_state})"
                self._pending_completion.pop(session_name, None)
            else:
                # Do NOT drop the transition. previous_state is consumed at the top of this
                # method, so without this the completion would be lost forever once the
                # stability guard suppressed it — the missed-notification failure mode that
                # the screen-scraping branch used to paper over by accident.
                self._pending_completion[session_name] = current_time
                logger.debug(f"Deferred notification for {session_name}: "
                           f"screen changed {screen_stable_duration:.1f}s ago "
                           f"(need {min_stability}s stability)")
        # 2. The session is asking for something. This is checked BEFORE the deferred
        # completion below: a held completion must never shadow a live request for input.
        # (Sequence that used to go silent forever: WORKING → unstable IDLE creates a hold,
        # then WAITING_INPUT arrives while a timer keeps repainting the pane, so the hold
        # branch matched every poll and the input request was never announced.)
        elif current_state == SessionState.WAITING_INPUT and previous_state != SessionState.WAITING_INPUT:
            # BUGFIX: Ignore UNKNOWN -> WAITING_INPUT transitions (restart false positive)
            if previous_state != SessionState.UNKNOWN:
                should_notify = True
                notification_reason = "Waiting for input"
                self._pending_completion.pop(session_name, None)
        # 3. A completion we deferred earlier, now that the screen has settled.
        # OVERLOADED and UNKNOWN do not release a hold: OVERLOADED means the monitor is
        # retrying a 529 on its own (nothing finished, nothing is being asked of the user),
        # and UNKNOWN means we cannot tell — neither establishes completion. CONTEXT_LIMIT
        # does not release a hold either: it is handled exclusively via branch 0's
        # auto-restart path, and releasing a hold here would let
        # send_completion_notification (which special-cases last_state==CONTEXT_LIMIT)
        # call send_context_limit_notification again, looping the auto-restart.
        elif session_name in self._pending_completion and current_state not in (
                SessionState.WORKING, SessionState.SCHEDULED,
                SessionState.OVERLOADED, SessionState.UNKNOWN,
                SessionState.CONTEXT_LIMIT):
            if screen_stable_duration >= min_stability:
                should_notify = True
                notification_reason = f"Work completed (deferred → {current_state})"
                self._pending_completion.pop(session_name, None)
        # 4. Quiet completion detection
        #
        # Branches 3 and 4 are heuristic fallbacks for completions the state machine never
        # saw as WORKING. Both read the screen, so on their own they fire on any idle pane
        # that still displays old output. They are therefore conditioned on having actually
        # observed this session working since the last notification. Limitation, stated
        # plainly: _work_seen lives in memory and is keyed by session name, so a monitor
        # restart or a session recreated under the same name loses or misattributes it. In
        # the lost case these fallbacks stay silent until the session works again; branch 1
        # still covers the ordinary path from persisted state.
        elif self._work_seen.get(session_name, False) and self.state_analyzer.detect_quiet_completion(session_name):
            should_notify = True
            notification_reason = "Quiet completion detected"
        # 5. Completion message detection
        elif current_state == SessionState.IDLE and self._work_seen.get(session_name, False):
            if screen_content and self.state_analyzer.has_completion_indicators(screen_content):
                # Require screen stability AND cooldown to prevent false alarms
                if current_time - last_notification_time > 10 and screen_stable_duration >= min_stability:
                    should_notify = True
                    notification_reason = "Completion message detected"
        
        # EMIT COMPLETION EVENT unconditionally on state transition
        # This MUST be outside the should_notify guard because:
        # 1. Screen stability may suppress notification for 1-2 poll cycles
        # 2. But completion_time must be recorded immediately for wait time tracking
        # 3. previous_state is consumed (updated to current) after this method returns
        if previous_state == SessionState.WORKING and current_state not in (SessionState.WORKING, SessionState.SCHEDULED):
            logger.info(f"🎯 Emitting completion event for {session_name} (WORKING → {current_state})")
            self.event_bus.emit(CompletionEvent(
                session_name=session_name,
                event_type=CompletionEventType.STATE_TRANSITION,
                timestamp=current_time,
                previous_state=previous_state.value,
                new_state=current_state.value,
                metadata={'reason': notification_reason or 'state_transition'}
            ))

        # With the hook in charge, the screen announces no completion and keeps
        # no hold or work evidence: after /exit the pane is a bare shell with no
        # hook file, and a leftover hold would be released there as "Work completed".
        if hook_mode:
            self._pending_completion.pop(session_name, None)
            self._work_seen[session_name] = False
            if should_notify and current_state not in (SessionState.WAITING_INPUT,
                                                       SessionState.ERROR):
                return False, None

        # Someone watching the pane saw it finish. Only completions are muted: a
        # request for input must still ring, whoever is looking. Only the
        # completion episode is closed, so the heuristics above do not re-fire it
        # on the next poll.
        if (should_notify and current_state != SessionState.WAITING_INPUT
                and is_pane_being_viewed(session_name)):
            logger.info(f"🔕 Skipped notification: {session_name} - {notification_reason} "
                        f"(pane is being viewed)")
            # Neither notification_sent nor last_notification_time: nothing was
            # sent, and either would start the cooldown that drops a following
            # request for input.
            self._work_seen[session_name] = False
            self._pending_completion.pop(session_name, None)
            return False, None

        if should_notify:
            self.notification_sent[session_name] = True
            self.last_notification_time[session_name] = current_time
            # This work episode has been reported; later heuristics need fresh evidence.
            self._work_seen[session_name] = False
            # A finished turn the screen reads as a question (or an error): that
            # alert covers the Stop -- already written, or about to be.
            if hook_mode and hook.stopped:
                self._mark_claude_hook(session_name, "stop_t", hook.last_stop_t)
            elif hook_mode:
                self._claude_hook_absorb[session_name] = (hook.pid, current_time)
            logger.info(f"📢 Notification: {session_name} - {notification_reason}")
            
            # Log notification event
            self.debugger.log_notification(
                session_name, NotificationEvent.SENT,
                notification_reason, current_state
            )
            return True, task_completion
        
        return False, None
    
    # --- Claude Stop hook (#28) ---------------------------------------------------

    def _claude_hook_alerts_path(self) -> str:
        return os.path.join(self.state_dir, "claude-hook-alerts.json")

    def _load_claude_hook_alerts(self) -> None:
        """Restore which Stops were already announced, so a restart does not repeat them."""
        try:
            with open(self._claude_hook_alerts_path()) as f:
                loaded = json.load(f)
            self._claude_hook_alerts = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            self._claude_hook_alerts = {}

    def _mark_claude_hook(self, session_name: str, key: str, value: float) -> None:
        """Record an announced (or deliberately skipped) Stop/pause and persist it."""
        with self._claude_hook_lock:
            entry = dict(self._claude_hook_alerts.get(session_name) or {})
            entry[key] = value
            self._claude_hook_alerts[session_name] = entry
            path = self._claude_hook_alerts_path()
            try:
                with open(path + ".tmp", "w") as f:
                    json.dump(self._claude_hook_alerts, f)
                os.replace(path + ".tmp", path)
            except OSError as e:
                logger.warning(f"Could not persist Claude hook alert state: {e}")

    def _claude_panes(self, session_name: str) -> list:
        """[(pane_id, pane_pid)] of the pane the screen logic reads; [] on any tmux error.

        Same target as the capture-pane calls (`-t <session>`, the active pane),
        so the hook record and the screen describe the same Claude.
        """
        try:
            result = subprocess.run(
                ["tmux", "display-message", "-p", "-t", session_name,
                 "#{pane_id}\t#{pane_pid}"],
                capture_output=True, text=True, timeout=5)
            if result.returncode != 0:
                return []
            return [(pane_id, int(pid)) for pane_id, pid in
                    (line.split("\t") for line in result.stdout.splitlines() if line)]
        except (subprocess.SubprocessError, OSError, ValueError):
            return []

    # A session found at monitor startup with a Stop older than this and no
    # announcement record is not announced: that turn ended long before this
    # monitor (or its state file) existed. Sessions that appear later are new,
    # and their Stops are judged like any other.
    _CLAUDE_HOOK_UNSEEN_MAX_AGE_S = 600
    _CLAUDE_HOOK_STARTUP_S = 120

    # A waiting/error alert absorbs a Stop written this long before or after it.
    _CLAUDE_HOOK_ABSORB_BEFORE_S = 10
    _CLAUDE_HOOK_ABSORB_AFTER_S = 60

    def _absorb_stop(self, session_name: str, hook) -> None:
        """Count the Stop that a waiting/error alert already covered as announced."""
        absorb = self._claude_hook_absorb.get(session_name)
        if absorb is None:
            return
        pid, alert_t = absorb
        if pid != hook.pid or time.time() - alert_t > self._CLAUDE_HOOK_ABSORB_AFTER_S + 60:
            self._claude_hook_absorb.pop(session_name, None)
            return
        if (hook.stopped and alert_t - self._CLAUDE_HOOK_ABSORB_BEFORE_S <= hook.last_stop_t
                <= alert_t + self._CLAUDE_HOOK_ABSORB_AFTER_S):
            self._mark_claude_hook(session_name, "stop_t", hook.last_stop_t)
            self._claude_hook_absorb.pop(session_name, None)

    def _current_claude_hook(self, session_name: str, now: float):
        """The hook record of the Claude running in this session now, or None."""
        try:
            rec = claude_hook_state.find_current(self._claude_panes(session_name))
        except Exception as e:  # noqa: BLE001 -- the screen logic still works without it
            logger.debug(f"Claude hook state unreadable for {session_name}: {e}")
            return None
        first_seen = session_name not in self._claude_hook_seen
        self._claude_hook_seen.add(session_name)
        if (rec is not None and rec.stopped and first_seen
                and now - self._started_at <= self._CLAUDE_HOOK_STARTUP_S
                and session_name not in self._claude_hook_alerts
                and now - rec.last_stop_t > self._CLAUDE_HOOK_UNSEEN_MAX_AGE_S):
            self._mark_claude_hook(session_name, "stop_t", rec.last_stop_t)
            self._mark_claude_hook(session_name, "cap_t", rec.pending_since_t or rec.last_stop_t)
        return rec

    def _hook_completion(self, session_name: str, due: tuple, previous_state: SessionState,
                         current_state: SessionState, current_time: float, hook=None):
        """Announce a completion the hook decided. Same cooldown and viewed-pane
        rules as the screen path, but no pane-hash stability wait (a pane with a
        live timer never settles) and no notification_sent gate (dedupe is per
        Stop). The Stop is marked announced only once the message went out
        (send_completion_notification); a failed send is retried after the cooldown."""
        kind, key, note = due
        # The dashboard's phone push follows this decision, not Telegram's
        # cooldown, viewed-pane mute or send outcome; publish is idempotent.
        if hook is not None:
            panes = self._claude_panes(session_name)
            claude_completions.publish(session_name, kind, key, note, hook.pid,
                                       panes[0][0] if panes else "", current_time)
        if current_time - self.last_notification_time.get(session_name, 0) < self.config.notification_cooldown:
            logger.debug(f"Notification cooldown active for {session_name} (hook {kind} deferred)")
            return False, None
        if previous_state == SessionState.WORKING and current_state != SessionState.SCHEDULED:
            self.event_bus.emit(CompletionEvent(
                session_name=session_name,
                event_type=CompletionEventType.STATE_TRANSITION,
                timestamp=current_time,
                previous_state=previous_state.value,
                new_state=current_state.value,
                metadata={'reason': 'claude_hook_stop'}
            ))
        self._pending_completion.pop(session_name, None)
        self._work_seen[session_name] = False
        mark = ("stop_t" if kind == "done" else "cap_t", key)
        reason = "Work completed (hook Stop)" if kind == "done" else f"Paused past cap (hook): {note}"
        if is_pane_being_viewed(session_name):
            logger.info(f"🔕 Skipped notification: {session_name} - {reason} (pane is being viewed)")
            self._mark_claude_hook(session_name, *mark)
            return False, None
        self._claude_hook_unsent[session_name] = mark
        self.notification_sent[session_name] = True
        self.last_notification_time[session_name] = current_time
        if note:
            self._claude_hook_note[session_name] = note
        logger.info(f"📢 Notification: {session_name} - {reason}")
        self.debugger.log_notification(session_name, NotificationEvent.SENT, reason, current_state)
        return True, None

    def session_exists(self, session_name: str) -> bool:
        """Check if tmux session exists"""
        result = os.system(f"tmux has-session -t {session_name} 2>/dev/null")
        return result == 0
    
    
    def _log_scraping_event(self, session_name: str, event_type: str, state: str):
        """Log scraping event and create marker for hooks safety net"""
        import json
        from datetime import datetime

        log_file = os.path.join(os.path.dirname(__file__), '../../logs/scraping_events.jsonl')
        os.makedirs(os.path.dirname(log_file), exist_ok=True)

        log_entry = {
            "timestamp": datetime.now().isoformat(),
            "session_name": session_name,
            "event_type": event_type,
            "state": state,
            "source": "scraping"
        }

        try:
            with open(log_file, 'a') as f:
                f.write(json.dumps(log_entry) + '\n')
        except Exception as e:
            logger.debug(f"Failed to log scraping event: {e}")

        # Create marker file to prevent duplicate idle_prompt notification
        # Extract project name from session (claude_<project> -> <project>)
        project_name = session_name
        if session_name.startswith("claude_"):
            project_name = session_name[7:]
        elif session_name.startswith("claude-"):
            project_name = session_name[7:]

        marker_dir = "/tmp/claude-ops-notified"
        marker_file = os.path.join(marker_dir, project_name)
        try:
            os.makedirs(marker_dir, exist_ok=True)
            # Touch the marker file
            with open(marker_file, 'w') as f:
                f.write(datetime.now().isoformat())
            logger.debug(f"Created notification marker: {marker_file}")
        except Exception as e:
            logger.debug(f"Failed to create marker file: {e}")

    def send_context_limit_notification(self, session_name: str):
        """Send context limit alert and auto-restart the session.

        When auto-restart is enabled (default), automatically restarts the session
        with a fresh context and handoff prompt. Sends a Telegram notification
        informing the user of the auto-restart.

        When auto-restart is disabled, sends a notification with restart/ignore buttons.

        Args:
            session_name: The session that hit the context limit
        """
        try:
            import json
            import requests

            self._log_scraping_event(session_name, "context_limit", "notified")

            bot_token = self.config.telegram_bot_token
            chat_id = self.config.telegram_chat_id
            url = f"https://api.telegram.org/bot{bot_token}/sendMessage"

            if self.config.context_limit_auto_restart:
                # Auto-restart mode: notify + restart
                message = (
                    f"⚠️ *Context Limit Reached*\n\n"
                    f"세션 `{session_name}` 컨텍스트 한도 도달.\n"
                    f"🔄 자동 재시작 중..."
                )
                data = {
                    "chat_id": chat_id,
                    "text": message,
                    "parse_mode": "Markdown",
                }
                requests.post(url, data=data, timeout=10)

                # Perform auto-restart
                success = self._auto_restart_session(session_name)

                # Send result notification
                if success:
                    result_msg = (
                        f"✅ `{session_name}` 자동 재시작 완료!\n\n"
                        f"🆕 Fresh context (이전 대화 없음)\n"
                        f"📋 핸드오프 프롬프트 전송됨"
                    )
                else:
                    result_msg = (
                        f"❌ `{session_name}` 자동 재시작 실패.\n"
                        f"수동으로 `/restart` 해주세요."
                    )
                data = {
                    "chat_id": chat_id,
                    "text": result_msg,
                    "parse_mode": "Markdown",
                }
                requests.post(url, data=data, timeout=10)
            else:
                # Manual mode: send notification with buttons
                message = (
                    f"⚠️ *Context Limit Reached*\n\n"
                    f"세션 `{session_name}`의 컨텍스트 윈도우가 가득 찼습니다.\n"
                    f"`/compact`는 이 상태에서 작동하지 않습니다 (API 호출 deadlock).\n\n"
                    f"🔄 새 세션으로 재시작하려면 아래 버튼을 눌러주세요."
                )
                keyboard = {
                    "inline_keyboard": [[
                        {"text": "🔄 Restart Session", "callback_data": f"ctx_restart:{session_name}"},
                        {"text": "❌ Ignore", "callback_data": f"ctx_ignore:{session_name}"},
                    ]]
                }
                data = {
                    "chat_id": chat_id,
                    "text": message,
                    "parse_mode": "Markdown",
                    "reply_markup": json.dumps(keyboard),
                }
                response = requests.post(url, data=data, timeout=10)
                if response.status_code == 200:
                    logger.info(f"⚠️ Sent context limit notification for session: {session_name}")
                else:
                    logger.error(f"Telegram API error {response.status_code}: {response.text}")

        except Exception as e:
            logger.error(f"Error sending context limit notification for {session_name}: {e}")

    def _wait_for_prompt(self, session_name: str, timeout: int = 30, prompt_chars: tuple = ('❯ ', '$ ')) -> bool:
        """Wait for a shell/Claude prompt to appear in the tmux session.

        Polls the last 5 lines of the tmux pane until a prompt character
        is found or timeout is reached.

        Args:
            session_name: The tmux session to poll
            timeout: Maximum seconds to wait
            prompt_chars: Tuple of prompt endings to look for

        Returns:
            True if prompt detected, False if timeout
        """
        start = time.time()
        while time.time() - start < timeout:
            try:
                result = subprocess.run(
                    ["tmux", "capture-pane", "-t", session_name, "-p"],
                    capture_output=True, text=True, timeout=5
                )
                if result.returncode == 0:
                    lines = result.stdout.strip().split('\n')
                    for line in lines[-5:]:
                        if any(line.rstrip().endswith(p.rstrip()) for p in prompt_chars):
                            return True
            except Exception:
                pass
            time.sleep(1)
        return False

    def _auto_restart_session(self, session_name: str) -> bool:
        """Auto-restart a Claude session that hit context limit.

        Exits the current session, clears the terminal (to prevent re-detection
        from old scroll buffer), collects handoff context, and starts
        a fresh Claude session with the handoff prompt.

        Uses prompt-polling instead of fixed delays to ensure each step
        completes before proceeding. Sends Enter separately from handoff
        text with verification retry.

        Args:
            session_name: The tmux session to restart

        Returns:
            True if restart succeeded, False otherwise
        """
        try:
            logger.info(f"🔄 Auto-restarting {session_name} after context limit...")

            # Step 1: Exit current Claude session
            subprocess.run(["tmux", "send-keys", "-t", session_name, "C-c"], timeout=5)
            time.sleep(1)
            # Send /exit, Escape (dismiss autocomplete), Enter separately
            # Claude Code's autocomplete intercepts Enter if sent atomically with /exit
            subprocess.run(["tmux", "send-keys", "-t", session_name, "/exit"], timeout=5)
            time.sleep(0.5)
            subprocess.run(["tmux", "send-keys", "-t", session_name, "Escape"], timeout=5)
            time.sleep(0.3)
            subprocess.run(["tmux", "send-keys", "-t", session_name, "Enter"], timeout=5)

            # Wait for shell prompt instead of fixed 3s delay
            if not self._wait_for_prompt(session_name, timeout=15, prompt_chars=('❯ ', '$ ')):
                logger.warning(f"⚠️ {session_name}: shell prompt not detected after /exit, proceeding anyway")

            # Step 2: Collect handoff context BEFORE clearing screen
            handoff = self._build_handoff_prompt(session_name)

            # Step 3: Clear terminal to remove old "Context limit reached" from scroll buffer
            # This prevents the monitor from re-detecting the old text and creating a restart loop
            subprocess.run(["tmux", "send-keys", "-t", session_name, "clear", "Enter"], timeout=5)
            time.sleep(1)

            # Step 4: Start fresh Claude session (NO --continue)
            subprocess.run(["tmux", "send-keys", "-t", session_name, "claude --dangerously-skip-permissions", "Enter"], timeout=5)

            # Wait for Claude's input prompt (❯) instead of fixed 5s delay
            if not self._wait_for_prompt(session_name, timeout=30, prompt_chars=('❯ ',)):
                logger.warning(f"⚠️ {session_name}: Claude prompt not detected after startup, proceeding anyway")

            # Step 5: Send handoff prompt with robust Enter delivery
            if handoff:
                if len(handoff) > 4000:
                    handoff = handoff[:3900] + "\n\n[핸드오프 프롬프트가 잘렸습니다. 상태 파일을 직접 확인해주세요.]"

                # Send text first, then Enter separately to prevent Enter loss
                subprocess.run(["tmux", "send-keys", "-t", session_name, handoff], timeout=10)
                time.sleep(0.5)
                subprocess.run(["tmux", "send-keys", "-t", session_name, "Enter"], timeout=5)
                time.sleep(1)

                # Verify: check if Claude started working (not still showing prompt)
                # If prompt still visible, Enter was lost — retry
                result = subprocess.run(
                    ["tmux", "capture-pane", "-t", session_name, "-p"],
                    capture_output=True, text=True, timeout=5
                )
                if result.returncode == 0:
                    last_lines = result.stdout.strip().split('\n')[-5:]
                    still_prompting = any(
                        line.rstrip().endswith('❯') or line.rstrip().endswith('❯ ')
                        for line in last_lines
                    )
                    if still_prompting:
                        logger.warning(f"⚠️ {session_name}: Enter may have been lost, retrying...")
                        time.sleep(1)
                        subprocess.run(["tmux", "send-keys", "-t", session_name, "Enter"], timeout=5)

            logger.info(f"✅ Auto-restart completed for {session_name}")

            # Reset monitor state + set cooldown to prevent re-detection from residual text
            with self.thread_lock:
                self.last_state[session_name] = SessionState.WORKING
                self.notification_sent[session_name] = True  # Block notifications during cooldown
                self._context_limit_restart_time[session_name] = time.time()

            return True

        except Exception as e:
            logger.error(f"❌ Auto-restart failed for {session_name}: {e}")
            # Set cooldown even on failure to prevent rapid-retry storm
            with self.thread_lock:
                self._context_limit_restart_time[session_name] = time.time()
            return False

    def _build_handoff_prompt(self, session_name: str) -> str:
        """Build a handoff prompt from screen log + minimal metadata.

        Uses the last 50 lines of tmux screen output as primary context,
        since OMC state files (notepad, MANIFEST) are auto-loaded by the
        new session's hooks. Only adds branch name and active OMC modes
        as lightweight metadata.

        Args:
            session_name: The tmux session name

        Returns:
            Handoff prompt string for the new session (max ~2500 chars)
        """
        parts = ["이전 세션이 context limit에 도달하여 새 세션으로 자동 재시작되었습니다.\n"]

        # 1. Metadata: branch + active OMC modes
        try:
            result = subprocess.run(
                ["tmux", "display-message", "-t", session_name, "-p", "#{pane_current_path}"],
                capture_output=True, text=True, timeout=5
            )
            cwd = result.stdout.strip() if result.returncode == 0 else None

            if cwd and os.path.isdir(cwd):
                branch = subprocess.run(
                    ["git", "branch", "--show-current"],
                    cwd=cwd, capture_output=True, text=True, timeout=5
                )
                branch_name = branch.stdout.strip() if branch.returncode == 0 else "unknown"

                # Check active OMC modes
                omc_state_dir = os.path.join(cwd, '.omc', 'state')
                active_modes = []
                if os.path.isdir(omc_state_dir):
                    for f in os.listdir(omc_state_dir):
                        if f.endswith('-state.json'):
                            active_modes.append(f.replace('-state.json', ''))

                meta = f"Branch: `{branch_name}`"
                if active_modes:
                    meta += f" | OMC: `{', '.join(active_modes)}`"
                parts.append(meta + "\n")
        except Exception:
            pass

        # 2. Screen log: last 50 lines (primary context)
        try:
            screen = subprocess.run(
                ["tmux", "capture-pane", "-t", session_name, "-p", "-S", "-50"],
                capture_output=True, text=True, timeout=5
            )
            if screen.returncode == 0 and screen.stdout.strip():
                lines = screen.stdout.strip().split('\n')
                # Filter out context limit error lines (noise for new session)
                filtered = [
                    line for line in lines
                    if "Context limit reached" not in line
                    and "context window exceeded" not in line
                    and "Conversation is too long" not in line
                ]
                screen_text = '\n'.join(filtered)
                # Truncate to ~2000 chars
                if len(screen_text) > 2000:
                    screen_text = screen_text[-2000:]
                parts.append(f"## 직전 화면 로그\n```\n{screen_text}\n```\n")
        except Exception as e:
            logger.warning(f"Failed to capture screen log: {e}")

        parts.append("이전 작업을 이어서 진행해주세요. (notepad, MANIFEST 등은 자동 로드됩니다)")
        return "\n".join(parts)

    def send_completion_notification(self, session_name: str, task_completion: Optional[TaskCompletion] = None):
        """Send work completion notification for a specific session with task details

        Args:
            session_name: The session to send notification for
            task_completion: Optional task completion details
        """
        # A hook-decided completion is marked announced only if this send works.
        hook_mark = self._claude_hook_unsent.pop(session_name, None)
        try:
            # Check if this is a context limit notification
            current_state = self.last_state.get(session_name, SessionState.UNKNOWN)
            if current_state == SessionState.CONTEXT_LIMIT:
                self.send_context_limit_notification(session_name)
                return

            # Log for comparison with hooks (POC)
            self._log_scraping_event(session_name, "completion", "notified")

            # Temporarily switch to this session for notification context
            original_session = session_manager.get_active_session()
            session_manager.switch_session(session_name)

            # Create a notifier for this session
            session_notifier = SmartNotifier(self.config)

            # Send completion notification
            # NOTE: task_completion support removed - using standard work completion notification
            success = session_notifier.send_work_completion_notification(
                note=self._claude_hook_note.pop(session_name, ""))

            # Switch back to original session
            session_manager.switch_session(original_session)

            # A 429 queues the message and returns False: it will arrive.
            if hook_mark and (success or session_notifier.last_send_queued is True):
                self._mark_claude_hook(session_name, *hook_mark)

            if success:
                priority_emoji = task_detector.get_priority_emoji(task_completion.priority) if task_completion else "✅"
                logger.info(f"{priority_emoji} Sent completion notification for session: {session_name}")
                # NOTE: Completion time is now marked in should_send_completion_notification()
                # This ensures it's recorded even if notification fails

                # Check for incomplete workflow: [Stage N/M] where N < M
                try:
                    scrollback = self.state_analyzer.get_screen_content(session_name)
                    if scrollback:
                        recent = '\n'.join(scrollback.split('\n')[-100:])
                        stage_info = parse_screen_progress(recent)
                        if stage_info and stage_info[0] < stage_info[1]:
                            self.notifier.send_notification_sync(
                                f"⚠️ *{session_name}* Stage {stage_info[0]}/{stage_info[1]}에서 멈춤\n"
                                f"워크플로우 미완료 — /log로 확인 필요"
                            )
                            logger.warning(
                                f"⚠️ {session_name}: incomplete workflow "
                                f"Stage {stage_info[0]}/{stage_info[1]}"
                            )
                except Exception as e:
                    logger.debug(f"Incomplete workflow check failed for {session_name}: {e}")
            else:
                logger.debug(f"⏭️ Skipped notification for session: {session_name} (duplicate or failed)")
                # Still mark completion if state changed (v2 tracker feature)
                if hasattr(self.tracker, 'mark_state_transition'):
                    self.tracker.mark_state_transition(session_name, 'waiting')

        except Exception as e:
            logger.error(f"Error sending completion notification for {session_name}: {e}")
    
    
    def _is_ticket_done_guard(self, session_name: str) -> bool:
        """Return True if the registered ticket for this session is done → suppress nudge.

        H9: Exceptions from is_ticket_done() → False (fail-open, nudge allowed).
        None return (session not registered) → tries auto-registration from session path,
        then re-checks. Still None after that → False (nudge allowed, default behaviour).
        """
        try:
            from ..utils.ticket_registry import is_ticket_done, auto_register_from_session_path
            result = is_ticket_done(session_name, self.state_dir)
            if result is None:
                # Not registered — try auto-registration from session working directory
                session_path = session_manager.get_session_path(session_name)
                if session_path and auto_register_from_session_path(
                    session_name, session_path, self.state_dir
                ):
                    result = is_ticket_done(session_name, self.state_dir)
            if result is not True:
                return False  # None (not registered) or False (open) → nudge allowed
            # Ticket is done — send dedup Telegram alert (session당 1회)
            if not self._ticket_done_notified.get(session_name):
                self._ticket_done_notified[session_name] = True
                try:
                    self.notifier.send_notification_sync(
                        f"✅ *{session_name}* 티켓 완료 — nudge 억제"
                    )
                except Exception:
                    pass
            return True
        except Exception as exc:
            logger.debug(
                "[ticket_registry] _is_ticket_done_guard error for %s: %s — returning False (nudge allowed)",
                session_name, exc,
            )
            return False  # fail-open

    def _check_progress_stall(self, session_name: str, curr_state: SessionState) -> None:
        """Detect multi-stage skill stall and escalate: nudge(×2) → Telegram(×1) → silence.

        Reads .omc/state/active-skill.json from the session's working directory
        and parses [Stage N/M] from screen content as fallback signal.
        Only triggers when session is IDLE (not WORKING/WAITING_INPUT).
        """
        now = time.time()

        # Rate-limit file I/O: check at most every 15 seconds
        if now - self._progress_check_at.get(session_name, 0) < self._progress_check_interval:
            return
        self._progress_check_at[session_name] = now

        # Get session working directory
        try:
            working_dir = session_manager.get_session_path(session_name)
        except Exception:
            return
        if not working_dir:
            return

        # Read file-based progress (v2 schema)
        file_progress = read_active_skill(working_dir)

        # Read screen-based progress (scrollback for stage pattern visibility)
        screen_content = self.state_analyzer.get_screen_content(session_name)
        # Limit to last 100 lines for freshness (avoid stale stage patterns from old runs)
        if screen_content:
            screen_lines = screen_content.split('\n')
            screen_for_stage = '\n'.join(screen_lines[-100:])
        else:
            screen_for_stage = None
        screen_progress = parse_screen_progress(screen_for_stage) if screen_for_stage else None
        screen_is_current = _is_screen_progress_current(file_progress, screen_for_stage or "")

        # Detect stall using dual-signal matrix
        is_stall = detect_progress_stall(
            file_progress=file_progress,
            screen_progress=screen_progress,
            session_state=curr_state.value,
            stall_threshold_seconds=300.0,
        )

        if not is_stall:
            return

        # Check stage change → reset counters
        # screen_progress is primary when screen is verified to be current run's output;
        # fall back to file_progress when screen is stale/residual from a different run.
        if screen_progress and screen_is_current:
            current_stage = screen_progress[0]
        elif file_progress:
            current_stage = file_progress.stage_num
        else:
            current_stage = 0
        last_stage = self._progress_last_stage.get(session_name, -1)
        if current_stage != last_stage:
            self._progress_last_stage[session_name] = current_stage
            self._progress_nudge_count[session_name] = 0
            self._progress_nudge_sent_at.pop(session_name, None)
            self._progress_telegram_sent[session_name] = False

        # Ticket done guard
        if self._is_ticket_done_guard(session_name):
            return

        # Recovery: if telegram already exhausted but screen has advanced past file stage,
        # the session is actually progressing — file just wasn't updated. Reset nudge state
        # so the next nudge cycle fires again. screen_is_current=True guards against residual
        # text from a different run triggering a spurious reset.
        # fall-through (no return): line below re-reads nudge_count=0/telegram_sent=False →
        # line 922+ `if nudge_count < 2:` block fires immediately.
        if (self._progress_telegram_sent.get(session_name, False)
                and file_progress and screen_progress and screen_is_current
                and file_progress.stage_num < screen_progress[0]):
            logger.info(
                f"🔄 {session_name}: stage mismatch recovery "
                f"(file={file_progress.stage_num} < screen={screen_progress[0]}), resetting nudge state"
            )
            self._progress_nudge_count[session_name] = 0
            self._progress_telegram_sent[session_name] = False
            self._progress_nudge_sent_at.pop(session_name, None)
            self._progress_last_stage.pop(session_name, None)

        nudge_count = self._progress_nudge_count.get(session_name, 0)
        last_nudge = self._progress_nudge_sent_at.get(session_name, 0)
        telegram_sent = self._progress_telegram_sent.get(session_name, False)

        # Build label for logging
        skill_name = file_progress.skill if file_progress else 'unknown'
        stage_label = file_progress.stage_label if file_progress else ''
        total = file_progress.total_stages if file_progress else (screen_progress[1] if screen_progress else '?')
        stage_info = f"Stage {current_stage}/{total}"
        if stage_label:
            stage_info += f" ({stage_label})"

        # Escalation: nudge(×2) → Telegram(×1) → silence
        if nudge_count < 2:
            # Cooldown check (first nudge is immediate, subsequent after 300s)
            if nudge_count > 0 and (now - last_nudge) < 300:
                return

            logger.info(f"🔔 {session_name}: progress stall at {stage_info} — nudge #{nudge_count + 1}/2")
            self._progress_nudge_count[session_name] = nudge_count + 1
            self._progress_nudge_sent_at[session_name] = now
            if self.config.auto_intervene:
                try:
                    subprocess.run(
                        ["tmux", "send-keys", "-t", session_name, "이어서 진행해줘", "Enter"],
                        timeout=5, check=False,
                    )
                except Exception as e:
                    logger.warning(f"tmux send-keys (progress nudge) failed for {session_name}: {e}")
            else:
                try:
                    self.notifier.send_notification_sync(
                        f"⚠️ *{session_name}*: progress stall at {stage_info}\n"
                        f"Auto-intervene off — manual check needed (`/log` or send '이어서 진행해줘')"
                    )
                except Exception as e:
                    logger.warning(f"alert (progress nudge) failed for {session_name}: {e}")

        elif not telegram_sent:
            # Cooldown after last nudge
            if (now - last_nudge) < 300:
                return

            # Calculate elapsed time
            if file_progress:
                elapsed_min = (datetime.now(timezone.utc) - file_progress.updated_at).total_seconds() / 60
            else:
                elapsed_min = 0

            logger.warning(f"⚠️ {session_name}: progress stall at {stage_info} — nudge exhausted, sending Telegram")
            try:
                self.notifier.send_notification_sync(
                    f"⚠️ *{session_name}*: {stage_info}에서 {elapsed_min:.0f}분째 정체\n"
                    f"스킬: {skill_name}\n"
                    f"액션: /log로 확인 또는 해당 세션에서 수동 입력"
                )
                self._progress_telegram_sent[session_name] = True
            except Exception as e:
                logger.warning(f"Telegram notification (progress stall) failed for {session_name}: {e}")

    def _check_resume_actions(self, session_name: str, curr_state: SessionState, prev_state: SessionState) -> None:
        """Check and trigger resume actions based on current session state.

        Called after should_send_completion_notification() so curr_state reflects
        the freshly updated last_state — eliminates 1-cycle stale lag.
        """
        is_overloaded = session_name in self.overload_retry_states
        _not_active = curr_state not in (SessionState.WORKING, SessionState.WAITING_INPUT)

        # --- stuck-after-agent auto-nudge ---
        if not is_overloaded and _not_active:
            now = time.time()
            if now - self._stuck_check_at.get(session_name, 0) >= self._stuck_check_interval:
                self._stuck_check_at[session_name] = now
                path = session_manager.get_session_path(session_name)
            else:
                path = None
            if path and self.state_analyzer.detect_stuck_after_agent(path, delay_seconds=45):
                if self._is_ticket_done_guard(session_name):
                    return  # 티켓 완료 — nudge 억제
                last_nudge = self._stuck_nudge_sent_at.get(session_name, 0)
                if time.time() - last_nudge > 300:
                    self._stuck_nudge_sent_at[session_name] = time.time()
                    if self.config.auto_intervene:
                        logger.info(f"🔔 {session_name}: stuck after agent result — sending nudge '마저해줘'")
                        try:
                            subprocess.run(
                                ["tmux", "send-keys", "-t", session_name, "마저해줘", "Enter"],
                                timeout=5, check=False,
                            )
                        except Exception as e:
                            logger.warning(f"tmux send-keys (stuck nudge) failed for {session_name}: {e}")
                    else:
                        logger.info(f"🔔 {session_name}: stuck after agent result — alerting (auto-intervene off)")
                        try:
                            self.notifier.send_notification_sync(
                                f"⚠️ *{session_name}*: stuck after agent result detected\n"
                                f"Auto-intervene off — manual check needed (try '마저해줘' or '/log')"
                            )
                        except Exception as e:
                            logger.warning(f"alert (stuck nudge) failed for {session_name}: {e}")

        # --- stuck-ca auto-nudge ---
        if not is_overloaded and _not_active:
            now = time.time()
            if now - self._ca_check_at.get(session_name, 0) >= self._stuck_check_interval:
                self._ca_check_at[session_name] = now
                ca_path = session_manager.get_session_path(session_name)
            else:
                ca_path = None
            if ca_path and self.state_analyzer.detect_stuck_ca(ca_path, delay_seconds=60):
                if self._is_ticket_done_guard(session_name):
                    return  # 티켓 완료 — nudge 억제
                last_ca_nudge = self._ca_nudge_sent_at.get(session_name, 0)
                if time.time() - last_ca_nudge > 300:
                    self._ca_nudge_sent_at[session_name] = time.time()
                    if self.config.auto_intervene:
                        logger.info(f"🔔 {session_name}: /ca stuck in EXECUTING — sending resume nudge '/ca'")
                        try:
                            subprocess.run(
                                ["tmux", "send-keys", "-t", session_name, "/ca", "Enter"],
                                timeout=5, check=False,
                            )
                        except Exception as e:
                            logger.warning(f"tmux send-keys (ca nudge) failed for {session_name}: {e}")
                    else:
                        logger.info(f"🔔 {session_name}: /ca stuck in EXECUTING — alerting (auto-intervene off)")
                        try:
                            self.notifier.send_notification_sync(
                                f"⚠️ *{session_name}*: /ca stalled in EXECUTING state\n"
                                f"Auto-intervene off — manual check needed (try '/ca' to resume)"
                            )
                        except Exception as e:
                            logger.warning(f"alert (ca nudge) failed for {session_name}: {e}")

        # --- post-C-c resume ---
        # After C-c, if session transitions to WAITING_INPUT, send "이어서 진행해줘".
        if session_name in self._post_ctrlc_at:
            _ctrlc_elapsed = time.time() - self._post_ctrlc_at[session_name]
            if (curr_state == SessionState.WAITING_INPUT
                    and _ctrlc_elapsed < self._stall_ctrlc_resume_timeout):
                if self.config.auto_intervene:
                    logger.info(
                        f"⚡ {session_name}: C-c 후 WAITING 전환 감지 ({_ctrlc_elapsed:.0f}s) — 자동 재개 전송"
                    )
                    try:
                        subprocess.run(
                            ["tmux", "send-keys", "-t", session_name, "이어서 진행해줘", "Enter"],
                            timeout=5, check=False,
                        )
                        self.notifier.send_notification_sync(
                            f"✅ *{session_name}* stall 복구 완료\n"
                            f"C-c 후 WAITING 전환 확인 — 자동 재개 전송"
                        )
                    except Exception as e:
                        logger.warning(f"post-C-c resume failed for {session_name}: {e}")
                    finally:
                        self._post_ctrlc_at.pop(session_name, None)
                else:
                    logger.info(
                        f"⚡ {session_name}: C-c 후 WAITING 전환 감지 ({_ctrlc_elapsed:.0f}s) — 알림 전송 (auto-intervene off)"
                    )
                    try:
                        self.notifier.send_notification_sync(
                            f"⚠️ *{session_name}*: C-c 후 WAITING 입력 대기 중\n"
                            f"Auto-intervene off — 수동 확인 필요 (재개하려면 '이어서 진행해줘' 전송)"
                        )
                    except Exception as e:
                        logger.warning(f"alert (post-C-c) failed for {session_name}: {e}")
                    finally:
                        self._post_ctrlc_at.pop(session_name, None)
            elif (curr_state == SessionState.ERROR
                  or _ctrlc_elapsed >= self._stall_ctrlc_resume_timeout):
                self._post_ctrlc_at.pop(session_name, None)

        # --- error auto-resume ---
        # When session stays idle after error, auto-send "이어서 진행해줘". Max 3 attempts.
        _ERROR_RESUME_DELAY = 90
        _ERROR_RESUME_MAX = 3
        if session_name in self._error_detected_at and not is_overloaded:
            with self.thread_lock:
                _detected_at = self._error_detected_at.get(session_name, 0)
                _count = self._error_auto_resume_count.get(session_name, 0)
            elapsed = time.time() - _detected_at
            if (elapsed >= _ERROR_RESUME_DELAY
                    and curr_state != SessionState.WORKING
                    and _count < _ERROR_RESUME_MAX
                    and self.session_exists(session_name)):
                with self.thread_lock:
                    self._error_auto_resume_count[session_name] = _count + 1
                    self._error_detected_at[session_name] = time.time()
                if self.config.auto_intervene:
                    logger.info(
                        f"⚡ {session_name}: auto-resuming after error "
                        f"(elapsed {elapsed:.0f}s, attempt #{_count + 1}/{_ERROR_RESUME_MAX})"
                    )
                    try:
                        subprocess.run(
                            ["tmux", "send-keys", "-t", session_name, "이어서 진행해줘", "Enter"],
                            timeout=5, check=False,
                        )
                    except Exception as e:
                        logger.warning(f"tmux send-keys (error auto-resume) failed for {session_name}: {e}")
                else:
                    logger.info(
                        f"⚡ {session_name}: error detected (elapsed {elapsed:.0f}s, alert #{_count + 1}/{_ERROR_RESUME_MAX}) — auto-intervene off"
                    )
                    try:
                        self.notifier.send_notification_sync(
                            f"⚠️ *{session_name}*: error state for {elapsed:.0f}s "
                            f"(alert {_count + 1}/{_ERROR_RESUME_MAX})\n"
                            f"Auto-intervene off — manual check needed"
                        )
                    except Exception as e:
                        logger.warning(f"alert (error auto-resume) failed for {session_name}: {e}")
            elif _count >= _ERROR_RESUME_MAX:
                logger.warning(
                    f"🛑 {session_name}: error auto-resume exhausted "
                    f"({_ERROR_RESUME_MAX} attempts) — manual intervention needed"
                )
                with self.thread_lock:
                    self._error_detected_at.pop(session_name, None)
                    self._error_auto_resume_count.pop(session_name, None)

        # --- progress stall detection (multi-stage skill) ---
        if not is_overloaded and _not_active:
            self._check_progress_stall(session_name, curr_state)

        # --- working-stall detection ---
        if self._is_ticket_done_guard(session_name):
            return  # 티켓 완료 — stall nudge 억제
        if curr_state == SessionState.WORKING and session_name in self._working_since:
            stall_elapsed = time.time() - self._working_since[session_name]
            if stall_elapsed >= self._stall_threshold:
                nudge_count = self._stall_nudge_count.get(session_name, 0)
                escape_count = self._stall_escape_count.get(session_name, 0)
                ctrlc_count = self._stall_ctrlc_count.get(session_name, 0)
                # The fast (60s) interrupt cooldown only makes sense when we are
                # actually escalating interventions (auto_intervene). In notify-only
                # mode it would turn into perpetual 60s alert spam, so stay on the
                # slow 300s cooldown there.
                in_interrupt_phase = (self.config.auto_intervene
                                      and nudge_count >= self._stall_max_nudges)
                cooldown = (self._stall_interrupt_cooldown if in_interrupt_phase
                            else self._stall_notify_cooldown)
                last_stall = self._stall_notified_at.get(session_name, 0)
                # hook 이벤트 체크 (Phase A: TTL 내 이벤트 있으면 확실히 working)
                if self._is_hook_supported(session_name) and self._check_hook_event(session_name):
                    logger.debug(f"⏸️ {session_name}: stall skip — hook event within TTL")
                    self._gc_hook_events(session_name)
                    return
                # GC (hook 지원 여부와 무관하게 오래된 파일 정리)
                self._gc_hook_events(session_name)
                # 멀티시그널 체크: bash child 또는 network 연결 있으면 stall 아님
                bash_child, net_est = self._check_stall_signals(session_name)
                if bash_child or net_est > 0:
                    logger.debug(
                        f"⏸️ {session_name}: stall skip — "
                        f"bash_child={bash_child}, net_est={net_est}"
                    )
                    self._log_stall_baseline(session_name, bash_child, net_est, curr_state.value, False)
                    return
                # 서브에이전트가 돌고 있으면 stall 이 아니다 (OMC agents:N,
                # 또는 Claude Code 자신의 "waiting for N background agent")
                if self._has_active_subagents(session_name):
                    logger.debug(f"⏸️ {session_name}: stall skip — subagent active")
                    return
                self._log_stall_baseline(session_name, bash_child, net_est, curr_state.value, False)
                if time.time() - last_stall > cooldown:
                    mins = stall_elapsed / 60
                    logger.warning(f"⚠️ {session_name}: WORKING {stall_elapsed:.0f}s 지속 — stall 의심")
                    self._stall_notified_at[session_name] = time.time()
                    try:
                        if not self.config.auto_intervene:
                            # Notify-only mode: alert at most _stall_max_notify times
                            # per WORKING episode (counter resets when the session
                            # leaves WORKING). Re-alerting a permanently-stuck/abandoned
                            # session every cycle is useless noise — stay silent after.
                            if nudge_count < self._stall_max_notify:
                                self._stall_nudge_count[session_name] = nudge_count + 1
                                msg = (
                                    f"⚠️ *{session_name}* 작업이 {mins:.1f}분째 WORKING 상태\n"
                                    f"Auto-intervene off — 수동 확인 필요 "
                                    f"(alert {nudge_count + 1}/{self._stall_max_notify}, /log로 점검)"
                                )
                                self.notifier.send_notification_sync(msg)
                            # else: cap reached — silent until state changes.
                        elif nudge_count < self._stall_max_nudges:
                            subprocess.run(
                                ["tmux", "send-keys", "-t", session_name, "계속해줘", "Enter"],
                                timeout=5, check=False,
                            )
                            self._stall_nudge_count[session_name] = nudge_count + 1
                            msg = (
                                f"⚠️ *{session_name}* 작업이 {mins:.1f}분째 진행 중\n"
                                f"stall 감지 — 재개 신호 전송 "
                                f"({nudge_count + 1}/{self._stall_max_nudges}회)"
                            )
                            logger.info(f"stall action: {msg}")
                        elif escape_count < self._stall_max_escapes:
                            subprocess.run(
                                ["tmux", "send-keys", "-t", session_name, "Escape"],
                                timeout=5, check=False,
                            )
                            self._stall_escape_count[session_name] = escape_count + 1
                            msg = (
                                f"🚨 *{session_name}* 작업이 {mins:.1f}분째 진행 중\n"
                                f"nudge {self._stall_max_nudges}회 무효 — "
                                f"Escape 인터럽트 전송 ({escape_count + 1}/{self._stall_max_escapes}회)"
                            )
                            logger.info(f"stall action: {msg}")
                        elif ctrlc_count < self._stall_max_ctrlc:
                            subprocess.run(
                                ["tmux", "send-keys", "-t", session_name, "C-c"],
                                timeout=5, check=False,
                            )
                            self._stall_ctrlc_count[session_name] = ctrlc_count + 1
                            self._post_ctrlc_at[session_name] = time.time()
                            msg = (
                                f"🚨 *{session_name}* 작업이 {mins:.1f}분째 진행 중\n"
                                f"Escape 무효 — Ctrl+C 강제 인터럽트 전송 "
                                f"({ctrlc_count + 1}/{self._stall_max_ctrlc}회)\n"
                                f"hung 스킬/서브에이전트 강제 중단 시도 중"
                            )
                            logger.info(f"stall action: {msg}")
                        else:
                            msg = (
                                f"🚨 *{session_name}* 자동 복구 실패\n"
                                f"작업 {mins:.1f}분, nudge {self._stall_max_nudges}회 + "
                                f"Escape {self._stall_max_escapes}회 + "
                                f"C-c {self._stall_max_ctrlc}회 모두 무효\n"
                                f"수동 확인이 필요합니다 (세션 재시작 권장)"
                            )
                            logger.info(f"stall action: {msg}")
                        self._log_stall_baseline(session_name, bash_child, net_est, curr_state.value, True)
                    except Exception as e:
                        logger.warning(f"stall notify failed for {session_name}: {e}")

    def _get_claude_pid(self, session_name: str) -> Optional[int]:
        """tmux pane PID로부터 claude 프로세스 PID를 찾습니다."""
        try:
            result = subprocess.run(
                ["tmux", "display-message", "-t", session_name, "-p", "#{pane_pid}"],
                capture_output=True, text=True, timeout=3, check=False,
            )
            if result.returncode != 0 or not result.stdout.strip():
                return None
            shell_pid = int(result.stdout.strip())
            try:
                import psutil
                shell_proc = psutil.Process(shell_pid)
                for child in shell_proc.children(recursive=False):
                    try:
                        cmdline = " ".join(child.cmdline())
                        if "claude" in cmdline.lower():
                            return child.pid
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
            except ImportError:
                ps_result = subprocess.run(
                    ["ps", "--ppid", str(shell_pid), "-o", "pid,args", "--no-headers"],
                    capture_output=True, text=True, timeout=3, check=False,
                )
                for line in ps_result.stdout.splitlines():
                    parts = line.strip().split(None, 1)
                    if len(parts) == 2 and "claude" in parts[1].lower():
                        return int(parts[0])
        except Exception:
            pass
        return None

    def _has_active_subagents(self, session_name: str) -> bool:
        """서브에이전트가 돌고 있는지 — 두 가지 증거 중 하나라도 있으면 True.

        1. OMC status bar 의 agents:N (N≥1) — 예: [OMC#4.13.2] | ... | agents:1
        2. Claude Code 자신의 "✻ Waiting for N background agent to finish"

        (2) 가 필요한 이유: 현재 OMC HUD 는 agents:N 을 출력하지 않는다.
        실측한 HUD 는 `🔧154 🤖7` 과 `← 9 agents` 를 쓰는데, 앞은 누적 카운터고
        뒤는 정적 힌트다(놀고 있는 세션도 같은 문자열을 찍는다). 즉 (1) 만으로는
        지금의 세션에서 면제가 걸리지 않는다.

        서브에이전트는 파일 I/O 만 하므로 bash child / network 신호가 없어도
        stall 이 아니다. 여기서 면제하지 않으면, 한 시간짜리 에이전트 실행이
        20분 지점부터 stall 경보를 만든다 — 잘못된 "완료" 알림을 잘못된 "멈춤"
        알림으로 바꾼 셈이 된다.
        """
        import re
        try:
            result = subprocess.run(
                ["tmux", "capture-pane", "-t", session_name, "-p"],
                capture_output=True, text=True, timeout=3, check=False,
            )
            if result.returncode != 0:
                return False
            screen = result.stdout
            m = re.search(r'\bagents:(\d+)\b', screen)
            if m and int(m.group(1)) >= 1:
                return True
            # Claude Code 가 직접 말해주는 경우. 판정기와 같은 규칙을 쓴다:
            # 문구가 아니라 입력상자 위에 있다는 위치가 증거다.
            from ..utils.session_state import SessionStateAnalyzer
            if SessionStateAnalyzer._waiting_on_background_agent(screen.split('\n')):
                return True
        except Exception as exc:
            logger.debug(f"_has_active_subagents error for {session_name}: {exc}")
        return False

    def _check_stall_signals(self, session_name: str) -> tuple:
        """Process tree + network 신호로 stall 여부를 보조 판단합니다.

        Returns:
            (bash_child: bool, net_est: int)
            bash_child=True이면 bash/sh/zsh 자식 프로세스 실행 중 (definitely working)
            net_est>0이면 api.anthropic.com과 ESTABLISHED 연결 있음 (LLM inference 중)
            실패 시 (False, 0) 반환 (보수적 폴백 — false negative 허용)
        """
        bash_child = False
        net_est = 0
        try:
            claude_pid = self._get_claude_pid(session_name)
            if claude_pid is None:
                return False, 0

            # bash child 탐지
            try:
                import psutil
                claude_proc = psutil.Process(claude_pid)
                for child in claude_proc.children(recursive=False):
                    try:
                        comm = child.name()
                        cmdline = child.cmdline()
                        if (comm in ("bash", "sh", "zsh")
                                and "-c" not in cmdline):
                            bash_child = True
                            break
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
            except ImportError:
                ps_result = subprocess.run(
                    ["ps", "--ppid", str(claude_pid), "-o", "comm,args", "--no-headers"],
                    capture_output=True, text=True, timeout=3, check=False,
                )
                for line in ps_result.stdout.splitlines():
                    parts = line.strip().split(None, 1)
                    if parts and parts[0] in ("bash", "sh", "zsh"):
                        args = parts[1] if len(parts) > 1 else ""
                        if "-c" not in args.split():
                            bash_child = True
                            break

            # 네트워크 감지 (api.anthropic.com:443 ESTABLISHED)
            net_est = self._get_net_established(claude_pid)

        except Exception as exc:
            logger.debug(f"_check_stall_signals error for {session_name}: {exc}")
        return bash_child, net_est

    def _check_hook_event(self, session_name: str) -> bool:
        """TTL 내 hook 이벤트 파일이 존재하면 True 반환 (stall skip 신호).

        Returns:
            True if a recent (within TTL) hook event exists for this session.
        """
        try:
            pattern = f"/tmp/ctb-events-{session_name}-*.json"
            now = time.time()
            for fpath in glob.glob(pattern):
                try:
                    if now - os.path.getmtime(fpath) > self._HOOK_EVENT_TTL:
                        continue
                    with open(fpath, "r", encoding="utf-8") as f:
                        event = json.load(f)
                    ts_str = event.get("timestamp_iso", "")
                    if ts_str:
                        ts = datetime.fromisoformat(ts_str.rstrip("Z")).replace(tzinfo=timezone.utc)
                        if now - ts.timestamp() <= self._HOOK_EVENT_TTL:
                            return True
                except Exception:
                    continue
        except Exception:
            pass
        return False

    def _gc_hook_events(self, session_name: str) -> None:
        """90s 초과 hook 이벤트 파일을 삭제합니다 (GC)."""
        try:
            now = time.time()
            for fpath in glob.glob(f"/tmp/ctb-events-{session_name}-*.json"):
                try:
                    if now - os.path.getmtime(fpath) > self._HOOK_EVENT_GC_TTL:
                        os.unlink(fpath)
                except Exception:
                    pass
        except Exception:
            pass

    def _is_hook_supported(self, session_name: str) -> bool:
        """이 세션이 hook 이벤트를 지원하는지 확인합니다."""
        flag_path = os.path.join(".omc", "state", "sessions", session_name, "hook_supported")
        return os.path.exists(flag_path)

    def _get_net_established(self, claude_pid: int) -> int:
        """claude 프로세스의 api.anthropic.com:443 ESTABLISHED 연결 수를 반환합니다."""
        try:
            result = subprocess.run(
                ["ss", "-tnp", f"pid,{claude_pid}"],
                capture_output=True, text=True, timeout=3, check=False,
            )
            count = 0
            for line in result.stdout.splitlines():
                if "ESTAB" in line and ":443" in line:
                    count += 1
            if count > 0 or result.returncode == 0:
                return count
        except Exception:
            pass

        # /proc 폴백
        try:
            tcp_file = f"/proc/{claude_pid}/net/tcp6"
            if not os.path.exists(tcp_file):
                tcp_file = f"/proc/{claude_pid}/net/tcp"
            count = 0
            with open(tcp_file, "r") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 4 and parts[3] == "0A":
                        # ESTABLISHED(0x0A), 원격 포트 443 = 0x01BB
                        remote = parts[2]
                        remote_port = int(remote.split(":")[1], 16) if ":" in remote else 0
                        if remote_port == 443:
                            count += 1
            return count
        except Exception:
            pass
        return 0

    def _log_stall_baseline(
        self,
        session_name: str,
        bash_child_exists: bool,
        net_established: int,
        screen_state: str,
        stall_fired: bool,
    ) -> None:
        """Log stall check signals for baseline measurement."""
        try:
            log_dir = ".omc/logs"
            os.makedirs(log_dir, exist_ok=True)
            now = datetime.utcnow()
            log_path = os.path.join(log_dir, f"stall-baseline-{now.strftime('%Y-%m-%d')}.jsonl")
            entry = {
                "timestamp": now.isoformat() + "Z",
                "session_id": session_name,
                "bash_child_exists": bash_child_exists,
                "net_established": net_established,
                "screen_state": screen_state,
                "stall_fired": stall_fired,
            }
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception as exc:
            logger.debug(f"stall baseline log failed: {exc}")

    def monitor_session(self, session_name: str, status_file: str):
        """Monitor a single session using simplified detection logic"""
        try:
            # T028: Load persisted state on startup to skip duplicate notifications
            persisted_state = self.load_persisted_state(session_name)

            # Initialize session tracking
            with self.thread_lock:
                if persisted_state:
                    # Resume from persisted state
                    self.last_screen_hash[session_name] = persisted_state.screen_hash
                    # BUGFIX: Always start with notification_sent=False on restart
                    # The persisted hash allows skip logic, but we should detect NEW work
                    self.notification_sent[session_name] = False
                    self._pending_completion.pop(session_name, None)
                    self._work_seen.pop(session_name, None)
                    try:
                        self.last_state[session_name] = SessionState(persisted_state.last_state)
                    except ValueError:
                        self.last_state[session_name] = SessionState.UNKNOWN
                    logger.info(f"📂 Loaded persisted state for {session_name}: screen_hash={persisted_state.screen_hash[:8]}, notification_sent reset to False")
                else:
                    # Fresh start
                    self.last_screen_hash[session_name] = ""
                    self.notification_sent[session_name] = False
                    self.last_state[session_name] = SessionState.UNKNOWN
                    self._pending_completion.pop(session_name, None)
                    self._work_seen.pop(session_name, None)

                self.last_notification_time[session_name] = 0
                # Preserve existing wait time records across restarts.
                # Only reset if the session has no completion record — this prevents
                # bot restarts from wiping all wait time data.
                has_record = session_name in getattr(self.tracker, 'completion_times', {})
                if not has_record:
                    self.tracker.reset_session(session_name)
                else:
                    logger.info(f"📊 Preserved completion record for {session_name}")
                # Initialize activity tracking
                self.last_activity_time[session_name] = time.time()

            logger.info(f"📊 Started simplified monitoring for {session_name}")
            
            while self.running:
                try:
                    # T027: Check if session still exists with reconnection retry logic
                    if not self.session_exists(session_name):
                        # Session disconnected - start or continue reconnection
                        if session_name not in self.reconnection_states:
                            # First detection of disconnection
                            reconnect_state = SessionReconnectionState(
                                session_name=session_name,
                                max_duration_seconds=self.config.session_reconnect_max_duration,
                                initial_backoff=self.config.session_reconnect_initial_backoff,
                                max_backoff=self.config.session_reconnect_max_backoff
                            )
                            self.reconnection_states[session_name] = reconnect_state
                            logger.warning(f"⚠️ Session {session_name} disconnected, starting reconnection attempts")

                        reconnect_state = self.reconnection_states[session_name]

                        # Check if we've exceeded max duration timeout
                        if reconnect_state.is_timed_out():
                            logger.error(f"❌ Session {session_name} reconnection FAILED after {reconnect_state.get_elapsed_time():.1f}s")
                            reconnect_state.mark_failed()
                            break

                        # Check if it's time for next retry
                        if time.time() >= reconnect_state.next_retry_time:
                            backoff = reconnect_state.get_next_backoff()
                            logger.info(f"🔄 Retry #{reconnect_state.retry_count} for {session_name}, next attempt in {backoff}s")

                        # Wait for backoff period before next check
                        time.sleep(min(self.config.check_interval, 1))
                        continue

                    # Session exists - check if we were in reconnection mode
                    if session_name in self.reconnection_states:
                        reconnect_state = self.reconnection_states[session_name]
                        reconnect_state.mark_success()
                        logger.info(f"✅ Session {session_name} reconnected successfully!")
                        del self.reconnection_states[session_name]
                        # Reset state after reconnection
                        self.notification_sent[session_name] = False
                        self.last_state[session_name] = SessionState.UNKNOWN
                        self._pending_completion.pop(session_name, None)
                        self._work_seen.pop(session_name, None)
                    
                    # --- 529 Overloaded auto-retry ---
                    current_screen = self.state_analyzer.get_screen_content(session_name)
                    is_overloaded = self.state_analyzer._detect_overloaded(current_screen or "")

                    if is_overloaded:
                        if session_name not in self.overload_retry_states:
                            # First detection: save last prompt and schedule first retry
                            saved = self.state_analyzer.extract_last_prompt(current_screen) or _FALLBACK_PROMPT
                            retry_state = OverloadRetryState(
                                session_name=session_name,
                                saved_prompt=saved,
                            )
                            retry_state.schedule_next()
                            self.overload_retry_states[session_name] = retry_state
                            logger.warning(
                                f"⚠️ {session_name}: API 529 overloaded detected. "
                                f"Retry in {retry_state.current_backoff}s (prompt: {saved[:60]!r})"
                            )
                        else:
                            retry_state = self.overload_retry_states[session_name]
                            if retry_state.is_ready():
                                retry_state.mark_retrying()
                                logger.info(
                                    f"🔁 {session_name}: Retry #{retry_state.retry_count} — "
                                    f"sending {retry_state.saved_prompt!r}"
                                )
                                try:
                                    subprocess.run(
                                        ["tmux", "send-keys", "-t", session_name,
                                         retry_state.saved_prompt, "Enter"],
                                        timeout=5, check=False
                                    )
                                except Exception as e:
                                    logger.warning(f"tmux send-keys failed for {session_name}: {e}")
                                retry_state.schedule_next()
                    elif session_name in self.overload_retry_states:
                        # Session recovered — clear retry state and resume work
                        recovered_state = self.overload_retry_states[session_name]
                        recovered_state.mark_recovered()
                        del self.overload_retry_states[session_name]
                        # Notify and re-send saved prompt: retries during rate limit
                        # were blocked, so explicitly resume now that limit is lifted.
                        elapsed_min = recovered_state.elapsed / 60
                        resume_prompt = recovered_state.saved_prompt
                        logger.info(
                            f"✅ {session_name}: rate limit lifted after "
                            f"{elapsed_min:.1f}min — resuming with saved prompt"
                        )
                        try:
                            subprocess.run(
                                ["tmux", "send-keys", "-t", session_name,
                                 resume_prompt, "Enter"],
                                timeout=5, check=False,
                            )
                        except Exception as e:
                            logger.warning(
                                f"tmux send-keys (rate limit recovery) failed "
                                f"for {session_name}: {e}"
                            )
                        self.notifier.send_notification_sync(
                            f"✅ *{session_name}* Rate limit 해제\n"
                            f"{elapsed_min:.1f}분 경과 후 복구 — 작업 재개 신호 전송"
                        )
                    # --- end overload retry ---

                    # Check for screen changes
                    screen_changed = self.has_screen_changed(session_name)
                    if screen_changed:
                        logger.debug(f"📺 Screen changed in {session_name}")

                    # Snapshot state BEFORE notification check
                    prev_state_snapshot = self.last_state.get(session_name)

                    # Check completion notification — updates last_state
                    try:
                        should_notify, task_completion = self.should_send_completion_notification(session_name)
                    finally:
                        curr_state_now = self.last_state.get(session_name, SessionState.UNKNOWN)

                    if should_notify:
                        logger.info(f"🎯 Sending completion notification for {session_name}")
                        self.send_completion_notification(session_name, task_completion)
                        self.last_activity_time[session_name] = time.time()

                        # T028: Persist state after notification
                        current_hash = self.last_screen_hash.get(session_name, "")
                        self.save_persisted_state(
                            session_name,
                            current_hash,
                            curr_state_now,
                            notification_sent=True
                        )

                    # State change logging
                    if prev_state_snapshot is not None and prev_state_snapshot != curr_state_now:
                        logger.info(f"🔄 {session_name}: {prev_state_snapshot} → {curr_state_now}")
                        self.debugger.log_state_change(
                            session_name, prev_state_snapshot, curr_state_now,
                            "Monitor loop state change"
                        )
                        if hasattr(self.tracker, 'mark_state_transition'):
                            state_name = 'working' if curr_state_now in (SessionState.WORKING, SessionState.SCHEDULED) else 'waiting'
                            self.tracker.mark_state_transition(session_name, state_name)

                    # error auto-resume: set timer on WORKING→ERROR transition
                    if (prev_state_snapshot != SessionState.ERROR
                            and curr_state_now == SessionState.ERROR
                            and session_name not in self._error_detected_at):
                        with self.thread_lock:
                            self._error_detected_at[session_name] = time.time()
                            self._error_auto_resume_count.setdefault(session_name, 0)
                        logger.info(
                            f"⚠️ {session_name}: Error Detected — "
                            f"will auto-resume in 90s if still idle"
                        )

                    # Clear error auto-resume state when no longer in ERROR
                    if (session_name in self._error_detected_at
                            and curr_state_now != SessionState.ERROR):
                        self._error_detected_at.pop(session_name, None)
                        self._error_auto_resume_count.pop(session_name, None)

                    # Resume actions (stuck/stall/post-C-c/error/working-stall)
                    # Now uses fresh curr_state_now — no 1-cycle stale lag
                    self._check_resume_actions(session_name, curr_state_now, prev_state_snapshot)

                    # e006: Update shared session state for web dashboard
                    self.shared_state.update_session(session_name, {
                        "state": curr_state_now.value,
                        "last_activity": self.last_activity_time.get(session_name, 0),
                        "screen_hash": self.last_screen_hash.get(session_name, ""),
                        "notification_sent": self.notification_sent.get(session_name, False),
                    })
                    self.shared_state.flush_if_due(interval=3.0)

                    # Wait before next check
                    time.sleep(self.config.check_interval)
                    
                except Exception as e:
                    logger.error(f"Error monitoring session {session_name}: {e}")
                    time.sleep(self.config.check_interval)
        
        finally:
            # Clean up when thread exits
            logger.info(f"🧹 Monitor thread for {session_name} is exiting")
            with self.thread_lock:
                # Clean up all session data
                for data_dict in [self.last_screen_hash, self.notification_sent,
                                self.last_state, self.last_notification_time,
                                self.last_activity_time]:
                    if session_name in data_dict:
                        del data_dict[session_name]
                if session_name in self.active_threads:
                    del self.active_threads[session_name]

                # T027: Clean up reconnection state
                if session_name in self.reconnection_states:
                    del self.reconnection_states[session_name]

                # e023: Clean up ticket-done dedup flag
                self._ticket_done_notified.pop(session_name, None)

                # T028: Clean up persisted state file
                try:
                    state_file = self.get_state_file_path(session_name)
                    if os.path.exists(state_file):
                        os.remove(state_file)
                        logger.debug(f"Removed persisted state file for {session_name}")
                except Exception as e:
                    logger.warning(f"Failed to remove persisted state file for {session_name}: {e}")

                # Clear state analyzer cache for this session
                self.state_analyzer.clear_cache(session_name)
                # Remove from wait time tracker
                self.tracker.remove_session(session_name)
                # e006: Remove from shared state and flush
                self.shared_state.remove_session(session_name)
                self.shared_state.flush()
    
    # --- Codex -----------------------------------------------------------------
    #
    # get_all_claude_sessions only lists ^claude sessions, and the Claude screen
    # analyzer must never run on a Codex pane, so Codex gets its own path: the
    # dashboard already reads each Codex session's state (hooks, pane title,
    # screen) and publishes it at /api/sessions. Polled from the existing
    # discovery loop rather than a new thread: that loop already wakes every
    # 5s, the fetch is a 2s-timeout loopback GET, and a thread would only add
    # shared-state locking for no gain.

    def _codex_alerts_path(self) -> str:
        return os.path.join(self.state_dir, "codex-alerts.json")

    def _load_codex_alerts(self) -> None:
        """Restore what was already announced, so a restart does not repeat it."""
        try:
            with open(self._codex_alerts_path()) as f:
                loaded = json.load(f)
            self._codex_alerts = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            self._codex_alerts = {}

    def _save_codex_alerts(self) -> None:
        path = self._codex_alerts_path()
        try:
            with open(path + ".tmp", "w") as f:
                json.dump(self._codex_alerts, f)
            os.replace(path + ".tmp", path)
        except OSError as e:
            logger.warning(f"Could not persist Codex alert state: {e}")

    def _fetch_dashboard_sessions(self) -> list:
        """The dashboard's session list. Raises on any failure; the caller rate-limits the log."""
        base = os.environ.get("CTB_DASHBOARD_API", "http://127.0.0.1:8420").rstrip("/")
        with urllib.request.urlopen(f"{base}/api/sessions", timeout=2) as resp:
            return json.load(resp)["sessions"]

    def _send_codex_message(self, name: str, headline: str, entry: dict) -> bool:
        """One Telegram message. The "세션" line is what reply-based targeting parses."""
        tail = " ".join((entry.get("recap") or entry.get("last_reply") or "").split())
        # Backticks and brackets would break Markdown and could be mistaken for a session tag.
        tail = tail.translate(str.maketrans("`[]", "'()"))[:200]
        # Legacy Markdown: a stray `_` or `*` in the recap opens an entity that
        # never closes and the whole message is rejected. Escape, don't strip.
        tail = re.sub(r"([_*])", r"\\\1", tail)
        body = f"{headline}\n\n🎯 **세션**: `{name}`"
        if tail:
            body += f"\n● {tail}"
        # Not send_notification_sync: it appends a footer naming config.session_name
        # (a Claude session), which would mislabel this message.
        self.notifier.last_send_queued = False
        sent = self.notifier._send_telegram_notification(body + deeplink_line(name))
        # A 429 queues the message and returns False; re-sending it from here
        # would deliver it twice.
        return sent or self.notifier.last_send_queued

    def poll_codex_sessions(self) -> None:
        """Announce Codex completions and approval requests found in the dashboard snapshot.

        A completion counts only from a hook or a title-observed stretch
        (completion_source): a screen-only one can fire mid-turn while the final
        answer streams. Never raises -- it runs inside the discovery loop.
        """
        try:
            sessions = self._fetch_dashboard_sessions()
        except Exception as e:  # noqa: BLE001 -- dashboard down must not stop Claude monitoring
            now = time.time()
            if now - self._codex_warned_at > 300:
                self._codex_warned_at = now
                logger.warning(f"Dashboard unreachable, Codex alerts paused: {e}")
            return
        changed = False
        try:
            for entry in sessions:
                if not isinstance(entry, dict) or entry.get("agent") != "codex":
                    continue
                name = entry.get("name")
                if not isinstance(name, str):
                    continue
                rec = self._codex_alerts.setdefault(name, {})
                waiting = entry.get("state") == "waiting"
                if waiting and not rec.get("waiting"):
                    if self._send_codex_message(name, f"🔔 `{name}` 승인/입력 대기 중 (Codex)", entry):
                        rec["waiting"] = True
                        changed = True
                elif not waiting and rec.get("waiting"):
                    rec["waiting"] = False
                    changed = True
                completed_at = entry.get("completed_at")
                if (completed_at and completed_at != rec.get("completed_at")
                        and entry.get("completion_source") in ("hook", "title")):
                    if is_pane_being_viewed(name):
                        logger.info(f"🔕 Skipped Codex completion for {name} (pane is being viewed)")
                        sent = True
                    else:
                        sent = self._send_codex_message(
                            name, f"✅ `{name}` 작업 완료 (Codex)", entry)
                    if sent:
                        rec["completed_at"] = completed_at
                        changed = True
        except Exception as e:  # noqa: BLE001
            logger.error(f"Codex poll failed: {e}")
        if changed:
            self._save_codex_alerts()

    def start_session_thread(self, session_name: str) -> bool:
        """Start monitoring thread for a session (thread-safe)"""
        with self.thread_lock:
            # Check if thread already exists and is alive
            if session_name in self.active_threads:
                existing_thread = self.active_threads[session_name]
                if existing_thread.is_alive():
                    logger.debug(f"🔄 Thread for {session_name} already running, skipping")
                    return False
                else:
                    # Clean up dead thread
                    del self.active_threads[session_name]
            
            # Start new thread
            status_file = self.get_status_file_for_session(session_name)
            logger.info(f"📊 Starting thread for session: {session_name} -> {status_file}")
            
            thread = threading.Thread(
                target=self.monitor_session,
                args=(session_name, status_file),
                name=f"monitor-{session_name}",
                daemon=True
            )
            thread.start()
            self.active_threads[session_name] = thread
            return True
    
    def cleanup_dead_threads(self):
        """Clean up finished threads and their associated data"""
        with self.thread_lock:
            dead_sessions = []
            for session_name, thread in self.active_threads.items():
                if not thread.is_alive():
                    dead_sessions.append(session_name)
            
            for session_name in dead_sessions:
                logger.debug(f"🧹 Cleaning up dead thread for {session_name}")
                del self.active_threads[session_name]
                # Clean up all associated data
                for data_dict in [self.last_screen_hash, self.notification_sent, 
                                self.last_state, self.last_notification_time]:
                    if session_name in data_dict:
                        del data_dict[session_name]
    
    def start_monitoring(self):
        """Start monitoring all Claude sessions"""
        logger.info("🚀 Starting multi-session monitoring...")
        self.running = True

        # Discover initial sessions
        active_sessions = self.discover_sessions()

        # Initialize tracker states for all sessions (T056 fix: wait time tracking on restart)
        for session_name in active_sessions:
            try:
                current_state = self.get_session_state(session_name)
                state_name = 'working' if current_state == SessionState.WORKING else 'waiting'
                if hasattr(self.tracker, 'mark_state_transition'):
                    self.tracker.mark_state_transition(session_name, state_name)
                    logger.debug(f"Initialized tracker state for {session_name}: {state_name}")
            except Exception as e:
                logger.warning(f"Failed to initialize tracker for {session_name}: {e}")

        # Start monitoring threads for initial sessions
        started_count = 0
        for session_name in active_sessions:
            if self.start_session_thread(session_name):
                started_count += 1
        
        if started_count == 0:
            logger.warning("❌ No Claude sessions found to monitor")
        else:
            logger.info(f"✅ Started monitoring {started_count} sessions: {list(active_sessions)}")
        
        # Session discovery loop
        while self.running:
            try:
                time.sleep(5)  # 5 second sleep for monitoring cycle
                claude_completions.touch_alive()
                
                # Regular monitoring tasks
                current_time = time.time()
                
                # Clean up dead threads first
                if current_time % 30 < 5:  # Every 30 seconds
                    self.cleanup_dead_threads()
                
                # Periodic cache cleanup (every 5 minutes)
                if current_time % 300 < 5:  # Every 5 minutes
                    self.state_analyzer.cleanup_expired_cache()
                    message_queue.cleanup_old_messages()  # Clean old keyboard messages too
                    self.tracker.cleanup_old_sessions()  # Clean up old session wait times
                
                self.poll_codex_sessions()

                # Discover current sessions
                current_sessions = self.discover_sessions()
                monitored_sessions = set(self.active_threads.keys())
                new_sessions = current_sessions - monitored_sessions
                
                # Start monitoring new sessions
                for session_name in new_sessions:
                    if self.session_exists(session_name):
                        if self.start_session_thread(session_name):
                            logger.info(f"🆕 New session detected and monitoring started: {session_name}")
                
            except KeyboardInterrupt:
                logger.info("🛑 Multi-session monitoring stopped by user")
                break
            except Exception as e:
                logger.error(f"Error in session discovery: {e}")
                time.sleep(30)
        
        self.running = False
        logger.info("🏁 Multi-session monitoring stopped")
    
    def stop_monitoring(self):
        """Stop monitoring and clean up all threads and data"""
        logger.info("🛑 Stopping multi-session monitoring...")
        self.running = False
        
        # Wait for all threads to finish (with timeout)
        with self.thread_lock:
            active_sessions = list(self.active_threads.keys())
        
        for session_name in active_sessions:
            thread = self.active_threads.get(session_name)
            if thread and thread.is_alive():
                logger.debug(f"⏳ Waiting for {session_name} monitor thread to stop...")
                thread.join(timeout=5)  # Wait max 5 seconds per thread
        
        # Force cleanup any remaining threads and all data
        with self.thread_lock:
            self.active_threads.clear()
            self.last_screen_hash.clear()
            self.notification_sent.clear()
            self.last_state.clear()
            self.last_notification_time.clear()
        
        logger.info("✅ All monitoring threads stopped and cleaned up")


def main():
    """Main entry point for Telegram bot with optional monitoring"""
    import threading
    from ..telegram.bot import TelegramBridge

    try:
        config = ClaudeOpsConfig()

        if config.hook_only_mode:
            logger.info("🪝 Hook-only mode enabled - notifications via Claude Code hooks")
            # Start Telegram bot only (no monitoring thread)
            bot = TelegramBridge(config)
            logger.info("🤖 Starting Telegram bot (hook-only mode)...")
            bot.run()
        else:
            # Legacy: Start monitoring in separate thread
            monitor = MultiSessionMonitor(config)
            monitor_thread = threading.Thread(target=monitor.start_monitoring, daemon=True)
            monitor_thread.start()
            logger.info("📊 Started monitoring thread (polling mode)")

            # Start Telegram bot (main thread)
            bot = TelegramBridge(config)
            logger.info("🤖 Starting Telegram bot...")
            bot.run()

    except KeyboardInterrupt:
        logger.info("Bot stopped by user")
        if 'monitor' in locals():
            monitor.stop_monitoring()
    except Exception as e:
        logger.error(f"Bot error: {e}")
        if 'monitor' in locals():
            monitor.stop_monitoring()


if __name__ == "__main__":
    main()