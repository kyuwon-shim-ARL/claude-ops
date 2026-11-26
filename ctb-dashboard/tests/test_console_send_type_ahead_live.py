"""Typing straight after Enter is not eaten by the send in flight.

User report 2026-11-26: Enter, then typing at once -- the new letters showed
up after the sent text, then vanished when the send landed. The box now
empties the moment Enter is pressed; a refused or failed send puts the text
back (ahead of anything typed since), so nothing is lost either way.
"""

import json

import pytest  # noqa: F401

from live_board import board  # noqa: F401  (fixture)

CONSOLE = "#ctb-console"
BOX = "#ctb-console textarea"


def open_console(page):
    page.evaluate("n => window.ctbConsole.open(n)", "claude_alpha")
    page.wait_for_selector(CONSOLE, state="visible")


def box(page):
    return page.eval_on_selector(BOX, "el => el.value")


def send_held(page, text):
    page.ctb_hold_prompts = []
    page.click(BOX)
    page.keyboard.type(text)
    page.keyboard.press("Enter")
    page.wait_for_function("() => true")
    for _ in range(50):
        if page.ctb_hold_prompts:
            break
        page.wait_for_timeout(50)
    assert page.ctb_hold_prompts, "the send never reached the server"


def test_the_box_empties_at_enter_and_keeps_what_is_typed_next(board):
    open_console(board)
    send_held(board, "first request")
    assert box(board) == ""
    board.keyboard.type("next")
    assert box(board) == "next"
    board.ctb_hold_prompts.pop().fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"ok": True, "submitted": True, "confirmed": True}))
    board.wait_for_timeout(300)
    assert box(board) == "next"


def test_a_refused_send_puts_the_text_back_ahead_of_new_typing(board):
    open_console(board)
    send_held(board, "first request")
    board.keyboard.type("next")
    board.ctb_hold_prompts.pop().fulfill(
        status=500, content_type="application/json", body="{}")
    board.wait_for_timeout(300)
    assert box(board) == "first request\nnext"


def test_a_refused_send_with_nothing_typed_restores_the_text(board):
    open_console(board)
    send_held(board, "first request")
    board.ctb_hold_prompts.pop().abort()
    board.wait_for_timeout(300)
    assert box(board) == "first request"
