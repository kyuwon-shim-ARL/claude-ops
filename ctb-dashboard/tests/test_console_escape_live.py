"""👀 N: how many times a session waiting on you was opened and left alone.

The habit this makes visible: an answer is hard to follow, so the reader
scrolls through it, says nothing, and moves on to another session. It only
shows the count -- what to do about it is the reader's call, so nothing here
suggests, interrupts or offers anything.

A pass is a visit of at least eight seconds to a session that is not busy,
ending (a switch, or closing the console) without a keystroke in the box, a
send or a key. The session's chip and card wear its passes since it last
changed state, louder as they grow.
"""

import time

import pytest

import live_board
from live_board import _session, open_board


@pytest.fixture
def board():
    saved = live_board.SESSIONS, live_board.QUADS
    live_board.SESSIONS = [
        _session("claude_alpha", state="working"),
        _session("claude_read", state="idle"),
        _session("claude_next", state="idle"),
        _session("claude_busy", state="working"),
        _session("claude_free", state="idle"),
        _session("claude_free2", state="idle"),
    ]
    # Priority: claude_read (#1) is more important than claude_next (#2);
    # claude_free is not queued at all.
    live_board.QUADS = {"Q1": [], "Q2": [], "Q3": [], "Q4": [],
                        "queue": ["claude_read", "claude_next"]}
    try:
        with open_board() as page:
            page.evaluate("() => { try { localStorage.removeItem('ctb_passes'); } catch (e) {} }")
            yield page
    finally:
        live_board.SESSIONS, live_board.QUADS = saved


def open_console(page, name):
    page.evaluate("n => window.ctbConsole.open(n)", name)
    page.wait_for_selector("#ctb-console", state="visible")
    page.wait_for_timeout(150)


def stay(page, ms):
    """Move the visit's start back, so the dwell is real without waiting."""
    page.evaluate("ms => window.ctbConsole._backdateVisit(ms)", ms)


def switch(page, name):
    page.evaluate("n => window.ctbConsole.open(n)", name)
    page.wait_for_timeout(150)


def pass_by(page, name="claude_read", ms=10_000):
    open_console(page, name)
    stay(page, ms)
    switch(page, "claude_next" if name != "claude_next" else "claude_read")


def skips(page, where, name="claude_read"):
    sel = {"chip": '#ctb-console [data-switch-session="%s"] .ctb-skip' % name,
           "card": '[data-session-name="%s"] .ctb-skip' % name}[where]
    return page.evaluate(
        "s => { const b = document.querySelector(s);"
        " return b && b.style.display !== 'none'"
        " ? [b.getAttribute('data-skip'), b.textContent] : null; }", sel)


def test_every_silent_visit_adds_to_the_sessions_count(board):
    pass_by(board)
    assert skips(board, "chip") == ["1", "\U0001f440 1"]
    pass_by(board)
    assert skips(board, "chip") == ["2", "\U0001f440 2"]
    pass_by(board)
    pass_by(board)
    # Red from the third time on; the number keeps counting.
    assert skips(board, "chip") == ["3", "\U0001f440 4"]
    assert skips(board, "card")[1] == "\U0001f440 4"


def test_closing_the_console_counts_too(board):
    open_console(board, "claude_read")
    stay(board, 10_000)
    board.evaluate("() => window.ctbConsole.close()")
    board.wait_for_timeout(100)
    assert skips(board, "card")[0] == "1"


@pytest.mark.parametrize("why", ["short", "typed", "key", "busy"])
def test_not_a_pass(board, why):
    name = "claude_busy" if why == "busy" else "claude_read"
    open_console(board, name)
    if why == "typed":
        board.fill("#ctb-console textarea", "음")
    if why == "key":
        board.evaluate("() => window.ctbConsole._sendKey('y')")
    stay(board, 2_000 if why == "short" else 10_000)
    switch(board, "claude_next")
    assert skips(board, "card", name) is None


def test_it_only_shows_never_suggests(board):
    for _ in range(4):
        pass_by(board, ms=60_000)
    assert board.evaluate("() => document.getElementById('ctb-escape')") is None
    open_console(board, "claude_read")
    stay(board, 60_000)
    board.wait_for_timeout(100)
    assert board.get_attribute("#ctb-console textarea", "placeholder").startswith("지시 입력")


def test_the_count_starts_over_once_the_session_moves_on(board):
    pass_by(board)
    assert skips(board, "card")[0] == "1"
    # Answered (here: it goes to work and comes back), so its state clock
    # moves past every recorded pass.
    for sess in board.ctb_sessions:
        if sess["name"] == "claude_read":
            sess["updated_at"] = time.time() + 5
    board.ctb_set_state("claude_read", "working")
    board.ctb_set_state("claude_read", "idle")
    board.wait_for_timeout(150)
    assert skips(board, "card") is None


# --- only an escape to LOWER priority counts --------------------------------
# Moving up the queue mid-answer is intended; it is not a pass.

def pass_to(page, src, dst, ms=10_000):
    open_console(page, src)
    stay(page, ms)
    switch(page, dst)


def test_switching_to_a_higher_priority_session_is_not_a_pass(board):
    pass_to(board, "claude_next", "claude_read")      # #2 -> #1
    assert skips(board, "card", "claude_next") is None


def test_switching_to_a_lower_priority_session_is_a_pass(board):
    pass_to(board, "claude_read", "claude_next")      # #1 -> #2
    assert skips(board, "card", "claude_read")[0] == "1"


def test_switching_from_queued_to_unqueued_is_a_pass(board):
    pass_to(board, "claude_read", "claude_free")
    assert skips(board, "card", "claude_read")[0] == "1"


def test_switching_from_unqueued_to_queued_is_not_a_pass(board):
    pass_to(board, "claude_free", "claude_read")
    assert skips(board, "card", "claude_free") is None


def test_two_unqueued_sessions_count(board):
    pass_to(board, "claude_free", "claude_free2")
    assert skips(board, "card", "claude_free")[0] == "1"
