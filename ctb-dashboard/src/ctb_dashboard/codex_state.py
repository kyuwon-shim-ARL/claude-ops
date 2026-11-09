"""State of an OpenAI Codex CLI session, read from its tmux screen.

A separate rule set from state_detector's Claude rules on purpose: the two
TUIs share almost no vocabulary, and a pattern added for one would leak into
the other. Rules come from captures of codex-cli 0.167.0 (tests/fixtures/codex/).

The live layout, top to bottom:

    • <header> (12s • esc to interrupt)     status line, only while a turn runs
    • Queued follow-up inputs / ↳ ...       optional: queued messages
    › <draft or placeholder>                the input box, '›' on its first row
      <draft continuation rows>
      <model> <effort> · <cwd>              footer, first row
      <hints / warnings>                    footer, second row

* The header is NOT always "Working": Codex swaps it for the first bold
  heading of the reasoning summary ("Verifying the queens count"). What marks
  the status line is its form -- a bullet, a timer, "esc to interrupt".
* Codex keeps the input box on screen while it works, so the box says
  nothing; the status line above it does. Popups (`/`, `@`), queued rows and a
  Tip line can sit between the two, so the line is looked for upward from the
  box rather than at a fixed distance from the pane's end.
* The status line only means something while the layout is live. Codex prints
  in the normal screen, so if it is killed mid-turn the last frame stays in the
  scrollback with a shell prompt under it -- reading that as WORKING forever is
  the stuck-WORKING failure this dashboard has already had once. Live means the
  footer is the last thing on screen.
* An approval or trust dialog ends in a key-hint footer ("Press enter to
  confirm or esc to cancel", "enter continue · esc back") and nothing after it.

Known gap: while the final answer is streaming Codex draws no status line, so
that stretch reads IDLE. The caller's WORKING hold covers short streams only,
and completion pushes are not sent for Codex sessions at all because of it.
"""

import re

from .state_detector import SessionState

# How far above the box a status line may sit: a popup is ~8 rows, queued
# messages 3, a Tip 1.
_ABOVE_BOX = 25

# The status line starts at column 0 with a bullet and carries a real timer
# token -- "(9s", "(4m 05s", "(1h 02m 05s" -- followed by the bullet before the
# hint, an ellipsis, or the line's end (a narrow pane cuts it short:
# "Working (9s • esc to interr…"). Prose that merely has a parenthesis after a
# bullet ("• Search foo (2 matches…") has no such token, and reading it as WORKING
# would stick.
_STATUS_RE = re.compile(
    r"^[•◦·]\s+.*\(\s*(?:\d+h\s*)?(?:\d+m\s*)?\d+s\s*(?:•|…|$)")

# What ends a turn in the transcript: a summary line, or a '■' error or
# interruption notice ("■ stream error: disconnected"). A status line above one of these is a
# previous turn's, not the current one.
_TURN_END_RE = re.compile(r"^\s*(?:Worked for\b|■ )")

# "<Enter> <verb> ... <Esc> <verb>" as the whole footer line. Anchored at the
# line start so prose that merely mentions the keys does not qualify.
_KEY_HINT_RE = re.compile(r"^\s*(?:press\s+)?enter\s+(?:to\s+)?\w+.*\besc\b", re.IGNORECASE)

# Footer first row: "  GPT-6-Astra high · /path/to/cwd" (cwd may be elided with …).
FOOTER_RE = re.compile(r"^\s{2}\S.*\s·\s[/~]\S*")


def input_index(lines: list[str]) -> int | None:
    """Index of the input box's first row: the last '›' line."""
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith("›"):
            return i
    return None


def footer_index(lines: list[str], start: int) -> int | None:
    """Index of the footer's first row after the box starting at `start`."""
    for i in range(start + 1, len(lines)):
        if FOOTER_RE.match(lines[i]):
            return i
    return None


def _layout_is_live(lines: list[str], box: int) -> bool:
    """Is the footer the last thing on screen, right under the box?

    Rows under the footer's first row are its hints and warnings: indented like
    it, and varied enough that matching their wording would mean missing some.
    A shell prompt is not indented.
    """
    foot = footer_index(lines, box)
    if foot is None:
        return False
    tail = [line for line in lines[foot + 1:] if line.strip()]
    return all(line.startswith("  ") for line in tail)


def detect_codex_state(screen: str) -> SessionState:
    """WAITING_INPUT, WORKING or IDLE for a Codex pane's screen text."""
    lines = screen.rstrip().split("\n")
    nonblank = [line for line in lines if line.strip()]
    if not nonblank:
        return SessionState.IDLE
    # A dialog owns the foot: its footer is the last line, nothing is drawn
    # below it.
    if _KEY_HINT_RE.match(nonblank[-1]):
        return SessionState.WAITING_INPUT

    box = input_index(lines)
    if box is None or not _layout_is_live(lines, box):
        return SessionState.IDLE
    seen = 0
    for line in reversed(lines[:box]):
        if not line.strip():
            continue
        if _TURN_END_RE.match(line):
            return SessionState.IDLE
        if _STATUS_RE.match(line):
            return SessionState.WORKING
        seen += 1
        if seen >= _ABOVE_BOX:
            break
    return SessionState.IDLE
