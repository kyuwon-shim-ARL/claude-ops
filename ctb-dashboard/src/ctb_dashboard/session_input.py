"""Send text and control keys into a live Claude Code session via tmux.

Kept out of server.py so the tmux argv contract can be tested directly.

Two send paths, because tmux send-keys treats a newline as an Enter keystroke:

* single line  -> ``send-keys <text> Enter`` in one call, matching the bot
  (claude_ctb/session_manager.py:354). One call matters: if the text and Enter
  arrive as separate invocations the session can process the text first and
  submit on its own, splitting a prompt in two.
* multiple lines -> ``load-buffer`` + ``paste-buffer -p`` (bracketed paste), so
  the TUI inserts the whole block as text, then a separate Enter submits it.
  Without ``-p`` the first newline submits and the rest of the prompt lands in
  a fresh, empty input.
"""

import logging
import re
import subprocess
import time
from typing import Callable

from . import claude_menu, claude_picker
from .session_readiness import free_text_row
from .codex_state import box_end_index, input_index
from .sessions import agent_of

logger = logging.getLogger(__name__)

# send_prompt delivers text through load-buffer on stdin, which is not subject
# to Linux's per-argument cap (MAX_ARG_STRLEN, 128 KiB); a 422 KiB bracketed
# paste was checked arriving byte-for-byte in a raw-mode pane. send_shell_line
# is different: it hands the text to `send-keys -l` as ONE argv element, so
# oversize text fails at execve instead of arriving -- it keeps its own cap
# with headroom below that ceiling. Both caps count BYTES, not characters:
# Korean is 3 bytes per character, so a character-based cap would reject a
# short Korean message while letting an oversized one through.
MAX_PROMPT_BYTES = 422 * 1024  # 384 KiB + 10% (2026-11-19)
MAX_SHELL_LINE_BYTES = 64 * 1024
_TMUX_TIMEOUT = 5
_BUFFER_NAME = "ctb-prompt"


def session_exists(name: str) -> bool:
    """Does this tmux session exist right now?"""
    try:
        result = subprocess.run(
            ["tmux", "has-session", "-t", name],
            capture_output=True, text=True, timeout=_TMUX_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        logger.warning("tmux has-session timed out for %s", name)
        return False
    return result.returncode == 0


def pane_command(name: str) -> str | None:
    """Foreground command running in the session's pane, e.g. 'claude' or 'bash'.

    This is what tells a live Claude session apart from a bare shell. Screen
    glyphs were tried first and were wrong: Claude Code draws its input with
    '❯' and └┴┘ box characters, not the ╭╰ set that was guessed, so every real
    session read as a shell. The running process is a fact rather than a
    rendering detail, so it survives Claude changing its UI.

    Returns None if tmux cannot answer -- callers must not treat that as
    evidence of anything.
    """
    try:
        result = subprocess.run(
            ["tmux", "display-message", "-p", "-t", name, "#{pane_current_command}"],
            capture_output=True, text=True, timeout=_TMUX_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        logger.warning("tmux display-message timed out for %s", name)
        return None
    if result.returncode != 0:
        return None
    return (result.stdout or "").strip() or None


def _pane_has_process(name: str, is_comm: Callable[[str], bool]) -> bool:
    """Is a process whose command name `is_comm` accepts running under this session's pane?

    See _pane_find_process for why the process table is walked.
    """
    return _pane_find_process(name, is_comm) is not None


def _pane_query(name: str, fmt: str) -> str | None:
    """One tmux format string for this session's pane; None on any failure."""
    try:
        result = subprocess.run(
            ["tmux", "display-message", "-p", "-t", name, fmt],
            capture_output=True, text=True, timeout=_TMUX_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        logger.warning("tmux %s query timed out for %s", fmt, name)
        return None
    if result.returncode != 0:
        return None
    return (result.stdout or "").strip() or None


def _pane_find_process(name: str, is_comm: Callable[[str], bool]) -> str | None:
    """Pid of the first process `is_comm` accepts at or under this session's pane, else None.

    pane_command() alone is not enough. tmux reports the foreground process
    *group leader*, and when claude shares a process group with the bash that
    launched it that leader is bash -- so a live Claude session reads as a
    shell. Ten sessions were refused this way before this existed.

    None on any uncertainty: a failed query is not evidence that Claude is
    there, and the caller falls back to judging by the pane command alone,
    which is what it did before.
    """
    pane_pid = _pane_query(name, "#{pane_pid}")
    if not pane_pid or not pane_pid.isdigit():
        return None
    return _find_in_tree(name, pane_pid, is_comm)


def _find_in_tree(name: str, pane_pid: str, is_comm: Callable[[str], bool]) -> str | None:
    try:
        # The whole process table once, then walk down from the pane: launched
        # through a wrapper (uv, a shell function), claude is a grandchild
        # rather than a direct child.
        table = subprocess.run(
            ["ps", "-eo", "pid=,ppid=,comm="],
            capture_output=True, text=True, timeout=_TMUX_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        logger.warning("ps query timed out for %s", name)
        return None
    if table.returncode != 0:
        return None

    children: dict[str, list[tuple[str, str]]] = {}
    for line in (table.stdout or "").splitlines():
        parts = line.split(None, 2)
        if len(parts) != 3:
            continue
        pid, ppid, comm = parts
        # The pane's own process counts too: `tmux new-session codex` has no
        # shell above it, and the agent IS the pane's root.
        if pid == pane_pid and is_comm(comm.strip()):
            return pid
        children.setdefault(ppid, []).append((pid, comm.strip()))

    # Exact command names: a 'claude-something' log tailer is not Claude.
    seen, stack = set(), [pane_pid]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        for pid, comm in children.get(current, ()):
            if is_comm(comm):
                return pid
            stack.append(pid)
    return None


def is_claude_comm(comm: str) -> bool:
    return comm in ("claude", "claude.exe")


def is_codex_comm(comm: str) -> bool:
    """'codex', or the musl build's binary name as the kernel cuts it to 15
    characters. Not every 'codex-*': codex-auth-chec is a different program."""
    return comm in ("codex", "codex-x86_64-un")


def pane_has_claude(name: str) -> bool:
    """Is a claude process running under this session's pane? (see _pane_has_process)"""
    return _pane_has_process(name, is_claude_comm)


def pane_has_codex(name: str) -> bool:
    """Is Codex running under this pane?

    The pane command reads 'node' (the npm shim) and the real agent is the
    'codex' binary it spawns, so only the process tree can say.
    """
    return _pane_has_process(name, is_codex_comm)


def pane_codex(name: str) -> tuple[str, int] | None:
    """(tmux pane id, pid of the Codex under it), or None if either is unknown.

    Together they name the hook's state file (`<pane>.<pid>.json`), so a file
    written by some other process is never found.
    """
    info = (_pane_query(name, "#{pane_id} #{pane_pid}") or "").split()
    if len(info) != 2 or not info[1].isdigit():
        return None
    pid = _find_in_tree(name, info[1], is_codex_comm)
    return (info[0], int(pid)) if pid else None


def _tmux(argv: list[str], stdin_text: str | None = None) -> None:
    """Run a tmux command, raising on anything but success."""
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "timeout": _TMUX_TIMEOUT,
    }
    if stdin_text is not None:
        kwargs["input"] = stdin_text
    result = subprocess.run(argv, **kwargs)
    if result.returncode != 0:
        raise RuntimeError(
            f"tmux {' '.join(argv[1:3])} failed (rc={result.returncode}): "
            f"{(result.stderr or '').strip()}"
        )


def _validate(text: str) -> str:
    stripped = text.strip()
    if not stripped:
        raise ValueError("prompt is empty")
    size = len(text.encode("utf-8"))
    if size > MAX_PROMPT_BYTES:
        raise ValueError(
            f"prompt is {size} bytes, over the {MAX_PROMPT_BYTES} limit"
        )
    return stripped


# Characters Claude Code reads as a mode switch rather than as text: '!' opens
# the bash box, '#' the memory box. Both are consumed at keypress time, so they
# only work when they arrive alone -- see _send_lead_char.
_MODE_CHARS = ("!", "#")


def _send_lead_char(name: str, char: str) -> None:
    """Deliver a mode-switch character as its own keystroke.

    ``send-keys -t s '!cf' Enter`` reaches the pane as a single 4-byte read
    (verified against a raw-mode reader), and a TUI that reads stdin in chunks
    treats a multi-byte chunk as a paste -- inserted as literal text, with no
    keypress for the '!' to act on. So a phone typing '!cf' got the string
    '!cf' in the prompt box instead of the bash box.

    Sent on its own the character arrives in its own read and switches the mode.
    Consecutive send-keys calls do not coalesce in the pty (checked back to
    back, ~4ms apart), so this needs no delay.
    """
    _tmux(["tmux", "send-keys", "-t", name, "-l", char])


def send_prompt(name: str, text: str) -> bool:
    """Type `text` into the session and submit it.

    -> True once the text has left the input box, False if it is still
    sitting there after every Enter (the caller should say so rather than
    report a send). Raises ValueError for unusable input and RuntimeError if
    tmux refuses.
    """
    body = _validate(text)
    # Normalise line endings so CRLF from a browser textarea does not read as
    # two separate newlines further down.
    body = body.replace("\r\n", "\n").replace("\r", "\n")

    opened_a_box = False
    # Codex has no '!' or '#' mode: the character is text there, and stays in
    # the body so the retry's needle matches what the box shows.
    if body[0] in _MODE_CHARS and agent_of(name) != "codex":
        if len(body) == 1:
            raise ValueError("prompt is only a mode character")
        _send_lead_char(name, body[0])
        body = body[1:]
        opened_a_box = True

    try:
        # Text first, as a bracketed paste; Enter only once it has landed.
        #
        # This used to be one call -- `send-keys <text> Enter` -- which puts
        # the text and the Enter into the pane as a single burst. Claude Code
        # reads a burst as a paste, and a paste's Enter is part of the paste,
        # not a keypress: the text lands in the box and sits there. Measured on
        # fresh sessions: a 43-character prompt went through, 163 and 413
        # characters stayed in the box, 1013 became "[Pasted text #1]" and
        # stayed. The mode character below was split off for exactly this
        # reason; the Enter never was.
        #
        # The paste path also carries newlines and a leading '-' as data, so
        # there is one path now instead of two.
        _tmux(["tmux", "load-buffer", "-b", _BUFFER_NAME, "-"], stdin_text=body)
        _tmux(["tmux", "paste-buffer", "-b", _BUFFER_NAME, "-t", name, "-p", "-d"])
        return _submit_when_landed(name, body)
    except (RuntimeError, subprocess.TimeoutExpired):
        # The mode character already landed, so the session is sitting in an
        # open shell (or memory) box with nothing in it. Leaving it that way is
        # worse than the failed send: the NEXT prompt -- ordinary prose, no '!'
        # -- would be typed into that box and run as a shell command. Escape
        # closes it. Best effort; the original failure is what the caller needs
        # to hear.
        if opened_a_box:
            try:
                _tmux(["tmux", "send-keys", "-t", name, "Escape"])
            except Exception:
                logger.warning("could not close the mode box on %s after a failed send", name)
        raise


# How long to wait for pasted text to show in the box, and how many Enters to
# spend getting it out. The Enter is re-sent only while OUR text is still in
# the box -- never merely because the box is non-empty, since Claude Code puts
# a dim suggestion there after a submit and an Enter on that is not ours to
# send.
_LAND_TIMEOUT = 2.0
_LAND_POLL = 0.1
_ENTER_TRIES = 3
_ENTER_SETTLE = 0.6


def _capture(name: str) -> str | None:
    """The pane's visible screen, or None when tmux cannot be read."""
    try:
        out = subprocess.run(["tmux", "capture-pane", "-p", "-t", name],
                             capture_output=True, text=True, timeout=_TMUX_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout


def _box_text(name: str) -> str | None:
    """What sits between the input box's two rules, spaces removed.

    Spaces go because the box wraps a long line at its own width, and a
    needle taken from the text must still be found across the wrap.
    """
    screen = _capture(name)
    if screen is None:
        return None
    lines = screen.split("\n")
    if agent_of(name) == "codex":
        # The last composer glyph (› or ») starts the box. Submitted prompts
        # higher up on screen can start with the same character.
        box = input_index(lines)
        if box is None:
            return None
        # Stop at the footer: its first row shows the cwd, so a prompt that
        # ends in the cwd's tail would match it and look unsent.
        end = box_end_index(lines, box)
        if end is None:
            # A menu row ("› 1. Yes, proceed (y)") in an approval dialog also
            # starts with '›', but a dialog has no footer under it.
            return None
        inside = "".join(lines[box:end])[1:]
        return "".join(ch for ch in inside if not ch.isspace())
    # Retrying Enter after a picker opens could confirm the highlighted row.
    if claude_menu.active(screen):
        return None
    rules = [i for i, line in enumerate(lines) if line.startswith("\u2500\u2500\u2500\u2500\u2500")]
    if len(rules) < 2:
        return None
    inside = "".join(lines[rules[-2] + 1:rules[-1]])
    return "".join(ch for ch in inside.replace("\u276f", "") if not ch.isspace())


def _still_ours(box: str | None, needle: str, strict: bool = False) -> bool:
    """Is the text we pasted still waiting in the box?

    `strict` is for Codex, whose empty box shows "Ask Codex to do anything": a
    short needle ("y", "do") is inside that, so a prompt of fewer than 12
    characters must be the whole box and a longer one must end it.

    A long paste is shown collapsed, as "[Pasted text #1 +N lines]", so the
    words themselves are not on screen; that marker counts as ours too.
    """
    if not box:
        return False
    # Codex's marker is "[Pasted Content 1921 chars]".
    if strict:
        found = box == needle or (len(needle) >= 12 and box.endswith(needle))
    else:
        found = needle and needle in box
    return found or "[Pastedtext" in box or "[PastedContent" in box


def _submit_when_landed(name: str, body: str) -> bool:
    needle = "".join(ch for ch in body if not ch.isspace())[-12:]
    strict = agent_of(name) == "codex"
    deadline = time.monotonic() + _LAND_TIMEOUT
    while time.monotonic() < deadline:
        if _still_ours(_box_text(name), needle, strict):
            break
        time.sleep(_LAND_POLL)
    else:
        # Preserve the timeout fallback for an unreadable pane. A chooser
        # that appeared after the readiness check would consume this Enter.
        if not strict and claude_menu.active(_capture(name) or ""):
            return False
    for _ in range(_ENTER_TRIES):
        _tmux(["tmux", "send-keys", "-t", name, "Enter"])
        time.sleep(_ENTER_SETTLE)
        if not _still_ours(_box_text(name), needle, strict):
            return True
    logger.warning("prompt to %s is still in the input box after %d Enters",
                   name, _ENTER_TRIES)
    return False


# How long the free-text field gets to open after its digit, and to show the
# pasted answer.
_FIELD_TIMEOUT = 2.0
_FIELD_POLL = 0.1


def _wait_for(name: str, ok) -> bool:
    deadline = time.monotonic() + _FIELD_TIMEOUT
    while True:
        if ok(_capture(name)):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(_FIELD_POLL)


def send_free_text(name: str, text: str, row: int, focused: bool) -> bool:
    """Answer an AskUserQuestion chooser through its "Type something." field.

    `row` and `focused` come from session_readiness.free_text_row. Checked
    against a live pane: the row's digit opens the field, a bracketed paste
    lands in it, and one Enter answers the question with the text verbatim.

    The field is a single line, so newlines become spaces. -> True once the
    answer has left the field. Raises RuntimeError if the field never opens:
    typing on regardless would put the text somewhere else.
    """
    body = re.sub(r"\s*\n\s*", " ",
                  _validate(text).replace("\r\n", "\n").replace("\r", "\n"))

    if not focused:
        # A digit sent to a field that is already open would be typed into it.
        _tmux(["tmux", "send-keys", "-t", name, str(row)])
        if not _wait_for(name, lambda s: free_text_row(s) == (row, True)):
            raise RuntimeError(f"the free-text field (row {row}) did not open")

    _tmux(["tmux", "load-buffer", "-b", _BUFFER_NAME, "-"], stdin_text=body)
    _tmux(["tmux", "paste-buffer", "-b", _BUFFER_NAME, "-t", name, "-p", "-d"])
    # Enter goes once, never retried: in a multi-question chooser a second
    # Enter would pick an option of the NEXT question.
    if not _wait_for(name, lambda s: claude_picker.field_contains(s, row, body)):
        return False
    _tmux(["tmux", "send-keys", "-t", name, "Enter"])
    time.sleep(_ENTER_SETTLE)

    after = _capture(name)
    return after is not None and not claude_picker.field_contains(after, row, body)


def is_shell_session(name: str) -> bool:
    """Was this session created as a bash-only session (the ``@ctb_shell``
    tmux user option, set by session_create.create_session)?

    False on any failure: an unmarked session is the common case, and a
    tmux hiccup must not be read as "this is a shell session" -- that
    would send the shell-mode text path (no readiness gate at all) to a
    session that was never meant to have it.
    """
    # No '=' exact-match prefix: verified against a live tmux 3.6a that
    # `show-options -t =NAME -qv @ctb_shell` comes back empty for a session
    # that was marked (via plain `-t NAME`) and plainly carries the option --
    # `show-options -t NAME` (no '=') sees it correctly. Session names here
    # are exact and unique, so the prefix buys nothing and costs this.
    try:
        result = subprocess.run(
            ["tmux", "show-options", "-t", name, "-qv", "@ctb_shell"],
            capture_output=True, text=True, timeout=_TMUX_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        logger.warning("tmux show-options timed out for %s", name)
        return False
    if result.returncode != 0:
        return False
    return (result.stdout or "").strip() == "1"


# The last successful scan, kept so a failed one does not have to answer
# "nothing is a shell session" -- which it is not entitled to say, having
# not actually looked. Module-level because the poller calls shell_sessions()
# fresh on every poll and the whole point is to remember across those calls.
_shell_sessions_cache: set[str] = set()


def shell_sessions(candidates: "list[str] | None" = None) -> set[str]:
    """Every tmux session name marked ``@ctb_shell`` -- one tmux call, for the
    poller, rather than a per-session query it would otherwise need to repeat
    on every session on every poll.

    Fails open on purpose, not closed: this set gates which sessions get
    screen-scraped and pushed about, and "assume nothing is a shell session"
    is the unsafe direction to guess in when the scan itself could not run.
    On failure this returns the last successful scan's set (sticky) unioned
    with every name in `candidates` that ends in ``_sh`` -- the suffix
    create_session always gives a shell session, so a session created during
    the very outage that broke the scan (and so missing from the sticky set)
    is still caught by its name alone. `candidates` is optional because not
    every caller has a session list in hand; omitting it only means that
    specific fallback does nothing, not that sticky stops working.
    """
    try:
        result = subprocess.run(
            ["tmux", "list-sessions", "-F", "#{session_name}\t#{@ctb_shell}"],
            capture_output=True, text=True, timeout=_TMUX_TIMEOUT,
        )
    except (subprocess.TimeoutExpired, OSError) as e:
        logger.warning("tmux list-sessions (shell marker scan) failed: %s", e)
        return _shell_sessions_fail_open(candidates)
    if result.returncode != 0:
        logger.warning("tmux list-sessions (shell marker scan) failed: rc=%d", result.returncode)
        return _shell_sessions_fail_open(candidates)
    out = set()
    for line in (result.stdout or "").splitlines():
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[1].strip() == "1":
            out.add(parts[0])
    _shell_sessions_cache.clear()
    _shell_sessions_cache.update(out)
    return out


def _shell_sessions_fail_open(candidates: "list[str] | None") -> set[str]:
    out = set(_shell_sessions_cache)
    if candidates:
        out.update(name for name in candidates if name.endswith("_sh"))
    return out


# tmux applies its own command-line splitting to a `send-keys -l` argument
# even though -l means "literal" and the text arrives double-dashed: verified
# against a live tmux 3.6a, `send-keys -l -- 'abc;'` reaches the pane as
# 'abc', and 'p;;' as 'p;' -- the LAST ';' of a trailing run is silently
# eaten, every time, however many there are. A ';' anywhere but at the very
# end ('x;y') is unaffected. Sent as its own keystroke -- `-H 3b`, hex for
# ';' -- instead of as text tmux's parser can see as chainable, it survives.
_TRAILING_SEMICOLONS = re.compile(r";+$")


def send_shell_line(name: str, text: str) -> None:
    """Type `text` into a bash-only session's pane and press Enter.

    Deliberately not send_prompt: there is no readiness gate (the caller --
    session_prompt's shell path -- already decided this pane is safe to
    type into), no mode-character handling, and no bracketed paste. A tmux
    buffer (load-buffer/paste-buffer) outlives the call it is used in and
    this path exists specifically for secrets, so the text never touches
    one -- ``send-keys -l`` types it as literal keystrokes instead.

    ``--`` ends tmux's own option parsing so a line starting with '-'
    (a flag-shaped password) is not read as one. See _TRAILING_SEMICOLONS
    for why a trailing ';' run is split off and sent separately.

    Raises RuntimeError on any tmux failure, including a timeout or a
    missing tmux binary -- caught here specifically so the error never
    carries `text` (a password, an API key) in its message or a log line.
    """
    if len(text.encode("utf-8")) > MAX_SHELL_LINE_BYTES:
        raise ValueError(f"shell line is over the {MAX_SHELL_LINE_BYTES} byte limit")
    trailing = _TRAILING_SEMICOLONS.search(text)
    body = text[:trailing.start()] if trailing else text
    semicolons = len(trailing.group()) if trailing else 0

    try:
        if body:
            _tmux(["tmux", "send-keys", "-t", name, "-l", "--", body])
        for _ in range(semicolons):
            _tmux(["tmux", "send-keys", "-t", name, "-H", "3b"])
        _tmux(["tmux", "send-keys", "-t", name, "Enter"])
    except (subprocess.TimeoutExpired, OSError) as e:
        logger.warning("send_shell_line to %s failed: %s", name, type(e).__name__)
        raise RuntimeError(f"tmux send-keys to {name} failed") from None


def send_interrupt(name: str) -> None:
    """Send ESC -- the same key the bot's /stop uses to halt Claude."""
    _tmux(["tmux", "send-keys", "-t", name, "Escape"])

# Keys the dashboard may send. An allowlist, not an escape hatch: this endpoint
# exists to answer Claude's permission prompts (y/n, numbered choices, arrow
# selection) from a phone. It skips send_prompt's readiness gate on purpose
# (see session_key's docstring), so arbitrary key sequences would be a way to
# type commands into a bare shell that gate would otherwise have refused.
ALLOWED_KEYS = frozenset({
    "Enter", "Escape", "Tab", "Space", "BSpace",
    "Up", "Down", "Left", "Right",
    "y", "n", "Y", "N",
    "1", "2", "3", "4", "5", "6", "7", "8", "9",
    "C-c",
    # Clearing the input line. Ctrl+U is the edit, not the interrupt: verified
    # against a live Claude Code pane with a Bash tool call in flight -- the
    # queued text vanished, the pane offered "Ctrl+Y to paste deleted text",
    # and the command ran to completion. Escape-Escape rewinds the
    # conversation and Ctrl+C interrupts the work; neither is what "clear what
    # I was typing" should cost.
    "C-u",
    # Codex 0.176's answer view for queued questions (2026-12-14): Shift+Left
    # opens it and steps to the next question, Shift+Right returns to the main
    # prompt, Ctrl+] skips a question. Esc is deliberately not here for this
    # view: it does not close it, and with a turn running it interrupts the work.
    "S-Left", "S-Right", "C-]",
})


def send_key(name: str, key: str) -> None:
    """Send a single key from ALLOWED_KEYS to the session.

    Raises ValueError for anything outside the allowlist.
    """
    if key not in ALLOWED_KEYS:
        raise ValueError(f"key {key!r} is not in the allowlist")
    _tmux(["tmux", "send-keys", "-t", name, key])
