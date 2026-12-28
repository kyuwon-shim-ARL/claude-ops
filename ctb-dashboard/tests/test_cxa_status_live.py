"""Restart indicators and the read-only session search, including live changes."""

import pytest

import live_board


@pytest.mark.parametrize("width,theme", [(390, "light"), (1380, "dark")])
def test_cxa_button_filters_sessions_and_clears_with_the_next_snapshot(monkeypatch, width, theme):
    sessions = [live_board._session("claude_alpha"), live_board._session("codex_current"),
                dict(live_board._session("codex_old"), cxa="stale"),
                dict(live_board._session("codex_busy", state="working"), cxa="pending")]
    monkeypatch.setattr(live_board, "SESSIONS", sessions)
    with live_board.open_board(theme=theme) as page:
        page.set_default_timeout(3500)
        page.set_viewport_size({"width":width, "height":850})
        button = page.locator("#btn-cxa")
        assert "재시작 필요 1" in button.inner_text() and "재시작 대기 1" in button.inner_text()
        assert page.locator("#grid [data-cxa-badge]").count() == 2
        button.click()
        visible = page.locator("[data-search-session]")
        assert visible.count() == 2
        assert page.inner_text('[data-search-session="codex_old"] [data-cxa-badge]') == "재시작 필요"
        assert page.inner_text('[data-search-session="codex_busy"] [data-cxa-badge]') == "재시작 대기"
        assert page.locator("#ctb-search-list").evaluate("n => n.scrollWidth <= n.clientWidth+1")
        old, busy = page.ctb_sessions[-2:]
        del old["cxa"]
        busy["cxa"] = "stale"
        page.ctb_set_state("codex_busy", "idle")
        page.wait_for_selector('[data-search-session="codex_old"]', state="detached")
        assert visible.count() == 1 and "재시작 필요" in visible.inner_text()
        visible.click()
        chip = page.locator('[data-switch-session="codex_busy"]')
        chip.wait_for()
        assert "재시작 필요" in chip.get_attribute("aria-label")
        assert chip.locator("[data-cxa-badge]").is_visible()
        del busy["cxa"]
        page.ctb_set_state("codex_busy", "idle")
        chip.locator("[data-cxa-badge]").wait_for(state="detached")
        assert button.evaluate("n=>n.hidden") and "재시작 필요" not in chip.get_attribute("aria-label")
        assert not page.ctb_keys
        assert not any(url.endswith(("/restart", "/prompt", "/key")) for url in page.ctb_requests)
