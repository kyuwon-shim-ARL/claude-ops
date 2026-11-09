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


def test_a_live_codex_session_is_not_a_live_claude_session(board):
    """atlas has a codex session and no claude one: each agent sees its own."""
    board.ctb_projects = [
        {"name": "atlas", "is_git": True, "session_exists": False,
         "session": "claude_atlas",
         "codex_session": "codex_atlas", "codex_session_exists": True},
    ]
    open_sheet(board)
    tag = ROWS + " >> text=세션 있음"
    assert board.locator(tag).count() == 0
    pick_first(board)
    assert "이미 있는 세션" not in board.inner_text(SHEET)
    board.click(CODEX)
    assert board.locator(tag).count() == 1
    assert "이미 있는 세션" in board.inner_text(SHEET)
    board.click(CLAUDE)
    assert board.locator(tag).count() == 0
    assert "이미 있는 세션" not in board.inner_text(SHEET)


def test_the_sheet_always_opens_on_claude(board):
    """"n, Enter" must mean Claude, whatever the last sheet was left on."""
    open_sheet(board)
    board.click(CODEX)
    board.keyboard.press("Escape")
    board.wait_for_selector(SHEET, state="hidden")
    open_sheet(board)
    assert board.get_attribute(CLAUDE, "aria-pressed") == "true"
    pick_first(board)
    press_start(board)
    assert board.ctb_created == [{"project": "atlas"}]


def test_bash_only_stands_the_toggle_down_and_sends_no_agent(board):
    open_sheet(board)
    pick_first(board)
    board.click(CODEX)
    board.check("#new-session-shell")
    assert board.is_disabled(CODEX)
    press_start(board)
    assert board.ctb_created == [{"project": "atlas", "shell": True}]
