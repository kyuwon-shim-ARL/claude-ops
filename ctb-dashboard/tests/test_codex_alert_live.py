"""A codex card's `completed_at` is shown, but the in-page alert is fired for it
only when the state came from a hook: mid-answer a screen-read codex pane reads
IDLE (no status line is drawn), so "task complete" would beep in the middle of
a turn."""

import time

import pytest

import live_board
from live_board import _session, open_board


@pytest.fixture
def board():
    saved = live_board.SESSIONS, live_board.QUADS
    live_board.SESSIONS = [_session("claude_alpha"), _session("codex_demo")]
    live_board.QUADS = {"Q1": ["claude_alpha", "codex_demo"], "Q2": [], "Q3": [], "Q4": []}
    try:
        with open_board() as page:
            page.wait_for_function("Array.isArray(window.ctbSessionOrder) && window.ctbSessionOrder.length")
            yield page
    finally:
        live_board.SESSIONS, live_board.QUADS = saved


def _fired(page, sessions):
    return page.evaluate("""sessions => {
        const fired = [];
        const real = notifyCompletion;
        notifyCompletion = name => fired.push(name);
        notifEnabled = true;
        localStorage.removeItem(NOTIF_COOLDOWN_KEY);
        try { checkFreshPinned(sessions); } finally { notifyCompletion = real; }
        return fired;
    }""", sessions)


def _fresh(name, agent):
    return {"name": name, "agent": agent, "state": "idle", "completed_at": time.time() - 5}


def test_a_fresh_claude_completion_alerts_and_a_codex_one_does_not(board):
    assert _fired(board, [_fresh("claude_alpha", "claude")]) == ["claude_alpha"]
    assert _fired(board, [_fresh("codex_demo", "codex")]) == []


def test_a_codex_completion_read_from_a_hook_alerts(board):
    """A hook's Stop is exact, unlike the screen, so the guard lets it through."""
    hooked = {**_fresh("codex_demo", "codex"), "state_source": "hook"}
    assert _fired(board, [hooked]) == ["codex_demo"]
    screened = {**_fresh("codex_demo", "codex"), "state_source": "screen"}
    assert _fired(board, [screened]) == []
