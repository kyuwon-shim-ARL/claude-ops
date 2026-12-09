"""10초만: do the thing for literally ten seconds, and you may stop.

Started only by pressing the button. Staying ten seconds on the same session
with the tab visible is a success and gets a loud, warm celebration; leaving
earlier just records how long it lasted, without a verdict. Time is driven
through `_advanceTen` where waiting for it would only slow the suite.
"""

import re

import pytest

import live_board
from live_board import _session, open_board

START = "#ctb-console [data-ten-start]"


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


def advance(page, n):
    page.evaluate("n => window.ctbConsole._advanceTen(n)", n)


def panel_text(page):
    return page.evaluate("() => (document.querySelector('[data-ten-panel]') || {innerText: ''}).innerText")


def recs(page, n=1):
    """The record POSTs are fire-and-forget from the page; wait for them to land."""
    for _ in range(40):
        if len(page.ctb_ten) >= n:
            break
        page.wait_for_timeout(50)
    return page.ctb_ten


def praise(page):
    return page.evaluate("() => window.ctbConsole._TEN_PRAISE")


def test_nothing_appears_on_its_own(board):
    open_console(board)
    board.wait_for_timeout(1500)
    assert board.query_selector("[data-ten-panel]") is None
    assert board.query_selector("[data-ten-cele]") is None
    assert board.ctb_ten == []


def test_press_starts_a_countdown_on_this_session(board):
    open_console(board)
    board.click(START)
    board.wait_for_selector("[data-ten-panel]")
    assert board.get_attribute("[data-ten-panel]", "data-ten-remaining") == "10"
    advance(board, 3200)
    assert board.get_attribute("[data-ten-panel]", "data-ten-remaining") == "7"
    assert board.evaluate("() => window.ctbConsole._ten.session") == "claude_alpha"
    assert board.ctb_ten == []          # nothing is recorded until it ends


def test_success_is_exactly_at_ten_seconds(board):
    open_console(board)
    board.click(START)
    advance(board, 9900)
    assert board.query_selector("[data-ten-cele]") is None
    assert board.ctb_ten == []
    advance(board, 100)
    board.wait_for_selector("[data-ten-cele]", timeout=1500)
    assert recs(board)[0]["completed"] is True


def test_ten_real_seconds_celebrates_and_records(board):
    open_console(board)
    board.click(START)
    board.wait_for_selector("[data-ten-cele]", timeout=14000)
    cele = board.evaluate("() => document.querySelector('[data-ten-cele]').innerText")
    assert "10초" in cele
    assert any(p in cele for p in praise(board))
    assert board.evaluate("() => window.ctbConsole._state.session") == "claude_alpha"
    rec = recs(board)[0]
    assert len(board.ctb_ten) == 1
    assert rec["completed"] is True and rec["lasted_s"] == 10
    assert rec["session"] == "claude_alpha" and rec["note"] == "" and rec["run"]
    # Dismissed on its own after a few seconds.
    board.wait_for_selector("[data-ten-cele]", state="detached", timeout=6000)
    assert "10초 기록됨" in panel_text(board)


def test_tap_dismisses_the_celebration(board):
    open_console(board)
    board.click(START)
    advance(board, 10000)
    board.wait_for_selector("[data-ten-cele]")
    board.click("[data-ten-cele]")
    assert board.query_selector("[data-ten-cele]") is None


def test_confetti_exists_normally(board):
    open_console(board)
    board.click(START)
    advance(board, 10000)
    board.wait_for_selector("[data-ten-cele]")
    assert board.evaluate("() => document.querySelectorAll('[data-ten-confetti]').length") >= 20


def test_reduced_motion_has_no_confetti_but_keeps_the_text(board):
    board.emulate_media(reduced_motion="reduce")
    open_console(board)
    board.click(START)
    advance(board, 10000)
    board.wait_for_selector("[data-ten-cele]")
    assert board.evaluate("() => document.querySelectorAll('[data-ten-confetti]').length") == 0
    assert "10초" in board.evaluate("() => document.querySelector('[data-ten-cele]').innerText")


def test_every_praise_line_allows_stopping_and_none_pushes_on(board):
    lines = praise(board)
    assert len(lines) >= 8 and len(set(lines)) == len(lines)
    for l in lines:
        assert not re.search(r"(계속|더 해|한 번 더|이어서|다음엔|내일)", l), l


def test_switching_session_at_six_seconds_records_six(board):
    open_console(board, "claude_alpha")
    board.click(START)
    advance(board, 6000)
    open_console(board, "claude_beta")
    rec = recs(board)[0]
    assert len(board.ctb_ten) == 1
    assert rec["lasted_s"] == 6 and rec["completed"] is False and rec["session"] == "claude_alpha"
    assert "6초 기록됨" in panel_text(board)
    assert board.query_selector("[data-ten-cele]") is None
    assert "실패" not in board.evaluate("() => document.body.innerText")
    # A later tick must not turn it into a success.
    advance(board, 20000)
    assert len(board.ctb_ten) == 1


def test_closing_the_console_early_records_it(board):
    open_console(board)
    board.click(START)
    advance(board, 4300)
    board.evaluate("() => window.ctbConsole.close()")
    assert [(r["lasted_s"], r["completed"]) for r in recs(board)] == [(4, False)]
    assert "4초 기록됨" in panel_text(board)


def test_hiding_the_tab_ends_it(board):
    open_console(board)
    board.click(START)
    advance(board, 2000)
    board.evaluate(
        "() => { Object.defineProperty(document, 'visibilityState', {get: () => 'hidden', configurable: true});"
        " Object.defineProperty(document, 'hidden', {get: () => true, configurable: true});"
        " document.dispatchEvent(new Event('visibilitychange')); }")
    assert [(r["lasted_s"], r["completed"]) for r in recs(board)] == [(2, False)]


def test_stop_button_records_neutrally(board):
    open_console(board)
    board.click(START)
    advance(board, 8500)
    board.click("[data-ten-stop]")
    assert [(r["lasted_s"], r["completed"]) for r in recs(board)] == [(8, False)]
    assert "8초 기록됨" in panel_text(board)
    assert "실패" not in board.evaluate("() => document.body.innerText")


def test_the_note_is_saved_under_the_same_run(board):
    open_console(board)
    board.click(START)
    board.click("[data-ten-note-toggle]")        # folded until asked for
    board.fill("[data-ten-note]", "하기 싫었다")      # typed during the countdown
    advance(board, 5000)
    board.click("[data-ten-stop]")
    assert recs(board)[0]["note"] == "하기 싫었다"
    board.fill("[data-ten-note]", "끝나고 나니 괜찮았다")
    board.click("[data-ten-save]")
    board.wait_for_function("() => window.ctbConsole._ten.saved === true")
    assert len(recs(board, 2)) == 2
    assert board.ctb_ten[1]["run"] == board.ctb_ten[0]["run"]
    assert board.ctb_ten[1]["note"] == "끝나고 나니 괜찮았다"
    assert board.ctb_ten[1]["lasted_s"] == 5


def test_history_lists_time_session_seconds_and_note(board):
    open_console(board)
    board.click(START)
    advance(board, 6000)
    board.click("[data-ten-note-toggle]")
    board.fill("[data-ten-note]", "피곤")
    board.click("[data-ten-stop]")
    board.click("[data-ten-save]")
    recs(board, 2)
    board.click("[data-ten-history]")
    board.wait_for_selector("[data-ten-row]")
    row = board.inner_text("[data-ten-row]")
    assert "claude_alpha" in row and "6초" in row and "피곤" in row
    assert re.search(r"\d\d:\d\d", row)


@pytest.mark.parametrize("w,h", [(390, 844), (1280, 800)])
def test_button_fits_in_the_composer_without_shrinking_the_box(board, w, h):
    board.set_viewport_size({"width": w, "height": h})
    board.wait_for_timeout(200)
    open_console(board)
    board.evaluate("() => window.ctbConsole._advanceGaze(200000)")
    # The worst real case: the mic key is there too (the harness has no mic).
    board.evaluate("() => document.querySelectorAll('#ctb-console .con-mic').forEach(m => m.style.display = 'inline-flex')")
    board.wait_for_timeout(300)
    L = board.evaluate(
        """() => {
          const R = e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
          const b = document.querySelector('#ctb-console [data-ten-start]');
          const g = document.querySelector('#ctb-console .ctb-gaze');
          const tools = document.querySelector('#ctb-console .con-keys-tools');
          return {b: R(b), inTools: tools.contains(b), g: R(g), input: R(document.querySelector('#ctb-console textarea')),
                  others: [...document.querySelectorAll('#ctb-console button')].filter(x => x !== b && x.offsetParent !== null).map(R),
                  w: innerWidth};
        }""")
    bl, bt, br, bb = L["b"]
    assert L["inTools"] and br - bl >= 36 and bb - bt >= 30
    assert bl >= 0 and br <= w
    for l, t, r, bo in L["others"] + [L["g"]]:
        assert br <= l or r <= bl or bb <= t or bo <= bt, (L["b"], [l, t, r, bo])
    with_btn = L["input"][2] - L["input"][0]
    board.evaluate("() => document.querySelector('#ctb-console [data-ten-start]').style.display = 'none'")
    board.wait_for_timeout(100)
    bare = board.evaluate("() => { const r = document.querySelector('#ctb-console textarea').getBoundingClientRect(); return r.width; }")
    # Phone: exactly as wide as without it. Desktop: one line, the box gives up
    # the key's own width and no more.
    assert abs(with_btn - bare) <= (1 if w == 390 else 80), (with_btn, bare)


@pytest.mark.parametrize("w,h", [(390, 844), (1280, 800)])
def test_panel_and_celebration_fit_the_screen(board, w, h):
    board.set_viewport_size({"width": w, "height": h})
    open_console(board)
    board.click(START)
    advance(board, 2000)

    def inside(sel):
        r = board.evaluate(
            "s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; }", sel)
        assert r[0] >= 0 and r[1] >= 0 and r[2] <= w and r[3] <= h, (sel, r)
    inside("[data-ten-panel]")
    advance(board, 9000)
    board.wait_for_selector("[data-ten-cele]")
    inside("[data-ten-cele] [data-ten-big]")
    assert board.evaluate("() => document.documentElement.scrollWidth <= innerWidth")


def test_note_is_folded_during_the_countdown_and_open_after(board):
    open_console(board)
    board.click(START)
    assert not board.is_visible("[data-ten-note]")
    board.click("[data-ten-note-toggle]")
    assert board.is_visible("[data-ten-note]")
    board.click("[data-ten-note-toggle]")
    assert not board.is_visible("[data-ten-note]")
    board.click("[data-ten-stop]")
    assert board.is_visible("[data-ten-note]")


@pytest.mark.parametrize("w,h", [(390, 844), (1280, 800)])
def test_the_composer_stays_usable_during_the_countdown(board, w, h):
    board.set_viewport_size({"width": w, "height": h})
    open_console(board)
    board.click(START)
    advance(board, 1000)
    board.wait_for_timeout(250)
    # Every composer control is on top at its centre: the strip covers none.
    hit = board.evaluate(
        """() => {
          const out = {};
          const probe = (name, e) => { const r = e.getBoundingClientRect();
            const t = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            out[name] = !!t && (t === e || e.contains(t)); };
          probe('input', document.querySelector('#ctb-console textarea'));
          document.querySelectorAll('#ctb-console .con-keys button').forEach((b, i) => {
            if (b.offsetParent !== null && getComputedStyle(b).pointerEvents !== 'none') probe('key' + i, b); });
          const p = document.querySelector('[data-ten-panel]').getBoundingClientRect();
          const row = document.querySelector('#ctb-console textarea').parentElement.getBoundingClientRect();
          out.above = p.bottom <= row.top + 1;
          // No other control (the y/n/1/2 tray included) sits under the strip.
          for (const b of document.querySelectorAll('#ctb-console button')) {
            if (b.offsetParent === null) continue;
            const r = b.getBoundingClientRect();
            if (r.width && r.height && r.top < p.bottom && r.bottom > p.top && r.left < p.right && r.right > p.left)
              out['covered ' + b.className + b.textContent.trim()] = false;
          }
          out.inside = p.left >= 0 && p.right <= innerWidth && p.top >= 0;
          return out;
        }""")
    assert all(hit.values()) and len(hit) >= 4, {k: v for k, v in hit.items() if not v}
    # Typing and sending are the point; neither ends the run.
    board.fill("#ctb-console textarea", "go")
    board.keyboard.press("Enter")
    board.wait_for_timeout(300)
    assert board.evaluate("() => window.ctbConsole._ten.running") is True
    assert board.ctb_ten == []
    advance(board, 9000)
    board.wait_for_selector("[data-ten-cele]")
    assert recs(board)[0]["completed"] is True
