"""Session navigation stays available when the reader or side panel has focus."""

from urllib.parse import urlsplit

import live_board
import pytest
from live_board import _session, open_board
from test_reading_live import turn

READER = "#ctb-reader .rd-scroll"
INPUT = ".con-input"
PANEL = "#ctb-artifacts"


@pytest.fixture
def page(monkeypatch):
    names = ["claude_alpha", "codex_alpha"] + [f"codex_lab{i}" for i in range(8)]
    sessions = [dict(_session(name, state="working" if i == 0 else "idle", age=i * 60),
                     path="/projects/" + name.split("_")[1]) for i, name in enumerate(names)]
    monkeypatch.setattr(live_board, "SESSIONS", sessions)
    monkeypatch.setattr(live_board, "QUADS", {"Q1": [names[0], names[4], names[6]],
                                             "Q2": [], "Q3": [], "Q4": [], "queue": [names[2]]})
    with open_board() as p:
        p.set_default_timeout(3500)
        row = turn("test", "파일 확인")
        detail = {**row, "html": "<p>완료</p>", "answer": "완료",
                  "context": {"request": "파일 확인", "answer": "완료"}}
        p.route("**/api/sessions/*/turns**", lambda r: r.fulfill(json=(
            {"turns": [row], "revision": "v"} if urlsplit(r.request.url).path.endswith("/turns")
            else detail)))
        p.route("**/api/sessions/*/artifacts**", lambda r: r.fulfill(json={
            "workspace": "alpha", "items": [], "fingerprint": "empty"}))
        p.set_viewport_size({"width": 1440, "height": 920})
        p.evaluate("window.ctbConsole.open('claude_alpha')")
        p.wait_for_selector(READER + " .rd-prose")
        p.wait_for_selector("#ctb-tab-artifacts")
        yield p
        assert not p.ctb_keys
        assert not any(url.endswith(("/key", "/prompt", "/answer-choice", "/delete")) for url in p.ctb_requests)


def rail(p):
    return p.locator("#ctb-console [data-switch-session]").evaluate_all(
        "nodes => nodes.map(b => b.dataset.switchSession)")


def current(p):
    return p.evaluate("window.ctbConsole._state.session")


@pytest.mark.parametrize("focus,chord", [
    ("reader", "Control+3"),
    ("toolbar", "Control+]"),
    ("requests", "Control+Backslash"),
    ("history-search", "Control+["),
    ("splitter", "Alt+2"),
    ("side-tab", "Alt+]"),
])
def test_session_navigation_works_after_focus_moves(page, focus, chord):
    p = page
    order = rail(p)
    assert order[:2] == ["claude_alpha", "codex_lab0"]
    p.fill(INPUT, "원래 세션 초안")
    if focus == "reader":
        p.click(READER + " .rd-prose p")
    elif focus == "toolbar":
        p.focus("[data-read-toggle]")
        p.keyboard.press("Enter")
    elif focus in ("requests", "history-search"):
        p.click("[data-open-requests]")
        if focus == "history-search":
            p.fill("#ctb-history-search", "파일")
    elif focus == "splitter":
        p.focus("#ctb-artifacts-grip")
    else:
        p.focus("#ctb-tab-artifacts")
    assert p.evaluate("document.activeElement.closest('#ctb-reader,#ctb-request-dock,#ctb-artifacts,"
                      "#ctb-artifacts-grip') !== null")
    target = {"Control+3": order[2], "Control+]": order[1], "Control+Backslash": order[1],
              "Control+[": order[-1], "Alt+2": order[1], "Alt+]": order[1]}[chord]
    p.keyboard.press(chord)
    assert current(p) == target, (focus, chord, current(p), order)
    assert p.input_value(INPUT) == ""
    p.wait_for_selector(READER + " .rd-prose")
    p.focus(READER)
    p.keyboard.press("Control+Tab")
    assert current(p) == "claude_alpha"
    assert p.input_value(INPUT) == "원래 세션 초안"


def test_shift_brackets_never_change_the_session(page):
    p = page
    p.focus("#ctb-tab-artifacts")
    for key in ("Control+Shift+]", "Control+Shift+["):
        p.keyboard.press(key)
        assert current(p) == "claude_alpha"
    p.click("[data-read-toggle]")
    assert not p.is_visible(READER)
    for key in ("Control+Shift+]", "Control+Shift+[", "Alt+Shift+]", "Alt+Shift+["):
        p.keyboard.press(key)
        assert current(p) == "claude_alpha", key
    # Nor open one from the board.
    p.evaluate("window.ctbConsole.close()")
    p.keyboard.press("Control+Shift+]")
    assert not current(p)


def test_peer_shortcut_switches_agent_in_place_with_independent_drafts(page):
    p = page
    p.fill(INPUT, "Claude 초안")
    p.focus(READER)
    p.keyboard.press("Control+Shift+Backslash")
    assert current(p) == "claude_alpha"
    p.keyboard.press("Control+Shift+Tab")
    assert current(p) == "codex_alpha"
    assert p.input_value(INPUT) == ""
    p.fill(INPUT, "Codex 초안")
    p.keyboard.press("Alt+Shift+Backslash")
    assert current(p) == "claude_alpha"
    assert p.input_value(INPUT) == "Claude 초안"
    p.keyboard.press("Control+Shift+Tab")
    assert current(p) == "codex_alpha"
    assert p.input_value(INPUT) == "Codex 초안"
    assert not any(path.endswith(("/peer", "/answer")) for path in p.ctb_requests)


def test_agent_switch_ignores_shell_sessions_on_either_side(page):
    p = page
    p.evaluate("window.ctbSessionAll.find(s => s.name === 'codex_alpha').shell = true")
    for name in ("claude_alpha", "codex_alpha"):
        p.evaluate("name => window.ctbConsole.open(name)", name)
        p.keyboard.press("Control+Shift+Tab")
        assert current(p) == name
    assert not any(path.endswith("/peer") for path in p.ctb_requests)


def test_queue_shortcut_is_independent_of_reader_and_panel_focus(page):
    p = page
    queue = p.locator("#ctb-console-queue")
    initial = queue.is_visible()
    p.focus(READER)
    p.keyboard.press("Control+Backquote")
    assert queue.is_visible() != initial
    p.click("[data-open-requests]")
    p.keyboard.press("Control+Backquote")
    assert queue.is_visible() == initial
    assert current(p) == "claude_alpha"


def test_side_draft_stays_with_its_session_and_local_keystrokes_stay_local(page):
    p = page
    p.click("[data-open-questions]")
    box = p.locator("#ctb-questions textarea:enabled")
    box.fill("질문 초안")
    box.press("Control+u")
    box.press("Shift+Tab")
    box.focus()
    box.press("Shift+Escape")
    assert current(p) == "claude_alpha"
    box.fill("질문 초안")
    box.press("Control+Shift+Tab")
    assert current(p) == "codex_alpha"
    p.click("[data-open-questions]")
    assert box.input_value() == ""
    box.press("Control+Tab")
    assert current(p) == "claude_alpha"
    p.wait_for_selector("#ctb-questions textarea:enabled")
    assert box.evaluate("b => b === document.activeElement")
    assert box.input_value() == "질문 초안"
    assert not any(path.endswith("/question") for path in p.ctb_requests)


def test_switches_are_ignored_for_composition_altgr_claimed_keys_and_repeated_agent_toggle(page):
    p = page
    p.focus(INPUT)
    p.evaluate("""() => {
      const send = opts => {
        const event = new KeyboardEvent('keydown', {bubbles:true, cancelable:true, ctrlKey:true, ...opts});
        if (opts.claim) event.preventDefault();
        document.activeElement.dispatchEvent(event);
      };
      send({key:'3', code:'Digit3', isComposing:true});
      send({key:']', code:'BracketRight', keyCode:229});
      send({key:'₩', code:'Backslash', altKey:true});
      send({key:'4', code:'Digit4', claim:true});
      send({key:'Tab', code:'Tab', shiftKey:true, repeat:true});
      send({key:'Tab', code:'Tab', shiftKey:true, isComposing:true});
      send({key:'Tab', code:'Tab', shiftKey:true, altKey:true});
    }""")
    assert current(p) == "claude_alpha"
    assert not any(path.endswith("/peer") for path in p.ctb_requests)


def test_all_nine_physical_digits_and_korean_backslash(page):
    p = page
    order = rail(p)
    for i in range(9, 0, -1):
        p.wait_for_selector(READER + " .rd-prose")
        p.focus(READER)
        p.keyboard.press("Control+" + str(i))
        assert current(p) == order[i-1]
    p.evaluate("""() => document.dispatchEvent(new KeyboardEvent('keydown', {
        code:'Backslash', key:'₩', altKey:true, shiftKey:true, bubbles:true, cancelable:true
    }))""")
    assert current(p) == "codex_alpha"
    p.evaluate("""() => document.dispatchEvent(new KeyboardEvent('keydown', {
        code:'Digit2', key:'™', altKey:true, bubbles:true, cancelable:true
    }))""")
    assert current(p) == order[1]
    p.evaluate("""() => document.dispatchEvent(new KeyboardEvent('keydown', {
        code:'Digit5', key:'[', altKey:true, bubbles:true, cancelable:true
    }))""")
    assert current(p) == order[4]


def test_macos_platform_uses_command_and_option_from_the_reader(page):
    p = page
    p.add_init_script("""Object.defineProperty(navigator, 'userAgentData', {value:{platform:'macOS'}})""")
    p.reload()
    p.wait_for_selector('[data-session-name="claude_alpha"]')
    p.evaluate("window.ctbConsole.open('claude_alpha')")
    p.wait_for_selector(READER + " .rd-prose")
    p.focus(READER)
    p.keyboard.press("Control+Shift+Tab")
    assert current(p) == "codex_alpha"
    p.keyboard.press("Alt+Shift+Backslash")
    assert current(p) == "claude_alpha"
    p.keyboard.press("Meta+2")
    assert current(p) == "codex_lab0"


def test_agent_key_uses_the_active_worktree_once_even_if_held(page):
    p = page
    calls = []
    source, dest = "codex_alpha_wt_docs", "claude_alpha_wt_docs"

    def reply(route):
        calls.append((route.request.method, urlsplit(route.request.url).path,
                      route.request.headers.get("x-ctb-secret")))
        route.fulfill(json={"session": dest, "status": "created"})

    p.route("**/api/sessions/*/peer", reply)
    p.evaluate("name => window.ctbConsole.open(name)", source)
    p.click("[data-open-requests]")
    p.keyboard.down("Control")
    p.keyboard.down("Shift")
    p.keyboard.down("Tab")
    p.wait_for_function("name => window.ctbConsole._state.session === name", arg=dest)
    p.keyboard.down("Tab")
    p.keyboard.up("Tab")
    p.keyboard.up("Shift")
    p.keyboard.up("Control")
    assert current(p) == dest
    assert calls == [("POST", f"/api/sessions/{source}/peer", "test-token")]


def test_overlay_switches_into_the_visible_session_and_restores_focus(page):
    p = page
    p.click("#ctb-artifacts-toggle")
    p.set_viewport_size({"width": 390, "height": 844})
    p.click("[data-open-requests]")
    p.wait_for_selector(PANEL + "[aria-modal=true]")
    p.keyboard.press("Control+Shift+Tab")
    assert current(p) == "codex_alpha"
    assert not p.is_visible(PANEL)
    assert p.locator(INPUT).evaluate("el => el === document.activeElement && !el.closest('[inert]')")


def test_model_dialog_blocks_session_and_peer_shortcuts(page):
    p = page
    p.evaluate("document.querySelector('#ctb-model-dialog').showModal()")
    for key in ("Control+3", "Control+]", "Control+Backslash", "Control+Shift+Tab"):
        p.keyboard.press(key)
        assert current(p) == "claude_alpha"
        assert p.is_visible("#ctb-model-dialog[open]")
    p.keyboard.press("Escape")
    p.keyboard.press("Control+Shift+Tab")
    assert current(p) == "codex_alpha"


def test_shortcuts_are_discoverable_in_tooltip_and_help(page):
    p = page
    switch = p.locator('[data-switch-agent="codex"]')
    assert "Ctrl+Shift+Tab" in switch.get_attribute("title")
    assert switch.get_attribute("aria-keyshortcuts") == "Control+Shift+Tab Alt+Shift+\\"
    for direction, key in (("prev", "["), ("next", "]")):
        button = p.locator(f"[data-read-{direction}]")
        assert "Ctrl+Shift+" + key in button.get_attribute("title")
        assert button.get_attribute("aria-keyshortcuts") == "Control+Shift+" + key
    p.focus(READER)
    p.keyboard.press("Shift+?")
    p.wait_for_selector('text=같은 폴더에서 Codex ↔ Claude 전환')
    assert "Ctrl+Shift+Tab" in p.inner_text("#con-help-panel")
    assert "Alt+Shift+\\" in p.inner_text("#con-help-panel")
    assert "Ctrl+/" in p.inner_text("#con-help-panel")
    assert "Ctrl+Shift+[" in p.inner_text("#con-help-panel")
    assert "Ctrl+Shift+]" in p.inner_text("#con-help-panel")
    p.keyboard.press("Control+/")
    assert not p.is_visible("#ctb-questions")
    p.keyboard.press("Control+Shift+Tab")
    assert current(p) == "claude_alpha"


def test_shortcut_help_opens_at_session_keys_and_fits_a_narrow_screen(page):
    p = page
    p.click("#ctb-artifacts-toggle")  # Keep the reader visible when narrowing the viewport.
    help_panel = p.locator("#con-help-panel")
    for width in (1440, 320):
        p.set_viewport_size({"width": width, "height": 740})
        p.focus(READER)
        p.keyboard.press("Shift+?")
        help_panel.wait_for()
        assert help_panel.evaluate("h => h.scrollTop === 0 && h.scrollWidth <= h.clientWidth")
        assert help_panel.evaluate("""h => {
            const agent = Array.from(h.querySelectorAll('kbd')).find(k => k.textContent.includes('Alt+Shift+\\\\'));
            return [h.querySelector('button'), agent].every(el => {
                const box = el.getBoundingClientRect(), panel = h.getBoundingClientRect();
                return box.top >= panel.top && box.bottom <= panel.bottom;
            });
        }""")
        help_panel.evaluate("h => h.scrollTop = h.scrollHeight")
        p.keyboard.press("Escape")
        assert current(p) == "claude_alpha"


def test_only_real_session_chords_escape_an_interactive_preview(page):
    p = page
    item = {"id": "doc", "title": "demo", "format": "html", "source": "file",
            "path": "demo.html", "kind": "document", "modified": 1, "version": "first"}
    p.route("**/artifacts", lambda r: r.fulfill(json={"items": [item], "fingerprint": "docs"}))
    p.route("**/artifacts?since=docs", lambda r: r.fulfill(json={"unchanged": True}))
    p.route("**/artifacts/doc", lambda r: r.fulfill(body='<button>문서에서 선택</button>', content_type="text/html"))
    p.route("**/artifacts/doc/history", lambda r: r.fulfill(json={"versions": []}))
    p.click("[data-refresh]")
    button = p.frame_locator("#ctb-artifacts iframe").get_by_text("문서에서 선택")
    button.click()
    button.evaluate("""b => {
      b.dispatchEvent(new KeyboardEvent('keydown', {
        key:'3', code:'Digit3', ctrlKey:true, bubbles:true
      }));
      parent.postMessage({code:'Tab', ctrlKey:true, shiftKey:true}, '*');
    }""")
    p.keyboard.press("1")
    p.keyboard.press("Control+Shift+Backslash")
    assert current(p) == "claude_alpha"
    p.keyboard.press("Control+Shift+Period")
    p.wait_for_selector("#ctb-requests")
    p.keyboard.press("Control+Period")
    button.click()
    p.keyboard.press("Control+Period")
    p.wait_for_selector(PANEL, state="hidden")
    assert not p.evaluate('window.ctbConsole._sendArmed()')
    p.keyboard.press("Control+Period")
    button.click()
    p.keyboard.press("Control+/")
    p.wait_for_selector("#ctb-questions textarea:enabled")
    p.keyboard.press("Control+/")
    button.click()
    p.route("**/api/question-search", lambda r: r.fulfill(json={"items": [], "more": False}))
    p.keyboard.press("Alt+/")
    p.wait_for_selector("#ctb-question-finder[open]", timeout=1500)
    p.keyboard.press("Escape")
    button.click()
    p.keyboard.press("Alt+Shift+ArrowUp")
    p.wait_for_function("window.ctbQueue[0] === 'claude_alpha'", timeout=1500)
    p.keyboard.press("Alt+Shift+ArrowRight")
    p.wait_for_function("window.ctbQueue[0] === 'codex_lab0'", timeout=1500)
    p.keyboard.press("Control+Backquote")
    p.wait_for_selector("#ctb-console-queue")
    p.keyboard.press("Control+Backquote")
    p.wait_for_selector("#ctb-console-queue", state="hidden")
    p.keyboard.down("Control")
    p.wait_for_selector("[data-numhint]:visible", timeout=1400)
    p.keyboard.press("3")
    p.keyboard.up("Control")
    p.wait_for_function("window.ctbConsole._state.session === 'codex_lab2'")
    p.wait_for_selector("[data-numhint]:visible", state="hidden")
    button.click()
    p.keyboard.press("Control+Backslash")
    p.wait_for_function("window.ctbConsole._state.session === 'codex_lab0'")
    button.click()
    p.keyboard.press("Control+[")
    p.wait_for_function("window.ctbConsole._state.session === 'claude_alpha'")
    button.click()
    p.keyboard.press("Control+Shift+Tab")
    p.wait_for_function("window.ctbConsole._state.session === 'codex_alpha'")
    assert not any(url.endswith("/peer") for url in p.ctb_requests)


def test_queue_priority_from_reader_and_movement_from_history_do_not_send_keys(page):
    p = page
    p.focus(READER)
    p.keyboard.press("Alt+Shift+ArrowUp")
    p.wait_for_function("window.ctbQueue[0] === 'claude_alpha'", timeout=1500)
    p.click("[data-open-requests]")
    p.fill("#ctb-history-search", "입력 중")
    p.keyboard.press("Alt+Shift+ArrowRight")
    p.wait_for_function("window.ctbQueue[1] === 'claude_alpha'", timeout=1500)
    assert p.input_value("#ctb-history-search") == "입력 중"
    assert current(p) == "claude_alpha"
    p.keyboard.press("Alt+Shift+ArrowLeft")
    p.wait_for_function("window.ctbQueue[0] === 'claude_alpha'", timeout=1500)
