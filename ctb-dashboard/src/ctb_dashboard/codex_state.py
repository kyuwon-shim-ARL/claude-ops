"""State of an OpenAI Codex CLI session, read from its tmux screen.

A separate rule set from state_detector's Claude rules on purpose: the two
TUIs share almost no vocabulary, and a pattern added for one would leak into
the other. Rules come from captures of codex-cli 0.167.0 (tests/fixtures/codex/).

What distinguishes the states on a Codex screen:

* Codex keeps its input box ('› Ask Codex to do anything') on screen while it
  works, so the box says nothing. The live signal is the status line directly
  above it: "• Working (12s • esc to interrupt)", replaced by "Worked for 22s"
  when the turn ends.
* An approval or trust dialog ends in a key-hint footer ("Press enter to
  confirm or esc to cancel", "enter continue · esc back") and nothing after it.

Both are read from the foot of the pane only. Codex prints in the normal
screen, so earlier turns -- including a "Working" line from a turn that has
since ended -- stay in the scrollback.
"""

import re

from .state_detector import SessionState

# The status line and its input box sit within the last handful of rows; a
# tool-output block above them can be long, so this is a window, not the screen.
_FOOT_LINES = 10

_WORKING_RE = re.compile(r"^\s*[•◦·]?\s*Working\s*\(.*esc to interrupt\)")

# "<Enter> <verb> ... <Esc> <verb>" as the whole footer line. Anchored at the
# line start so prose that merely mentions the keys does not qualify.
_KEY_HINT_RE = re.compile(r"^\s*(?:press\s+)?enter\s+(?:to\s+)?\w+.*\besc\b", re.IGNORECASE)


def _foot(screen: str) -> list[str]:
    return [line for line in screen.split("\n") if line.strip()][-_FOOT_LINES:]


def detect_codex_state(screen: str) -> SessionState:
    """WAITING_INPUT, WORKING or IDLE for a Codex pane's screen text."""
    foot = _foot(screen)
    if not foot:
        return SessionState.IDLE
    # A dialog owns the foot: its footer is the last line, nothing is drawn
    # below it, so it is checked there only.
    if _KEY_HINT_RE.match(foot[-1]):
        return SessionState.WAITING_INPUT
    if any(_WORKING_RE.match(line) for line in foot):
        return SessionState.WORKING
    return SessionState.IDLE
