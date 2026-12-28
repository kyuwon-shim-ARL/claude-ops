"""
Session State Detection for CTB Dashboard.

Detects Claude Code session states (WORKING, IDLE, WAITING_INPUT, etc.)
by analyzing tmux screen content with pattern matching.

Extracted from claude_ctb.utils.session_state (core detection subset).
"""

import json
import os
import subprocess
import sys
import time
import logging
import re
from enum import Enum
from pathlib import Path
from typing import Optional, Dict
from datetime import datetime

from . import claude_menu
from .sessions import agent_of

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# SessionState: import canonical from claude_ctb when available, otherwise
# fall back to a local definition. P1 S0 enum consolidation (was TODOS.md
# 2026-04-16 silent divergence item). The canonical module lives at
# {repo_root}/claude_ctb/utils/session_state.py.
# ---------------------------------------------------------------------------
try:
    from claude_ctb.utils.session_state import SessionState as SessionState  # type: ignore
except ImportError:
    # Attempt repo-root sys.path discovery (dev-layout where claude_ctb/
    # sits at a parent of this package). Walk up until we find the module.
    _this = Path(__file__).resolve()
    _found = False
    for _ancestor in _this.parents:
        _candidate = _ancestor / "claude_ctb" / "utils" / "session_state.py"
        if _candidate.is_file():
            if str(_ancestor) not in sys.path:
                sys.path.insert(0, str(_ancestor))
            try:
                from claude_ctb.utils.session_state import SessionState as SessionState  # type: ignore # noqa: F401
                _found = True
            except ImportError:
                pass
            break
    if not _found:
        # Fallback: local definition. Kept in sync with canonical via
        # tests/test_session_state_parity.py.
        class SessionState(Enum):  # type: ignore[no-redef]
            """Local fallback — used only when claude_ctb is not importable."""
            CONTEXT_LIMIT = "context_limit"
            ERROR = "error"
            OVERLOADED = "overloaded"
            WAITING_INPUT = "waiting"
            WORKING = "working"
            STUCK_AFTER_AGENT = "stuck_after_agent"
            IDLE = "idle"
            SCHEDULED = "scheduled"
            UNKNOWN = "unknown"


class StateTransition:
    """Represents a state change event"""
    def __init__(self, session: str, from_state: Optional[SessionState],
                 to_state: SessionState, timestamp: datetime = None):
        self.session = session
        self.from_state = from_state
        self.to_state = to_state
        self.timestamp = timestamp or datetime.now()

    def __repr__(self):
        return f"StateTransition({self.session}: {self.from_state} -> {self.to_state})"


class SessionStateAnalyzer:
    """
    Unified session state analyzer - single source of truth for all state detection.

    This class replaces the fragmented logic that was scattered across:
    - working_detector.py
    - multi_monitor.py.is_waiting_for_input()
    - notifier.py._is_work_running_from_content()
    """

    # State priority for conflict resolution (lower number = higher priority)
    STATE_PRIORITY = {
        SessionState.CONTEXT_LIMIT: 0,
        SessionState.ERROR: 1,
        SessionState.WAITING_INPUT: 2,
        SessionState.WORKING: 3,
        SessionState.STUCK_AFTER_AGENT: 35,  # Between WORKING(30) and IDLE(40) on ×10 scale
        SessionState.IDLE: 40,
        SessionState.UNKNOWN: 50,
    }

    # Claude Code spinner/bullet glyphs used for tool execution and thinking.
    _TOOL_GLYPHS = '\u00b7\u2722\u2733\u2736\u273b\u273d\u25cf\u23fa'

    # "✻ Sautéed for 40s · done 3:58 PM · 4 shells still running"
    # Claude Code (2026-04+) stamps the completion line with `· done <time>`.
    # The date part varies with age ("3:58 PM", "Tuesday 5:38 PM",
    # "Friday, Jun 26, 9:44 AM"), so the match is anchored on the H:MM clock
    # that every variant ends in -- "· done reviewing the diff" in prose does
    # not qualify. AM/PM optional for a 24h locale.
    # A completion line names how long it took. Without the unit the same
    # shape fits "Waiting for 1 background agent to finish", which means the
    # opposite -- see the canonical detector for the whole story.
    _DURATION_RE = r'\d+(?:\.\d+)?\s*(?:ms|s|m|h)\b'

    # Claude Code's own line for a turn that has handed off to an agent. The
    # main loop is not generating, so nothing says 'esc to interrupt'.
    # Whitespace is loose: tmux breaks a long line at the pane edge, not at a
    # space, and capture-pane strips the trailing blank.
    _WAITING_ON_AGENT_RE = re.compile(
        r'^\s*[' + _TOOL_GLYPHS + r'*]?\s*'
        r'waiting\s*for\s*[1-9]\d*\s*background\s*agents?\s*to\s*finish\s*$',
        re.IGNORECASE,
    )
    _INPUT_BOX_RE = re.compile(r'^\s*(?:\u276f|\u2502\s*>)')
    _RULE_RE = re.compile(r'^\s*[\u2500\u2501\u2550]{5,}\s*$')
    _WRAP_ROWS = 3

    # Claude Code 2.1.258+ agent roster row (below the input box, not above
    # it): "\u25ef <name>  <description>   <elapsed> \u00b7 \u2193 <tokens>" for a running
    # agent, versus "\u25ef <name>  <description>   idle" for a finished one.
    # The elapsed+token tail is the signal -- a plain "idle" tail must not
    # match. Anchored to the END of the (joined) row: the metrics must be
    # the row's terminal status, not a substring followed by more text (a
    # wrapped description continuing past the metrics is not a live row).
    # Elapsed is any run of h/m/s components -- "42s", "1h 2m", "1h2m42s".
    _AGENT_ROSTER_RUNNING_RE = re.compile(
        r'^\s*\u25ef\s+\S+.*?'
        r'\d+[hms](?:\s*\d+[hms])*\s*\u00b7\s*\u2193\s*\d+(?:\.\d+)?[kKmM]?'
        r'\s*(?:tokens?)?\s*$'
    )

    @classmethod
    def _logical_lines(cls, lines, index):
        """The row at `index`, and it rejoined with the rows above it."""
        out = [lines[index]]
        joined = lines[index]
        for back in range(1, cls._WRAP_ROWS):
            j = index - back
            if j < 0:
                break
            joined = lines[j].rstrip('\n') + joined.lstrip()
            out.append(joined)
        return out

    @classmethod
    def _input_box_top(cls, lines):
        """Index of the rule that opens the input box, or None.

        What is inside the box is the user's draft -- typed or pasted, and it
        can contain anything, including a ❯ of its own and a transcript that
        mentions waiting for an agent. The rule above the box is the line
        between what the session did and what the user is typing.
        """
        box = None
        for i in range(len(lines) - 1, -1, -1):
            if cls._INPUT_BOX_RE.match(lines[i]):
                box = i
                break
        if box is None:
            return None
        for j in range(box - 1, max(-1, box - 6), -1):
            if cls._RULE_RE.match(lines[j]):
                return j
            if lines[j].strip():
                return None
        return None

    @classmethod
    def _input_box_row(cls, lines):
        """Index of the ❯ prompt row itself, or None."""
        for i in range(len(lines) - 1, -1, -1):
            if cls._INPUT_BOX_RE.match(lines[i]):
                return i
        return None

    @classmethod
    def _input_box_bottom(cls, lines):
        """Index of the rule that CLOSES the input box, or None.

        The box is: rule, one or more ❯ rows (a multi-line draft can put
        arbitrary text -- including a pasted roster row -- between them), then
        the closing rule. Only rows after that closing rule are the live
        screen; what is above it, draft included, is not evidence of what the
        session is doing right now.
        """
        box = cls._input_box_row(lines)
        if box is None:
            return None
        for i in range(box + 1, len(lines)):
            if cls._RULE_RE.match(lines[i]):
                return i
        return None

    @classmethod
    def _agent_roster_running(cls, lines) -> bool:
        """True when the agent roster (below the input box) shows a live run.

        Claude Code 2.1.258+ prints the roster below the ❯ prompt instead of
        the 'waiting for N background agents' line above it. Only rows after
        the box's closing rule count -- a pasted transcript above or inside
        the draft must not match. Each row is joined cumulatively with up to
        two following rows to tolerate the narrow-pane wrap that splits
        '... ↓ 175.1k' (or even '... ·' / '↓ 175.1k') across rows.
        """
        bottom = cls._input_box_bottom(lines)
        if bottom is None:
            return False
        for i in range(bottom + 1, len(lines)):
            joined = lines[i]
            if cls._AGENT_ROSTER_RUNNING_RE.match(joined):
                return True
            for nxt in range(i + 1, min(i + cls._WRAP_ROWS, len(lines))):
                joined = joined.rstrip('\n') + lines[nxt].lstrip()
                if cls._AGENT_ROSTER_RUNNING_RE.match(joined):
                    return True
        return False

    @classmethod
    def _waiting_on_background_agent(cls, lines) -> bool:
        """True when the live bottom of the screen is that waiting line.

        Position is the evidence, not the words: they are written into the
        transcript every time it happens, and they arrive as prose when
        somebody pastes a transcript.
        """
        top = cls._input_box_top(lines)
        if top is None:
            return False
        for j in range(top - 1, -1, -1):
            if not lines[j].strip() or cls._RULE_RE.match(lines[j]):
                continue
            return any(cls._WAITING_ON_AGENT_RE.match(cand)
                       for cand in cls._logical_lines(lines, j))
        return False

    # Claude Code's startup logo line. Relaunching Claude in the same pane
    # (!cf) leaves the dead instance's last frame -- e.g. `· Processing…`
    # over an empty prompt -- in scrollback above this line.
    _LAUNCH_BANNER_RE = re.compile(r'^\s*\u2590\u259b.*Claude Code v\d')

    _DONE_MARKER_RE = re.compile(r'\u00b7\s*done\s+[^\u00b7\n]*?\d{1,2}:\d{2}(?:\s*[AP]M)?')

    # Fragments Claude Code appends after `done` for things left alive in the
    # background. Scoped to those nouns: tool output saying "server still
    # running" is not a background tail and must not touch the gate.
    _BG_TAIL_RE = re.compile(
        r'(?:background tasks?|local agents?|shells?)\s+still\s+running|to manage\)'
    )

    @classmethod
    def _bg_tail_is_done(cls, lines) -> bool:
        """True when every background-tail fragment hangs off a `done` line.

        `done` is the authoritative end-of-turn marker; "N shells / background
        tasks / local agents still running" after it lists what is left alive
        in the background, not work on the turn. A background shell can live
        for days, and reading it as WORKING would silence the completion
        notification for that long. Without `done` (older Claude Code) the
        legacy reading -- background tail = still working -- is kept.

        A narrow pane wraps the completion line over several rows, so the
        marker is looked for on the fragment's logical line: the row itself
        plus the rows above it up to and including the nearest one that opens
        with a spinner glyph (a wrap continuation never does). A row that
        opens with a glyph is a line of its own and borrows nothing from above.
        """
        found = False
        glyph_start = re.compile(rf'^\s*[{cls._TOOL_GLYPHS}] ')
        for i, line in enumerate(lines):
            if not cls._BG_TAIL_RE.search(line):
                continue
            found = True
            j = i
            while j > 0 and i - j < 4 and not glyph_start.search(lines[j]):
                j -= 1
            if not any(cls._DONE_MARKER_RE.search(l) for l in lines[j:i + 1]):
                return False
        return found

    # Working-state guard patterns: if any of these appear in recent screen content,
    # Claude is working and NOT waiting for user input.
    _WORKING_GUARD_PATTERNS = [
        "esc to interrupt",
        "ctrl+c to interrupt",
        "ctrl+b to run in background",
        "Thinking\u2026",
        "Running\u2026",
        "Implementing",
        "Building",
        "Testing",
        "Installing",
        "Processing",
        "Analyzing",
        "Compacting",
        "Running PreCompact hooks",
    ]

    def __init__(self):
        # Legacy alias
        self.working_patterns = self._WORKING_GUARD_PATTERNS

        # Patterns indicating user input is required
        self.input_waiting_patterns = [
            "Do you want to proceed?",
            "Choose an option:",
            "Select:",
            "Enter your choice:",
            "What would you like to do?",
            "How would you like to proceed?",
            "Please choose:",
            "Continue?",
            "\u276f 1.",
            "\u276f 2.",
            "Question ",
            "\u2502 Option \u2502",
            "\u2502 A ",
            "\u2502 B ",
            "\u2502 C ",
            "\u2502 D ",
            "\u2502 Short ",
            "\u2502 Other ",
            "\u250c\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u252c",
            "(<=",
        ]

        # Completion message patterns
        self.completion_patterns = [
            "Build succeeded",
            "Tests passed",
            "All tests passed",
            "0 errors",
            "0 failures",
            "Done!",
            "\u2705 All",
            r"took \d+\.\d+s",
            r"in \d+\.\d+ seconds",
            r"[\u00b7\u2722\u2733\u2736\u273b\u273d\u25cf\u23fa] \w+ for \d+[ms]",
        ]

        # Command prompt patterns (regex)
        self.prompt_patterns = [
            r"\$$",
            r"\$ $",
            r">$",
            r"> $",
            r"\u276f$",
            r"\u276f $",
            r">>>$",
            r">>> $",
            r"In \[\d+\]:$",
            r"In \[\d+\]: $",
            r"\w+@[\w\-\.]+.*\$$",
            r"\w+@[\w\-\.]+.*\$ $",
        ]

        # Cache for screen content to avoid repeated tmux calls
        self._screen_cache: Dict[str, tuple[str, datetime]] = {}
        self._cache_ttl_seconds = 1

        # Cache for computed states
        self._state_cache: Dict[str, tuple[SessionState, datetime]] = {}
        self._state_cache_ttl_seconds = 0.5

        # When invalidate(name) last ran. A capture that was already in
        # flight when invalidate() landed can still finish afterward and
        # write its now-stale result back into the cache, silently undoing
        # the invalidation -- get_screen_content/get_state compare the time
        # they started against this before writing, and skip the write if
        # invalidate() happened after they started.
        self._invalidated_at: Dict[str, datetime] = {}

        # Track screen stability for quiet completion detection
        self._last_screen_hash: Dict[str, str] = {}
        self._screen_stable_count: Dict[str, int] = {}

        # WORKING state hold timer
        self._last_working_time: Dict[str, float] = {}
        self._working_hold_seconds = 10

        # Regex for OMC context percentage: ctx:67% or ctx:[████░░░░░░]67%
        self._context_pct_re = re.compile(
            r'ctx:\[?[█░#\-]*\]?(\d+)%'
        )
        # Fallback: Claude Code native context display
        self._context_native_re = re.compile(
            r'Context left until auto-compact:\s*(\d+)%'
        )
        # Codex footer: "Context 53% left · weekly 70% left · ..." (remaining)
        self._context_codex_re = re.compile(r'(?<!\w)Context (\d{1,3})% left\b')

    def get_screen_content(self, session_name: str, use_cache: bool = True) -> Optional[str]:
        """
        Get tmux screen content with optional caching.

        Args:
            session_name: Name of the tmux session
            use_cache: Whether to use cached content (default: True)

        Returns:
            Screen content as string, or None if failed
        """
        now = datetime.now()

        # Check cache first. .get() rather than `in` + index: another thread's
        # invalidate() can pop the entry between the two, and that race would
        # otherwise raise KeyError here.
        if use_cache:
            entry = self._screen_cache.get(session_name)
            if entry is not None:
                content, timestamp = entry
                if (now - timestamp).total_seconds() < self._cache_ttl_seconds:
                    return content

        try:
            log_lines = 200

            result = subprocess.run(
                f"tmux capture-pane -t {session_name} -p -S -{log_lines}",
                shell=True,
                capture_output=True,
                text=True,
                timeout=5,
            )

            if result.returncode == 0:
                content = result.stdout
                # Don't let a capture that started before an invalidate()
                # write its stale result back in after the fact.
                invalidated_at = self._invalidated_at.get(session_name)
                if invalidated_at is None or invalidated_at <= now:
                    self._screen_cache[session_name] = (content, now)
                return content
            else:
                logger.warning(f"Failed to capture tmux pane for {session_name}: {result.stderr}")
                return None

        except subprocess.TimeoutExpired:
            logger.warning(f"Timeout capturing screen content for {session_name}")
            return None
        except Exception as e:
            logger.error(f"Error getting screen content for {session_name}: {e}")
            return None

    def invalidate(self, session_name: str) -> None:
        """Drop cached screen/state for a session right after we send it
        input -- otherwise the next poll inside cache_ttl would read what
        tmux looked like *before* the send and the board would lag."""
        self._screen_cache.pop(session_name, None)
        self._state_cache.pop(session_name, None)
        self._invalidated_at[session_name] = datetime.now()

    @staticmethod
    def _collapse_sub_output(lines: list) -> list:
        """Remove sub-output lines and their indented continuations.

        Claude Code renders tool output as:
            * Tool(args)
              output line 1
                 continuation line 2  (5+ leading spaces)
                 ...N more lines...

        Collapsing them keeps only initiator/status lines, so a small
        fixed-size window always reaches the working indicator.
        """
        result = []
        in_sub_output = False
        for line in lines:
            stripped = line.strip()
            leading = len(line) - len(line.lstrip()) if stripped else 0

            if '\u23bf' in line:
                in_sub_output = True
                continue

            if in_sub_output:
                if not stripped:
                    in_sub_output = False
                    result.append(line)
                    continue
                if leading >= 5:
                    continue
                in_sub_output = False

            result.append(line)
        return result

    def _detect_working_state(self, screen_content: str) -> bool:
        """Detect whether Claude is actively working based on screen content.

        Priority cascade:
        1.  'esc to interrupt' / 'ctrl+c to interrupt' in last 25 lines
        1b. OMC background task '(running)' in last 25 lines
        1c. Claude Code background tasks still running
        1d. Active spinner glyph with ellipsis in recent raw lines
        2.  Filtered content, prompt-anchored, collapse-compressed:
            2a. String patterns
            2b. Structural regex
        3.  Bottom-up prompt scan in last 10 lines -> IDLE
        4.  Default -> not working
        """
        if not screen_content:
            return False

        lines = screen_content.split('\n')

        # Only the live instance's screen counts: drop everything above the
        # last launch banner.
        for i in range(len(lines) - 1, -1, -1):
            if self._LAUNCH_BANNER_RE.match(lines[i]):
                lines = lines[i:]
                break

        # Last 25 lines for interrupt indicators
        recent_lines = lines[-25:]
        recent_content = '\n'.join(recent_lines)

        # PRIORITY 1: Check for interrupt indicators in RECENT content
        interrupt_patterns = ["esc to interrupt", "ctrl+c to interrupt"]
        for pattern in interrupt_patterns:
            if pattern in recent_content:
                logger.debug(f"WORKING: '{pattern}' detected in recent lines")
                return True
        # Line-wrap fallback
        for i in range(len(recent_lines) - 1):
            joined = recent_lines[i].rstrip() + recent_lines[i + 1].lstrip()
            for pattern in interrupt_patterns:
                if pattern in joined:
                    logger.debug(f"WORKING: '{pattern}' detected via line-wrap join")
                    return True

        # PRIORITY 1b: OMC background task actively running
        for line in recent_lines:
            if '\u23f5\u23f5' in line and '(running)' in line:
                logger.debug("WORKING: OMC background task '(running)' detected")
                return True

        # PRIORITY 1c: Claude Code background tasks / local agents still running
        # Matches both old "background tasks still running" and new "local agents still running"
        # A `· done <time>` line owns whatever trails it (see _bg_tail_is_done).
        if ('background task' in recent_content or 'local agents' in recent_content) and 'still running' in recent_content:
            if self._bg_tail_is_done(recent_lines):
                logger.debug("1c: background tail hangs off a `done` line -> not working")
            else:
                logger.debug("WORKING: Claude background task(s)/local agents still running detected")
                return True

        # PRIORITY 1c-3: waiting on a background agent (live, above the input box)
        if self._waiting_on_background_agent(recent_lines):
            logger.debug("WORKING: waiting on a background agent")
            return True

        # PRIORITY 1c-3b: agent roster below the input box shows a running row
        if self._agent_roster_running(lines):
            logger.debug("WORKING: agent roster shows a running agent")
            return True

        # PRIORITY 1d: Active spinner glyph with ellipsis
        _spinner_active_re = re.compile(
            rf'^\s*[{SessionStateAnalyzer._TOOL_GLYPHS}] \S+\u2026'
        )
        for line in recent_lines:
            if _spinner_active_re.search(line):
                logger.debug(f"WORKING: active spinner glyph+ellipsis: {line.strip()[:60]}")
                return True

        # Build FILTERED content: remove OMC status bar lines and separators
        filtered_lines = []
        # Index (in filtered_lines) of the last `\u276f` directly under a
        # separator: the live input box, whatever text it holds.
        input_box_idx = None
        after_separator = False
        for line in lines:
            if any(marker in line for marker in ['[OMC#', '\u23f5\u23f5', 'bypass permissions']):
                continue
            stripped = line.strip()
            if stripped and stripped.startswith('\u2500') and stripped.endswith('\u2500'):
                after_separator = True
                continue
            if after_separator and stripped.startswith('\u276f'):
                input_box_idx = len(filtered_lines)
            after_separator = False
            filtered_lines.append(line)

        # PRIORITY 2: Find prompt position, check content before it
        # Prefer the live input box: after a relaunch in the same pane (!cf)
        # the dead Claude's last frame is still in scrollback, and the live box
        # is not a bare prompt when it shows placeholder or typed text.
        prompt_idx = input_box_idx
        if prompt_idx is None:
            for i in range(len(filtered_lines) - 1, -1, -1):
                s = filtered_lines[i].strip()
                if s in ['\u276f', '\u276f\xa0', '\u276f ']:
                    prompt_idx = i
                    break

        if prompt_idx is not None:
            pre_prompt = filtered_lines[:prompt_idx]
            collapsed = self._collapse_sub_output(pre_prompt)
            non_blank = [l for l in collapsed if l.strip()]
            check_lines = non_blank[-1:] if non_blank else []
        else:
            collapsed = self._collapse_sub_output(filtered_lines)
            non_blank = [l for l in collapsed if l.strip()]
            check_lines = non_blank[-8:]
        check_content = '\n'.join(check_lines)

        # 2a: String-based working patterns
        working_patterns = [
            "ctrl+b to run in background",
            "tokens \xb7 thought for",
            "background task still running",
            "local agents still running",      # Newer Claude Code phrasing (post-update)
            "to manage)",
            "Compacting",
            "Running PreCompact hooks",
        ]
        if "| thinking |" in check_content:
            logger.debug("WORKING: '| thinking |' detected in filtered content")
            return True

        _bg_tail_patterns = {
            "background task still running", "local agents still running", "to manage)",
        }
        # Last few non-blank lines, not just check_lines: a wrapped tail puts
        # `done` one line above the fragment check_lines holds.
        _tail_done = self._bg_tail_is_done(non_blank[-6:])
        for pattern in working_patterns:
            if pattern in check_content:
                if pattern in _bg_tail_patterns and _tail_done:
                    logger.debug(f"2a: '{pattern}' hangs off a `done` line -> not working")
                    continue
                logger.debug(f"WORKING: '{pattern}' detected in filtered content")
                return True

        # 2b-guard: Past-tense completion line -> NOT working
        if re.search(
            rf'^\s*[{SessionStateAnalyzer._TOOL_GLYPHS}] \w+ for {SessionStateAnalyzer._DURATION_RE}',
            check_content, re.MULTILINE,
        ):
            if ('background task' not in check_content and 'local agents' not in check_content) \
                    or _tail_done:
                logger.debug("NOT WORKING: past-tense completion line detected")
                return False
            else:
                logger.debug("WORKING: past-tense line has background task(s)/local agents still running")
                return True

        # 2b: Structural regex patterns
        structural_patterns = [
            rf'^\s*[{SessionStateAnalyzer._TOOL_GLYPHS}] \S+\u2026',
            rf'^\s*[{SessionStateAnalyzer._TOOL_GLYPHS}] (?:Running|Reading|Writing|Editing|Searching|Calling|Fetching|Executing)',
            r'[\u2193\u2191] [\d.,]+k? tokens',
            r'\d+s\s+\xb7\s+[\d.,]+k?\s+tokens',
            r'\d+m\s+\d+s\s+\xb7\s+[\d.,]+k?\s+tokens',
            r'Running \d+ ',
            r'Skill\(',
            r'Retrying in \d+',
            r'attempt \d+/\d+',
        ]
        for pattern in structural_patterns:
            if re.search(pattern, check_content, re.MULTILINE):
                logger.debug(f"WORKING: structural pattern '{pattern}' matched")
                return True

        # PRIORITY 3: Check for prompts -> IDLE
        for i in range(len(lines) - 1, max(len(lines) - 10, -1), -1):
            line = lines[i]
            stripped = line.strip()

            if not stripped:
                continue

            if any(marker in line for marker in ['[OMC#', '\u23f5\u23f5', 'bypass permissions']):
                continue

            if stripped.startswith('\u2500') and stripped.endswith('\u2500'):
                continue

            if stripped in ['>', '\u276f', '\u2502 >', '\u2502 \u276f'] or line.endswith(('$ ', '> ', '\u276f ')):
                logger.debug("IDLE: Prompt detected, no working patterns found")
                return False

            break

        return False

    # --- a chooser's own footer -------------------------------------------
    #
    # When Claude Code puts a chooser up it draws the keys underneath it:
    #
    #     Enter to confirm · Esc to cancel
    #     Enter to select · ↑/↓ to navigate · Esc to cancel
    #
    # That footer is worth more than any of the question wordings above it.
    # The wordings are guesses -- "Do you want to proceed?", "Choose an
    # option:" -- and they missed the one that matters most in practice: the
    # "Do you trust this folder?" prompt a session opens with, which blocks it
    # completely. Eleven live sessions were sitting on a chooser and every one
    # of them was reported IDLE.
    #
    # What identifies the footer is its FORM, not its words: a line made of
    # nothing but "<key> to <verb>" segments joined by '·'. That is what keeps
    # the far more common lines that merely mention a key out of it --
    #
    #     … +2 lines (ctrl+o to expand)
    #     Read 1 file (ctrl+o to expand)
    #     ⏵⏵ bypass permissions on (shift+tab to cycle) · ← 8 agents
    #
    # -- all of which are hints parenthesised inside a longer line, and the
    # last of which sits at the bottom of every working session on the
    # machine. Prose that quotes a hint ("the Esc to close overlay") is
    # excluded the same way: the rest of the sentence is not a key segment.
    _KEY_HINT_KEY = (
        r'(?:enter|return|esc(?:ape)?|tab|shift\s*\+\s*tab|space|'
        r'ctrl\s*\+\s*\w+|alt\s*\+\s*\w+|'
        r'[\u2190-\u2193](?:\s*/\s*[\u2190-\u2193])?|[\u2190-\u2193]{2}|'
        r'[a-z0-9])'
    )
    _KEY_HINT_SEGMENT = re.compile(
        r'^' + _KEY_HINT_KEY + r'\s+to\s+(?P<verb>[a-z]+)(?:\s+[a-z]+){0,3}$',
        re.IGNORECASE)

    # Verbs that make a footer mean the opposite. 'interrupt' is what Claude
    # offers while it is generating, 'cycle' belongs to the permission-mode
    # line, 'expand' to a collapsed tool result. None of them is a question.
    _NOT_A_QUESTION = frozenset({"interrupt", "cycle", "expand"})

    # Two segments, not one. A chooser names at least the accept key and the
    # way out, and the bar has to be above a single "Esc to close" appearing
    # in a sentence. A one-segment footer, if Claude Code ever draws one, is
    # left to the wordings above rather than widening this.
    _MIN_HINT_SEGMENTS = 2

    # Box-drawing verticals. A chooser's footer is drawn OUTSIDE the box, on a
    # line of its own -- all three forms found in a hundred and sixty thousand
    # lines of real scrollback are bare. Anything fenced by these is something
    # else quoting the words: a table, or -- the one that matters -- text the
    # user typed or pasted into the input box, which Claude Code draws as a
    # bordered box. An earlier version STRIPPED these before matching, which
    # turned the continuation line of a pasted draft into a perfect footer and
    # reported the session as blocked on a chooser that does not exist.
    # The footer has to be the LAST non-blank line on the pane.
    #
    # Not "near the bottom": Claude Code's input box is sometimes drawn with
    # no side borders, so a draft that quotes a footer --
    #
    #     ────────────────────────────────────
    #     ❯ Please explain this footer:
    #       Enter to confirm · Esc to cancel
    #     ────────────────────────────────────
    #       ⏵⏵ bypass permissions on (shift+tab to cycle)
    #
    # -- puts a perfect footer five lines off the bottom while the session is
    # not blocked on anything. Checked against every pane on this machine: all
    # eleven live choosers had the footer as the last line, and the only other
    # matches in a hundred and sixty thousand lines of scrollback were forty
    # and seventy-nine lines up, in transcript text.

    _BOX_VERTICALS = '\u2502\u2503\u2551|'

    @classmethod
    def _is_key_hint_footer(cls, line: str) -> bool:
        """Is this line a chooser's key footer, and nothing else?"""
        stripped = line.strip()
        if any(ch in stripped for ch in cls._BOX_VERTICALS):
            return False
        parts = [p.strip() for p in stripped.split('\u00b7')]
        if len(parts) < cls._MIN_HINT_SEGMENTS:
            return False
        for part in parts:
            match = cls._KEY_HINT_SEGMENT.match(part)
            if not match:
                return False
            # From the regex, not a split on a literal ' to ': the pattern
            # accepts any whitespace, and a tab made the split return one
            # element and raise IndexError out through get_state.
            if match.group('verb').lower() in cls._NOT_A_QUESTION:
                return False
        return True

    def _detect_input_waiting(self, screen_content: str) -> bool:
        """Detect if session is waiting for user input."""
        if not screen_content:
            return False

        lines = screen_content.split('\n')
        recent_content = '\n'.join(lines[-25:])

        if claude_menu.active(screen_content):
            return True

        # If working indicators present, NOT waiting for input
        for indicator in self._WORKING_GUARD_PATTERNS:
            if indicator in recent_content:
                return False

        # The footer, the structural signal, the last line on the pane. It runs after the working guard above, but that guard
        # recognises fewer cases than _detect_working_state, so a pane that
        # is generating AND showing a footer can set both and the priority
        # table picks WAITING_INPUT. That is the pre-existing ordering, not
        # something this placement establishes.
        tail = [ln for ln in lines if ln.strip()]
        if tail and self._is_key_hint_footer(tail[-1]):
            return True

        recent_lines = lines[-10:]
        for line in recent_lines:
            for pattern in self.input_waiting_patterns:
                if pattern in line:
                    return True

        return False

    def _detect_context_limit(self, screen_content: str) -> bool:
        """Detect if session has hit the context window limit."""
        if not screen_content:
            return False

        context_limit_patterns = [
            "Context limit reached",
            "Conversation is too long",
            "context window exceeded",
            "Context left until auto-compact: 0%",
        ]

        lines = screen_content.split('\n')
        recent_content = '\n'.join(lines[-15:])

        return any(pattern.lower() in recent_content.lower() for pattern in context_limit_patterns)

    def _detect_error_state(self, screen_content: str) -> bool:
        """Detect if session is in an error state."""
        if not screen_content:
            return False

        lines = screen_content.split('\n')
        recent_lines = lines[-25:]
        recent_content_wide = '\n'.join(recent_lines)

        # Guard: if working indicators are present, error strings are likely
        # part of Claude's analysis output
        if any(guard in recent_content_wide for guard in self._WORKING_GUARD_PATTERNS):
            return False

        error_patterns = [
            "Error:",
            "Failed:",
            "Exception:",
            "Timeout:",
            "Connection refused",
            "Permission denied",
        ]

        recent_content = '\n'.join(lines[-10:])
        return any(pattern in recent_content for pattern in error_patterns)

    # How long (seconds) after last tool_result before flagging stuck.
    # 60s matches session_state.py's 45s nudge threshold + buffer for API latency —
    # OMC sub-agents (Agent tool) take 30-120s; 10s was causing false positives.
    _STUCK_DETECTION_DELAY = 60
    # Don't flag sessions whose JSONL hasn't changed in this many seconds
    _STUCK_MAX_AGE = 3600

    def _is_omc_skill_active(self, session_path: str) -> bool:
        """Return True if the session has a live OMC skill in progress.

        Reads {session_path}/.omc/state/active-skill.json (v2 schema).
        A skill with status='in_progress' means Claude is orchestrating sub-agents
        and being IDLE is expected — suppress the stuck badge in that case.
        """
        if not session_path:
            return False
        import time as _time
        active_skill_path = os.path.join(session_path, '.omc', 'state', 'active-skill.json')
        if not os.path.isfile(active_skill_path):
            return False
        try:
            # Ignore stale files (> 10 min old without an update = skill likely died)
            age = _time.time() - os.path.getmtime(active_skill_path)
            if age > 600:
                return False
            with open(active_skill_path, 'r', encoding='utf-8', errors='ignore') as fh:
                data = json.loads(fh.read())
            return data.get('status') == 'in_progress'
        except Exception:
            return False

    def _detect_stuck_after_agent(self, session_path: str) -> bool:
        """Detect if session is stuck: agent returned tool_result but no assistant follow-up.

        Reads the session's most recent JSONL file from ~/.claude/projects/.
        Returns True if the last meaningful exchange ends with an unanswered tool_result
        that has been sitting for at least _STUCK_DETECTION_DELAY seconds.
        """
        if not session_path:
            return False

        # OMC skill running → orchestrator session is intentionally idle while
        # sub-agents work; suppress the stuck badge entirely.
        if self._is_omc_skill_active(session_path):
            return False

        import glob as _glob
        import time as _time

        # Encode session path to Claude storage format: /home/foo/bar -> -home-foo-bar
        encoded = session_path.replace('/', '-')
        if encoded.startswith('-'):
            pass  # already has leading dash from leading /
        claude_base = os.path.expanduser("~/.claude/projects")
        project_dir = os.path.join(claude_base, encoded)

        if not os.path.isdir(project_dir):
            return False

        try:
            jsonl_files = [
                f for f in _glob.glob(os.path.join(project_dir, "*.jsonl"))
                if os.path.isfile(f)
            ]
            if not jsonl_files:
                return False

            # Most recently modified JSONL (active session)
            jsonl_files.sort(key=os.path.getmtime, reverse=True)
            latest = jsonl_files[0]

            mtime = os.path.getmtime(latest)
            age = _time.time() - mtime

            # Don't flag: too fresh (agent might still be processing) or too old
            if age < self._STUCK_DETECTION_DELAY or age > self._STUCK_MAX_AGE:
                return False

            # Read last 150 lines
            with open(latest, 'r', encoding='utf-8', errors='ignore') as fh:
                tail = fh.readlines()[-150:]

            messages = []
            for line in tail:
                line = line.strip()
                if not line:
                    continue
                try:
                    messages.append(json.loads(line))
                except json.JSONDecodeError:
                    pass

            # Find positions of last assistant and last user-with-tool_result
            last_assistant_idx = -1
            last_tool_result_idx = -1

            for i, entry in enumerate(messages):
                msg = entry.get('message', {})
                role = msg.get('role', '')
                content = msg.get('content', [])

                if role == 'assistant':
                    last_assistant_idx = i
                elif role == 'user' and isinstance(content, list):
                    for c in content:
                        if isinstance(c, dict) and c.get('type') == 'tool_result':
                            last_tool_result_idx = i
                            break

            # Stuck: tool_result arrived AFTER last assistant turn
            if last_tool_result_idx <= last_assistant_idx:
                return False
            if last_assistant_idx < 0:
                return False

            # Verify the assistant turn before the tool_result used Agent tool
            for i in range(last_assistant_idx, -1, -1):
                msg = messages[i].get('message', {})
                if msg.get('role') != 'assistant':
                    continue
                content = msg.get('content', [])
                if isinstance(content, list):
                    for c in content:
                        if isinstance(c, dict) and c.get('type') == 'tool_use':
                            # Agent tool is the primary culprit, but also flag other tools
                            return True
                break

            return False

        except Exception as e:
            logger.debug(f"_detect_stuck_after_agent error for {session_path}: {e}")
            return False

    def get_state(self, session_name: str, session_path: str = None, use_cache: bool = True) -> SessionState:
        """
        Get the current state of a session with priority-based resolution.

        Args:
            session_name: Name of the tmux session
            use_cache: Whether to use cached state (default: True)

        Returns:
            Current SessionState
        """
        now = datetime.now()

        # Check state cache first. Same .get() race-safety as get_screen_content.
        if use_cache:
            entry = self._state_cache.get(session_name)
            if entry is not None:
                cached_state, timestamp = entry
                if (now - timestamp).total_seconds() < self._state_cache_ttl_seconds:
                    return cached_state

        screen_content = self.get_screen_content(session_name, use_cache=use_cache)

        if screen_content is None:
            # Prefer stale cached state over UNKNOWN when screen is unreadable —
            # avoids stuck sessions dropping below idle just because tmux had a
            # momentary read failure.
            stale = self._state_cache.get(session_name)
            state = stale[0] if stale is not None else SessionState.UNKNOWN
        elif not screen_content.strip():
            state = SessionState.IDLE
        elif agent_of(session_name) == "codex":
            # Its own rules, not a blend: see codex_state. Imported here
            # because codex_state needs SessionState from this module.
            from .codex_state import detect_codex_state
            state = detect_codex_state(screen_content)
        elif claude_menu.active(screen_content):
            # A complete live dialog can quote an error, a limit warning or
            # a progress message inside the question or one of its options.
            state = SessionState.WAITING_INPUT
        else:
            detected_states = []

            if self._detect_context_limit(screen_content):
                detected_states.append(SessionState.CONTEXT_LIMIT)

            if self._detect_error_state(screen_content):
                detected_states.append(SessionState.ERROR)

            if self._detect_input_waiting(screen_content):
                detected_states.append(SessionState.WAITING_INPUT)

            if self._detect_working_state(screen_content):
                detected_states.append(SessionState.WORKING)

            if not detected_states:
                # Session is IDLE — check if it's actually stuck after an agent result
                if session_path and self._detect_stuck_after_agent(session_path):
                    detected_states.append(SessionState.STUCK_AFTER_AGENT)
                else:
                    detected_states.append(SessionState.IDLE)

            state = min(detected_states, key=lambda s: self.STATE_PRIORITY[s])

        # Update state cache -- same invalidate-vs-in-flight-capture guard as
        # get_screen_content: an invalidate() that landed after this call
        # started must not be undone by this call's own stale write.
        if use_cache:
            invalidated_at = self._invalidated_at.get(session_name)
            if invalidated_at is None or invalidated_at <= now:
                self._state_cache[session_name] = (state, now)

        return state

    def extract_context_percent(self, screen_content: Optional[str]) -> Optional[int]:
        """Extract context window usage percentage from OMC statusline in screen content.

        Parses OMC HUD format: ctx:67% or ctx:[████░░░░░░]67%
        Fallback: Claude Code native 'Context left until auto-compact: XX%'

        Returns:
            Context usage percentage (0-100), or None if not found
        """
        if not screen_content:
            return None

        # Search bottom-up (statusline is near the bottom)
        lines = screen_content.split('\n')
        for line in reversed(lines[-30:]):
            m = self._context_pct_re.search(line)
            if m:
                return min(100, max(0, int(m.group(1))))

        # Fallback: Claude Code native context display (shows remaining, not used)
        for line in reversed(lines[-15:]):
            m = self._context_native_re.search(line)
            if m:
                remaining = int(m.group(1))
                return min(100, max(0, 100 - remaining))

        # Codex: its footer, also a remaining figure. A pane taller than its
        # content pads the bottom with blank rows, so count only real lines.
        filled = [ln for ln in lines if ln.strip()]
        for line in reversed(filled[-15:]):
            m = self._context_codex_re.search(line)
            if m:
                return min(100, max(0, 100 - int(m.group(1))))

        return None

    # Prompt detection patterns — mirrored from claude_ctb/utils/prompt_recall.py.
    # Keep in sync: any pattern change should be applied to both locations.
    _PROMPT_PATTERNS = [
        re.compile(r'^>\s*(.+)$'),               # > prompt
        re.compile(r'^❯\s*(.+)$'),              # ❯ prompt
        re.compile(r'^Human:\s*(.+)$'),          # Human: prefix
        re.compile(r'^사용자:\s*(.+)$'),          # Korean 사용자:
        re.compile(r'^@[\w가-힣]+\s+(.+)$'),     # @command form
    ]

    # Slash commands to filter out (system/navigation commands, not user work)
    _SLASH_BLOCKLIST = frozenset({
        '/help', '/clear', '/exit', '/quit', '/reset', '/model', '/compact',
    })

    @staticmethod
    def _is_allowed_prompt(text: str) -> bool:
        """Check if prompt text should be displayed (slash command blocklist filter)."""
        if text.startswith('/'):
            cmd = text.split()[0].lower()
            return cmd not in SessionStateAnalyzer._SLASH_BLOCKLIST
        return True

    _MEANINGLESS_PROMPT_RE = [
        re.compile(r'^[0-9]+$'),
        re.compile(r'^[yYnN]$'),
        re.compile(r'^(yes|no)$', re.IGNORECASE),
        re.compile(r'^(quit|exit|q)$', re.IGNORECASE),
        re.compile(r'^\s*$'),
        re.compile(r'^[0-9]+\.\s*Yes', re.IGNORECASE),
        re.compile(r'^[0-9]+\.\s*No', re.IGNORECASE),
        re.compile(r'^❯\s*[0-9]+\.'),
        re.compile(r'^(Continue|Stop|Cancel)\s*\?*$', re.IGNORECASE),
    ]

    @staticmethod
    def _is_meaningful_prompt(text: str) -> bool:
        """Filter out UI choices, single-char answers, and other noise."""
        if len(text) < 5 or len(text) > 500:
            return False
        for pat in SessionStateAnalyzer._MEANINGLESS_PROMPT_RE:
            if pat.match(text):
                return False
        return True

    def extract_last_prompt(self, screen_content: Optional[str]) -> Optional[str]:
        """Extract the last user prompt/message from screen content.

        Uses the same 5-pattern matching and quality filter as the Telegram
        prompt_recall system for consistency.

        Returns:
            Last user prompt text (truncated to 200 chars), or None if not found
        """
        if not screen_content:
            return None

        lines = screen_content.split('\n')
        prompts = []

        for line in lines:
            stripped = line.strip()
            for pat in self._PROMPT_PATTERNS:
                m = pat.match(stripped)
                if m:
                    text = m.group(1).strip()
                    if text and self._is_allowed_prompt(text) and self._is_meaningful_prompt(text):
                        prompts.append(text)
                    break

        if prompts:
            # Deduplicate, return last match
            seen = dict.fromkeys(prompts)
            return list(seen)[-1][:200]

        # Fallback: continuation line after bare ❯ prompt
        for i in range(len(lines) - 1, max(len(lines) - 50, -1), -1):
            line = lines[i].strip()
            if line in ['\u276f', '\u276f ']:
                continue
            if i > 0:
                prev = lines[i - 1].strip()
                if prev in ['\u276f', '\u276f '] and line and not line.startswith(('\u2500', '[OMC#', '\u23f5')):
                    if self._is_meaningful_prompt(line):
                        return line[:200]

        return None

    # A source may only claim "current work" if its file is recent. Without
    # this, a session whose active-state files have all gone quiet falls
    # through to whatever stale file answers first -- observed 2026-07-31 as a
    # three-month-old MANIFEST.yaml labelling a card with "[e025]".
    WORK_CONTEXT_FRESH_SECONDS = 72 * 3600

    def _fresh(self, path: Path) -> bool:
        try:
            return (time.time() - path.stat().st_mtime) < self.WORK_CONTEXT_FRESH_SECONDS
        except OSError:
            return False

    def extract_work_context(self, session_path: Optional[str]) -> Optional[str]:
        """Extract current work context from OMC state files in the session's working directory.

        Checks in priority order:
        1a. .omc/state/*-state.json — active mode goal/task
        1b. .omc/state/critique-lock.json — converged/executing ticket
        1c. .omc/state/skill-sessions.json — active skill
        2.  .omc/notepad.md — priority section first line
        3.  MANIFEST.yaml — current experiment ID + title
        4.  CLAUDE.md — project name from heading
        5.  git branch + directory name
        6.  directory name only

        Returns:
            Short work context string (truncated to 120 chars), or None
        """
        if not session_path:
            return None

        root = Path(session_path)

        # 1. OMC active mode state
        state_dir = root / ".omc" / "state"
        if state_dir.is_dir():
            try:
                for state_file in sorted(state_dir.glob("*-state.json")):
                    if not self._fresh(state_file):
                        continue
                    try:
                        data = json.loads(state_file.read_text(encoding="utf-8"))
                        status = data.get("status", "")
                        if status in ("active", "running", "in_progress"):
                            goal = data.get("goal") or data.get("task") or data.get("description", "")
                            mode = state_file.stem.replace("-state", "")
                            if goal:
                                ctx = f"[{mode}] {goal}"
                                return ctx[:120]
                            elif mode:
                                return f"[{mode}] active"
                    except (json.JSONDecodeError, OSError):
                        continue
            except OSError:
                pass

        # 1b. OMC critique-lock.json — converged/executing ticket summary
        lock_file = root / ".omc" / "state" / "critique-lock.json"
        if lock_file.is_file() and self._fresh(lock_file):
            try:
                lock = json.loads(lock_file.read_text(encoding="utf-8"))
                verdict = lock.get("final_verdict", "")
                summary = lock.get("ticket_summary", "")
                if verdict in ("CONVERGED", "EXECUTING") and summary:
                    # Use source_skill as badge tag (e.g. 'ca', 'ralplan') when
                    # available; fall back to generic 'exec'/'plan' for older locks.
                    skill = lock.get("source_skill") or ("exec" if verdict == "EXECUTING" else "plan")
                    return f"[{skill}] {summary}"[:120]
                if verdict == "EXECUTED" and summary:
                    # A ticket finished within the freshness window is still the
                    # best description of what this session has been doing --
                    # better than falling through to a directory name (or, as
                    # observed, to a stale MANIFEST).
                    skill = lock.get("source_skill") or "exec"
                    return f"[{skill}\u2713] {summary}"[:120]
            except (json.JSONDecodeError, OSError):
                pass

        # 1c. OMC skill-sessions.json — active skill
        skill_file = root / ".omc" / "state" / "skill-sessions.json"
        if skill_file.is_file() and self._fresh(skill_file):
            try:
                skills = json.loads(skill_file.read_text(encoding="utf-8"))
                if isinstance(skills, dict):
                    for sid, info in skills.items():
                        if isinstance(info, dict) and info.get("status") in ("active", "running"):
                            skill_name = info.get("skill", sid)
                            return f"[{skill_name}] active"[:120]
            except (json.JSONDecodeError, OSError):
                pass

        # 2. OMC notepad priority section
        notepad = root / ".omc" / "notepad.md"
        if notepad.is_file():
            try:
                content = notepad.read_text(encoding="utf-8")
                in_priority = False
                for line in content.split("\n"):
                    if re.match(r"^##\s+.*[Pp]riority", line):
                        in_priority = True
                        continue
                    if in_priority:
                        stripped = line.strip()
                        if stripped.startswith("##"):
                            break
                        if stripped and stripped != "---" and not stripped.startswith("<!--"):
                            text = re.sub(r"^[-*]\s+", "", stripped)
                            if text:
                                return text[:120]
            except OSError:
                pass

        # 3. MANIFEST.yaml — current experiment (check root and outputs/)
        manifest = root / "MANIFEST.yaml"
        if not manifest.is_file():
            manifest = root / "outputs" / "MANIFEST.yaml"
        if manifest.is_file() and self._fresh(manifest):
            try:
                content = manifest.read_text(encoding="utf-8")
                current_exp = None
                current_desc = None
                last_active_exp = None
                last_active_desc = None
                in_experimental = False
                for line in content.split("\n"):
                    m = re.match(r"^\s*-?\s*(e\d{3,4})\s*:", line)
                    if m:
                        current_exp = m.group(1)
                        current_desc = None
                        in_experimental = False
                    if current_exp:
                        tm = re.match(r"""^\s+(?:title|name|description):\s*["']?(.+?)["']?\s*$""", line)
                        if tm:
                            current_desc = tm.group(1).strip()
                        sm = re.match(r"^\s+status:\s*(\w+)", line)
                        if sm and sm.group(1) == "experimental":
                            in_experimental = True
                            last_active_exp = current_exp
                            last_active_desc = current_desc
                # Prefer last experimental experiment; fall back to last experiment
                exp = last_active_exp or current_exp
                desc = last_active_desc or current_desc
                if exp and desc:
                    return f"[{exp}] {desc}"[:120]
                elif exp:
                    return f"[{exp}] active"
            except OSError:
                pass

        # 4. CLAUDE.md — project description from heading or first line
        claude_md = root / "CLAUDE.md"
        if claude_md.is_file():
            try:
                content = claude_md.read_text(encoding="utf-8")
                for line in content.split("\n")[:30]:
                    stripped = line.strip()
                    # Match "# ProjectName" or "> **Project Name**: ..."
                    hm = re.match(r"^#\s+(.+)", stripped)
                    if hm:
                        title = hm.group(1).strip()
                        # Skip generic headings like "CLAUDE.md", "README", "# Configuration"
                        if title and len(title) > 3 and not re.match(r"(?i)^(claude\.?md|readme|config)", title):
                            return f"[project] {title}"[:120]
                    pm = re.match(r"^>\s+\*\*Project\s+Name\*\*:\s*(.+)", stripped, re.IGNORECASE)
                    if pm:
                        return f"[project] {pm.group(1).strip()}"[:120]
            except OSError:
                pass

        # 5. Generic fallback: git branch + directory name (works for any session)
        dir_name = root.name
        try:
            result = subprocess.run(
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                cwd=str(root),
                capture_output=True, text=True, timeout=1,
            )
            if result.returncode == 0:
                branch = result.stdout.strip()
                if branch:
                    return f"[{branch}] {dir_name}"[:120]
        except (subprocess.TimeoutExpired, OSError):
            logger.debug(f"Git branch lookup failed for {session_path}")
        except Exception:
            pass

        # 6. Non-git directory: show directory name only
        if dir_name:
            return f"[dir] {dir_name}"[:120]

        return None

    # Same [Stage N/M ...] grammar the monitor's progress_tracker.py uses.
    # Vendored, not imported: ctb-dashboard does not depend on claude_ctb.
    _SCREEN_STAGE_RE = re.compile(r"\[Stage\s+(\d+)/(\d+)(?:\s[^\]]*)?\]")

    def extract_screen_progress(self, screen_content: Optional[str]) -> Optional[tuple]:
        """Most recent [Stage N/M] marker on screen -> (n, m), or None."""
        if not screen_content:
            return None
        matches = self._SCREEN_STAGE_RE.findall(screen_content)
        if not matches:
            return None
        try:
            return int(matches[-1][0]), int(matches[-1][1])
        except ValueError:
            return None

    def extract_last_reply(self, screen_content: Optional[str]) -> Optional[str]:
        """First line of Claude's most recent response.

        Claude Code prefixes assistant output lines with a '\u25cf ' bullet
        (verified against a live pane -- not guessed glyphs; see the
        session_readiness shell-detection incident).
        """
        if not screen_content:
            return None
        for line in reversed(screen_content.split("\n")[-60:]):
            stripped = line.strip()
            if stripped.startswith("\u25cf"):
                text = stripped[1:].strip()
                if text:
                    return text[:100]
        return None

    # Claude Code prints a session recap above the prompt a while after work
    # finishes: "※ recap: <one or two sentences> (disable recaps in /config)".
    # It is a far better card summary than the first line of the last reply,
    # so prefer it when present. Continuation lines are indented under the ※.
    _RECAP_RE = re.compile(r'^\u203b\s*recap:\s*(.*)$')
    _RECAP_TAIL_RE = re.compile(r'\(disable recaps in /config\)\s*$')

    def extract_recap(self, screen_content: Optional[str]) -> Optional[str]:
        """Claude Code's own session recap, joined into one line."""
        if not screen_content:
            return None
        lines = screen_content.split("\n")
        start = None
        first = ""
        for i in range(len(lines) - 1, -1, -1):
            m = self._RECAP_RE.match(lines[i].strip())
            if m:
                start = i
                first = m.group(1).strip()
                break
        if start is None:
            return None
        parts = [first] if first else []
        for line in lines[start + 1:]:
            # Continuation lines are indented; anything else ends the block.
            if not line.startswith("  "):
                break
            stripped = line.strip()
            if not stripped or stripped.startswith(("\u276f", "\u2500", "[OMC#", "\u23f5")):
                break
            parts.append(stripped)
        text = self._RECAP_TAIL_RE.sub("", " ".join(parts)).strip()
        return text[:300] or None

    def extract_pending_task_count(self, screen_content: str) -> int | None:
        """Count unchecked TodoWrite tasks visible on screen.

        Returns the count of '- [ ]' items near the last TodoWrite marker,
        or None if no TodoWrite block is found (badge hidden on frontend).
        Returns 0 if TodoWrite block exists but all tasks are done.
        """
        if not screen_content:
            return None
        lines = screen_content.split("\n")
        sliced = lines[-50:]
        todo_sliced_idx = -1  # sentinel: not found
        for sliced_idx, line in enumerate(sliced):
            if "TodoWrite" in line:
                todo_sliced_idx = sliced_idx
        if todo_sliced_idx == -1:
            return None
        start = max(0, todo_sliced_idx - 25)
        end = min(len(sliced), todo_sliced_idx + 25)
        count = sum(
            1 for line in sliced[start:end]
            if line.strip().startswith("- [ ]")
        )
        return count
