"""멍 게이지: how long I have been just looking, without sending.

One clock per browser. It runs only while the console is open, the tab is
visible, the reader touched the page within the last minute and is not in
the middle of typing. A send or a key resets it; typing only pauses it, and
switching sessions leaves it alone. It is a display: nothing here suggests,
prompts or offers.

The fill and level thresholds are driven through `_advanceGaze` instead of
waiting five real minutes.
"""

import pytest

import live_board
from live_board import _session, open_board

FULL = 5 * 60 * 1000
WARN = 3 * 60 * 1000


@pytest.fixture
def board():
    saved = live_board.SESSIONS
    live_board.SESSIONS = [
        _session("claude_alpha", state="idle"),
        _session("claude_beta", state="idle"),
    ]
    try:
        with open_board() as page:
            page.evaluate("() => { try { localStorage.removeItem('ctb_gaze'); } catch (e) {} }")
            yield page
    finally:
        live_board.SESSIONS = saved


def open_console(page, name="claude_alpha"):
    page.evaluate("n => window.ctbConsole.open(n)", name)
    page.wait_for_selector("#ctb-console", state="visible")
    page.wait_for_timeout(150)


def ms(page):
    return page.evaluate("() => window.ctbConsole._gaze.ms")


def advance(page, n):
    page.evaluate("n => window.ctbConsole._advanceGaze(n)", n)


def shown(page, sel):
    return page.evaluate(
        "s => { const b = document.querySelector(s);"
        " return b && b.style.display !== 'none'"
        " ? [b.getAttribute('data-gaze-level'), b.getAttribute('data-gaze-fill'),"
        " b.textContent.trim()] : null; }", sel)


HEAD = "#ctb-console .ctb-gaze"
TOP = "#app-header .ctb-gaze"


def test_clock_runs_while_viewing_with_recent_interaction(board):
    open_console(board)
    board.wait_for_timeout(2600)
    assert 1500 <= ms(board) <= 3500


def test_clock_pauses_when_the_reader_is_away(board):
    open_console(board)
    board.evaluate("() => { window.ctbConsole._gaze.interactAt -= 61000; }")
    board.wait_for_timeout(300)
    before = ms(board)
    board.wait_for_timeout(1800)
    assert ms(board) == before
    # Touching the page again starts it moving.
    board.mouse.click(5, 5)
    board.wait_for_timeout(1800)
    assert ms(board) > before


def test_clock_pauses_while_typing(board):
    open_console(board)
    board.fill("#ctb-console textarea", "음")
    board.wait_for_timeout(300)
    before = ms(board)
    board.wait_for_timeout(1800)
    assert ms(board) == before
    board.evaluate("() => { window.ctbConsole._gaze.typedAt -= 16000; }")
    board.wait_for_timeout(1800)
    assert ms(board) > before


def test_clock_does_not_run_with_the_console_closed(board):
    open_console(board)
    board.evaluate("() => window.ctbConsole.close()")
    board.wait_for_timeout(200)
    before = ms(board)
    board.wait_for_timeout(1800)
    assert ms(board) == before


def test_send_resets(board):
    open_console(board)
    advance(board, 120_000)
    assert ms(board) >= 120_000
    board.fill("#ctb-console textarea", "go")
    board.keyboard.press("Enter")
    board.wait_for_timeout(100)
    assert ms(board) < 1500


def test_a_key_resets(board):
    open_console(board)
    advance(board, 120_000)
    board.evaluate("() => window.ctbConsole._sendKey('y')")
    assert ms(board) < 1500


def test_typing_alone_does_not_reset(board):
    open_console(board)
    advance(board, 120_000)
    board.fill("#ctb-console textarea", "음")
    assert ms(board) >= 120_000


def test_switching_sessions_does_not_reset(board):
    open_console(board, "claude_alpha")
    advance(board, 120_000)
    open_console(board, "claude_beta")
    assert ms(board) >= 120_000


@pytest.mark.parametrize("n,level,fill,text", [
    (0, "0", "0.00", "0:00"),
    (150_000, "0", "0.50", "2:30"),
    (WARN - 1000, "0", "0.60", "2:59"),
    (WARN, "1", "0.60", "3:00"),
    (FULL - 1000, "1", "1.00", "4:59"),
    (FULL, "2", "1.00", "5:00"),
    (3_900_000, "2", "1.00", "1h 05m"),
])
def test_level_fill_and_text(board, n, level, fill, text):
    open_console(board)
    board.evaluate("() => window.ctbConsole._gaze.ms = 0")
    advance(board, n)
    for sel in (HEAD, TOP):
        got = shown(board, sel)
        assert got is not None, sel
        assert got[0] == level and got[1] == fill, (sel, got)
        assert got[2].startswith(text), (sel, got)


def test_it_only_shows_never_suggests(board):
    open_console(board)
    advance(board, 10 * FULL)
    assert board.evaluate("() => document.querySelectorAll('#ctb-console .ctb-gaze [role=button], .ctb-gaze button').length") == 0
    assert board.get_attribute("#ctb-console textarea", "placeholder").startswith("지시 입력")


def test_it_survives_a_reload(board):
    open_console(board)
    advance(board, 200_000)
    board.wait_for_timeout(1200)       # a tick saves it
    board.reload()
    board.wait_for_selector('[data-session-name="claude_alpha"]')
    board.wait_for_timeout(300)
    assert board.evaluate("() => window.ctbConsole._gazeMs()") >= 200_000
    got = shown(board, TOP)
    assert got is not None and got[0] == "1"


def test_storage_throwing_does_not_break_the_console():
    init = ("const _g = Storage.prototype.getItem, _s = Storage.prototype.setItem;"
            "Storage.prototype.getItem = function (k) { if (k === 'ctb_gaze') throw new Error('x'); return _g.call(this, k); };"
            "Storage.prototype.setItem = function (k, v) { if (k === 'ctb_gaze') throw new Error('x'); return _s.call(this, k, v); };")
    saved = live_board.SESSIONS
    live_board.SESSIONS = [_session("claude_alpha", state="idle")]
    try:
        with open_board(init=init) as page:
            open_console(page)
            page.wait_for_timeout(1600)
            assert ms(page) > 0
            assert shown(page, HEAD) is not None
            page.evaluate("() => window.ctbConsole._sendKey('y')")
            assert ms(page) < 1500
    finally:
        live_board.SESSIONS = saved


def _layout(page):
    return page.evaluate(
        """() => {
          const R = e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
          const g = document.querySelector('#ctb-console .ctb-gaze');
          const row = document.querySelector('#ctb-console textarea').parentElement;
          const btns = [...document.querySelectorAll('#ctb-console button')]
            .filter(b => b.offsetParent !== null).map(R);
          return {g: R(g), input: R(document.querySelector('#ctb-console textarea')),
                  row: R(row), b: btns, w: innerWidth, h: innerHeight,
                  title: document.querySelector('#ctb-console header > div, #ctb-console > div').clientWidth};
        }""")


@pytest.mark.parametrize("w,h", [(390, 844), (1280, 800)])
def test_console_gauge_sits_in_the_composer_row(board, w, h):
    board.set_viewport_size({"width": w, "height": h})
    board.wait_for_timeout(200)
    open_console(board)
    advance(board, 200_000)
    board.wait_for_timeout(300)
    L = _layout(board)
    gl, gt, gr, gb = L["g"]
    assert gr - gl > 20 and gl >= 0 and gr <= w and gt >= 0 and gb <= h
    # Beside the send key, in the composer row -- not in the header.
    rl, rt, rr, rb = L["row"]
    assert rt - 2 <= gt and gb <= rb + 2
    il, it, ir, ib = L["input"]
    # The box keeps the width it had without the gauge.
    board.evaluate("() => document.querySelectorAll('#ctb-console .ctb-gaze').forEach(n => n.style.display = 'none')")
    board.wait_for_timeout(100)
    bare = _layout(board)["input"]
    # Phone: the gauge rides its own row, so the box is exactly as wide as before.
    # Desktop: one line, the box gives up the gauge's width and no more.
    slack = 1 if w == 390 else 80
    assert abs((ir - il) - (bare[2] - bare[0])) <= slack
    assert (ir - il) >= (0.45 * (rr - rl) if w == 390 else 200)
    for l, t, r, b in L["b"]:
        assert gr <= l or r <= gl or gb <= t or b <= gt, (L["g"], [l, t, r, b])


def test_gauge_does_not_take_the_title_width(board):
    board.set_viewport_size({"width": 390, "height": 844})
    open_console(board)
    with_gauge = board.evaluate("() => window.ctbConsole._state && document.querySelector('#ctb-console').firstElementChild.firstElementChild.clientWidth")
    board.evaluate("() => document.querySelectorAll('#ctb-console .ctb-gaze').forEach(n => n.remove())")
    board.wait_for_timeout(100)
    without = board.evaluate("() => document.querySelector('#ctb-console').firstElementChild.firstElementChild.clientWidth")
    assert with_gauge == without


def test_board_top_bar_gauge_fits_on_a_phone(board):
    board.set_viewport_size({"width": 390, "height": 844})
    open_console(board)
    advance(board, 200_000)
    board.evaluate("() => window.ctbConsole.close()")
    board.wait_for_timeout(200)
    r = board.evaluate(
        "s => { const r = document.querySelector(s).getBoundingClientRect();"
        " return [r.left, r.right, r.width]; }", TOP)
    assert r[2] > 20 and r[0] >= 0 and r[1] <= 390
    over = board.evaluate(
        """() => {
          const g = document.querySelector('#app-header .ctb-gaze').getBoundingClientRect();
          return [...document.querySelectorAll('#app-header button, #app-header #badge-count, #app-header #conn-status')]
            .filter(b => b.offsetParent !== null).map(b => b.getBoundingClientRect())
            .filter(r => !(g.right <= r.left || r.right <= g.left || g.bottom <= r.top || r.bottom <= g.top)).length;
        }""")
    assert over == 0


def test_on_a_wide_screen_the_gauge_sits_on_the_keys_line(board):
    """Same top and bottom as the key beside it -- it used to centre itself on
    the taller composer row and float 11px above the keys."""
    board.set_viewport_size({"width": 1280, "height": 800})
    board.evaluate("n => window.ctbConsole.open(n)", "claude_alpha")
    board.wait_for_selector("#ctb-console [data-line]")
    board.wait_for_timeout(200)
    g, k = board.evaluate("""() => {
      const r = e => { const b = e.getBoundingClientRect(); return [b.top, b.bottom]; };
      const g = document.querySelector('#ctb-console .ctb-gaze');
      return [r(g), r(document.querySelector('#ctb-console .con-clip'))];
    }""")
    assert abs(g[0] - k[0]) <= 1 and abs(g[1] - k[1]) <= 1, (g, k)
