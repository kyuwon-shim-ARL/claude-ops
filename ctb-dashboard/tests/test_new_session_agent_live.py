"""The new-session sheet lets you pick Codex, and says so in the request.

Driven in a real browser; the create POST is the board harness's mock, which
records each body in ``page.ctb_created``.
"""

import pytest  # noqa: F401

from live_board import board  # noqa: F401  (fixture)

SHEET = "#new-session-modal"
ROWS = "#new-session-projects [data-project]"
CODEX = SHEET + " [data-agent=codex]"
CLAUDE = SHEET + " [data-agent=claude]"


def open_sheet(page):
    page.keyboard.press("n")
    page.wait_for_selector(SHEET, state="visible")
    page.wait_for_selector(ROWS)


def pick_first(page):
    page.keyboard.press("Enter")           # the caret is in the search box


def press_start(page):
    page.click(SHEET + " button:has-text('세션 시작')")
    page.wait_for_selector(SHEET, state="hidden")


def test_picking_codex_sends_agent_codex(board):
    open_sheet(board)
    pick_first(board)
    assert "claude_atlas" in board.inner_text(SHEET)
    board.click(CODEX)
    assert "codex_atlas" in board.inner_text(SHEET)
    press_start(board)
    assert board.ctb_created == [{"project": "atlas", "agent": "codex"}]


def test_the_default_is_claude_and_the_request_says_nothing_of_agents(board):
    open_sheet(board)
    assert board.get_attribute(CLAUDE, "aria-pressed") == "true"
    assert board.get_attribute(CODEX, "aria-pressed") == "false"
    pick_first(board)
    press_start(board)
    assert board.ctb_created == [{"project": "atlas"}]


def test_codex_worktree_previews_a_codex_session_name(board):
    open_sheet(board)
    pick_first(board)
    board.click(CODEX)
    board.click(SHEET + " button:has-text('새로 만들기')")
    board.keyboard.type("refactor")
    assert "codex_atlas_wt_refactor" in board.inner_text(SHEET)
    board.keyboard.press("Enter")
    board.wait_for_selector(SHEET, state="hidden")
    assert board.ctb_created == [
        {"project": "atlas", "worktree": "refactor", "agent": "codex"}]


def test_bash_only_stands_the_toggle_down_and_sends_no_agent(board):
    open_sheet(board)
    pick_first(board)
    board.click(CODEX)
    board.check("#new-session-shell")
    assert board.is_disabled(CODEX)
    press_start(board)
    assert board.ctb_created == [{"project": "atlas", "shell": True}]
