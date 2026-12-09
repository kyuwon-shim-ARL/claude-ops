"""처리 순서 1~5: loud tokens, a blink on coming back, a nag while waiting.

The first five places in the queue wear a graded token on every surface
(board card, board queue row, console chip, console queue row). A top-five
session that goes from working back to something you have to act on gets an
arrival mark on whatever it sits on. The single most important session that
is waiting on you gets a nag level that rises with the wait, and the tab
title says so; nothing else nags, and the session you are looking at does
not nag at you.

Animations are switched off by the harness, so what is asserted is the state
the CSS animates from: data-rank, data-rank-arrive, data-rank-nag, the title.
"""

import pytest

import live_board
from live_board import _session, open_board

QUEUE = ["claude_one", "claude_two", "claude_three", "claude_four",
         "claude_five", "claude_six"]


@pytest.fixture
def board():
    saved = live_board.SESSIONS, live_board.QUADS
    live_board.SESSIONS = [
        _session("claude_one", state="working", age=30),
        # The head once #1 is busy: waited 11 minutes -> level 2.
        _session("claude_two", state="idle", age=11 * 60),
        # Waited far longer, but it is not the head: it must not nag.
        _session("claude_three", state="waiting", age=2 * 3600),
        _session("claude_four", state="idle", age=20),
        _session("claude_five", state="idle", age=20),
        _session("claude_six", state="idle", age=5 * 3600),
        _session("claude_free", state="idle", age=5 * 3600),
        # open_board() waits for this one's card.
        _session("claude_alpha", state="working"),
    ]
    live_board.QUADS = {"Q1": QUEUE + ["claude_free"], "Q2": [], "Q3": [],
                        "Q4": [], "queue": QUEUE}
    try:
        with open_board() as page:
            page.wait_for_selector('[data-session-name="claude_one"]')
            page.wait_for_timeout(200)
            yield page
    finally:
        live_board.SESSIONS, live_board.QUADS = saved


def card_rank(page, name):
    return page.evaluate(
        "n => { const b = document.querySelector("
        "'[data-session-name=\"' + n + '\"] [data-queue-badge]');"
        " return b ? b.getAttribute('data-rank') : 'none'; }", name)


def host_attr(page, sel, attr):
    return page.evaluate(
        "([s, a]) => { const h = document.querySelector(s);"
        " return h ? h.getAttribute(a) : 'missing'; }", [sel, attr])


def card_sel(name):
    return '[data-session-name="%s"]' % name


def open_console(page, name):
    page.evaluate("n => window.ctbConsole.open(n)", name)
    page.wait_for_selector("#ctb-console", state="visible")
    page.wait_for_timeout(150)


def test_top_five_wear_a_graded_token_and_sixth_does_not(board):
    for i, name in enumerate(QUEUE[:5], start=1):
        assert card_rank(board, name) == str(i), name
    assert card_rank(board, "claude_six") is None
    assert card_rank(board, "claude_free") == "none"
    # #1 is the solid token, not the old outline pill.
    bg = board.evaluate(
        "() => getComputedStyle(document.querySelector("
        "'[data-session-name=\"claude_one\"] [data-queue-badge]')).backgroundColor")
    assert bg == "rgb(79, 70, 229)"


def test_console_chip_and_queue_row_wear_the_same_token(board):
    open_console(board, "claude_free")
    board.evaluate("() => window.ctbConsole._el().qToggle.click()")
    board.wait_for_timeout(150)
    chip = board.evaluate(
        "() => Array.from(document.querySelectorAll("
        "'#ctb-console [data-switch-session] .ctb-rank'))"
        ".map(b => b.getAttribute('data-rank-name') + '=' + b.getAttribute('data-rank'))")
    assert "claude_one=1" in chip and "claude_five=5" in chip
    assert "claude_six=null" in chip
    row = board.evaluate(
        "() => Array.from(document.querySelectorAll("
        "'#ctb-console-queue .ctb-rank'))"
        ".map(b => b.getAttribute('data-rank'))")
    assert row[:6] == ["1", "2", "3", "4", "5", None]
    # The console's own .con-qnum colour must not win over the token.
    bg = board.evaluate(
        "() => getComputedStyle(document.querySelector("
        "'#ctb-console-queue .ctb-rank[data-rank=\"1\"]')).backgroundColor")
    assert bg == "rgb(79, 70, 229)"


def test_only_the_head_nags_and_the_title_names_it(board):
    # #1 is working, so #2 is the most important one waiting on you.
    assert host_attr(board, card_sel("claude_two"), "data-rank-nag") == "2"
    assert host_attr(board, card_sel("claude_three"), "data-rank-nag") is None
    assert host_attr(board, card_sel("claude_six"), "data-rank-nag") is None
    assert board.title().startswith("⏳ #2 two 11분")
    # The wait rides on the token of every waiting top-five session.
    wait = board.evaluate(
        "() => document.querySelector('[data-session-name=\"claude_three\"]"
        " [data-queue-badge]').getAttribute('data-rank-wait')")
    assert wait == "2시간"


def test_coming_back_from_work_blinks_and_takes_the_head(board):
    # Looking at another session, so the rail is on screen too: its chips are
    # patched in place, not rebuilt, so only the timer ends their blink.
    open_console(board, "claude_free")
    chip = '#ctb-console [data-switch-session="claude_one"]'
    assert host_attr(board, card_sel("claude_one"), "data-rank-arrive") is None
    board.ctb_set_state("claude_one", "idle")
    board.wait_for_timeout(200)
    assert host_attr(board, card_sel("claude_one"), "data-rank-arrive") == ""
    assert host_attr(board, chip, "data-rank-arrive") == ""
    # It is now the head, and has waited only seconds: no nag yet, and the
    # title no longer points at #2.
    assert host_attr(board, card_sel("claude_two"), "data-rank-nag") is None
    assert not board.title().startswith("⏳")
    # The blink is a moment, not a state -- and it must end on its own, not
    # because some later board render happened to repaint. Both outside ways
    # in are muted from here: the board's publication and its queue panel's
    # direct call.
    board.evaluate(
        "() => { const d = window.dispatchEvent.bind(window);"
        " window.dispatchEvent = e => e.type === 'ctb:sessions' || d(e);"
        " window.ctbPaintRanks = () => {}; }")
    board.wait_for_timeout(2700)
    assert host_attr(board, chip, "data-rank-arrive") is None


def test_a_session_already_idle_does_not_blink(board):
    board.ctb_set_state("claude_two", "waiting")
    board.wait_for_timeout(200)
    assert host_attr(board, card_sel("claude_two"), "data-rank-arrive") is None


def test_the_session_you_are_looking_at_does_not_nag(board):
    open_console(board, "claude_two")
    board.evaluate("() => window.ctbPaintRanks()")
    chip = '#ctb-console [data-switch-session="claude_two"]'
    assert host_attr(board, chip, "data-rank-nag") is None
    assert not board.title().startswith("⏳")
