"""The focus toast names the session without its agent prefix -- codex too."""

import pytest

import live_board
from live_board import _session, open_board


@pytest.fixture
def board():
    saved = live_board.SESSIONS
    live_board.SESSIONS = [_session("claude_alpha"), _session("codex_demo")]
    try:
        with open_board() as page:
            page.wait_for_function("Array.isArray(window.ctbSessionOrder) && window.ctbSessionOrder.length")
            yield page
    finally:
        live_board.SESSIONS = saved


@pytest.mark.parametrize("name,label", [("codex_demo", "Focused demo"), ("claude_alpha", "Focused alpha")])
def test_the_focus_toast_drops_the_agent_prefix(board, name, label):
    board.route("**/api/focus-session", lambda r: r.fulfill(
        status=200, content_type="application/json", body='{"status":"focused"}'))
    board.evaluate("name => focusSession(document.querySelector('.card, [data-session]') || document.body, name)", name)
    board.wait_for_function("l => document.body.innerText.includes(l)", arg=label)
    assert not board.evaluate("l => document.body.innerText.includes(l)", "Focused " + name)
