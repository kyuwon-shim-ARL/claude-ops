"""Use the shipped console. All tmux actions here are intercepted in Chromium."""

import json

import live_board
import pytest
from live_board import _session, open_board

CODEX = '#ctb-console [data-switch-agent="codex"]'
CLAUDE = '#ctb-console [data-switch-agent="claude"]'
MODAL = '#new-session-modal'
TAKE = '#ctb-console [data-peer-answer]'


@pytest.fixture
def page(monkeypatch):
    monkeypatch.setattr(live_board, "SESSIONS", [
        dict(_session("claude_alpha"), path="/projects/alpha"),
        dict(_session("codex_alpha"), path="/projects/alpha", agent="codex"),
        dict(_session("codex_alpha_wt_topic"), path="/projects/alpha/.claude/worktrees/topic"),
        dict(_session("claude_alpha_sh"), shell=True, path="/projects/alpha"),
    ])
    with open_board() as p:
        yield p


def show(p, name):
    p.evaluate("n => window.ctbConsole.open(n)", name)
    p.wait_for_selector("#ctb-console")


def current(p):
    return p.evaluate("window.ctbConsole._state.session")


def test_peer_switch_preserves_drafts_and_never_sends_or_creates(page):
    show(page, "claude_alpha")
    assert page.get_attribute(CLAUDE, "aria-pressed", timeout=1500) == "true"
    assert page.get_attribute(CODEX, "aria-pressed") == "false"
    assert "+" not in page.inner_text(CODEX)
    page.fill(".con-input", "Claude 초안")
    page.click(CODEX)
    assert current(page) == "codex_alpha"
    assert page.input_value(".con-input") == ""
    assert page.get_attribute(CODEX, "aria-pressed") == "true"
    page.fill(".con-input", "Codex 초안")
    page.click(CLAUDE)
    assert current(page) == "claude_alpha"
    assert page.input_value(".con-input") == "Claude 초안"
    page.click(CODEX)
    assert page.input_value(".con-input") == "Codex 초안"
    assert not any(path.endswith(("/peer", "/create", "/prompt", "/key")) for path in page.ctb_requests)
    for agent in ("codex", "claude"):
        chip = page.locator(f'[data-switch-session="{agent}_alpha"]')
        assert agent not in chip.inner_text().lower()
        assert chip.locator(f'[data-agent-tag="{agent}"] svg').is_visible()
        assert agent in chip.get_attribute("aria-label").lower()
        assert agent in page.locator(f'[data-session-name="{agent}_alpha"] .agent-badge').inner_text().lower()


def test_phone_shows_the_active_agent_even_when_the_controls_are_folded(page):
    page.set_viewport_size({"width": 390, "height": 844})
    show(page, "codex_alpha")

    def visible_agent():
        mark = page.locator('[data-active-agent]')
        assert mark.locator('svg').is_visible()
        return mark.get_attribute('aria-label')

    assert not page.is_visible(CODEX)
    assert "Codex" in visible_agent()
    page.click(".con-head-more")
    page.click(CLAUDE)
    assert not page.is_visible(CLAUDE)
    assert "Claude" in visible_agent()


def test_the_active_symbol_matches_switcher_and_rail_across_themes(page):
    show(page, "codex_alpha")
    marks = {}
    for agent, selector in (("codex", CODEX), ("claude", CLAUDE)):
        b = page.locator(selector)
        assert agent not in b.inner_text().lower()
        assert agent in b.get_attribute("aria-label").lower()
        assert agent in b.get_attribute("title").lower()
        marks[agent] = b.locator("svg path").get_attribute("d", timeout=1200)
        if agent == "claude":
            b.focus()
            # Firefox serializes the attr() expression, WebKit and Chromium its value.
            assert "Claude" in b.get_attribute("data-agent-label")
            tooltip = b.evaluate("e => getComputedStyle(e,'::after').content")
            assert "Claude" in tooltip or tooltip == "attr(data-agent-label)"
            b.click()
        active = page.locator(f'[data-active-agent="{agent}"]')
        assert active.is_visible() and active.locator("svg path").get_attribute("d") == marks[agent]
        assert b.get_attribute("aria-pressed") == "true"
        chip = page.locator(f'[data-switch-session="{agent}_alpha"] [data-agent-tag] svg')
        assert chip.locator("path").get_attribute("d") == marks[agent]
    assert marks["codex"] != marks["claude"]
    for theme in ('dark', 'light', 'parchment'):
        colors = page.evaluate("""name => {
          localStorage.setItem('ctb_theme', name);
          document.dispatchEvent(new Event('ctb-theme'));
          return ['codex','claude'].map(agent => getComputedStyle(document.querySelector(
            '[data-switch-session="' + agent + '_alpha"] [data-agent-tag] svg')).color);
        }""", theme)
        assert colors[0] != colors[1]
    show(page, "claude_alpha_sh")
    assert not page.is_visible(CODEX)
    assert not page.is_visible(CLAUDE)
    active = page.locator('[data-active-agent="bash"]')
    assert active.is_visible() and "bash" in active.get_attribute("aria-label")
    path = active.locator("svg path").get_attribute("d", timeout=1200)
    assert path and path not in marks.values()
    assert page.locator('[data-switch-session="claude_alpha_sh"] [data-agent-tag="bash"] path').get_attribute("d") == path
    assert page.inner_text('[data-session-name="claude_alpha_sh"] .agent-badge') == "bash"


def test_new_shell_is_ready_before_the_first_snapshot(page):
    name = "claude_atlas_sh"
    sent = []

    def created(route):
        assert route.request.post_data_json == {"project": "atlas", "shell": True}
        route.fulfill(json={"session": name, "status": "created", "path": "/projects/atlas"})

    def prompt(route):
        sent.append(route.request.post_data_json)
        route.fulfill(json={"status": "sent", "confirmed": True})

    page.route("**/api/sessions/create", created)
    page.route(f"**/api/sessions/{name}/prompt", prompt)
    page.keyboard.press("n")
    page.click("[data-project=atlas]")
    page.check("#new-session-shell")
    page.click(MODAL + " button:has-text('세션 시작')")
    page.wait_for_function("n => window.ctbConsole._state.session === n", arg=name)
    chip = page.locator(f'[data-switch-session="{name}"]')
    assert page.is_visible('[data-active-agent="bash"]')
    assert chip.locator('[data-agent-tag="bash"] svg').is_visible()
    assert not chip.evaluate("e => e.hasAttribute('data-gone')")
    assert not page.is_visible(CLAUDE) and not page.is_visible(CODEX)
    assert "bash" in page.get_attribute(".con-input", "placeholder")
    assert not page.is_visible("[data-copy-answer]")
    assert not any(f"/{name}/turns" in path for path in page.ctb_requests)
    page.fill(".con-input", "shell-first-line")
    assert not page.evaluate("JSON.stringify(localStorage).includes('shell-first-line')")
    with page.expect_response(f"**/api/sessions/{name}/prompt"):
        page.press(".con-input", "Enter")
    assert sent == [{"text": "shell-first-line", "shell": True}]
    page.ctb_sessions.append(dict(_session(name), shell=True, agent="bash"))
    page.ctb_set_state(name, "idle")
    assert chip.count() == 1
    assert chip.locator('[data-agent-tag="bash"] svg').is_visible()
    assert not chip.locator('[data-agent-tag="claude"],[data-agent-tag="codex"]').count()


def test_restored_shell_keeps_its_worktree_and_yields_to_a_later_live_marker(page):
    name = "claude_atlas_wt_topic_sh"
    page.route("**/api/sessions/restore", lambda route: route.fulfill(
        json={"session": name, "status": "created", "shell": True, "worktree": "topic"}))
    page.keyboard.press("Alt+Shift+q")
    page.wait_for_function("n => window.ctbConsole._state.session === n", arg=name, timeout=2500)
    chip = page.locator(f'[data-switch-session="{name}"]')
    assert page.evaluate("ctbConsole.currentAgent()") == "bash"
    assert chip.locator('[data-agent-tag="bash"] svg').is_visible()
    assert "topic_sh" in chip.inner_text()
    assert not any(f"/{name}/turns" in path for path in page.ctb_requests)

    # A real Claude worktree called topic_sh can later reuse this tmux name.
    page.ctb_sessions.append(dict(_session(name), shell=False, agent="claude"))
    page.ctb_set_state(name, "idle")
    page.wait_for_selector('[data-active-agent="claude"]', timeout=2000)
    assert not page.evaluate("n => ctbConsole._isShellSession(n)", name)
    assert chip.locator('[data-agent-tag="claude"] svg').is_visible()
    assert "bash" not in page.get_attribute(".con-input", "placeholder")


def test_late_shell_marker_repaints_the_open_rail_and_controls(page):
    name = "claude_late_sh"
    show(page, name)
    page.ctb_sessions.append(dict(_session(name), shell=True, agent="bash"))
    page.ctb_set_state(name, "idle")
    page.wait_for_selector('[data-active-agent="bash"]', timeout=1800)
    chip = page.locator(f'[data-switch-session="{name}"]')
    assert chip.locator('[data-agent-tag="bash"] svg').is_visible()
    assert "bash" in chip.get_attribute("aria-label")
    assert "bash" in page.get_attribute(".con-input", "placeholder")
    assert not page.is_visible("[data-copy-answer]")
    assert not page.is_visible(CLAUDE) and not page.is_visible(CODEX)


@pytest.mark.parametrize("width", [320, 1280])
def test_ctrl_f_uses_rail_symbols_without_visible_agent_names(page, width):
    page.set_viewport_size({"width": width, "height": 840})
    show(page, "codex_alpha")
    page.keyboard.press("Control+f")
    page.wait_for_selector("#ctb-search-list")
    search = page.locator('[aria-controls="ctb-search-list"]')
    assert search.get_attribute("placeholder") == "세션 검색"
    for theme in ("dark", "light", "parchment"):
        page.evaluate("""t => {
            localStorage.setItem('ctb_theme',t);
            document.dispatchEvent(new Event('ctb-theme'));
        }""", theme)
        colors = set()
        for agent, name in (("codex", "codex_alpha"), ("claude", "claude_alpha"), ("bash", "claude_alpha_sh")):
            row = page.locator(f'[data-search-session="{name}"]')
            mark = row.locator(f'[data-agent-tag="{agent}"]')
            assert mark.locator('svg').is_visible()
            assert agent not in row.inner_text().lower()
            assert mark.get_attribute('title').lower() == agent
            assert agent in row.get_attribute('aria-label').lower()
            assert mark.bounding_box()['width'] <= 28
            assert row.evaluate("r => r.scrollWidth <= r.clientWidth")
            rail = page.locator(f'[data-switch-session="{name}"] [data-agent-tag]')
            assert mark.locator('path').get_attribute('d') == rail.locator('path').get_attribute('d')
            color = mark.locator('svg').evaluate('e => getComputedStyle(e).color')
            assert color == rail.locator('svg').evaluate('e => getComputedStyle(e).color')
            colors.add(color)
        assert len(colors) == 3
    results = page.locator('#ctb-search-list [role=option]')
    for agent, count in (("bash", 1), ("codex", 2), ("claude", 1)):
        search.fill(f"{agent}:alpha")
        assert results.count() == count
        assert results.locator(f'[data-agent-tag="{agent}"] svg:visible').count() == count
    page.keyboard.press('Enter')
    assert current(page) == 'claude_alpha'


def test_start_peer_in_worktree_and_retain_last_successful_choice(page):
    calls = []

    def reply(r):
        calls.append((r.request.method, r.request.headers.get("x-ctb-secret")))
        r.fulfill(json={"session": "claude_alpha_wt_topic", "status": "created"})

    page.route("**/codex_alpha_wt_topic/peer", reply)
    show(page, "codex_alpha_wt_topic")
    assert "+" in page.locator(CLAUDE).inner_text(timeout=1500)
    page.click(CLAUDE)
    page.wait_for_function("window.ctbConsole._state.session==='claude_alpha_wt_topic'")
    assert calls == [("POST", "test-token")]
    assert not page.ctb_created
    show(page, "claude_alpha_sh")
    assert not page.is_visible(CODEX)
    assert not page.is_visible(CLAUDE)


def test_successful_choice_survives_reload_cancel_and_shell_do_not_replace_it(page):
    page.keyboard.press("n")
    page.wait_for_selector("[data-project]")
    page.click(MODAL + " [data-agent=codex]")
    page.click("[data-project=atlas]")
    page.click(MODAL + " button:has-text('세션 시작')")
    page.wait_for_selector(MODAL, state="hidden")
    assert page.ctb_created == [{"project": "atlas", "agent": "codex"}]
    page.reload()
    page.wait_for_selector('[data-session-name="claude_alpha"]')
    page.keyboard.press("n")
    assert page.get_attribute(MODAL + " [data-agent=codex]", "aria-pressed") == "true"
    page.click(MODAL + " [data-agent=claude]")
    page.keyboard.press("Escape")
    page.keyboard.press("n")
    assert page.get_attribute(MODAL + " [data-agent=codex]", "aria-pressed") == "true"
    page.click("[data-project=atlas]")
    page.click(MODAL + " [data-agent=claude]")
    page.check("#new-session-shell")
    page.click(MODAL + " button:has-text('세션 시작')")
    page.wait_for_selector(MODAL, state="hidden")
    page.evaluate("window.ctbNewSession.open()")
    assert page.get_attribute(MODAL + " [data-agent=codex]", "aria-pressed") == "true"


def test_slow_peer_creation_cannot_pull_the_reader_back(page):
    held = []
    page.route("**/codex_alpha_wt_topic/peer", lambda r: held.append(r))
    show(page, "codex_alpha_wt_topic")
    page.click(CLAUDE, timeout=1500)
    page.wait_for_timeout(100)
    show(page, "claude_alpha")
    assert held
    held[0].fulfill(body=json.dumps({"session": "claude_alpha_wt_topic", "status": "created"}))
    page.wait_for_timeout(100)
    assert current(page) == "claude_alpha"


def test_optional_handoff_appends_to_the_destination_draft_without_sending(page):
    hits = []

    def answer(route):
        hits.append(route.request.url)
        route.fulfill(json={"markdown": "결과 **0.0420**", "agent": "claude", "streaming": False})

    page.route("**/claude_alpha/answer", answer)
    show(page, "codex_alpha")
    page.fill(".con-input", "검토할 내용")
    page.click(CLAUDE)
    page.fill(".con-input", "Claude 초안")
    page.click(CODEX)
    assert not hits
    assert "Claude" in page.inner_text(TAKE, timeout=1200)
    page.click(TAKE)
    page.wait_for_function("document.querySelector('.con-input').value.includes('0.0420')")
    assert len(hits) == 1
    draft = page.input_value(".con-input")
    assert draft.startswith("검토할 내용") and "Claude" in draft and "결과 **0.0420**" in draft
    assert not any(path.endswith(("/prompt", "/key")) for path in page.ctb_requests)
    page.click(CLAUDE)
    assert page.input_value(".con-input") == "Claude 초안"
    page.click(CODEX)
    assert page.input_value(".con-input") == draft
    show(page, "claude_alpha_sh")
    assert not page.is_visible(TAKE)


def test_late_handoff_cannot_change_a_different_visit(page):
    held = []
    page.route("**/claude_alpha/answer", lambda r: held.append(r))
    show(page, "claude_alpha")
    page.click(CODEX)
    page.click(TAKE, timeout=1200)
    page.wait_for_timeout(100)
    page.click(CLAUDE)
    page.click(CODEX)
    page.fill(".con-input", "새 초안")
    held[0].fulfill(json={"markdown": "stale"})
    page.wait_for_timeout(100)
    assert page.input_value(".con-input") == "새 초안"


def test_agent_filter_in_the_palette_and_loaded_worktree_tags(page):
    page.route("**/atlas/worktrees", lambda r: r.fulfill(json={
        "project": "atlas", "is_git": True, "worktrees": [
            {"name": "test", "session_exists": False, "codex_session_exists": True}]}))
    page.keyboard.press("n")
    page.click("[data-project=atlas]")
    page.wait_for_selector(MODAL + " select option", state="attached")
    assert "세션 있음" not in page.text_content(MODAL + " select")
    page.click(MODAL + " [data-agent=codex]")
    assert "세션 있음" in page.text_content(MODAL + " select")
    page.click(MODAL + " [data-agent=claude]")
    assert "세션 있음" not in page.text_content(MODAL + " select")
    page.keyboard.press("Escape")
    page.keyboard.press("f")
    page.fill('[aria-controls="ctb-search-list"]', 'codex alpha')
    assert page.locator('#ctb-search-list [data-search-session]').count() == 2
    page.fill('[aria-controls="ctb-search-list"]', 'claude:alpha')
    assert page.locator('#ctb-search-list [data-search-session]').count() == 1
    assert page.locator('#ctb-search-list [data-search-session]').get_attribute('data-search-session') == "claude_alpha"
