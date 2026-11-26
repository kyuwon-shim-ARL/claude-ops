"""‹ › beside 전송 walk the rail one session at a time, like Ctrl+[ and ].

User request 2026-11-26: 다음 (>>o) jumps to the most important idle
session; these step to the neighbours. Send and 다음 are icon-only now, which
is where the room came from.
"""

import pytest  # noqa: F401

from live_board import board  # noqa: F401  (fixture)

CONSOLE = "#ctb-console"


def open_console(page, name):
    page.evaluate("n => window.ctbConsole.open(n)", name)
    page.wait_for_selector(CONSOLE, state="visible")


def current(page):
    return page.evaluate("window.ctbConsole._state.session")


def test_the_walk_keys_match_the_bracket_keys(board):
    open_console(board, "claude_alpha")
    board.keyboard.press("Control+]")
    by_key = current(board)
    assert by_key != "claude_alpha"
    board.keyboard.press("Control+[")
    assert current(board) == "claude_alpha"
    board.click("#ctb-console .con-walk-next")
    assert current(board) == by_key
    board.click("#ctb-console .con-walk-prev")
    assert current(board) == "claude_alpha"


def test_send_and_next_carry_no_words(board):
    open_console(board, "claude_alpha")
    for sel in (".con-send", ".con-next", ".con-walk-prev", ".con-walk-next"):
        text = board.inner_text("#ctb-console " + sel).strip()
        assert text == "", (sel, text)
