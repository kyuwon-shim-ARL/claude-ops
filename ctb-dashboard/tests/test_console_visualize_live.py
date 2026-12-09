"""Codex's "Visualization unavailable on this device." becomes a button.

The pane cannot draw a `visualize{...}` block; the console can, in a sandboxed
iframe. The Nth placeholder from the END of the visible text is the Nth ref
from the end of the rollout. The original line is hidden, not deleted, so line
numbers, find and copy still have it.
"""

import pytest

import live_board
from live_board import _session, open_board

PH = "Visualization unavailable on this device."
REFS = [
    {"id": "aaaaaaaaaaaa", "path": "/x/one.html", "title": "", "mode": ""},
    {"id": "bbbbbbbbbbbb", "path": "/x/two.html", "title": "", "mode": "wide"},
    {"id": "cccccccccccc", "path": "/x/three.html", "title": "", "mode": ""},
]
LOG = "\n".join(["• 첫 답변", PH, "중간 글", "   " + PH + "  ", "끝 글", "› "])


@pytest.fixture
def board():
    saved = live_board.SESSIONS
    live_board.SESSIONS = [_session("codex_demo", state="idle"), _session("claude_alpha", state="idle")]
    try:
        with open_board() as page:
            page.ctb_log = LOG
            page.ctb_visuals = REFS
            yield page
    finally:
        live_board.SESSIONS = saved


def open_console(page, name="codex_demo"):
    page.evaluate("n => window.ctbConsole.open(n)", name)
    page.wait_for_selector("#ctb-console", state="visible")
    page.wait_for_selector("#ctb-console [data-vis]", timeout=4000) if name.startswith("codex") else page.wait_for_timeout(400)


def buttons(page):
    return page.evaluate(
        "() => [...document.querySelectorAll('#ctb-console [data-vis]')].map(b => [b.getAttribute('data-vis'), b.textContent.trim()])")


def test_placeholders_become_buttons_aligned_from_the_end(board):
    open_console(board)
    # Two placeholders, three refs: the last two refs, in order.
    assert buttons(board) == [["bbbbbbbbbbbb", "📊 시각화 열기"], ["cccccccccccc", "📊 시각화 열기"]]


def test_original_lines_are_hidden_not_deleted(board):
    open_console(board)
    got = board.evaluate(
        "() => [...document.querySelectorAll('#ctb-console [data-line]')]"
        ".filter(n => n.textContent.includes('Visualization unavailable'))"
        ".map(n => [n.style.display, n.hasAttribute('data-vis-src')])")
    assert got == [["none", True], ["none", True]]
    assert board.evaluate("() => window.ctbConsole._state.lines.length") == 6


def test_tap_opens_a_sandboxed_iframe_and_close_removes_it(board):
    open_console(board)
    board.click("#ctb-console [data-vis='cccccccccccc']")
    board.wait_for_selector("#ctb-console iframe[data-vis-frame]")
    got = board.evaluate(
        "() => { const f = document.querySelector('#ctb-console iframe[data-vis-frame]');"
        " return [f.getAttribute('src'), f.getAttribute('sandbox')]; }")
    assert got == ["/api/sessions/codex_demo/visualizations/cccccccccccc", "allow-scripts"]
    # The page really loads inside it.
    fr = [f for f in board.frames if f != board.main_frame][0]
    fr.wait_for_selector("#hi")
    board.click("#ctb-console [data-vis-close]")
    assert board.query_selector("#ctb-console iframe[data-vis-frame]") is None


def test_escape_closes_the_sheet_before_the_console(board):
    open_console(board)
    board.click("#ctb-console [data-vis='bbbbbbbbbbbb']")
    board.wait_for_selector("#ctb-console iframe[data-vis-frame]")
    board.keyboard.press("Escape")
    assert board.query_selector("#ctb-console iframe[data-vis-frame]") is None
    assert board.evaluate("() => window.ctbConsole.isOpen()")


def test_claude_sessions_never_get_buttons(board):
    board.ctb_log = LOG
    board.evaluate("n => window.ctbConsole.open(n)", "claude_alpha")
    board.wait_for_timeout(600)
    assert buttons(board) == []
    assert not any("/visualizations" in u for u in board.ctb_requests)


def test_no_refs_leaves_the_placeholder_text(board):
    board.ctb_visuals = []
    board.evaluate("n => window.ctbConsole.open(n)", "codex_demo")
    board.wait_for_timeout(600)
    assert buttons(board) == []
    got = board.evaluate(
        "() => [...document.querySelectorAll('#ctb-console [data-line]')].filter(n => n.style.display === 'none').length")
    assert got == 0


def test_sheet_is_full_width_on_a_phone(board):
    board.set_viewport_size({"width": 390, "height": 844})
    open_console(board)
    board.click("#ctb-console [data-vis='cccccccccccc']")
    board.wait_for_selector("#ctb-console iframe[data-vis-frame]")
    r = board.evaluate(
        "() => { const f = document.querySelector('#ctb-console iframe[data-vis-frame]').getBoundingClientRect();"
        " const c = document.querySelector('#ctb-console [data-vis-close]').getBoundingClientRect();"
        " return [f.left, f.right, f.top, f.bottom, c.left, c.right, c.top, c.bottom, innerWidth, innerHeight]; }")
    fl, fr_, ft, fb, cl, cr, ct, cb, w, h = r
    assert fl <= 12 and fr_ >= w - 12 and fb <= h
    assert cl >= 0 and cr <= w and ct >= 0 and cb <= ft + 60
    assert cr - cl >= 40 and cb - ct >= 40
