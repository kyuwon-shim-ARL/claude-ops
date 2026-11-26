"""A session picked from the palette is on screen, marked, in the rail.

User report 2026-11-26: after Ctrl+F found a session, the rail at the top
did not show it -- the chip was off the edge of a long rail, or missing --
so where the console now was had to be hunted for.
"""

import pytest  # noqa: F401

import live_board
from live_board import _session, open_board

CONSOLE = "#ctb-console"
NAMES = ["claude_s%02d" % i for i in range(1, 25)]


def chip_view(page, name):
    return page.evaluate(
        """n => {
          const strip = document.querySelector('#ctb-console .con-rail');
          const chip = strip && strip.querySelector('[data-switch-session="' + n + '"]');
          if (!chip) return null;
          const s = strip.getBoundingClientRect(), c = chip.getBoundingClientRect();
          return { current: chip.getAttribute('aria-current') === 'true',
                   inside: c.left >= s.left - 1 && c.right <= s.right + 1 };
        }""", name)


@pytest.mark.parametrize("width", [1280, 390])
@pytest.mark.parametrize("old", [False, True], ids=["recent", "filtered-out-by-age"])
def test_a_palette_pick_lands_in_view_on_the_rail(width, old):
    saved = live_board.SESSIONS
    live_board.SESSIONS = [_session("claude_alpha")] + [
        _session(n, age=30 * 86400 if (old and n == "claude_s22") else 60) for n in NAMES]
    try:
        with open_board() as page:
            page.set_viewport_size({"width": width, "height": 844})
            page.evaluate("n => window.ctbConsole.open(n)", NAMES[0])
            page.wait_for_selector(CONSOLE, state="visible")
            page.wait_for_timeout(300)
            page.evaluate("() => window.ctbConsole.openPalette()")
            page.keyboard.type("s22")
            page.keyboard.press("Enter")
            page.wait_for_timeout(400)
            assert page.evaluate("window.ctbConsole._state.session") == "claude_s22"
            assert chip_view(page, "claude_s22") == {"current": True, "inside": True}
    finally:
        live_board.SESSIONS = saved


@pytest.mark.parametrize("width", [1280, 390])
def test_a_pick_from_the_board_search_lands_in_view_on_the_rail(width):
    """The console closed: the board's own search opens it on the pick."""
    saved = live_board.SESSIONS
    live_board.SESSIONS = [_session("claude_alpha")] + [_session(n) for n in NAMES]
    try:
        with open_board() as page:
            page.set_viewport_size({"width": width, "height": 844})
            page.keyboard.press("Control+f")
            page.keyboard.type("s22")
            page.keyboard.press("Enter")
            page.wait_for_selector(CONSOLE, state="visible")
            page.wait_for_timeout(6500)          # past a board poll
            assert page.evaluate("window.ctbConsole._state.session") == "claude_s22"
            assert chip_view(page, "claude_s22") == {"current": True, "inside": True}
    finally:
        live_board.SESSIONS = saved


def test_on_a_phone_every_chip_shows_its_name():
    """Live 2026-11-26 at 390px: a chip read '#11 [blank] 유휴 —' -- the name
    was the part squeezed to nothing, so the picked session was on screen,
    marked, and still could not be found. The name now outlasts the rest."""
    saved = live_board.SESSIONS
    live_board.SESSIONS = [_session("claude_alpha")] + [
        _session("claude_generative-antibiotic-pa"), _session("codex_proposal"),
        _session("claude_abx-summary_wt_harness-pilot", state="waiting")]
    for x in live_board.SESSIONS:
        x["context_percent"] = 62
    try:
        with open_board() as page:
            page.set_viewport_size({"width": 390, "height": 844})
            page.evaluate("n => window.ctbConsole.open(n)", "codex_proposal")
            page.wait_for_selector(CONSOLE, state="visible")
            page.wait_for_timeout(300)
            widths = page.evaluate(
                "() => [...document.querySelectorAll('#ctb-console .con-rail [data-switch-session]')]"
                ".map(c => [c.getAttribute('data-switch-session'),"
                " c.querySelector('.con-chip-name').getBoundingClientRect().width,"
                " c.querySelector('.con-chip-name').scrollWidth])")
            for name, w, full in widths:
                assert w >= min(40, full - 1), (name, w, full)
            cur = [x for x in widths if x[0] == "codex_proposal"][0]
            assert cur[1] >= cur[2] - 1, cur          # "proposal" shown whole
    finally:
        live_board.SESSIONS = saved
