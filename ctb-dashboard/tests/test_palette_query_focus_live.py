"""Typing in the session palette selects the best match, every keystroke.

The selection is held as a session name so that a state change between an
arrow press and Enter cannot swap the row under it. That same stickiness
used to apply to typing: the row picked by the first letter stayed selected
after the next letter re-ranked the list, so the highlight sat on the fifth
row while the best match was on top -- and Enter opened the wrong session.
"""
import pytest  # noqa: F401

from live_board import board  # noqa: F401  (fixture)
from test_state_legibility_live import open_console, open_palette

SELECTED = "[aria-selected='true']"


def _session(name):
    return {"name": name, "state": "idle", "updated_at": 0,
            "last_activity": 0, "work_context": ""}


def _selected(page):
    return page.eval_on_selector(SELECTED, "r => r.dataset.searchSession")


def _first_row(page):
    return page.eval_on_selector("[data-search-session]",
                                 "r => r.dataset.searchSession")


def _seed(page):
    # "ab-c" lists first; "abc" is only the better match once "c" is typed.
    page.ctb_sessions = [_session("claude_ab-c"), _session("claude_abc")]
    page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_timeout(200)


def test_the_next_letter_moves_the_selection_to_the_new_top(board):
    _seed(board)
    open_console(board, "claude_ab-c")
    open_palette(board)
    board.keyboard.type("ab")
    board.wait_for_timeout(80)
    assert _selected(board) == _first_row(board) == "claude_ab-c"
    board.keyboard.type("c")
    board.wait_for_timeout(80)
    assert _first_row(board) == "claude_abc"
    assert _selected(board) == "claude_abc"


def test_typing_after_an_arrow_goes_back_to_the_top(board):
    _seed(board)
    open_console(board, "claude_ab-c")
    open_palette(board)
    board.keyboard.type("ab")
    board.keyboard.press("ArrowDown")
    assert _selected(board) == "claude_abc"
    board.keyboard.press("Backspace")
    board.wait_for_timeout(80)
    assert _selected(board) == _first_row(board)


def test_enter_opens_the_top_match(board):
    _seed(board)
    open_console(board, "claude_ab-c")
    open_palette(board)
    board.keyboard.type("ab")
    board.wait_for_timeout(80)
    board.keyboard.type("c")
    board.wait_for_timeout(80)
    board.keyboard.press("Enter")
    board.wait_for_timeout(200)
    current = board.eval_on_selector(
        '#ctb-console [data-switch-session][aria-current="true"]',
        "c => c.dataset.switchSession")
    assert current == "claude_abc"
