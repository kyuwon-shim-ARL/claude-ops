"""What is picked in the new-session sheet is visible where the eye is.

User report 2026-11-26: after a click the search box still held only the
query, the picked row was a faint tint, and keyboard picking was hard to
follow. Picking now writes the name into the box (selected, so typing
replaces it), marks the row with a check, keeps the caret in the box, and a
hint line says what Enter will do next.
"""

import pytest  # noqa: F401

from live_board import board  # noqa: F401  (fixture)

SHEET = "#new-session-modal"
ROWS = "#new-session-projects [data-project]"
SEARCH = "#new-session-modal input[role=combobox]"


def open_sheet(page):
    page.keyboard.press("n")
    page.wait_for_selector(SHEET, state="visible")
    page.wait_for_selector(ROWS)


def search_state(page):
    return page.eval_on_selector(SEARCH, """el => ({
        value: el.value,
        focused: document.activeElement === el,
        selected: el.value.slice(el.selectionStart, el.selectionEnd)})""")


def row_text(page, name):
    return page.inner_text(f"#new-session-projects [data-project='{name}']")


def hint(page):
    return page.inner_text("#new-session-hint")


def test_a_click_writes_the_pick_into_the_box_and_keeps_the_caret_there(board):
    open_sheet(board)
    board.keyboard.type("bor")
    board.click("#new-session-projects [data-project='borealis']")
    s = search_state(board)
    assert s == {"value": "borealis", "focused": True, "selected": "borealis"}
    assert "✓" in row_text(board, "borealis")


def test_enter_writes_the_pick_into_the_box(board):
    open_sheet(board)
    board.keyboard.press("ArrowDown")
    board.keyboard.press("Enter")
    assert search_state(board)["value"] == "borealis"
    assert "✓" in row_text(board, "borealis")
    assert "✓" not in row_text(board, "atlas") if board.query_selector(
        "#new-session-projects [data-project='atlas']") else True


def test_typing_after_a_pick_replaces_it_and_searches_again(board):
    open_sheet(board)
    board.keyboard.press("Enter")                # atlas
    board.keyboard.type("bor")
    assert search_state(board)["value"] == "bor"
    names = board.eval_on_selector_all(ROWS, "els => els.map(e => e.dataset.project)")
    assert names == ["borealis"]


def test_the_hint_says_what_enter_does_next(board):
    open_sheet(board)
    assert "선택" in hint(board)
    board.keyboard.press("Enter")                # atlas picked
    h = hint(board)
    assert "atlas" in h and "시작" in h


def test_a_click_then_enter_starts_the_session(board):
    open_sheet(board)
    board.click("#new-session-projects [data-project='atlas']")
    board.keyboard.press("Enter")
    board.wait_for_selector(SHEET, state="hidden")
    assert "/api/sessions/create" in board.ctb_requests


def test_after_a_pick_the_whole_list_stays_for_the_arrows(board):
    open_sheet(board)
    board.keyboard.type("bor")
    board.keyboard.press("Enter")                # borealis picked
    names = board.eval_on_selector_all(ROWS, "els => els.map(e => e.dataset.project)")
    assert names == ["atlas", "borealis"]
    board.keyboard.press("ArrowUp")
    board.keyboard.press("Enter")                # atlas picked
    assert search_state(board)["value"] == "atlas"


def test_the_hint_follows_the_cursor_off_the_pick(board):
    open_sheet(board)
    board.keyboard.press("Enter")                # atlas picked
    board.keyboard.press("ArrowDown")            # cursor on borealis
    h = hint(board)
    assert "borealis" in h and "선택" in h and "시작" not in h
