"""Closing the console, ending a session and forcing a blocked end are distinct."""

from urllib.parse import urlsplit

import pytest

from live_board import open_board

TRASH = "#ctb-console [data-end-session]"
FIRST = "claude_alpha"
SECOND = "claude_beta"


def show(p, name=FIRST):
    p.evaluate("name => window.ctbConsole.open(name)", name)
    p.wait_for_selector("#ctb-console")


def current(p):
    return p.evaluate("window.ctbConsole._state.session")


@pytest.fixture
def console():
    with open_board() as p:
        p.set_default_timeout(2200)
        p.calls, p.held = [], []
        p.block = p.hold = False
        p.worktree = True

        def intercept(route):
            req = route.request
            name = urlsplit(req.url).path.split("/")[-2]
            assert req.method == "POST" and req.headers["x-ctb-secret"] == "test-token"
            p.calls.append((name, req.post_data_json))
            if p.hold:
                p.held.append(route)
            elif p.block:
                route.fulfill(status=409, json={"status": "blocked", "check": {
                    "is_worktree": p.worktree, "reasons": ["변경 사항 있음"]}})
            else:
                route.fulfill(json={"status": "deleted"})

        p.route("**/api/sessions/*/delete", intercept)
        p.set_viewport_size({"width": 1440, "height": 900})
        show(p)
        yield p
        assert not p.ctb_keys


def test_x_only_hides_and_two_quick_clicks_cannot_end_the_neighbour(console):
    p = console
    p.click('[aria-label="콘솔 닫기"]')
    assert not p.is_visible("#ctb-console") and not p.calls
    show(p)
    p.click(TRASH)
    p.wait_for_function("window.ctbConsole._state.session !== 'claude_alpha'")
    neighbour = current(p)
    assert neighbour
    p.locator(TRASH).evaluate("b => b.click()")
    p.wait_for_timeout(100)
    assert p.calls == [(FIRST, {"force": False, "allow_worktree": True})]
    assert current(p) == neighbour


@pytest.mark.parametrize("worktree", [False, True])
def test_only_a_second_click_can_force_the_same_blocked_session(console, worktree):
    p = console
    p.block, p.worktree = True, worktree
    p.click(TRASH)
    p.wait_for_selector(TRASH + "[data-armed]")
    assert p.calls == [(FIRST, {"force": False, "allow_worktree": True})]
    assert current(p) == FIRST and "변경 사항 있음" in p.inner_text("#ctb-console")
    assert ("휴지통" if worktree else "강제 종료") in p.get_attribute(TRASH, "title")
    p.block = False
    p.click(TRASH)
    p.wait_for_function("window.ctbConsole._state.session !== 'claude_alpha'")
    assert p.calls[-1] == (FIRST, {"force": True, "allow_worktree": worktree})
    assert len(p.calls) == 2


def test_force_expires_and_never_follows_a_round_trip(console):
    p = console
    p.block = True
    p.click(TRASH)
    p.wait_for_selector(TRASH + "[data-armed]")
    show(p, SECOND)
    show(p)
    assert not p.locator(TRASH + "[data-armed]").count()
    p.click(TRASH)
    p.wait_for_selector(TRASH + "[data-armed]")
    p.wait_for_selector(TRASH + "[data-armed]", state="detached", timeout=5000)
    p.click(TRASH)
    p.wait_for_selector(TRASH + "[data-armed]")
    assert len(p.calls) == 3 and not any(body["force"] for _, body in p.calls)


def test_slow_close_cannot_take_focus_back_from_a_different_session(console):
    p = console
    p.hold = True
    p.click(TRASH)
    p.wait_for_selector(TRASH + ":disabled")
    p.locator(TRASH).evaluate("b => b.click()")
    show(p, SECOND)
    assert len(p.held) == 1
    p.held[0].fulfill(json={"status": "deleted"})
    p.wait_for_selector(TRASH + ":enabled")
    assert current(p) == SECOND and len(p.calls) == 1


def test_unrelated_conflict_never_allows_a_force_click(console):
    p = console
    p.hold = True
    p.click(TRASH)
    p.wait_for_selector(TRASH + ":disabled")
    p.held[0].fulfill(status=409, json={"detail": "다른 오류", "check": {"is_worktree": True}})
    p.wait_for_selector(TRASH + ":enabled")
    assert not p.locator(TRASH + "[data-armed]").count()
    assert len(p.calls) == 1 and not p.calls[0][1]["force"]


def test_end_is_reachable_in_the_phone_tools_and_never_submits_a_draft(console):
    p = console
    p.set_viewport_size({"width": 390, "height": 844})
    p.fill(".con-input", "초안")
    p.click(".con-head-more")
    p.block = True
    p.click(TRASH)
    p.wait_for_selector(TRASH + "[data-armed]")
    assert p.input_value(".con-input") == "초안"
    assert not any(url.endswith("/prompt") for url in p.ctb_requests)
