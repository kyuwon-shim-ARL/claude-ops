"""State of an OpenAI Codex CLI session, read from its tmux screen.

A separate rule set from state_detector's Claude rules on purpose: the two
TUIs share almost no vocabulary, and a pattern added for one would leak into
the other. Rules come from captures of codex-cli 0.167.0 (tests/fixtures/codex/).

The live layout, top to bottom:

    • <header> (12s • esc to interrupt)     status line, only while a turn runs
    • Queued follow-up inputs / ↳ ...       optional: queued messages
    › <draft or placeholder>                the input box, '›' on its first row
      <draft continuation rows>
                                            a blank row
      <status line items>  <warnings>       footer: tui.status_line, or a hint
      <hints>                               footer, second row (0.167.0 only)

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
that stretch reads IDLE. The caller's WORKING hold covers short streams only.
Hook events (codex_hook.py) fill that gap: combine() lets them decide, but only
while the screen reads IDLE, and the terminal title (title_state) is a second
witness. Completion pushes are sent for Codex sessions only when the completion
came from a hook or ended a title-observed WORKING stretch.
"""

import json
import logging
import os
import re
import time
from dataclasses import dataclass

from .state_detector import SessionState

logger = logging.getLogger(__name__)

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


# codex-cli 0.176: while a turn runs the agent can queue questions for the user.
# Just above the ruled box:
#     • Queued follow-up inputs
#       ? 2 questions
#         shift+← to answer
# Shift+← opens an answer view that replaces the box; its footer is
#     enter submit   ^] skip   shift+→ main prompt   shift+← next question
# under a "1 of 2" line. Shift+→ returns to the main prompt. Esc does not close
# it, and with a turn running Esc interrupts the work.
_QUEUED_HEADER_RE = re.compile(r"^•\s+Queued follow-up inputs\s*$")
_QUESTIONS_RE = re.compile(r"^\s+\?\s+(\d+)\s+questions?\s*$")
_ANSWER_FOOTER_RE = re.compile(
    r"\s*enter\s+submit\s+\^\]\s+skip\s+shift\+→\s+(?:main prompt|prev question)"
    r"(?:\s+shift\+←\s+next question)?\s*")
_ANSWER_POS_RE = re.compile(r"^\s+(\d+)\s+of\s+(\d+)\s*$")
# The notice is a header and two rows; queued messages ("↳ ...") may add some.
_NOTICE_ROWS = 10
_ANSWER_ROWS = 20


def input_index(lines: list[str]) -> int | None:
    """The composer starts with › or, with Ultra in Codex 0.178, »."""
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith(("›", "»")):
            return i
    return None


# codex-cli 0.176 draws the box between two full-width rules; the footer sits
# directly under the bottom one, with no blank row (measured 2026-12-11).
_RULE_RE = re.compile(r"^\u2500{5,}\s*$")


def _bottom_rule(lines: list[str], start: int) -> int | None:
    """Index of the rule closing the box that starts at `start`, if it is ruled."""
    for i in range(start + 1, len(lines)):
        if _RULE_RE.match(lines[i]):
            return i
    return None


def box_end_index(lines: list[str], box: int) -> int | None:
    """End (exclusive) of the box's own rows: its bottom rule, else the footer."""
    rule = _bottom_rule(lines, box)
    return rule if rule is not None else footer_index(lines, box)


def footer_index(lines: list[str], start: int) -> int | None:
    """Index of the footer's first row after the box starting at `start`.

    Found by position, not wording: the footer is the last block of rows on the
    screen, set off from the box by a blank row and indented two columns. What
    it says is the user's `tui.status_line` with items dropped to fit the pane
    ("Context 30% left · weekly 99% left · 652K used · GPT-6.1-Sol medium" --
    no cwd), or for a moment only a hint ("esc again to edit previous
    message"). Matching a path in it read every such live session as dead.
    The last block rather than the first after the box, because a draft may
    hold blank rows of its own. A dialog's key hint sits in the same place
    under its menu and is not a footer.
    """
    rule = _bottom_rule(lines, start)
    if rule is not None:
        foot = rule + 1
        if foot >= len(lines) or not lines[foot].startswith("  ") \
                or _KEY_HINT_RE.match(lines[foot]):
            return None
        return foot
    end = len(lines)
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    foot = end - 1
    while foot > start and lines[foot - 1].strip():
        foot -= 1
    if foot <= start + 1:           # no blank row between the box and the block
        return None
    if not lines[foot].startswith("  ") or _KEY_HINT_RE.match(lines[foot]):
        return None
    return foot


def _queued_rows(lines: list[str], box: int | None) -> list[str]:
    """Return notices immediately above the input box.

    The header must be the last bullet above the box with only blank or
    indented rows between it and the box's top rule, so transcript prose that
    says "? 2 questions" is not read as a notice.
    """
    if box is None:
        return []
    end = box - 1 if box > 0 and _RULE_RE.match(lines[box - 1]) else box
    for i in range(end - 1, max(end - 1 - _NOTICE_ROWS, -1), -1):
        line = lines[i]
        if _QUEUED_HEADER_RE.match(line):
            return lines[i+1:end]
        if line.strip() and not line.startswith(" "):
            break
    return []


def queued_questions(lines: list[str]) -> int:
    """Count the questions in Codex's queue notice, if present."""
    for row in _queued_rows(lines, input_index(lines)):
        if match := _QUESTIONS_RE.match(row):
            return int(match[1])
    return 0


def new_queued_prompt(before: str, after: str, text: str) -> bool:
    """A truncated preview or a pre-existing row does not confirm a new send."""
    def count(screen):
        lines = (screen or "").splitlines()
        box = input_index(lines)
        if box is None or not _layout_is_live(lines, box):
            return 0
        return sum(row.strip() == "↳ " + text.strip() for row in _queued_rows(lines, box))

    now = count(after)
    return bool(now and now > count(before))


@dataclass(frozen=True)
class CommandApproval:
    command: str = ""
    reason: str = ""
    # Only complete, recognized dialogs can receive a native shortcut.
    dialog: str = ""
    kind: str = "shell"
    shortened: bool = False


def field_footer(rows: list[str]) -> int | None:
    """Index of the last Codex form hint, including a wrapped hint."""
    for i in range(len(rows)-1, max(-1, len(rows)-4), -1):
        if " ".join(row.strip() for row in rows[i:]) == "enter to submit | esc to cancel":
            return i
    return None


def dialog_hint(rows: list[str]) -> bool:
    """Unknown live forms can be announced without assuming what Enter does."""
    return bool(rows and (_KEY_HINT_RE.match(rows[-1]) or field_footer(rows) is not None))


def _mcp_approval(lines, visible, rows, end):
    # This form uses Enter on the highlighted row, not the shell's 'y'.
    # Require a single field and exactly the native Allow/Cancel pair.
    start = next((i for i in range(end-1, max(-1, end-40), -1)
                  if re.fullmatch(r"Field \d+/\d+", rows[i])), None)
    if start is None or start + 3 >= end:
        return None
    for header_end in range(start+2, min(start+6, end-1)):
        header = " ".join(rows[start+1:header_end])
        tool = re.fullmatch(r'Allow the ([\w.-]{1,128}) MCP server to run tool "([\w.-]{1,128})"\?', header)
        if tool:
            break
    else:
        return None
    args = rows[header_end:end-2]
    shortened = any(s.endswith(("...", "…")) for s in args)
    dialog = "\n".join(lines[visible[start]:visible[-1]+1])
    if (rows[start] != "Field 1/1"
            or not re.fullmatch(r"› 1\. Allow +Run the tool and continue", rows[end-2])
            or not re.fullmatch(r"2\. Cancel +Cancel this tool call", rows[end-1])
            or not all(re.match(r"^[\w.-]+: ", row) for row in args)
            or re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", dialog)):
        dialog = ""
    return CommandApproval("\n".join(args) or "표시된 인수 없음", f"{tool[1]} · {tool[2]}",
                           dialog, "mcp", shortened)


def _approval_options(rows):
    if sum(row.startswith("›") for row in rows) != 1:
        return False
    options = [row.removeprefix("›").strip() for row in rows]
    extra = " ".join(options[1:])
    deny = "No, and tell Codex what to do differently (esc)"
    if extra == "2. " + deny:
        return True
    # The optional rule can wrap across many terminal rows. Never send
    # Enter (which could select it), even if the cursor is on that row.
    if not extra.startswith("2. Yes, and don't ask again for commands that start with `"):
        return False
    # At 80x24 only the rule explanation can scroll off the bottom.
    # Both 'y' and the cancel hint are still visible in this layout.
    return extra.endswith("` (p) 3. " + deny) or (rows[0].startswith("›") and rows[-1] == "↓")


def command_approval(lines: list[str]) -> CommandApproval | None:
    """Recognize a live permission prompt even if it is only safe to preview."""
    visible = [i for i, line in enumerate(lines) if line.strip()]
    rows = [lines[i].strip() for i in visible]
    if (end := field_footer(rows)) is not None:
        return _mcp_approval(lines, visible, rows, end)
    if not rows or rows[-1] != "Press enter to confirm or esc to cancel":
        return None
    option = next((i for i in reversed(range(len(rows)))
                   if rows[i].removeprefix("›").strip() == "1. Yes, proceed (y)"), None)
    if option is None or not any(re.match(r"^›\s*\d+\. ", line) for line in rows[option:-1]):
        return None
    # A short pane may only show the options. Never borrow a command from
    # scrollback when the heading or the command itself has scrolled away.
    start = next((i for i in reversed(range(option))
                  if rows[i] == "Would you like to run the following command?"), None)
    if start is None:
        return CommandApproval()
    body = rows[start+1:option]
    cmd = next((i for i, line in enumerate(body) if line.startswith("$ ")), None)
    if cmd is None:
        return CommandApproval()
    # Keep blank lines and command indentation, removing only Codex's gutter.
    first = visible[start+1+cmd]
    command = "\n".join([lines[first].lstrip()[2:],
                         *(line.removeprefix("  ") for line in lines[first+1:visible[option]])]).rstrip()
    reason = next((i for i, line in enumerate(body[:cmd]) if line.startswith("Reason: ")), None)
    why = "\n".join(body[reason:cmd])[8:] if reason is not None else ""
    dialog = "\n".join(lines[visible[start]:visible[-1]+1])
    if (body[:1] != ["Environment: local"] or (cmd != 1 and reason != 1)
            or not command.strip() or any(row.startswith("$ ") for row in body[cmd+1:])
            or re.search(r"\[…|\^a view all|[\x00-\x09\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", dialog)
            or not _approval_options(rows[option:-1])):
        dialog = ""
    return CommandApproval(command, why, dialog)


def answer_footer_start(lines: list[str]) -> int | None:
    """Match the entire last hint, which wraps to two or three rows on narrow panes."""
    end = len(lines)
    while end and not lines[end-1].strip():
        end -= 1
    for i in range(end-1, max(-1, end-4), -1):
        if _ANSWER_FOOTER_RE.fullmatch(" ".join(lines[i:end])):
            return i
    return None


def menu_footer(lines: list[str]) -> tuple[int, str] | None:
    """The live picker hint can wrap in a narrow pane. Only 's' is session-only."""
    for i in range(len(lines)-1, max(-1, len(lines)-4), -1):
        hint = " ".join(row.strip() for row in lines[i:])
        if hint == "enter select · esc back":
            return i, "select"
        if hint in ("enter default · s session · esc back", "enter apply · s session · esc back"):
            return i, "session"
        # A new verb is evidence of a menu, not permission to send a key.
        if re.fullmatch(r"enter [a-z]+ · esc back", hint):
            return i, "open" if hint.startswith("enter open ") else "other"
    return None


def usage_report(lines: list[str]) -> bool:
    """Codex /usage occupies the entire alternate screen, without scrollback."""
    if len(lines) < 6 or not re.fullmatch(r" Usage(?: · [^\n]+)?", lines[0]):
        return False
    if not _RULE_RE.fullmatch(lines[2].strip()) or not re.fullmatch(
            r"(?:(?:pgup/pgdn scroll|←/→ day) · )?esc back", lines[-2].strip()):
        return False
    if lines[-1].strip() == "R retry":
        return not lines[1].strip() and lines[0].rstrip() == " Usage"
    return bool(re.fullmatch(r"tab(?:/1[–-]5)? report · (?:z dashboard · \? help|z all · \?) · R refresh",
                             lines[-1].strip()) and re.fullmatch(
        r"[‹ ]*(?:(?:\d )?(?:Overview|Credits|Tokens|Plugins|Skills) +)*(?:\d )?"
        r"(?:Overview|Credits|Tokens|Plugins|Skills)[ ›]*", lines[1]))


def answering_questions(lines: list[str]) -> tuple[int, int] | None:
    """(k, n) while the answer view ("k of n") is open, else None.

    A final single question omits the position. Require its queue header
    as well as the title and answer field to distinguish a bare footer.
    """
    foot = answer_footer_start(lines)
    if foot is None:
        return None
    footer = " ".join(lines[foot:])
    for i in range(foot - 1, max(foot - 1 - _ANSWER_ROWS, -1), -1):
        if _QUEUED_HEADER_RE.fullmatch(lines[i]):
            if ("main prompt" in footer and "next question" not in footer
                    and sum(bool(row.strip()) for row in lines[i+1:foot]) >= 2):
                return 1, 1
            return None
        m = _ANSWER_POS_RE.match(lines[i])
        if m:
            pos, total = int(m.group(1)), int(m.group(2))
            return (pos, total) if 1 <= pos <= total else None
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
    if dialog_hint(nonblank) or menu_footer(nonblank) or usage_report(lines):
        return SessionState.WAITING_INPUT
    # The answer view replaces the box, so no live layout is found below.
    if answering_questions(lines) is not None:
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


# --- terminal title ------------------------------------------------------------

# Codex sets the terminal title through OSC and tmux keeps it as #{pane_title}.
# Measured on codex-cli 0.167.2 (2026-11-16): while a turn runs it is
# "<braille spinner> <text> | <project>", continuous for a whole 77s turn, and a
# plain title again within 0.5s of "Worked for". That covers the stretch where
# the screen has no status line (the streaming final answer). The spinner must
# stand alone between spaces/ends, as in herdr's Codex manifest, so braille
# inside a word does not count. Before Codex sets a title the pane title is the
# hostname, so a title with no spinner says "not working" and nothing more.
_SPINNER_RE = re.compile(r"(?:^| )[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏](?: |$)")


def title_state(title: str) -> SessionState | None:
    """WORKING for a spinner title, WAITING_INPUT for "Action Required", else None.

    None is "no opinion": the caller keeps the screen and hook reading. The
    title can only promote, and is only worth asking for while a Codex process
    is in the pane -- a Codex killed mid-turn leaves its last title behind.
    """
    title = title or ""
    # Blocked outranks working: a spinner can still be drawn beside the notice.
    if "Action Required" in title:
        return SessionState.WAITING_INPUT
    if _SPINNER_RE.search(title):
        return SessionState.WORKING
    return None


# --- hook events ---------------------------------------------------------------

# Same default as codex_hook.py, which runs without this package.
HOOK_DIR_DEFAULT = "~/.claude-ops/codex-hook-state"

# A hook that says working/waiting while the screen has read IDLE continuously
# this long is not believed any more. The longest stretch a working turn showed
# no status line in the benchmark was 72s.
BACKSTOP_S = 300

_HOOK_STATES = {
    "working": SessionState.WORKING,
    "waiting": SessionState.WAITING_INPUT,
    "idle": SessionState.IDLE,
}


@dataclass(frozen=True)
class HookState:
    state: str                   # "working" | "waiting" | "idle"
    t: float                     # when the last event arrived
    last_stop_t: float | None    # last Stop (a real completion), not Interrupt
    last_work_t: float | None    # last working/waiting event

    @property
    def completed(self) -> bool:
        """Did the last turn end with a Stop, with nothing started since?"""
        return (self.state == "idle" and self.last_stop_t is not None
                and self.last_stop_t >= (self.last_work_t or 0))


def hook_state_path(pane_id: str, codex_pid: int, state_dir: str | None = None) -> str:
    """The hook's state file for a pane and the Codex running in it; naming matches codex_hook.py."""
    state_dir = state_dir or os.environ.get("CTB_CODEX_HOOK_DIR") or HOOK_DIR_DEFAULT
    name = "%s.%d.json" % (re.sub(r"\W", "", pane_id), codex_pid)
    return os.path.join(os.path.expanduser(state_dir), name)


def read_hook_state(path: str) -> HookState | None:
    """What the hook last recorded in this file, if it is readable and well formed.

    The pid is in the file name, so a file from another Codex process is not
    found rather than found and rejected; the record's own pid is checked
    against the name anyway, in case a file was copied or renamed.
    """
    try:
        with open(path) as f:
            rec = json.load(f)
        if rec["state"] not in _HOOK_STATES or not path.endswith(".%d.json" % rec["pid"]):
            return None
        last_stop, last_work = rec.get("last_stop_t"), rec.get("last_work_t")
        return HookState(
            state=rec["state"], t=float(rec["t"]),
            last_stop_t=float(last_stop) if last_stop is not None else None,
            last_work_t=float(last_work) if last_work is not None else None)
    except (OSError, ValueError, KeyError, TypeError):
        return None


# (session, hook event time) pairs already warned about: combine runs every poll.
_backstop_warned: set = set()


def combine(screen: SessionState, hook: HookState | None,
            screen_idle_since: float | None = None, now: float | None = None,
            name: str = "") -> tuple[SessionState, str]:
    """(state, "screen" | "hook"): the screen decides unless it reads IDLE.

    A visible dialog or status line is current by construction; a hook file can
    be stale. IDLE is the one reading the screen is known to get wrong (the
    streaming final answer), so only there does a hook get the say -- and only
    for BACKSTOP_S of continuous idleness on screen, after which a hook that
    still says working/waiting is taken to have missed its Stop.
    """
    if screen != SessionState.IDLE or hook is None:
        return screen, "screen"
    if hook.state != "idle" and screen_idle_since is not None:
        now = time.time() if now is None else now
        if now - screen_idle_since >= BACKSTOP_S:
            if (name, hook.t) not in _backstop_warned:
                if len(_backstop_warned) > 1000:
                    _backstop_warned.clear()
                _backstop_warned.add((name, hook.t))
                logger.warning("Codex hook says %s but the screen of %s has read idle for "
                               "%ds; ignoring it (backstop)", hook.state, name or "?",
                               now - screen_idle_since)
            return screen, "screen"
    return _HOOK_STATES[hook.state], "hook"
