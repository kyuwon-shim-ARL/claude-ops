"""The plan tag on every surface, and the button to the oldest waiting plan."""

import time

import pytest

import live_board


@pytest.mark.parametrize("width,theme", [(390, "light"), (1380, "dark")])
def test_plan_tags_and_the_jump_to_the_oldest(monkeypatch, width, theme):
    now = time.time()
    monkeypatch.setattr(live_board, "SESSIONS", [
        live_board._session("claude_alpha"),
        dict(live_board._session("claude_new"), plan={"state": "ready", "since": now - 130}),
        dict(live_board._session("codex_old"), plan={"state": "ready", "since": now - 1400}),
        dict(live_board._session("claude_busy", state="working"), plan={"state": "planning", "since": None})])
    with live_board.open_board(theme=theme) as page:
        page.set_default_timeout(3500)
        page.set_viewport_size({"width": width, "height": 850})
        tag = lambda name: page.locator(f'#grid .ctb-plan[data-plan-name="{name}"]')
        assert tag("codex_old").inner_text() == "수행 대기 · 23분"
        assert tag("claude_new").inner_text() == "수행 대기 · 2분"
        assert tag("claude_busy").inner_text() == "기획 중"
        assert not tag("claude_alpha").is_visible()
        button = page.locator("#btn-plan")
        assert button.inner_text() == "📋 수행 대기 2"
        order = page.evaluate("window.ctbSessionOrder.map(s => s.name)")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        button.click()
        page.wait_for_function("window.ctbConsole._state.session === 'codex_old'")
        chip = page.locator('[data-switch-session="codex_old"]')
        assert chip.locator(".ctb-plan").inner_text() == "수행 대기 · 23분"
        assert "수행 대기" in chip.get_attribute("aria-label")
        head = page.locator("#ctb-reader [data-plan-open]")
        assert head.text_content() == "수행 대기 · 23분"
        old = next(s for s in page.ctb_sessions if s["name"] == "codex_old")
        del old["plan"]
        page.ctb_set_state("codex_old", "working")
        chip.locator(".ctb-plan").wait_for(state="hidden")
        assert head.text_content() == ""
        assert button.text_content() == "📋 수행 대기 1"
        page.ctb_set_state("codex_old", "idle")
        assert page.evaluate("window.ctbSessionOrder.map(s => s.name)") == order
        assert not page.ctb_keys
