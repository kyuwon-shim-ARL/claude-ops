"""Drive the shipped console and its resizable results pane in Chromium."""

import json
from urllib.parse import urlsplit

import live_board
import pytest
from ctb_dashboard import server
from fastapi.testclient import TestClient
from live_board import _session, open_board

PANEL = "#ctb-artifacts"
TOGGLE = "#ctb-artifacts-toggle"
GRIP = "#ctb-artifacts-grip"
PREVIEW = PANEL + " [data-preview]"
FRAME_URL = "**/static/artifact-frame.html*"
SELECT = PANEL + " [data-versions]"
NOW = 1797220800


def entry(uid, kind, title, fmt, *, path="", src="file", offset=0):
    return {"id": uid, "kind": kind, "title": title, "path": path, "source": src,
            "format": fmt, "modified": NOW + offset, "version": uid + "-v1"}


@pytest.fixture
def board(monkeypatch):
    sessions = [dict(_session(name), path="/projects/alpha", shell=name.endswith("_sh"))
                for name in ("claude_alpha", "codex_alpha", "claude_alpha_sh")]
    sessions.append(dict(_session("claude_beta"), path="/projects/beta"))
    monkeypatch.setattr(live_board, "SESSIONS", sessions)
    with open_board() as p:
        p.set_default_timeout(3500)
        p.hits = []
        p.catalog = [
            entry("scores", "table", "scores.csv", "csv", path="outputs/scores.csv"),
            entry("chart", "figure", "trend.svg", "svg", path="figures/trend.svg", offset=-300),
            entry("inline", "table", "실험 정리", "md", src="claude", offset=-600),
            entry("vis", "figure", "분포", "visualize", src="codex", path="plots/vis.html", offset=-900),
        ]
        p.hold = False
        p.held = []
        p.refuse = False
        p.fail_preview = False

        def route(r):
            path = urlsplit(r.request.url)
            p.hits.append((path.path, r.request.headers.get("x-ctb-secret"), path.query))
            if p.refuse:
                return r.fulfill(status=403, json={"detail": "no"})
            name = path.path.split("/")[3]
            if name == "claude_beta":
                return r.fulfill(json={"workspace": "beta", "items": [], "fingerprint": "other"})
            if path.path.endswith("/artifacts"):
                return r.fulfill(json={"workspace": "alpha", "items": p.catalog,
                                       "fingerprint": str(len(p.catalog))})
            if path.path.endswith("/history"):
                return r.fulfill(json={"versions": [
                    {"id": "saved-abc", "modified": NOW - 7200, "source": "snapshot"},
                    {"id": "git-def", "modified": NOW - 86400, "source": "git"}]})
            if path.path.endswith("/chart"):
                return r.fulfill(content_type="image/svg+xml", body=(
                    '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="240">'
                    '<rect width="600" height="240" fill="green"/></svg>'))
            if path.path.endswith("/vis"):
                return r.fulfill(content_type="text/html", body="""<p id="ok">static</p>
                  <script>
                    try { parent.document.title = 'SHOULD NEVER HAPPEN'; }
                    catch (_) { document.getElementById('ok').textContent = 'interactive'; }
                  </script>""")
            if p.fail_preview:
                return r.fulfill(status=409, json={"detail": "갱신 중"})
            if p.hold:
                p.held.append(r)
                return
            value = "0.1000" if "revision=" in path.query else "0.2300"
            return r.fulfill(json={"rows": [["Run", "Score", "Note"],
                                            ["A", value, "<img src=x onerror=alert(1)>"]],
                                   "truncated": False})

        p.route("**/api/sessions/*/artifacts**", route)
        yield p


def show(p, name="codex_alpha", width=1440):
    p.set_viewport_size({"width": width, "height": 900})
    p.evaluate("n => window.ctbConsole.open(n)", name)
    p.wait_for_selector(TOGGLE, timeout=1300)


def test_docked_preview_auth_history_and_no_markup_execution(board):
    show(board)
    board.wait_for_selector(PREVIEW + " td")
    assert "0.2300" in board.inner_text(PREVIEW)
    assert "<img" in board.inner_text(PREVIEW) and not board.query_selector(PREVIEW + " img")
    assert board.locator(PANEL).bounding_box()["x"] > board.locator(".con-well").bounding_box()["width"]
    board.select_option(SELECT, "saved-abc")
    board.wait_for_selector(PREVIEW + " td:text('0.1000')")
    board.click(PANEL + " [data-compare]")
    board.wait_for_selector(PREVIEW + " td:text('0.2300')")
    assert board.locator(PREVIEW + " table").count() == 2
    assert board.locator(PREVIEW + " .ar-changed").all_text_contents() == ["0.1000", "0.2300"]
    assert all(token == "test-token" for _, token, _ in board.hits)
    assert not any("test-token" in query for _, _, query in board.hits)
    board.click(PANEL + " [data-expand]")
    assert board.locator(PANEL).bounding_box()["width"] > 1350
    board.keyboard.press("Escape")
    assert board.is_visible(PANEL)
    assert board.locator(PANEL).bounding_box()["width"] < 1000


def test_drag_keyboard_double_click_limits_and_restore(board):
    show(board)
    board.wait_for_selector(GRIP)
    def width():
        return board.locator(PANEL).bounding_box()["width"]

    start = width()
    rect = board.locator(GRIP).bounding_box()
    x, y = rect["x"] + rect["width"] / 2, rect["y"] + 100
    board.mouse.move(x, y)
    board.mouse.down()
    board.mouse.move(x - 135, y, steps=8)
    board.mouse.up()
    assert width() == pytest.approx(start + 135, abs=2)
    board.click(TOGGLE)
    assert not board.is_visible(PANEL)
    board.reload()
    show(board)
    assert not board.is_visible(PANEL)
    board.click(TOGGLE)
    assert width() == pytest.approx(start + 135, abs=2)
    board.focus(GRIP)
    board.keyboard.press("ArrowRight")
    assert width() < start + 130
    board.keyboard.press("End")
    assert board.locator(".con-well").bounding_box()["width"] >= 530
    board.dblclick(GRIP)
    assert width() == pytest.approx(start, abs=2)


def test_result_chat_keeps_file_version_comparison_and_scrolled_preview(board):
    from test_reading_live import turn
    p = board
    row = turn('request', '표 확인')
    p.route("**/codex_alpha/turns**", lambda r: r.fulfill(json=(
        {"turns": [row], "revision": "a"} if urlsplit(r.request.url).path.endswith('/turns')
        else {**row, "answer": "확인했습니다.", "context": {"request": "표 확인", "answer": "확인했습니다."}})))
    p.route("**/artifacts/scores**", lambda r: r.fallback() if '/history' in r.request.url
            else r.fulfill(json={"rows": [["실험", "점수"]] + [[str(i), str(i/100)] for i in range(50)]}))
    show(p)
    p.fill(PANEL + ' input[type=search]', 'scores')
    p.select_option(SELECT, "saved-abc")
    p.click('[data-compare]')
    p.wait_for_selector(PREVIEW + " .ar-view:nth-child(2) td")
    scroll = p.locator(PREVIEW + ' .ar-scroll').first
    scroll.evaluate("e => e.scrollTop = 180")
    p.click('[data-open-questions]')
    p.wait_for_selector('#ctb-questions textarea:enabled')
    assert not p.is_visible(PREVIEW) and not p.is_visible('#ctb-tab-requests')
    p.click('[data-panel-back]')
    assert p.input_value(PANEL + ' input[type=search]') == 'scores'
    assert p.input_value(SELECT) == "saved-abc"
    assert p.get_attribute('[data-compare]', 'aria-pressed') == 'true'
    assert p.locator(PREVIEW + " table:visible").count() == 2
    assert scroll.evaluate("e => e.scrollTop") == 180
    assert p.evaluate('document.activeElement.id') == 'ctb-tab-artifacts'


def test_browse_search_zoom_and_switch_without_losing_selection(board):
    show(board)
    board.click(PANEL + ' [data-kind="figure"]')
    board.wait_for_selector(PREVIEW + " img")
    image = board.locator(PREVIEW + " img")
    assert image.get_attribute("src").startswith("data:image/svg+xml")
    board.wait_for_function("document.querySelector('#ctb-artifacts img').naturalWidth === 600")
    image.click()
    assert "ar-zoom" in image.get_attribute("class")
    assert not board.is_visible('[data-item="scores"]')
    board.click('[data-item="vis"]')
    frame = board.locator(PREVIEW + " iframe")
    assert frame.get_attribute("sandbox") == "allow-scripts"
    board.frame_locator(PREVIEW + " iframe").locator("#ok").wait_for()
    board.click(PANEL + ' [data-kind="all"]')
    board.fill(PANEL + ' input[type="search"]', "실험")
    board.click('[data-item="inline"]')
    assert not board.is_visible('[data-item="scores"]')
    board.click('[data-switch-agent="claude"]')
    board.wait_for_function("window.ctbConsole._state.session === 'claude_alpha'")
    board.wait_for_selector('[data-item="inline"][aria-current="true"]')
    assert board.is_visible(PREVIEW + " td")
    board.evaluate("window.ctbConsole.open('claude_beta')")
    board.wait_for_selector(PANEL + " :text('아직')")
    assert not board.is_visible(PREVIEW + " table")
    assert board.input_value(PANEL + ' input[type="search"]') == ""


def test_switch_to_a_newly_launched_peer_keeps_the_chosen_revision_before_sse_catches_up(board):
    board.ctb_sessions = [s for s in board.ctb_sessions if s["name"] != "claude_alpha"]
    board.reload()
    board.route("**/codex_alpha/peer", lambda r: r.fulfill(
        json={"status": "created", "session": "claude_alpha"}))
    show(board)
    board.select_option(SELECT, "saved-abc")
    board.wait_for_selector(PREVIEW + " td:text('0.1000')")
    board.click('[data-switch-agent="claude"]')
    board.wait_for_function("window.ctbConsole._state.session === 'claude_alpha'")
    board.wait_for_selector(PREVIEW + " td:text('0.1000')", timeout=1500)
    assert board.input_value(SELECT) == "saved-abc"


def test_interactive_figure_runs_in_isolation_with_the_real_dashboard_policy(board):
    shipped = TestClient(server.app).get("/")
    assert "nonce-" in shipped.headers["content-security-policy"]
    board.route("http://ctb.test/?board=1", lambda r: r.fulfill(
        content_type="text/html", body=shipped.content,
        headers={"Content-Security-Policy": shipped.headers["content-security-policy"]}))
    board.reload()
    show(board)
    board.click('[data-item="vis"]')
    frame = board.frame_locator(PREVIEW + " iframe")
    frame.get_by_text("interactive", exact=True).wait_for()
    assert board.title() != "SHOULD NEVER HAPPEN"


def test_refresh_retries_a_failed_preview_even_when_the_catalogue_is_unchanged(board):
    board.fail_preview = True
    show(board)
    board.wait_for_selector(PREVIEW + " :text('갱신 중')")
    board.fail_preview = False
    board.click(PANEL + " [data-refresh]")
    board.wait_for_selector(PREVIEW + " td:text('0.2300')")


def test_poll_follows_new_items_without_disturbing_a_historical_view(board):
    show(board)
    board.wait_for_selector(PREVIEW + " td")
    board.catalog.insert(0, entry("fresh", "table", "중간 결과", "md", src="codex", offset=2))
    board.wait_for_selector('[data-item="fresh"][aria-current=true]', timeout=6500)
    board.click('[data-item="scores"]')
    board.select_option(SELECT, "git-def")
    board.wait_for_selector(PREVIEW + " td:text('0.1000')")
    board.catalog.insert(0, entry("newer", "table", "다음 결과", "md", src="claude", offset=5))
    board.click(PANEL + " [data-refresh]")
    board.wait_for_selector('[data-item="newer"]')
    assert board.input_value(SELECT) == "git-def"
    assert "0.1000" in board.inner_text(PREVIEW)
    board.click(PANEL + " [data-follow]")
    board.wait_for_selector('[data-item="newer"][aria-current=true]')


def test_compare_a_conversation_table_with_a_file_or_two_different_figures(board):
    show(board)
    board.wait_for_selector(PREVIEW + " td")
    assert not board.query_selector('[data-pair="chart"]')
    pick = '[data-pair="inline"]'
    board.click(pick, timeout=1500)
    board.wait_for_selector(PREVIEW + " .ar-view:nth-child(2) td")
    captions = board.locator(PREVIEW + " .ar-caption").all_text_contents()
    assert "실험 정리" in captions[0] and "scores.csv" in captions[1]
    assert board.locator(PREVIEW + " table").count() == 2
    assert board.get_attribute(PANEL + " [data-follow]", "aria-pressed") == "false"
    board.click(PANEL + " [data-compare]")
    board.wait_for_selector(PREVIEW + " td")
    assert board.locator(PREVIEW + " table").count() == 1
    board.click('[data-item="chart"]')
    board.click('[data-pair="vis"]')
    board.wait_for_selector(PREVIEW + " img")
    board.frame_locator(PREVIEW + " iframe").get_by_text("interactive").wait_for()
    board.catalog = [x for x in board.catalog if x["id"] != "vis"]
    board.click(PANEL + " [data-refresh]")
    board.wait_for_selector(PREVIEW + " iframe", state="detached")
    assert not board.is_visible(PANEL + " [data-compare]")
    assert board.is_visible(PREVIEW + " img")


def test_do_not_highlight_unrelated_cells_or_reordered_rows(board):
    board.route("**/artifacts/inline", lambda r: r.fulfill(
        json={"rows": [["Run", "Score", "Note"], ["different", "1", "changed"]]}))
    show(board)
    board.click('[data-pair="inline"]', timeout=1500)
    board.wait_for_selector(PREVIEW + " td:text('different')")
    board.wait_for_selector(PREVIEW + " td:text('0.2300')")
    assert not board.query_selector(PREVIEW + " .ar-changed")


def test_phone_sheet_escape_and_shell_privacy(board):
    show(board, width=390)
    assert not board.is_visible(PANEL)
    board.click(TOGGLE)
    board.wait_for_selector(PREVIEW + " td")
    assert not board.is_visible(GRIP)
    r = board.locator(PANEL).bounding_box()
    assert r["x"] >= 0 and r["x"] + r["width"] <= 390
    board.keyboard.press("Escape")
    assert not board.is_visible(PANEL)
    assert board.evaluate("window.ctbConsole.isOpen()")
    board.evaluate("window.ctbConsole.open('claude_alpha_sh')")
    assert not board.is_visible(TOGGLE)
    assert not any("alpha_sh" in path for path, _, _ in board.hits)


def test_panel_focus_does_not_forward_keys_to_the_session(board):
    show(board)
    board.fill(PANEL + " input", "scores")
    board.keyboard.press("Shift+Escape")
    board.keyboard.press("Shift+Tab")
    board.wait_for_timeout(120)
    assert not board.ctb_keys
    assert board.is_visible(PANEL)


def test_activating_a_row_with_the_keyboard_keeps_focus_on_that_row(board):
    show(board)
    board.focus('[data-item="inline"]')
    board.keyboard.press("Enter")
    board.wait_for_selector('[data-item="inline"][aria-current=true]')
    assert board.evaluate("document.activeElement.dataset.item") == "inline"
    board.keyboard.press("Shift+Escape")
    board.wait_for_timeout(100)
    assert not board.ctb_keys


def test_invisible_console_is_not_interactive_beneath_the_fullscreen_preview(board):
    show(board)
    board.click(PANEL + " [data-expand]")
    board.focus(PANEL + " [data-close]")
    board.keyboard.press("Tab")
    assert board.evaluate("!!document.activeElement.closest('#ctb-artifacts')")
    board.focus(PANEL + " [data-follow]")
    board.keyboard.press("Shift+Tab")
    assert board.evaluate("!!document.activeElement.closest('#ctb-artifacts')")
    board.keyboard.press("Escape")
    assert board.is_visible(GRIP)


def test_stale_preview_and_auth_failure_cannot_leave_a_table_visible(board):
    board.hold = True
    show(board)
    board.wait_for_selector('[data-item="scores"]')
    board.wait_for_timeout(150)
    assert board.held
    board.hold = False
    board.click('[data-item="chart"]')
    board.wait_for_selector(PREVIEW + " img")
    try:
        board.held[0].fulfill(body=json.dumps({"rows": [["stale"]]}))
    except live_board.sync_api.Error as exc:
        assert "closed" in str(exc).lower() or "cancel" in str(exc).lower()
    board.wait_for_timeout(100)
    assert board.is_visible(PREVIEW + " img")
    board.refuse = True
    board.click(PANEL + " [data-refresh]")
    board.wait_for_selector(PANEL + " [data-unlock]")
    assert not board.is_visible(PREVIEW + " img")
    assert not board.is_visible('[data-item="scores"]')


def test_narrow_dock_leaves_room_for_input_and_scrolls_instead_of_splitting_column_names(board):
    show(board, width=948)
    board.click(TOGGLE)
    board.wait_for_selector(PREVIEW + " td")
    got = board.evaluate("""() => {
      const table = document.querySelector('#ctb-artifacts table');
      table.rows[0].cells[1].textContent = 'Precision';
      table.rows[0].cells[2].textContent = 'Validation score';
      table.rows[1].cells[0].textContent = 'Fine-tuned';
      const th = table.rows[0].cells[1];
      const line = parseFloat(getComputedStyle(th).lineHeight);
      return [document.querySelector('.con-input').clientWidth, th.clientHeight - 16, line,
        getComputedStyle(th).textAlign, getComputedStyle(table.rows[1].cells[0]).position];
    }""")
    assert got[0] >= 200, got
    assert got[1] <= got[2] + 1, got
    assert got[3:] == ["right", "sticky"]


def test_document_pages_sheet_history_and_compare(board):
    from urllib.parse import parse_qs
    from test_artifacts import PNG

    board.catalog.extend([
        entry("report", "document", "report.pdf", "pdf", path="report.pdf"),
        entry("book", "table", "scores.xlsx", "xlsx", path="scores.xlsx")])
    hits = []

    def document(r):
        path = urlsplit(r.request.url)
        query = parse_qs(path.query)
        assert r.request.headers.get("x-ctb-secret") == "test-token"
        if path.path.endswith("/history"):
            return r.fallback()
        hits.append(query)
        if path.path.endswith("/report"):
            return r.fulfill(content_type="image/png", headers={"X-CTB-Pages": "3"}, body=PNG)
        sheet = query.get("sheet", ["원자료"])[0]
        return r.fulfill(json={"sheets": ["원자료", "집계"], "sheet": sheet, "height": 2, "width": 2,
                               "row_offset": 2, "col_offset": 1,
                               "rows": [[sheet, "점수"], ["A", "0.21" if "revision" in query else "0.33"]]})

    board.route("**/artifacts/report**", document)
    board.route("**/artifacts/book**", document)
    show(board)
    board.click('[data-kind="document"]', timeout=1300)
    board.wait_for_selector(PREVIEW + " img")
    assert board.input_value("[data-page]") == "1"
    board.click("[data-page-next]")
    board.wait_for_selector(PREVIEW + " img")
    assert hits[-1]["page"] == ["2"]
    board.select_option(SELECT, "saved-abc")
    board.wait_for_selector(PREVIEW + " [data-page-next]")
    assert hits[-1] == {"revision": ["saved-abc"], "page": ["2"]}
    board.fill("[data-page]", "3")
    board.press("[data-page]", "Enter")
    board.wait_for_selector("[data-page-next]:disabled")
    assert not board.ctb_keys
    board.click('[data-kind="table"]')
    board.click('[data-item="book"]')
    board.wait_for_selector(PREVIEW + " td:text('원자료')")
    assert board.inner_text(PREVIEW + " th[scope=col]:first-of-type") == "B"
    assert board.inner_text(PREVIEW + " th[scope=row]") == "3"
    board.select_option("[data-sheet]", "집계")
    board.wait_for_selector(PREVIEW + " td:text('집계')")
    board.select_option(SELECT, "saved-abc")
    board.wait_for_selector(PREVIEW + " td:text('0.21')")
    assert board.input_value("[data-sheet]") == "집계"
    board.click(PANEL + " [data-compare]")
    board.wait_for_selector(PREVIEW + " td:text('0.33')")
    assert board.locator(PREVIEW + " .ar-changed").all_text_contents() == ["0.21", "0.33"]
    assert board.locator(PREVIEW + " .ar-scroll").first.bounding_box()["height"] > 170
    board.locator("[data-sheet]").first.select_option("원자료")
    board.wait_for_selector(PREVIEW + " td:text('원자료')")
    board.wait_for_selector(PREVIEW + " td:text('집계')")
    assert not board.query_selector(PREVIEW + " .ar-changed")


def test_zoom_pan_scale_fit_resize_and_keyboard(board):
    show(board)
    board.click('[data-item="chart"]')
    box = board.locator(PREVIEW + " .ar-scroll")
    img = board.locator(PREVIEW + " img")
    img.wait_for()
    board.wait_for_selector("[data-zoom-in]", timeout=1400)
    first = img.bounding_box()["width"]
    board.click("[data-zoom-in]")
    board.click("[data-zoom-in]")
    assert img.bounding_box()["width"] > first * 1.5
    rect = box.bounding_box()
    x = rect["x"] + rect["width"] * .6
    y = rect["y"] + rect["height"] / 2
    board.mouse.move(x, y)
    before = box.evaluate("e=>e.scrollLeft")
    board.mouse.down()
    board.mouse.move(x-75, y, steps=5)
    board.mouse.up()
    assert box.evaluate("e=>e.scrollLeft") > before + 40
    board.click("[data-zoom-actual]")
    assert img.bounding_box()["width"] == pytest.approx(600, abs=2)
    board.click("[data-zoom-fit]")
    assert img.bounding_box()["width"] == pytest.approx(first, abs=2)
    box.focus()
    board.keyboard.press("+")
    assert img.bounding_box()["width"] > first
    board.keyboard.press("0")
    assert not board.ctb_keys
    board.click(PANEL + " [data-expand]")
    board.wait_for_function("""w=> document.querySelector('#ctb-artifacts img').offsetWidth > w + 100""", arg=first)
    board.keyboard.press("Escape")
    board.wait_for_function("""w=> Math.abs(document.querySelector('#ctb-artifacts img').offsetWidth-w)<2""", arg=first)


def test_phone_zoom_controls_and_pdf_navigation_stay_inside_panel(board):
    from test_artifacts import PNG
    board.catalog.insert(0, entry("paper", "document", "종합.pdf", "pdf", path="종합.pdf"))
    board.route("**/artifacts/paper", lambda r: r.fulfill(content_type="image/png",
                headers={"X-CTB-Pages": "123"}, body=PNG))
    show(board, width=320)
    board.click(TOGGLE)
    board.wait_for_selector("[data-zoom-in]", timeout=1400)
    for selector in ("[data-page-next]", "[data-zoom-fit]", "[data-zoom-in]", "[data-kind=document]"):
        rect = board.locator(selector).bounding_box()
        assert 0 <= rect["x"] <= 320 - rect["width"] + 1
    board.click("[data-zoom-in]")
    assert board.locator(PREVIEW + " img.ar-zoom").count() == 1


def test_wheel_and_two_finger_zoom_keep_the_panel_open(board):
    show(board, width=390)
    board.click(TOGGLE)
    board.click('[data-item="chart"]')
    board.wait_for_selector("[data-zoom-in]")
    img = board.locator(PREVIEW + " img")
    box = board.locator(PREVIEW + " .ar-image").bounding_box()
    x, y = box["x"] + box["width"]/2, box["y"] + box["height"]/2
    original = img.bounding_box()["width"]
    board.mouse.move(x, y)
    board.keyboard.down("Control")
    board.mouse.wheel(0, -50)
    board.keyboard.up("Control")
    grown = "w => document.querySelector('#ctb-artifacts img').offsetWidth > w * 1.3"
    board.wait_for_function(grown, arg=original)
    board.click("[data-zoom-fit]")
    cdp = board.context.new_cdp_session(board)
    cdp.send("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 2})
    for phase, delta in (("touchStart", 30), ("touchMove", 44), ("touchMove", 62), ("touchEnd", 0)):
        points = [{"id": n, "x": xx, "y": y} for n, xx in enumerate([x-delta, x+delta])] if delta else []
        cdp.send("Input.dispatchTouchEvent", {"type": phase, "touchPoints": points})
    board.wait_for_function(grown, arg=original)
    assert img.bounding_box()["width"] == pytest.approx(original * 62/30, rel=.04)
    assert not board.ctb_keys


def test_turning_a_pdf_page_while_git_is_slow_keeps_history(board):
    from test_artifacts import PNG
    board.catalog.insert(0, entry("paper", "document", "results.pdf", "pdf", path="results.pdf"))
    pending = []

    def get(r):
        if r.request.url.endswith("/history"):
            pending.append(r)
            if len(pending) == 1:
                return
            return r.fallback()
        r.fulfill(content_type="image/png", headers={"X-CTB-Pages": "4"}, body=PNG)

    board.route("**/artifacts/paper**", get)
    show(board)
    board.click("[data-page-next]")
    board.wait_for_selector('[data-page-prev]:enabled')
    assert len(pending) >= 1
    pending[0].fulfill(json={"versions": [{"id": "saved-abc", "modified": NOW - 120, "source": "snapshot"}]})
    board.wait_for_selector(SELECT)
    board.select_option(SELECT, "saved-abc")
    board.wait_for_selector('[data-page-prev]:enabled')
    assert board.input_value("[data-page]") == "2"


def result_files(p):
    from test_reading_live import turn

    row = turn("request", "기획서와 보고서를 검토해 줘")
    files = {
        "plans/interactive.html": entry("plan", "document", "interactive.html", "html",
                                       path="plans/interactive.html"),
        "plans/notes.md#팀원별-수정안": dict(entry("notes", "document", "notes.md", "markdown",
                                              path="plans/notes.md"), fragment="팀원별-수정안"),
        "outputs/scores.csv": p.catalog[0],
        "/outside/보고서.hwpx": {"id": "report", "turn": "request", "download": True, "title": "보고서.hwpx"},
    }
    answer = """<p><a href="plans/interactive.html"><strong>인터랙티브 기획서 열기</strong></a> ·
      <a href="plans/notes.md#팀원별-수정안">공동 기획서</a> · <a href="outputs/scores.csv">테스트 10건</a></p>
      <table><tbody><tr><td>한글</td><td><a href="/outside/보고서.hwpx">다운로드</a></td></tr>
      <tr><td>CSV</td><td><a href="outputs/scores.csv"><b>다운로드</b></a></td></tr></tbody></table>
      <p><a href="https://example.org/plan.pdf">외부 사이트</a> <a href="/etc/unavailable.pdf">미확인 파일</a></p>"""
    p.route("**/codex_alpha/turns**", lambda r: r.fulfill(json=(
        {"turns": [row], "revision": "a"} if urlsplit(r.request.url).path.endswith('/turns')
        else {**row, "answer": "기획서", "html": answer, "files": files,
              "context": {"request": "요청", "answer": "기획서"}})))
    p.route("**/artifacts/plan", lambda r: r.fulfill(content_type="text/html", body="""
        <button onclick="this.textContent='선택됨'">채택</button>
        <script>try {parent.document.body.dataset.compromised = '1'} catch (_) {}</script>"""))
    p.route("**/artifacts/notes", lambda r: r.fulfill(json={"html":
            "<h1>개발 목표</h1>" + "<p>서문</p>" * 35 + "<h2>팀원별 수정안</h2>" + "<p>설명</p>" * 35}))
    return files


@pytest.mark.parametrize("width", [1440, 390])
def test_result_links_open_exact_previews_and_keep_the_answer(board, width):
    p = board
    files = result_files(p)
    show(p, width=width)
    close = TOGGLE if width > 939 else '[data-close]'
    launch = p.locator('#ctb-reader [data-open-artifact="plan"]')
    launch.wait_for()
    assert launch.evaluate("""b => {
        const style = getComputedStyle(b);
        const external = b.closest('.rd-prose').querySelector('a[href]');
        return style.color === getComputedStyle(external).color && style.whiteSpace !== 'nowrap';
    }""")
    if width > 1000:
        p.fill(PANEL + " input[type=search]", "scores")
        p.select_option(SELECT, "saved-abc")
        p.click('[data-compare]')
        p.click(TOGGLE)
    assert not p.is_visible(PANEL)
    before = p.url
    launch.press('Enter')
    frame = p.frame_locator(PREVIEW + ' iframe')
    frame.get_by_text("채택").click()
    frame.get_by_text("선택됨").wait_for()
    assert not p.get_attribute('body', 'data-compromised')
    assert p.get_attribute(PREVIEW + " iframe", "sandbox") == "allow-scripts"
    assert p.input_value(PANEL + ' input[type=search]') == ""
    assert p.get_attribute('[data-compare]', 'aria-pressed') == "false"
    assert p.get_attribute('[data-follow]', 'aria-pressed') == "false"
    assert p.is_visible('[data-item="plan"][aria-current=true]')
    p.click(close)
    assert launch.evaluate('e => document.activeElement === e')
    p.locator('#ctb-reader').get_by_text("공동 기획서").click()
    title = p.locator(PREVIEW + " h2")
    title.wait_for()
    assert title.evaluate("""el => Math.abs(el.getBoundingClientRect().top -
        el.closest('.ar-scroll').getBoundingClientRect().top) < 32""")
    p.catalog.append(files['plans/notes.md#팀원별-수정안'])
    p.click('[data-refresh]')
    p.wait_for_selector('[data-item="notes"][aria-current=true]')
    assert p.locator(PREVIEW + " .ar-scroll").evaluate("e => e.scrollTop > 300")
    p.click(close)
    p.locator('#ctb-reader').get_by_text("테스트 10건").click()
    p.wait_for_selector(PREVIEW + " td:text('0.2300')")
    p.click(close)
    assert p.url == before and not p.ctb_keys
    assert p.get_attribute('#ctb-reader a:text("외부 사이트")', 'target') == '_blank'
    assert p.get_attribute('#ctb-reader a:text("외부 사이트")', 'rel') == 'noopener noreferrer'
    assert not p.locator('#ctb-reader a[href]:text("미확인 파일")').count()
    assert '열 수 없음' not in p.inner_text('#ctb-reader')
    p.click('#ctb-reader [data-file-reason]')
    assert '/etc/unavailable.pdf' in p.inner_text('#ctb-reader')


@pytest.mark.parametrize("width", [390, 1380])
def test_active_worktree_attachments_join_only_the_selected_answer(board, width):
    from test_reading_live import turn

    p = board
    p.catalog = []
    old, new = turn("old", "이전 요청"), turn("new", "산출물")
    doc = dict(entry("kit", "document", "plan.md", "markdown", path="docs/plan.md"),
               turn="new", checkout="external-wt")
    data = {**new, "answer": "산출물", "files": {"/ext/plan.md": doc, "/ext/plan.md#intro": doc},
            "html": '<p><a href="/ext/plan.md">기획 열기</a></p>', "context": {"request":"산출물"}}
    p.route("**/codex_alpha/turns**", lambda r: r.fulfill(json=(
        {"turns":[old, new], "revision":"1"} if urlsplit(r.request.url).path.endswith("/turns")
        else data if urlsplit(r.request.url).path.endswith("/new") else
        {**old, "answer":"이전 결과", "context":{"request":"이전 요청"}})))
    hits = []

    def preview(route):
        hits.append(urlsplit(route.request.url).query)
        route.fulfill(json={"html": "<h1>제출 계획</h1>"})

    p.route("**/artifacts/kit**", preview)
    show(p, width=width)
    p.wait_for_selector('#ctb-reader [data-open-artifact="kit"]')
    if not p.is_visible(PANEL):
        p.click(TOGGLE)
    p.wait_for_selector(PREVIEW + " h1:text('제출 계획')")
    assert p.locator(PANEL + ' [data-item="kit"]').count() == 1
    assert "external-wt" in p.inner_text(PANEL)
    assert hits and set(hits) == {"turn=new"}
    p.click(PANEL + " [data-close]" if width < 940 else TOGGLE)
    p.click("[data-read-prev]")
    p.wait_for_selector('#ctb-reader :text("이전 결과")')
    p.click(TOGGLE)
    p.wait_for_selector(PANEL + ' [data-item="kit"]', state="detached")


def test_preview_of_shared_answer_file_uses_the_turn_for_every_read(board):
    from test_reading_live import turn

    p = board
    row = turn("request", "요약과 검토본")
    file = dict(entry("report", "document", "요약.md", "markdown", path="worklog/work/요약.md"), turn="request")
    data = {**row, "answer": "요약문", "files": {"/work/summary.md": file},
            "html": '<p><a href="/work/summary.md">요약문</a> <a href="gone.pdf">검토본</a></p>',
            "file_issues": {"gone.pdf": "파일을 찾을 수 없습니다."}}
    p.route("**/codex_alpha/turns**", lambda r: r.fulfill(json=(
        {"turns": [row], "revision": "a"} if urlsplit(r.request.url).path.endswith('/turns') else data)))
    hits = []

    def report(r):
        parsed = urlsplit(r.request.url)
        hits.append((parsed.path.split("/")[-1], parsed.query))
        if parsed.path.endswith("/download"):
            return r.fulfill(content_type="application/octet-stream", body=b"original")
        return r.fulfill(json={"html": "<h1>변경 내역</h1>"})

    p.route("**/artifacts/report**", report)
    show(p)
    p.click('#ctb-reader [data-open-artifact="report"]')
    p.wait_for_selector(PREVIEW + " h1:text('변경 내역')")
    assert not p.is_visible(SELECT)
    with p.expect_download() as saved:
        p.click(PANEL + ' [data-download]')
    assert saved.value.suggested_filename == "요약.md"
    assert hits == [("report", "turn=request"), ("download", "turn=request")]
    p.click('#ctb-reader [data-file-reason]')
    assert "파일을 찾을 수 없습니다." in p.inner_text('#ctb-reader')
    p.click('#ctb-reader [data-file-reason]')
    assert "파일을 찾을 수 없습니다." not in p.inner_text('#ctb-reader')


def test_download_in_answer_table_and_panel_uses_private_original_and_version(board):
    p = board
    result_files(p)
    downloads = []

    def download(r):
        url = urlsplit(r.request.url)
        downloads.append((url.path, url.query, r.request.headers.get('x-ctb-secret')))
        if len(downloads) == 4:
            return r.fulfill(status=404, json={"detail": "파일을 찾을 수 없습니다"})
        return r.fulfill(content_type='application/octet-stream', body=b'original bytes')

    p.route("**/artifacts/*/download**", download)
    show(p, width=1024)
    links = p.locator('#ctb-reader table [data-download-artifact]')
    links.first.wait_for()
    assert links.count() == 2
    before = p.url
    for i, filename in enumerate(("보고서.hwpx", "scores.csv")):
        with p.expect_download() as saved:
            links.nth(i).click()
        assert saved.value.suggested_filename == filename
        assert saved.value.path().read_bytes() == b"original bytes"
        assert p.url == before and not p.is_visible(PANEL)
    p.locator('#ctb-reader').get_by_text("테스트 10건").click()
    p.select_option(SELECT, "saved-abc")
    assert p.get_attribute(PANEL + ' [data-download]', 'aria-label') == '선택한 버전 다운로드'
    with p.expect_download() as saved:
        p.click(PANEL + ' [data-download]')
    assert saved.value.suggested_filename == "scores.csv"
    assert [v[1] for v in downloads] == ["turn=request", "", "revision=saved-abc"]
    assert downloads[0][0].endswith('/report/download') and downloads[1][0].endswith('/scores/download')
    assert all(v[2] and v[2] not in v[1] for v in downloads)
    links.first.click()
    p.wait_for_selector('#ctb-reader :text("파일을 찾을 수 없습니다")')
    assert not p.ctb_keys


def test_panel_shortcut_after_interacting_with_a_sandboxed_document(board):
    p = board
    result_files(p)
    show(p)
    launch = p.locator('#ctb-reader [data-open-artifact="plan"]')
    launch.click()
    frame = p.frame_locator(PREVIEW + ' iframe')
    frame.get_by_text('채택').click()
    frame.get_by_text('선택됨').evaluate("""b => {
        b.dispatchEvent(new KeyboardEvent('keydown', {
            code:'Backquote', ctrlKey:true, shiftKey:true, bubbles:true
        }));
    }""")
    assert p.is_visible(PREVIEW)
    p.keyboard.press('Control+Shift+Backquote')
    p.wait_for_selector(PANEL, state='hidden', timeout=1400)
    assert launch.evaluate('b => document.activeElement === b')
    p.keyboard.press('Control+Shift+Backquote')
    frame.get_by_text("선택됨").wait_for()
    assert not p.ctb_keys


def test_follow_up_file_opens_from_chat_without_losing_its_draft(board):
    p = board
    files = result_files(p)
    p.route("**/turns/request/question", lambda r: r.fulfill(json={
        "provider": "codex", "answer": "점검표", "html": '<a href="outputs/scores.csv">점검표</a>',
        "files": {"outputs/scores.csv": files["outputs/scores.csv"]}}))
    show(p)
    p.click('[data-open-questions]')
    box = p.locator('#ctb-questions textarea')
    box.fill('표가 어디 있어?')
    p.click('[data-ask-send]')
    button = p.locator('#ctb-questions [data-open-artifact="scores"]')
    button.wait_for()
    box.fill('두 번째 질문 초안')
    button.click()
    p.wait_for_selector(PREVIEW + " td:text('0.2300')")
    assert not p.is_visible('#ctb-questions')
    p.click('[data-open-questions]')
    assert box.input_value() == '두 번째 질문 초안'
    assert button.is_visible() and not p.ctb_keys


def test_linked_html_has_only_inline_interactivity_and_no_network_access(board):
    p = board
    result_files(p)
    outgoing = []
    p.route("**/unwanted", lambda r: (outgoing.append(r.request.url), r.abort()))
    p.route("**/artifacts/plan", lambda r: r.fulfill(content_type="text/html",
            body=server._artifacts._HTML_PREFIX + """<!doctype html>
                <img src="/unwanted"><p>대기</p>
                <script>
                  fetch('/unwanted').catch(() => document.querySelector('p').textContent = '차단');
                </script>"""))
    show(p)
    p.click('[data-open-artifact="plan"]')
    frame = p.frame_locator(PREVIEW + ' iframe')
    frame.get_by_text('차단').wait_for()
    assert not outgoing


def test_html_ignores_unrelated_messages_before_the_document(board):
    p = board
    result_files(p)
    # A script in the frame can post a message before the parent's load
    # handler sends the document. That message must not consume the listener.
    p.add_init_script("""if (self !== top) {
        document.addEventListener('DOMContentLoaded', () => {
            window.postMessage({type:'unrelated'}, '*');
        }, {once:true});
    }""")
    p.evaluate("""() => window.addEventListener('load', e => {
        if (e.target instanceof HTMLIFrameElement) e.target.contentWindow.postMessage('unrelated', '*');
    }, true)""")
    show(p, width=390)
    p.click('[data-open-artifact="plan"]')
    frame = p.frame_locator(PREVIEW + ' iframe')
    frame.get_by_text('채택').click()
    frame.get_by_text('선택됨').wait_for()
    assert not p.get_attribute('body', 'data-compromised')


def silent_frames(p, times=None):
    """Load a valid shell page that never acknowledges the document."""
    attempts = []

    def silent_frame(route):
        attempts.append(route.request.url)
        route.fulfill(content_type='text/html', body=f'<p id="silent-{len(attempts)}"></p>')

    p.route(FRAME_URL, silent_frame, times=times)
    return attempts


def test_unresponsive_frame_retries_once_then_offers_recovery(board):
    p = board
    result_files(p)
    outgoing = []
    p.route("**/unwanted", lambda r: (outgoing.append(r.request.url), r.abort()))
    p.route("**/artifacts/plan", lambda r: r.fulfill(content_type="text/html",
            body=server._artifacts._HTML_PREFIX + """<!doctype html>
                <img src="/unwanted"><h1>검토할 본문</h1>
                <a href="#part">목차</a><h2 id="part" style="margin-top:800px">검토 항목</h2>
                <script>document.querySelector('h1').textContent = '대화형 문서'</script>"""))
    show(p, width=390)
    p.clock.install()
    attempts = silent_frames(p)
    p.click('[data-open-artifact="plan"]')
    frame = p.frame_locator(PREVIEW + ' iframe')
    for attempt in (1, 2):
        frame.locator(f'#silent-{attempt}').wait_for(state='attached')
        assert p.get_attribute(PREVIEW, 'aria-busy') == 'true'
        p.clock.fast_forward(6000)
    retry = p.locator(PREVIEW + ' [data-error]').get_by_role('button', name='다시 시도')
    retry.wait_for()
    assert not p.get_attribute(PREVIEW, 'aria-busy')
    assert p.is_visible(PANEL + ' [data-download]')
    frame.get_by_text('검토할 본문').wait_for()
    assert p.get_attribute(PREVIEW + ' iframe', 'sandbox') == ''
    assert p.is_visible(PREVIEW + ' :text("스크립트 없이")')
    frame.get_by_text('목차').click()
    assert frame.locator('#part').evaluate('e => location.hash === "#part" && scrollY > 0')
    p.clock.fast_forward(18000)
    assert len(attempts) == 2
    p.unroute(FRAME_URL)
    retry.click()
    frame.get_by_text('대화형 문서').wait_for()
    assert not p.locator(PREVIEW + ' [data-error]').count()
    assert not outgoing


def test_frame_retry_restores_visualization_without_refetching_it(board):
    p = board
    show(p)
    p.clock.install()
    silent_frames(p, times=1)
    p.click('[data-item="vis"]')
    frame = p.frame_locator(PREVIEW + ' iframe')
    frame.locator('#silent-1').wait_for(state='attached')
    p.clock.fast_forward(6000)
    frame.get_by_text('interactive').wait_for()
    assert sum(path.endswith('/artifacts/vis') for path, _, _ in p.hits) == 1
    assert p.get_attribute(PREVIEW + ' iframe', 'sandbox') == 'allow-scripts'


def test_switching_away_from_a_silent_frame_cancels_its_retry(board):
    p = board
    show(p)
    p.clock.install()
    attempts = silent_frames(p)
    p.click('[data-item="vis"]')
    p.frame_locator(PREVIEW + ' iframe').locator('#silent-1').wait_for(state='attached')
    p.click('[data-item="scores"]')
    p.wait_for_selector(PREVIEW + " td:text('0.2300')")
    p.clock.fast_forward(18000)
    assert len(attempts) == 1
    assert p.is_visible(PREVIEW + " td:text('0.2300')")
    assert not p.locator(PREVIEW + ' [data-error]').count()


def test_switching_between_answer_files_reuses_the_open_catalogue(board):
    p = board
    result_files(p)
    show(p)
    p.wait_for_selector(PREVIEW + " td")
    p.click('[data-open-artifact="plan"]')
    p.wait_for_selector(PREVIEW + ' iframe')
    p.click('[data-open-artifact="scores"]')
    p.wait_for_selector(PREVIEW + ' td')
    assert len([path for path, _, search in p.hits if path.endswith('/artifacts') and not search]) == 1
    assert not any(search.startswith('since=') for _, _, search in p.hits)
