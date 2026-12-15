"""The dashboard lands in the console, and the console can start a session.

The board is a data hub now; what the user does there is open the console and,
now and then, start a new session. So the page opens the console by itself
(queue #1, else the last session, else the first) and the console carries its
own "+ 새 세션". `?board` keeps the grid for anyone who wants it.
"""

import pytest

import live_board
from live_board import open_board

CON = "#ctb-console"


@pytest.fixture
def queue(monkeypatch):
    def put(names):
        q = dict(live_board.QUADS)
        q["queue"] = names
        monkeypatch.setattr(live_board, "QUADS", q)
    return put


def shown(page):
    return page.evaluate("() => window.ctbConsole._state.session")


def land_on(page, name):
    page.wait_for_function(
        "n => window.ctbConsole._state.session === n", arg=name, timeout=5000)


def test_lands_on_queue_number_one(queue):
    queue(["claude_delta", "claude_beta"])
    with open_board(land=True) as page:
        land_on(page, "claude_delta")


@pytest.mark.parametrize("on_wake", [False, True])
def test_phone_waits_for_the_live_queue_without_showing_cards(queue, on_wake):
    queue(["claude_gone", "claude_delta", "claude_beta"])
    with open_board(touch=True) as page:
        page.set_viewport_size({"width": 390, "height": 844})
        held = []
        page.route("**/api/pinned", lambda r: held.append(r), times=1)
        page.goto("http://ctb.test/")
        # A foreground refresh can publish sessions before the pin read returns.
        if on_wake:
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_selector('[data-session-name="claude_alpha"]', state='attached', timeout=2200)
        assert not page.is_visible('#grid') and not page.is_visible('#app-header')
        assert page.is_visible('#ctb-starting')
        assert shown(page) is None
        held[0].fulfill(json=live_board.QUADS)
        land_on(page, "claude_delta")
        assert not page.is_visible('#ctb-starting')
        assert page.is_visible(CON) and not page.ctb_keys
        page.evaluate("window.ctbConsole.close()")
        assert page.is_visible('#grid') and page.is_visible('#app-header')


def test_offline_pin_read_skips_cards_and_still_opens_a_remembered_session(monkeypatch):
    monkeypatch.setattr(live_board, 'PIN_READS_TO_FAIL', 5)
    with open_board(land=True, touch=True,
                    init="localStorage.setItem('ctb_last_session','claude_delta')") as page:
        page.wait_for_selector('[data-session-name]', state='attached')
        assert not page.is_visible('#grid')
        land_on(page, "claude_delta")
        assert page.is_visible(CON) and not page.is_visible('#ctb-starting')


def test_deep_link_beats_queue(queue):
    queue(["claude_delta"])
    with open_board(land=True, query="session=claude_beta") as page:
        land_on(page, "claude_beta")
        assert not page.is_visible('#ctb-starting')
        page.wait_for_timeout(600)
        assert shown(page) == "claude_beta"


def test_falls_back_to_last_session_then_first():
    with open_board(land=True) as page:
        land_on(page, "claude_alpha")           # nothing remembered: first
        page.evaluate("n => window.ctbConsole.open(n)", "claude_beta")
        assert page.evaluate("localStorage.getItem('ctb_last_session')") == "claude_beta"
    with open_board(land=True,
                    init="try{localStorage.setItem('ctb_last_session','claude_delta')}catch(e){}") as page:
        land_on(page, "claude_delta")
    with open_board(land=True,
                    init="try{localStorage.setItem('ctb_last_session','claude_gone')}catch(e){}") as page:
        land_on(page, "claude_alpha")           # remembered one has ended


def test_no_sessions_stays_on_board(monkeypatch):
    monkeypatch.setattr(live_board, "SESSIONS", [])
    with open_board(land=True) as page:
        page.wait_for_timeout(1500)
        assert shown(page) is None
        assert not page.is_visible(CON)
        assert page.is_visible('#btn-new-session') and not page.is_visible('#ctb-starting')


def test_board_query_disables_landing():
    with open_board() as page:
        page.wait_for_timeout(800)
        assert shown(page) is None
        assert page.is_visible('#grid') and not page.is_visible('#ctb-starting')


def test_lands_only_once(queue):
    queue(["claude_delta"])
    with open_board(land=True) as page:
        land_on(page, "claude_delta")
        page.evaluate("() => window.ctbConsole.close()")
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(800)
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(800)
        assert not page.is_visible(CON)


@pytest.mark.parametrize("w,h", [(390, 844), (1280, 800)])
def test_new_session_from_console(w, h):
    with open_board(land=True, touch=(w == 390)) as page:
        page.set_viewport_size({"width": w, "height": h})
        land_on(page, "claude_alpha")
        page.wait_for_timeout(300)
        if w == 390:
            page.click("%s .con-head-more" % CON)
        btn = page.locator("%s [data-new-session]" % CON)
        assert btn.is_visible()
        btn.click()
        page.wait_for_selector("#new-session-modal", state="visible")
        top = page.evaluate("""() => {
          const s = document.querySelector('#new-session-modal');
          const r = s.getBoundingClientRect();
          const hit = document.elementFromPoint(r.left + r.width / 2, r.top + 20);
          return s.contains(hit);
        }""")
        assert top
        page.screenshot(path="/tmp/claude-1004/-home-kyuwon-projects-claude-ops/"
                        "e2b8a794-4222-4d33-9c54-d28b0d82019c/scratchpad/"
                        + ("newsession-phone.png" if w == 390 else "newsession-desktop.png"))
