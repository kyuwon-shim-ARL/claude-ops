"""Models belong to the selected CLI. Choice clicks never answer a different session."""

from urllib.parse import urlsplit

import pytest

from test_reading_live import board, show, READER  # noqa: F401

TRIGGER = "#ctb-session-model"
DIALOG = "#ctb-model-dialog"
TAB = "#ctb-tab-choices"
ALERT = "#ctb-choice-alert"
CHOICES = "#ctb-choices"
CODEX = "codex_alpha"
CLAUDE = "claude_alpha"
Q1, Q2 = "1"*24, "2"*24
KEY = "a"*24
USAGE = dict(total=1234567, input=1234444, output=123, cache_read=5000, reasoning=70,
             as_of="2026-12-14T07:00:00Z", limits=[dict(minutes=300, remaining=82, reset=1897203000),
             dict(minutes=10080, remaining=63.75, reset=1897357000)])


def controls(agent):
    options = [dict(id="gpt-test", label="GPT-Test", efforts=["high", "low"], default="low"),
               dict(id="gpt-alt", label="GPT-Alt", efforts=["low", "medium"], default="medium")]
    if agent == "claude":
        options = [dict(id=k, label=k.capitalize(), efforts=[]) for k in ("opus", "sonnet")]
    return dict(target=KEY if agent == "codex" else "b"*24, provider=agent, models=options, current=options[0]["id"],
                usage=USAGE.copy(), effort="high" if agent == "codex" else "", source="screen", empty=True,
                choices=[dict(id=Q1, title="리포트를 어느 형식으로 드릴까요?", options=["표", "그래프"], multi=False),
                         dict(id=Q2, title="어떤 결과를 확인할까요?", options=["기준", "비교 <img>"],
                              multi=agent == "claude", descriptions=["실험 A", "실험 B"])])


@pytest.fixture()
def tools(board):  # noqa: F811
    p = board
    p.route("**/codex_alpha/peer", lambda r: r.fulfill(json={"session": CLAUDE, "status": "existing"}))
    p.actions, p.reads, p.blocks = [], [], []
    p.menu_pages = []
    p.reject_action = p.defer_action = p.unauthorized = False
    p.data = {CODEX: controls("codex"), CLAUDE: controls("claude")}

    def route(r):
        path = urlsplit(r.request.url)
        name, suffix = path.path.split("/")[-2:]
        assert r.request.headers.get("x-ctb-secret") == "test-token"
        assert "test-token" not in path.query
        data = p.data[name]
        if p.unauthorized:
            return r.fulfill(status=403, json={"detail": "invalid"})
        if suffix == "controls":
            p.reads.append(name)
            return r.fulfill(json=data)
        assert r.request.method == "POST"
        req = r.request.post_data_json
        p.actions.append((name, suffix, req))
        if p.defer_action:
            p.blocks.append(r)
            return
        if p.reject_action:
            return r.fulfill(status=409, json={"detail": "세션이 달라졌습니다."})
        if suffix == "model-menu":
            data["menu"] = p.menu_pages.pop(0)
            return r.fulfill(json={"status": "navigated" if data["menu"] or req["pick"] == "back" else "applied"})
        if suffix == "command-approval":
            data.pop("command_approval")
            return r.fulfill(json={"status": "approved" if req["decision"] == "approve_once" else "denied"})
        if suffix == "terminal-key":
            p.after_key(data)
            return r.fulfill(json={"status": "pressed"})
        if suffix == "terminal-choice":
            data.pop("prompt")
            return r.fulfill(json={"status": "chosen"})
        if suffix == "answer-choice":
            ids = [a["id"] for a in req["answers"]]
            data["choices"] = [q for q in data["choices"] if q["id"] not in ids]
            return r.fulfill(json={"status": "sent"})
        if name == CLAUDE and not req.get("resolve"):
            data["pending"] = req["model"]
            return r.fulfill(json={"status": "confirm", "pending": req["model"]})
        data["pending"] = ""
        if req.get("resolve") == "cancel":
            return r.fulfill(json={"status": "cancelled"})
        data.update(current=req["model"], effort=req.get("effort", ""))
        return r.fulfill(json={"status": "applied"})

    for suffix in ("controls", "model", "model-menu", "answer-choice", "command-approval", "terminal-choice", "terminal-key"):
        p.route("**/api/sessions/*/" + suffix, route)
    yield p
    assert not p.ctb_keys and not p.questions


@pytest.mark.parametrize("width", [390, 1380])
def test_codex_model_and_effort_in_choices_with_no_agent_question(tools, width):
    from ctb_dashboard import codex_menu
    from test_session_models import CODEX_MODELS, EFFORTS

    p = tools
    models, levels = map(codex_menu.describe, (CODEX_MODELS, EFFORTS))
    p.data[CODEX].update(choices=[], terminal_questions=0, menu=models, empty=False)
    p.menu_pages = [levels, None]
    publish_wait(p, CODEX, "waiting")
    show(p, width)
    p.wait_for_selector(ALERT)
    if width == 390:
        assert not p.is_visible(CHOICES)
        p.click(ALERT)
    panel = p.locator("[data-choice-menu]")
    panel.wait_for()
    assert p.inner_text(ALERT) == p.inner_text(TAB+" b") == "1"
    assert "모델 선택" in p.get_attribute("[data-open-choices]", "title")
    assert "GPT-6.2-Astra (현재)" in panel.inner_text()
    assert panel.locator("label").count() == 8
    assert not p.is_visible("[data-choice-empty]") and not p.is_visible("[data-choice-send]")
    assert p.is_disabled("[data-menu-pick]") and not p.actions
    assert p.is_visible("[data-menu-next]") and not p.is_visible("[data-menu-previous]")
    assert panel.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    panel.locator("label").first.click()
    with p.expect_response("**/controls"):
        p.click("[data-choice-refresh]")
    assert panel.locator("input").first.is_checked() and not p.actions
    p.click("[data-menu-pick]")
    p.wait_for_selector("#ctb-menu-title:has-text('GPT-6.3-Astra')")
    assert p.is_disabled("[data-menu-pick]") and p.inner_text(ALERT) == "1"
    panel.get_by_text("More reasoning…").click()
    assert p.inner_text("[data-menu-pick]") == "고급 강도 보기"
    panel.locator("label").nth(2).click()
    assert p.inner_text("[data-menu-pick]") == "이 세션에 적용"
    p.click("[data-menu-pick]")
    panel.wait_for(state="hidden")
    assert "이 세션" in p.inner_text("[data-choice-message]")
    assert not p.is_visible(ALERT) and not p.is_visible(TAB+" b")
    assert p.actions == [(CODEX, "model-menu", dict(target=KEY, menu=models["id"], pick=0)),
                         (CODEX, "model-menu", dict(target=KEY, menu=levels["id"], pick=2))]


def test_codex_other_selection_has_a_terminal_link_and_blocks_sending_a_draft(tools):
    p = tools
    show(p)
    p.click(ALERT)
    p.locator("[data-choice-other]").first.check()
    note = p.locator("[data-choice-text]").first
    note.fill("작성 중")
    p.data[CODEX]["menu"] = {"kind": "other"}
    p.click("[data-choice-refresh]")
    p.wait_for_selector("[data-review-menu]")
    assert p.inner_text(ALERT) == "3" and p.is_disabled("[data-choice-send]")
    assert not p.is_visible("[data-menu-pick]") and not p.is_visible("[data-menu-back]")
    note.press("Enter")
    p.click("[data-review-menu]")
    p.wait_for_selector(".con-well")
    assert not p.actions and not p.ctb_keys
    p.data[CODEX].pop("menu")
    p.click("[data-choice-refresh]")
    p.wait_for_selector("[data-choice-menu]", state="hidden")
    assert note.input_value() == "작성 중" and p.is_enabled("[data-choice-send]")


def test_typing_model_refreshes_the_menu_without_waiting_for_an_ai_turn(tools):
    from ctb_dashboard import codex_menu
    from test_session_models import CODEX_MODELS

    p = tools
    p.data[CODEX]["choices"] = []

    def submit(route):
        assert route.request.post_data_json["text"] == "/model"
        p.data[CODEX].update(menu=codex_menu.describe(CODEX_MODELS), empty=False)
        route.fulfill(json=dict(status="sent", confirmed=True, submitted=True))

    p.route("**/api/sessions/*/prompt", submit)
    show(p)
    p.wait_for_selector(TRIGGER + ':has-text("GPT-Test")')
    p.wait_for_selector(READER+" td")
    previous = p.inner_text("[data-sent-prompt]")
    p.fill(".con-input", "/model")
    p.locator(".con-input").press("Enter")
    # No session-state event, no change to the transcript, no manual refresh.
    p.wait_for_selector("[data-choice-menu]", timeout=2000)
    assert p.is_visible(READER+" td") and p.inner_text("[data-sent-prompt]") == previous
    assert p.inner_text(ALERT) == "1" and not p.actions


@pytest.mark.parametrize("width", [390, 1380])
def test_claude_model_command_opens_choices_and_applies_only_to_this_session(tools, width):
    p = tools
    data = p.data[CLAUDE]
    data["choices"] = []
    menu = dict(kind="model", id=Q1, cursor=0, options=[
        dict(label="Opus (current)", description="Opus 5.6"), dict(label="Sonnet", description="Sonnet 5.6")])
    p.menu_pages = [None]

    def submit(route):
        assert route.request.post_data_json == {"text": "/model"}
        data.update(menu=menu, empty=False)
        route.fulfill(json=dict(status="sent", confirmed=True, submitted=True))

    p.route("**/claude_alpha/prompt", submit)
    show(p, width, CLAUDE)
    p.wait_for_selector(READER + " td")
    p.wait_for_selector(TRIGGER + ':has-text("Opus")', state="attached")
    prior = p.inner_text("[data-sent-prompt]")
    p.fill(".con-input", "/model")
    p.locator(".con-input").press("Enter")
    p.wait_for_selector("[data-choice-menu]", timeout=2200)
    assert p.is_visible(READER) and p.inner_text("[data-sent-prompt]") == prior
    assert p.inner_text(ALERT) == "1" and "Opus (현재)" in p.inner_text("[data-choice-menu]")
    assert p.is_disabled("[data-menu-pick]") and not p.actions
    assert not p.is_visible("[data-choice-send]")
    p.locator("[data-menu-options] label").nth(1).click()
    assert p.inner_text("[data-menu-pick]") == "이 세션에 적용"
    p.click("[data-menu-pick]")
    p.wait_for_selector("[data-choice-menu]", state="hidden")
    assert not p.is_visible(ALERT)
    assert p.actions == [(CLAUDE, "model-menu", dict(target=data["target"], menu=Q1, pick=1))]


@pytest.mark.parametrize("resolve,label", [("confirm", "변경 확인"), ("cancel", "취소")])
def test_claude_switch_warning_can_be_resolved_in_choices(tools, resolve, label):
    p = tools
    data = p.data[CLAUDE]
    data.update(choices=[], pending="sonnet", empty=False)
    publish_wait(p, CLAUDE, "waiting")
    show(p, name=CLAUDE)
    p.wait_for_selector(CHOICES + ":has-text('Sonnet')")
    assert "토큰" in p.inner_text(CHOICES) and p.inner_text(ALERT) == "1" and not p.actions
    p.locator(CHOICES).get_by_role("button", name=label, exact=True).click()
    p.wait_for_selector(ALERT, state="hidden")
    assert p.actions == [(CLAUDE, "model", dict(target=data["target"], model="sonnet", resolve=resolve))]


def test_claude_choice_refusal_surfaces_the_menu_and_keeps_the_draft(tools):
    p = tools
    data = p.data[CLAUDE]
    data.update(choices=[])

    def refuse(r):
        data.update(menu=dict(kind="model", id=Q1, cursor=0, options=[dict(label="Opus")]), empty=False)
        r.fulfill(status=409, json=dict(reason="awaiting_choice", message="키 전송을 쓰세요."))

    p.route("**/claude_alpha/prompt", refuse)
    show(p, name=CLAUDE)
    p.wait_for_selector(READER + " td")
    p.fill(".con-input", "2")
    p.locator(".con-input").press("Enter")
    p.wait_for_selector("[data-choice-menu]", timeout=2200)
    assert p.input_value(".con-input") == "2" and not p.actions
    assert "awaiting_choice" not in p.inner_text("#ctb-console")


def test_first_claude_command_opens_model_choices_even_without_an_answer(tools):
    p = tools
    data = p.data[CLAUDE]
    data.update(choices=[])
    p.route("**/claude_alpha/turns**", lambda r: r.fulfill(json={"turns": [], "revision": "empty"}))

    def submit(r):
        data.update(menu=dict(kind="model", id=Q1, cursor=0, options=[dict(label="Opus")]), empty=False)
        r.fulfill(json={"status": "sent", "submitted": True})

    p.route("**/claude_alpha/prompt", submit)
    p.evaluate("window.ctbConsole.open('claude_alpha')")
    p.wait_for_selector(TRIGGER + ':has-text("Opus")')
    p.wait_for_selector(READER, state="hidden")
    p.fill(".con-input", "/model")
    p.locator(".con-input").press("Enter")
    p.wait_for_selector("[data-menu-options] input", timeout=2200)
    assert not p.actions and p.is_disabled("[data-menu-pick]")


@pytest.mark.parametrize("width", [390, 1380])
def test_usage_survives_a_late_menu_and_report_without_an_assistant_turn(tools, width):
    from ctb_dashboard import codex_menu
    from test_usage_controls import PICKER, REPORT, TOKENS

    p = tools
    p.data[CODEX].update(choices=[], terminal_questions=0)
    report = REPORT.replace("7.4B", "7.4B <img src=x>") + "\n"
    initial, opened, tokens = map(codex_menu.describe, (PICKER, report, TOKENS))
    p.menu_pages = [opened, tokens, None]
    show(p, width)
    p.wait_for_selector(READER + " td")
    p.wait_for_selector(TRIGGER + ':has-text("GPT-Test")', state="attached")
    prior = p.inner_text("[data-sent-prompt]")
    reads = []

    def submit(r):
        assert r.request.post_data_json == {"text": "/usage"}
        r.fulfill(json=dict(status="sent", confirmed=True, submitted=True))

    def poll(r):
        reads.append(r.request.method)
        if len(reads) == 2:
            p.data[CODEX].update(menu=initial, empty=False)
        r.fulfill(json=p.data[CODEX])

    p.route("**/api/sessions/*/prompt", submit)
    p.route("**/codex_alpha/controls", poll)
    p.fill(".con-input", "/usage")
    p.locator(".con-input").press("Enter")
    p.wait_for_selector("[data-usage-open]", timeout=2200)
    assert p.is_visible(READER + " td") and p.inner_text("[data-sent-prompt]") == prior
    assert p.inner_text(ALERT) == "1" and not p.actions
    assert "초기화" in p.inner_text("[data-choice-menu]")
    assert not p.is_visible("[data-menu-pick]") and not p.is_visible("[data-choice-send]")
    p.click("[data-usage-open]")
    p.wait_for_selector("[data-usage-report]:has-text('7.4B')")
    assert not p.locator("[data-usage-report] img").count()
    assert "demo@example.test" in p.inner_text("[data-choice-menu]")
    assert p.locator("[data-choice-menu]").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    p.click('[data-usage-tabs] button:text("토큰")')
    p.wait_for_selector("[data-usage-report]:has-text('g Model')")
    assert "다음 날" in p.inner_text("[data-menu-next]")
    p.click("[data-menu-back]")
    p.wait_for_selector("[data-choice-menu]", state="hidden")
    assert not p.is_visible(ALERT) and p.is_visible(READER + " td")
    assert [a[-1]["pick"] for a in p.actions] == [0, 2, "back"]
    assert not p.ctb_keys and set(reads) == {"GET"}


@pytest.mark.parametrize("name,minutes,seconds,expected", [
    (CODEX, 10080, 4*86400 + 18*3600 + 40*60, "4일 18시간 후 갱신"),
    (CLAUDE, 300, 2*3600 + 15*60, "2시간 15분 후 갱신"),
    (CODEX, 10080, 23*3600 + 59*60, "23시간 59분 후 갱신"),
    (CLAUDE, 300, 19*60, "19분 후 갱신"),
    (CODEX, 300, 35, "1분 내 갱신"),
])
def test_live_header_uses_time_until_reset_not_the_window_length(tools, name, minutes, seconds, expected):
    p = tools
    now = 1800000000
    p.clock.set_fixed_time(now)
    p.data[name]["usage"].update(limits=[dict(minutes=minutes, remaining=57, reset=now+seconds)])
    show(p, name=name)
    p.wait_for_selector(TRIGGER + ':has-text("57%")')
    assert p.inner_text(TRIGGER + " small") == "잔여 57% · " + expected
    assert expected in p.get_attribute(TRIGGER, "aria-label")
    assert not p.actions


@pytest.mark.parametrize("width", [1380, 390, 320])
def test_claude_header_shows_the_model_version(tools, width):
    p = tools
    p.data[CLAUDE]["current_label"] = "Opus 5.6"
    show(p, width, name=CLAUDE)
    p.wait_for_selector(TRIGGER + ':has-text("Opus 5.6")', state="attached")
    if not p.is_visible(TRIGGER):
        p.click(".con-head-more")
    title = p.locator(TRIGGER + " b")
    assert title.inner_text() == "Opus 5.6"
    assert title.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    assert "Opus 5.6" in p.get_attribute(TRIGGER, "aria-label")


@pytest.mark.parametrize("width", [1380, 390, 375, 320])
def test_both_live_reset_times_fit_and_refresh_without_altering_the_meter(tools, width):
    p = tools
    now = 1800000000
    p.clock.set_fixed_time(now)
    p.data[CODEX]["usage"].update(limits=[
        dict(minutes=300, remaining=81.25, reset=now+4*3600+59*60),
        dict(minutes=10080, remaining=63.75, reset=now+23*3600+59*60)])
    show(p, width)
    p.wait_for_selector(TRIGGER + ':has-text("81.25%")', state="attached")
    if not p.is_visible(TRIGGER):
        p.click(".con-head-more")
    label = p.locator(TRIGGER + " small")
    assert "5시간 81.25% · 4시간 59분 후 갱신" in label.inner_text()
    assert "주간 63.75% · 23시간 59분 후 갱신" in label.inner_text()
    assert label.evaluate("e => e.scrollWidth <= e.clientWidth + 1 && e.scrollHeight <= e.clientHeight + 1")
    assert p.locator(TRIGGER).evaluate("e => e.getBoundingClientRect().right <= innerWidth")
    if width >= 375:
        assert p.locator(TRIGGER).evaluate("""e => e.getBoundingClientRect().top ===
            e.parentElement.querySelector('.con-quad').getBoundingClientRect().top""")
    p.click(TRIGGER)
    assert p.locator(DIALOG + " .su-window span").all_inner_texts() == ["5시간", "7일"]
    assert all("초기화" in t for t in p.locator(DIALOG + " .su-window small").all_inner_texts())
    p.clock.set_fixed_time(now+60)
    p.click("[data-model-refresh]")
    p.wait_for_selector(TRIGGER + ':has-text("4시간 58분")', state="attached")
    assert "23시간 58분 후 갱신" in label.inner_text() and not p.actions


def test_expired_header_reset_never_displays_a_negative_countdown(tools):
    p = tools
    p.clock.set_fixed_time(1800000000)
    p.data[CODEX]["usage"].update(limits=[dict(minutes=300, remaining=1, reset=1799999999)])
    show(p)
    p.wait_for_selector(TRIGGER + ':has-text("GPT-Test")')
    assert p.inner_text(TRIGGER + " small") == "갱신 확인 중"


def test_usage_switch_replaces_old_quota_and_never_displays_an_old_account_on_error(tools):
    p = tools
    p.clock.set_fixed_time(1800000000)
    p.data[CODEX]["choices"] = []
    p.data[CODEX]["usage"].update(account_slot="old-slot",
                                 limits=[dict(minutes=10080, remaining=6, reset=1800000000+2*86400)])
    show(p)
    p.click(TRIGGER)
    p.wait_for_selector(DIALOG + ':has-text("old-slot")')
    assert p.inner_text(TRIGGER + " small") == "잔여 6% · 2일 후 갱신"
    p.data[CODEX]["usage"].update(account_slot="new-slot", limits=[], quota_source="restart")
    p.click("[data-model-refresh]")
    p.wait_for_selector(DIALOG + ':has-text("재시작")')
    assert "6%" not in p.inner_text(TRIGGER) and "old-slot" not in p.inner_text(DIALOG)
    p.data[CODEX]["target"] = "e"*24
    p.data[CODEX]["usage"].update(limits=[dict(minutes=10080, remaining=98, reset=0)], quota_source="terminal")
    p.click("[data-model-refresh]")
    p.wait_for_selector(TRIGGER + ':has-text("98%")')
    assert p.inner_text(TRIGGER + " small") == "잔여 98% · 갱신 시각 미확인"
    assert "new-slot" in p.inner_text(DIALOG) and "터미널" in p.inner_text(DIALOG)
    assert "1,234,567" in p.inner_text(DIALOG)
    p.route("**/codex_alpha/controls", lambda r: r.fulfill(status=409, json={"detail": "세션 전환 중"}))
    p.click("[data-model-refresh]")
    p.wait_for_selector(DIALOG + ':has-text("세션 전환 중")')
    assert "98%" not in p.inner_text(TRIGGER) and "new-slot" not in p.inner_text(DIALOG)
    assert not p.actions


def test_unrecognized_slash_menu_notices_without_losing_regular_receipt(tools):
    p = tools
    p.data[CODEX]["choices"] = []
    show(p)
    p.wait_for_selector(READER+" td")
    prior = p.inner_text("[data-sent-prompt]")

    def submit(r):
        if r.request.post_data_json["text"] == "/example":
            p.data[CODEX].update(menu={"kind": "other"}, empty=False)
        r.fulfill(json=dict(status="sent", confirmed=True, submitted=True))

    p.route("**/api/sessions/*/prompt", submit)
    p.fill(".con-input", "/example")
    p.locator(".con-input").press("Enter")
    p.wait_for_selector("[data-review-menu]", timeout=2000)
    assert p.is_visible(READER+" td") and p.inner_text("[data-sent-prompt]") == prior
    assert not p.is_visible("[data-usage-open]") and not p.is_visible("[data-menu-back]")
    p.data[CODEX].pop("menu")
    p.click("[data-choice-refresh]")
    p.wait_for_selector("[data-review-menu]", state="hidden")
    p.fill(".con-input", "/my-skill")
    p.locator(".con-input").press("Enter")
    p.wait_for_selector('[data-sent-prompt]:has-text("/my-skill")')
    assert not p.actions


@pytest.mark.parametrize("width", [390, 1380])
def test_approval_alone_is_visible_without_question_events_and_opens_without_a_key(tools, width):
    p = tools
    command = "node /tmp/" + "a"*100 + ".cjs"
    p.data[CODEX].update(choices=[], terminal_questions=0,
                         command_approval=dict(command=command, reason="테스트 <img>"))
    show(p, width)
    p.wait_for_selector(ALERT)
    assert p.inner_text(ALERT) == "1"
    if not p.is_visible(CHOICES):
        p.click(ALERT)
    panel = p.locator("[data-choice-approval]")
    assert panel.is_visible() and command in panel.inner_text() and "테스트 <img>" in panel.inner_text()
    assert not panel.locator("[data-decision]").count()
    assert not panel.locator("img").count() and not p.is_visible("[data-choice-empty]")
    assert not p.is_visible("[data-choice-send]") and not p.locator(CHOICES+" input").count()
    assert panel.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    p.click("[data-review-command]")
    p.wait_for_selector(".con-well")
    assert p.inner_text("[data-read-toggle]") == "보던 답변"
    p.click("[data-read-toggle]")
    p.wait_for_selector(READER+" td")
    assert not p.actions and not p.ctb_keys


@pytest.mark.parametrize(("width", "decision", "label"), [
    (390, "approve_once", "이번만 승인"), (1380, "deny", "거절"),
])
def test_explicit_approval_in_choices_without_visiting_terminal(tools, width, decision, label):
    p = tools
    command = "curl --head https://example.invalid/" + "a"*110 + " | grep -iE\n'^(HTTP|location:)'"
    p.data[CODEX].update(choices=[], command_approval=dict(id=Q1, command=command, reason="헤더 <img> 확인"))
    show(p, width)
    p.wait_for_selector(ALERT)
    if not p.is_visible(CHOICES):
        p.click(ALERT)
    panel = p.locator("[data-choice-approval]")
    panel.wait_for()
    assert panel.locator("[data-decision]").all_text_contents() == ["이번만 승인", "거절"]
    assert not panel.locator("[data-decision]:focus,img").count() and not p.actions
    assert "직접 승인" not in panel.inner_text() and command == panel.locator("pre").text_content()
    assert panel.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    assert p.is_visible(READER+" td")
    panel.get_by_role("button", name=label, exact=True).click()
    panel.wait_for(state="hidden")
    assert p.actions == [(CODEX, "command-approval", dict(target=KEY, approval=Q1, decision=decision))]
    assert ("승인" if decision == "approve_once" else "거절") in p.inner_text("[data-choice-message]")
    assert p.is_visible(READER+" td") and not p.is_visible(ALERT)


@pytest.mark.parametrize(("width", "decision"), [(390, "approve_once"), (1380, "deny")])
def test_mcp_approval_in_choices_shows_target_and_truncation(tools, width, decision):
    p = tools
    args = "prompt: 확인해 주세요 <img>...\nthreadId: " + "a"*80
    p.data[CODEX].update(choices=[], command_approval=dict(id=Q1, kind="mcp", shortened=True, command=args,
                                                         reason="codex_tui · send_message_to_thread"))
    show(p, width)
    p.wait_for_selector(ALERT)
    if not p.is_visible(CHOICES):
        p.click(ALERT)
    panel = p.locator("[data-choice-approval]")
    assert "MCP 도구 실행 승인" in panel.inner_text() and "생략" in panel.inner_text()
    assert "codex_tui · send_message_to_thread" in panel.inner_text() and args == panel.locator("pre").text_content()
    assert not panel.locator("[data-decision]:focus,img").count() and not p.actions
    assert panel.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    assert panel.locator("[data-decision]").all_text_contents() == ["이번만 허용", "거절"]
    panel.locator('[data-decision="'+decision+'"]').click()
    panel.wait_for(state="hidden")
    assert p.actions == [(CODEX, "command-approval", dict(target=KEY, approval=Q1, decision=decision))]
    assert "도구" in p.inner_text("[data-choice-message]")
    assert p.is_visible(READER+" td") and not p.is_visible(ALERT)


def test_approval_keeps_drafts_and_does_not_resend_an_uncertain_decision(tools):
    p = tools
    show(p)
    p.click(ALERT)
    p.locator("[data-choice-other]").first.check()
    note = p.locator("[data-choice-text]").first
    note.fill("작성 중인 답변")
    p.data[CODEX]["command_approval"] = dict(id=Q1, command="printf test", reason="테스트")
    p.click("[data-choice-refresh]")
    p.wait_for_selector("[data-choice-approval]")
    p.defer_action = True
    with p.expect_request("**/command-approval"):
        p.click("[data-decision=deny]")
    assert p.is_disabled("[data-decision=deny]") and p.is_disabled("[data-decision=approve_once]")
    with p.expect_response("**/controls"):
        p.blocks[0].fulfill(json={"status":"unconfirmed"})
    p.wait_for_selector("[data-choice-message].su-error")
    assert not p.locator("[data-decision]:enabled").count()
    assert p.is_disabled("[data-choice-send]") and note.input_value() == "작성 중인 답변"
    p.data[CODEX].pop("command_approval")
    p.click("[data-choice-refresh]")
    p.wait_for_selector("[data-choice-approval]", state="hidden")
    assert p.is_enabled("[data-choice-send]") and note.input_value() == "작성 중인 답변"
    assert len(p.actions) == 1


def test_poll_replaces_old_approval_button_without_approving_a_different_command(tools):
    p = tools
    p.data[CODEX].update(choices=[], command_approval=dict(id=Q1, command="printf one"))
    show(p)
    p.wait_for_selector(ALERT)
    if not p.is_visible(CHOICES):
        p.click(ALERT)
    button = p.wait_for_selector("[data-decision=approve_once]")
    button.focus()
    p.data[CODEX]["command_approval"] = dict(id=Q2, command="printf two")
    p.evaluate("document.querySelector('[data-choice-refresh]').click()")
    p.wait_for_selector("[data-approval-command]:has-text('printf two')")
    button.evaluate("b=>b.click()")
    assert not p.actions and not p.locator("[data-decision]:focus").count()
    p.reject_action = True
    p.click("[data-decision=approve_once]")
    p.wait_for_selector("[data-choice-message].su-error")
    assert "달라졌습니다" in p.inner_text("[data-choice-message]")
    assert p.actions == [(CODEX, "command-approval", dict(target=KEY, approval=Q2, decision="approve_once"))]


def test_approval_busy_allows_manual_recheck_and_new_command_drops_old_receipt(tools):
    p = tools
    p.data[CODEX].update(choices=[], command_approval=dict(id=Q1, command="printf one"))
    show(p, 320)
    p.click(ALERT)
    p.defer_action = True
    with p.expect_request("**/command-approval"):
        p.click("[data-decision=deny]")
    with p.expect_response("**/controls"):
        p.blocks[0].fulfill(status=409, json={"detail":"이 세션에 다른 입력을 보내고 있습니다."})
    p.wait_for_selector("[data-decision=deny]:enabled")
    assert len(p.actions) == 1
    p.defer_action = False
    p.click("[data-decision=deny]")
    p.wait_for_selector("[data-choice-message]:has-text('거절')")
    p.data[CODEX]["command_approval"] = dict(id=Q2, command="printf two")
    p.click("[data-choice-refresh]")
    p.wait_for_selector("[data-approval-command]:has-text('printf two')")
    assert not p.is_visible("[data-choice-message]") and p.is_enabled("[data-decision=deny]")
    assert len(p.actions) == 2


def test_late_approval_response_cannot_change_a_different_session(tools):
    p = tools
    p.data[CODEX].update(choices=[], command_approval=dict(id=Q1, command="printf one"))
    show(p)
    p.wait_for_selector(ALERT)
    if not p.is_visible(CHOICES):
        p.click(ALERT)
    p.defer_action = True
    with p.expect_request("**/command-approval"):
        p.click("[data-decision=approve_once]")
    p.click("[data-switch-agent=claude]")
    p.wait_for_selector(CHOICES + ":has-text('claude_alpha')", state="attached")
    if not p.is_visible(CHOICES):
        p.click(ALERT)
    p.blocks[0].fulfill(json={"status": "approved"})
    p.wait_for_selector(CHOICES + " input[type=checkbox]")
    assert not p.is_visible("[data-choice-message]") and not p.is_visible("[data-choice-approval]")
    assert p.actions == [(CODEX, "command-approval", dict(target=KEY, approval=Q1, decision="approve_once"))]


def test_approval_coexists_with_regular_questions_without_losing_drafts(tools):
    p = tools
    show(p)
    p.click(ALERT)
    p.locator("[data-choice-other]").first.check()
    note = p.locator("[data-choice-text]").first
    note.fill("작성 중인 답변")
    p.data[CODEX]["command_approval"] = dict(command="node verify.cjs", reason="확인")
    p.click("[data-choice-refresh]")
    p.wait_for_selector("[data-choice-approval]")
    assert p.inner_text(ALERT) == p.inner_text(TAB+" b") == "3"
    assert p.locator(CHOICES+" fieldset").count() == 2 and note.input_value() == "작성 중인 답변"
    assert p.is_disabled("[data-choice-send]")
    note.press("Enter")
    assert not p.actions and not p.ctb_keys
    p.data[CODEX].pop("command_approval")
    p.click("[data-choice-refresh]")
    p.wait_for_selector("[data-choice-approval]", state="hidden")
    assert p.inner_text(ALERT) == "2" and note.input_value() == "작성 중인 답변"
    assert p.is_enabled("[data-choice-send]") and not p.actions
    note.press("Enter")
    p.wait_for_function("document.querySelector('#ctb-choice-alert').innerText==='1'")
    assert len(p.actions) == 1 and p.actions[0][2]["answers"] == [{"id":Q1,"text":"작성 중인 답변"}]


@pytest.mark.parametrize("width", [390, 1380])
def test_prompt_code_keeps_three_lines_and_copies_without_sending(tools, width):
    from ctb_dashboard.choice_queue import question

    p = tools
    code = "ip -br -4 addr\nss -lnt 'sport = :22'\nip route get 192.0.2.11"
    prompt = "터미널에서 다음 세 줄의 출력을 확인해 주세요.\n\n```\n" + code + "\n```"
    p.data[CODEX]["choices"] = [question("k", prompt, [], "")]
    p.evaluate("""() => {
        window.writes = [];
        Object.defineProperty(navigator, 'clipboard', {value:{writeText: async t => writes.push(t)}});
    }""")
    show(p, width)
    p.click(ALERT)
    legend = p.locator(CHOICES + " legend")
    assert legend.locator("code").count() == 1
    assert "```" not in legend.inner_text() and legend.locator("code").inner_text() == code
    assert legend.locator("code").evaluate("""e => {
        const line = parseFloat(getComputedStyle(e).lineHeight);
        return e.clientHeight >= line*3-1 && e.clientHeight < line*4 && e.scrollWidth <= e.clientWidth;
    }""")
    p.fill(CHOICES + " textarea", "결과를 확인 중")
    p.get_by_role("button", name="코드 복사", exact=True).click()
    p.wait_for_function("writes.length === 1")
    assert p.evaluate("writes") == [code]
    assert not p.actions and p.input_value(CHOICES + " textarea") == "결과를 확인 중"


def test_choice_plain_lines_and_multiple_code_blocks_are_inert_and_fit_a_phone(tools):
    from ctb_dashboard.choice_queue import question

    p = tools
    code = "  <img src=x>\n\n\tfoo  bar"
    prompt = "첫 줄\n  두 번째 줄\n```txt\n" + code + "\n```\n다음\n~~~\n" + "x"*140 + "\n~~~"
    p.data[CLAUDE]["choices"] = [question("k", prompt, ["A\nB", "C"], "", descriptions=["줄1\n줄2", ""])]
    p.evaluate("""() => {
        window.writes = [];
        Object.defineProperty(navigator, 'clipboard', {value:null});
        document.execCommand = () => { writes.push(document.activeElement.value); return true; };
    }""")
    show(p, 320, CLAUDE)
    p.click(ALERT)
    area = p.locator(CHOICES + " .su-list")
    assert "첫 줄\n  두 번째 줄" in area.inner_text()
    assert "A\nB" in area.inner_text() and "줄1\n줄2" in area.inner_text()
    assert area.locator("code").all_inner_texts() == [code, "x"*140]
    assert not area.locator("img").count()
    assert area.evaluate("e => e.scrollWidth <= e.clientWidth+1")
    assert area.locator("code").last.evaluate("e => e.scrollWidth > e.clientWidth")
    area.get_by_role("button", name="코드 복사", exact=True).first.click()
    assert p.evaluate("writes") == [code] and not p.actions


def test_unclosed_fence_keeps_the_original_text_and_has_no_copy_action(tools):
    p = tools
    prompt = "입력 예시\n```bash\n  first\n\tsecond"
    p.data[CODEX]["choices"][0]["title"] = prompt
    show(p)
    p.click(ALERT)
    question = p.locator(CHOICES + " legend").first
    assert prompt in question.inner_text()
    assert not question.locator("button").count() and not p.actions


def test_model_and_meter_with_reasoning(tools):
    p = tools
    show(p)
    p.wait_for_selector(TRIGGER + ':has-text("GPT-Test")')
    p.click(TRIGGER)
    assert CODEX in p.inner_text(DIALOG)
    assert "1,234,567" in p.inner_text(DIALOG)
    assert "82%" in p.inner_text(DIALOG) and "63.75%" in p.inner_text(DIALOG)
    assert p.input_value("[data-main-model]") == "gpt-test"
    assert p.input_value("[data-main-effort]") == "high"
    assert not p.actions
    p.select_option("[data-main-model]", "gpt-alt")
    assert p.input_value("[data-main-effort]") == "medium"
    p.select_option("[data-main-effort]", "low")
    p.click("[data-model-apply]")
    p.wait_for_selector(TRIGGER + ':has-text("GPT-Alt")')
    assert p.actions == [(CODEX, "model", {"target": KEY, "model": "gpt-alt", "effort": "low"})]
    p.keyboard.press("Escape")
    assert not p.is_visible(DIALOG) and p.evaluate("window.ctbConsole.isOpen()")


def test_claude_explicit_confirmation_and_cancel(tools):
    p = tools
    show(p)
    p.click('[data-switch-agent=claude]')
    p.wait_for_function("window.ctbConsole._state.session === 'claude_alpha'")
    p.click(TRIGGER)
    p.wait_for_selector("[data-main-model] option[value=opus]", state="attached")
    assert not p.is_visible("[data-main-effort]")
    p.select_option("[data-main-model]", "sonnet")
    p.click("[data-model-apply]")
    p.wait_for_selector("[data-model-confirm]")
    assert len(p.actions) == 1 and p.actions[0][0] == CLAUDE
    p.click("[data-model-cancel]")
    p.wait_for_selector("[data-model-confirm]", state="hidden")
    assert p.actions[-1][2]["resolve"] == "cancel"
    p.select_option("[data-main-model]", "sonnet")
    p.click("[data-model-apply]")
    p.click("[data-model-confirm]")
    p.wait_for_selector(TRIGGER + ":has-text('Sonnet')")
    assert p.actions[-1][2] == {"target": "b"*24, "model": "sonnet", "resolve": "confirm"}


def test_batch_uses_selected_ids_only_and_skips_duplicates(tools):
    p = tools
    show(p)
    p.click(ALERT)
    assert CODEX in p.inner_text(CHOICES) and "비교 <img>" in p.inner_text(CHOICES)
    assert not p.locator(CHOICES + " img").count()
    assert p.is_disabled("[data-choice-send]") and not p.locator(CHOICES + " input:checked").count()
    p.locator(CHOICES + " label").nth(1).click()
    p.locator(CHOICES + " fieldset").nth(1).locator('label').first.click()
    assert not p.actions
    p.defer_action = True
    p.click("[data-choice-send]")
    p.wait_for_selector("[data-choice-send]:disabled")
    assert p.actions == [(CODEX, "answer-choice", dict(target=KEY,
                          answers=[dict(id=Q1, options=[1]), dict(id=Q2, options=[0])]))]
    p.data[CODEX]["choices"] = []
    p.blocks[0].fulfill(json={"status": "sent"})
    p.wait_for_selector(CHOICES + ":has-text('보냈습니다')")
    assert not p.is_visible(ALERT)
    assert not p.is_visible(CHOICES + " label")


def test_single_question_hide_restore_and_revalidate_on_error(tools):
    p = tools
    show(p)
    p.click(ALERT)
    p.locator("[data-choice-hide]").first.click()
    assert p.locator(CHOICES + " fieldset").count() == 1
    p.click("[data-choice-restore]")
    assert p.locator(CHOICES + " fieldset").count() == 2
    p.locator(CHOICES + " label").first.click()
    p.reject_action = True
    p.click("[data-choice-send]")
    p.wait_for_selector(CHOICES + ":has-text('세션이 달라졌습니다.')")
    assert len(p.actions[0][2]["answers"]) == 1 and len(p.actions) == 1
    assert p.locator(CHOICES + " input:checked").count() == 1
    p.data[CODEX]["choices"] = p.data[CODEX]["choices"][1:]
    p.click("[data-choice-refresh]")
    p.wait_for_selector(CHOICES + " fieldset:nth-of-type(2)", state="detached")
    assert not p.locator(CHOICES + " input:checked").count() and p.is_disabled("[data-choice-send]")


def test_switch_drops_selections_and_late_response(tools):
    p = tools
    show(p)
    p.click(ALERT)
    p.locator(CHOICES + " label").first.click()
    p.defer_action = True
    p.click("[data-choice-send]")
    p.click("[data-switch-agent=claude]")
    p.wait_for_selector(CHOICES + ":has-text('claude_alpha')")
    p.blocks[0].fulfill(json={"status": "sent"})
    p.wait_for_selector(CHOICES + " input[type=checkbox]")
    assert not p.locator(CHOICES + " input:checked").count()
    p.locator(CHOICES + " label").first.click()
    assert p.is_disabled("[data-choice-send]")
    second = p.locator(CHOICES + " fieldset").nth(1)
    second.locator('label').nth(0).click()
    second.locator('label').nth(1).click()
    p.defer_action = False
    p.click("[data-choice-send]")
    p.wait_for_selector(CHOICES + ":has-text('보냈습니다')")
    assert p.actions[-1][0] == CLAUDE and p.actions[-1][2]["answers"][-1]["options"] == [0, 1]
    p.evaluate("window.ctbConsole.open('claude_shell')")
    assert "claude_shell" not in p.reads and not p.is_visible(TRIGGER)


def test_small_screen_and_not_authenticated(tools):
    p = tools
    show(p, width=320)
    p.click(ALERT)
    p.wait_for_selector(CHOICES + " fieldset")
    assert p.locator(CHOICES).evaluate("n=>n.scrollWidth <= n.clientWidth")
    assert p.locator(".ar-tabs").evaluate("n=>n.scrollWidth <= n.clientWidth")
    p.keyboard.press("Escape")
    p.click(".con-head-more")
    p.click(TRIGGER)
    assert p.locator(DIALOG).evaluate("n=>n.scrollWidth <= n.clientWidth + 1")
    p.keyboard.press("Escape")
    p.unauthorized = True
    p.click(ALERT)
    p.click("[data-choice-refresh]")
    p.wait_for_selector(CHOICES + " label", state="detached")
    assert "리포트" not in p.inner_text(CHOICES)
    assert not p.actions


def test_historical_answer_shows_its_own_numbers(tools):
    p = tools
    t = p.turns[2]
    usage = {**USAGE, "model": "gpt-older", "total": 12878}
    p.route("**/turns/three", lambda r: r.fulfill(json={**t, "answer": "완료", "usage": usage,
                                                          "context": {"request": "A", "answer": "B"}}))
    show(p)
    p.wait_for_selector(READER + " .su-usage summary")
    assert "12,878" in p.inner_text(READER + " .su-usage summary")
    assert "당시 잔여 5시간 82% · 7일 63.75%" in p.inner_text(READER + " .su-usage summary")
    p.click(READER + " .su-usage summary")
    assert "gpt-older" in p.inner_text(READER)
    p.click("[data-read-prev]")
    assert "중단" in p.inner_text(READER) and not p.is_visible(READER + " .su-usage")
    p.click("[data-read-prev]")
    p.wait_for_selector(READER + ":has-text('최종 결과 one')")
    assert not p.is_visible(READER + " .su-usage")


@pytest.mark.parametrize("entry", ["model", "artifacts", "history"])
def test_one_login_restores_all_tools(tools, entry):
    p = tools
    p.set_viewport_size({"width": 1450, "height": 920})
    p.evaluate("window.ctbControl.clear(); window.ctbConsole.open('codex_alpha')")
    p.wait_for_selector(TRIGGER)
    assert p.is_visible(".con-well") and not p.is_visible(READER)
    assert not p.reads and not p.hits
    p.once("dialog", lambda d: d.accept("test-token"))
    if entry == "model":
        p.click(TRIGGER)
        p.wait_for_selector("[data-main-model] option", state="attached")
        p.keyboard.press("Escape")
    else:
        p.click("#ctb-artifacts-toggle")
        if entry == "history":
            p.click("#ctb-tab-requests")
            p.click("#ctb-artifacts [data-retry]")
        else:
            p.click("#ctb-artifacts [data-unlock]")
    p.wait_for_selector(ALERT)
    p.wait_for_selector("#ctb-request-dock [data-open-questions]")
    assert p.is_visible(READER) and not p.is_visible(".con-well")
    assert p.reads == [CODEX] and not p.actions


def test_short_viewport_menu_does_not_push_the_input_off_screen(tools):
    p = tools
    p.data[CODEX]["models"][0]["label"] = "GPT-6.3-Astra"
    p.data[CODEX]["effort"] = "persistent"
    show(p, width=375)
    p.click("[data-read-toggle]")
    p.set_viewport_size({"width": 375, "height": 430})
    p.wait_for_selector(ALERT)
    p.wait_for_selector("#ctb-console[data-short]")
    p.locator(ALERT).click(trial=True)
    assert p.locator(".con-well").evaluate("e=>e.clientHeight >= 35")
    p.click(".con-head-more")
    p.wait_for_selector(TRIGGER)
    assert p.locator(".con-input").evaluate("e=>e.getBoundingClientRect().bottom <= innerHeight")
    assert p.locator(TRIGGER + " b").evaluate("e=>e.scrollWidth <= e.clientWidth+1")
    p.click(TRIGGER)
    assert p.locator("[data-main-model]").evaluate("e=>e.clientWidth > 175")


@pytest.mark.parametrize("width,height", [(375, 430), (320, 430), (390, 412), (568, 320)])
@pytest.mark.parametrize("native", [False, True])
def test_short_view_with_unanswered_native_questions(tools, native, width, height):
    from test_console_codex_questions_live import ANSWERING, QUEUED
    p = tools
    p.ctb_log = ANSWERING if native else QUEUED
    p.ctb_log_hash = "h-queued"
    # A board poll can replace the in-page copy during a viewport change.
    next(x for x in p.ctb_sessions if x["name"] == CODEX)["questions"] = 2
    p.evaluate("window.ctbSessionAll.find(x=>x.name==='codex_alpha').questions=2")
    show(p, width=width)
    p.click("[data-read-toggle]")
    p.set_viewport_size({"width": width, "height": height})
    p.wait_for_selector(".con-qbar [data-qkey='S-Left']")
    p.wait_for_selector("#ctb-console[data-short]")
    if native:
        p.locator(".con-qbar [data-qkey='S-Right']").click(trial=True)
    else:
        p.locator(ALERT).click(trial=True)
        p.locator(".con-qbar [data-qkey='S-Left']").click(trial=True)
    assert p.locator(".con-well").evaluate("e=>e.clientHeight >= 35")
    # Terminal feedback must still have room beside the native answer keys.
    status = p.locator('.con-notices [role=status]')
    status.evaluate("""e => {
        e.textContent = '더 이상 이전 내용이 없습니다';
        e.style.visibility = 'visible';
    }""")
    assert status.evaluate("e => e.clientHeight <= 30 && e.scrollWidth <= e.clientWidth")
    assert p.locator(".con-well").evaluate("e=>e.clientHeight >= 35")
    assert p.locator(".con-input").evaluate("e=>e.getBoundingClientRect().bottom <= innerHeight")


def publish_wait(p, name, status, count=0):
    row = next(s for s in p.ctb_sessions if s["name"] == name)
    row.update(state=status, questions=count)
    p.evaluate("""row => {
        Object.assign(window.ctbSessionAll.find(s => s.name === row.name), row);
        window.dispatchEvent(new CustomEvent('ctb:sessions'));
    }""", row)


@pytest.mark.parametrize("name,state,count", [(CLAUDE, "waiting", 0), (CODEX, "working", 2)])
def test_result_reader_surfaces_live_questions_once_without_selecting(tools, name, state, count):
    p = tools
    publish_wait(p, name, state, count)
    show(p, name=name)
    first = p.locator(CHOICES + " input").first
    first.wait_for()
    assert first.evaluate("i => i === document.activeElement")
    assert p.is_visible(READER) and p.get_attribute("[data-read-toggle]", "aria-pressed") == "true"
    assert not p.locator(CHOICES + " input:checked").count() and not p.actions
    p.click("[data-panel-back]")
    p.wait_for_selector(ALERT)
    assert p.is_visible("#ctb-figures")
    p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    p.wait_for_function("document.querySelector('#ctb-tab-choices b').textContent === '2'")
    p.wait_for_timeout(130)
    assert not p.is_visible(CHOICES)
    p.click(ALERT)
    assert first.evaluate("i => i === document.activeElement")
    assert not p.actions


def test_new_codex_count_refreshes_even_while_still_working_and_preserves_caret(tools):
    p = tools
    batch = p.data[CODEX].pop("choices")
    p.data[CODEX]["choices"] = []
    publish_wait(p, CODEX, "working")
    show(p)
    p.wait_for_selector(TRIGGER + ':has-text("GPT-Test")')
    p.fill(".con-input", "이어서 쓸 초안")
    p.data[CODEX]["choices"] = batch
    publish_wait(p, CODEX, "working", 2)
    p.wait_for_selector(CHOICES + " label", timeout=1800)
    assert p.input_value(".con-input") == "이어서 쓸 초안"
    assert p.locator(".con-input").evaluate("i => i === document.activeElement")
    assert not p.actions


def test_question_does_not_cover_a_follow_up_or_reopen_a_hidden_panel(tools):
    p = tools
    publish_wait(p, CODEX, "working")
    show(p)
    p.click("[data-open-questions]")
    draft = p.locator("#ctb-questions textarea:enabled")
    draft.fill("별도 질문")
    publish_wait(p, CODEX, "working", 2)
    p.wait_for_selector(ALERT)
    assert draft.is_visible() and draft.input_value() == "별도 질문"
    p.click("#ctb-artifacts-toggle")
    publish_wait(p, CLAUDE, "waiting")
    p.evaluate("window.ctbConsole.open('claude_alpha')")
    p.wait_for_selector(ALERT)
    assert p.is_visible(READER) and not p.is_visible("#ctb-artifacts")
    p.click(ALERT)
    assert p.is_visible(CHOICES) and not p.actions


def test_phone_shows_a_direct_question_action_without_covering_the_reader(tools):
    p = tools
    publish_wait(p, CLAUDE, "waiting")
    show(p, name=CLAUDE, width=390)
    p.wait_for_selector(ALERT)
    assert p.is_visible(READER) and not p.is_visible("#ctb-artifacts")
    p.click(ALERT)
    p.wait_for_selector(CHOICES + " label")
    assert p.is_visible(READER) and not p.actions


def test_live_claude_ask_beats_delayed_session_status_and_submits_both_tabs(tools):
    p = tools
    data = p.data[CLAUDE]
    data.update(terminal_questions=2, empty=False)
    data["choices"][0].update(header="개통 범위")
    data["choices"][1].update(header="서비스 계정", multi=False)
    publish_wait(p, CLAUDE, "working")
    show(p, name=CLAUDE)
    p.wait_for_selector(CHOICES + " label", timeout=2600)
    assert p.inner_text(ALERT) == "2"
    assert "개통 범위" in p.inner_text(CHOICES) and "서비스 계정" in p.inner_text(CHOICES)
    fields = p.locator(CHOICES + " fieldset")
    fields.nth(0).locator("input").nth(1).check()
    assert p.is_disabled("[data-choice-send]") and not p.actions
    fields.nth(1).locator("input").first.check()
    p.click("[data-choice-send]")
    p.wait_for_selector(ALERT, state="hidden")
    assert p.actions == [(CLAUDE, "answer-choice", dict(target=data["target"], answers=[
        dict(id=Q1, options=[1]), dict(id=Q2, options=[0])]))]


def test_incomplete_claude_dialog_has_an_explanation_and_recovers_on_refresh(tools):
    p = tools
    data = p.data[CLAUDE]
    questions = data.pop("choices")
    notice = "Claude에서 답변을 선택 중입니다. 전체 보기에서 선택한 내용을 확인하세요."
    data.update(choices=[], choice_notice=notice, empty=False)
    publish_wait(p, CLAUDE, "waiting")
    show(p, name=CLAUDE, width=390)
    p.wait_for_selector(ALERT, timeout=2600)
    p.click(ALERT)
    assert p.inner_text("[data-choice-empty]") == notice
    assert not p.is_visible("[data-choice-send]") and p.is_visible("[data-review-choice]")
    data.update(choices=questions, choice_notice="", terminal_questions=2)
    p.click("[data-choice-refresh]")
    p.wait_for_selector(CHOICES + " label")
    assert p.inner_text(ALERT) == "2" and not p.is_visible("[data-review-choice]")
    assert not p.is_visible("[data-choice-empty]") and not p.actions


def test_switching_to_a_waiting_session_focuses_the_question_above_an_empty_draft(tools):
    p = tools
    show(p)
    publish_wait(p, CLAUDE, 'waiting')
    p.evaluate("window.ctbConsole.open('claude_alpha', true)")
    first = p.locator(CHOICES + ' input').first
    first.wait_for()
    assert first.evaluate('i => i === document.activeElement')
    assert not p.actions and p.is_visible(READER)


@pytest.mark.parametrize("width", [390, 1380])
def test_an_unrecognized_prompt_is_counted_and_shown_in_choices(tools, width):
    p = tools
    text = "Bash command\n  git push <img> " + "a"*90 + "\nDo you want to proceed?\n❯ 1. Yes\n  2. No"
    p.data[CLAUDE].update(choices=[], waiting=text)
    show(p, width, name=CLAUDE)
    p.wait_for_selector(ALERT)
    assert p.inner_text(ALERT) == "1"
    if not p.is_visible(CHOICES):
        p.click(ALERT)
    preview = p.locator("[data-choice-waiting]")
    preview.wait_for()
    assert preview.text_content() == text and not preview.locator("img").count()
    assert preview.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    assert "입력을 기다립니다" in p.inner_text("[data-choice-empty]")
    p.data[CLAUDE].pop("waiting")
    p.click("[data-choice-refresh]")
    preview.wait_for(state="hidden")
    assert not p.is_visible(ALERT) and p.inner_text("[data-choice-empty]") == "지금 답할 질문이 없습니다."
    p.data[CLAUDE]["waiting"] = text
    p.click("[data-choice-refresh]")
    p.click("[data-review-choice]")
    p.wait_for_selector(".con-well")
    assert not p.actions and not p.ctb_keys


def terminal_prompt(uid=Q1, command="git push <img> " + "a"*90, **extra):
    return dict(id=uid, title="Do you want to proceed?", text="Bash command\n  " + command, partial=False, options=[
        dict(number=1, label="Yes"), dict(number=2, label="Yes, and don't ask again for " + "b"*80), dict(number=3, label="No")], **extra)


@pytest.mark.parametrize(("width", "pick"), [(390, 1), (390, 3), (1380, 2)])
def test_claude_permission_is_answered_in_choices(tools, width, pick):
    p = tools
    p.data[CLAUDE].update(choices=[], prompt=terminal_prompt())
    show(p, width, name=CLAUDE)
    p.wait_for_selector(ALERT)
    assert p.inner_text(ALERT) == "1"
    if not p.is_visible(CHOICES):
        p.click(ALERT)
    group = p.locator("[data-prompt-options]")
    group.wait_for()
    assert "git push <img>" in p.inner_text("[data-choice-waiting]") and not p.locator(CHOICES + " img").count()
    assert [t[:2] for t in group.locator("button").all_text_contents()] == ["1.", "2.", "3."]
    assert not group.locator("button:focus").count() and not p.actions
    assert p.locator(CHOICES).evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    assert all(b.bounding_box()["height"] >= 44 for b in group.locator("button").all())
    group.locator("button").nth(pick-1).click()
    group.wait_for(state="hidden")
    assert p.actions == [(CLAUDE, "terminal-choice", dict(target="b"*24, prompt=Q1, pick=pick))]
    assert "선택을 보냈습니다" in p.inner_text("[data-choice-message]") and not p.is_visible(ALERT)


def test_a_double_click_or_a_replaced_prompt_answers_only_once(tools):
    p = tools
    p.data[CLAUDE].update(choices=[], prompt=terminal_prompt())
    show(p, 390, name=CLAUDE)
    p.click(ALERT)
    old = p.locator("[data-prompt-options] button").first.element_handle()
    p.defer_action = True
    with p.expect_request("**/terminal-choice"):
        old.evaluate("b => { b.click(); b.click(); }")
    while not p.blocks:
        p.wait_for_timeout(20)
    p.data[CLAUDE]["prompt"] = terminal_prompt(Q2, "rm other")
    p.blocks[0].fulfill(json={"status": "chosen"})
    p.wait_for_selector("[data-choice-waiting]:has-text('rm other')")
    p.wait_for_selector("[data-prompt-options] button:enabled")
    old.evaluate("b => b.click()")
    assert len(p.actions) == 1


@pytest.mark.parametrize("width", [390, 1380])
def test_a_permission_with_a_time_limit_says_so_and_keeps_its_buttons(tools, width):
    p = tools
    p.data[CLAUDE].update(choices=[], prompt=terminal_prompt(command="line\n"*120 + "rm last", deadline="1:59"))
    show(p, width, name=CLAUDE)
    p.wait_for_selector(ALERT)
    if not p.is_visible(CHOICES):
        p.click(ALERT)
    limit = p.locator("[data-prompt-deadline]")
    limit.wait_for()
    assert "1:59 뒤" in limit.inner_text() and not p.is_visible("[data-prompt-partial]")
    button = p.locator("[data-prompt-options] button").last
    before = button.element_handle()
    p.data[CLAUDE]["prompt"]["deadline"] = "1:52"
    p.click("[data-choice-refresh]")
    p.wait_for_function("document.querySelector('[data-prompt-deadline]').textContent.includes('1:52')")
    assert before.evaluate("b => b.isConnected"), "a tick replaced the button under the finger"
    # A long command scrolls in its own box, so the answer stays reachable.
    assert button.evaluate("b => b.getBoundingClientRect().bottom <= innerHeight")
    button.click()
    p.locator("[data-prompt-options]").wait_for(state="hidden")
    assert p.actions[-1][2]["pick"] == 3


@pytest.mark.parametrize("width", [390, 1380])
def test_an_unknown_dialog_is_worked_with_keys_without_the_full_terminal(tools, width):
    p = tools
    screen = "Pick a colour <img>\n  ◉ Red  ○ Blue\nspace to flip"
    p.data[CLAUDE].update(choices=[], waiting=screen, keys=dict(id=Q1, text=screen))
    show(p, width, name=CLAUDE)
    p.wait_for_selector(ALERT)
    if not p.is_visible(CHOICES):
        p.click(ALERT)
    keys = p.locator("[data-terminal-keys] button")
    keys.first.wait_for()
    assert p.inner_text("[data-choice-waiting]") == screen and "키로 답하세요" in p.inner_text("[data-choice-empty]")
    assert not p.locator("[data-terminal-keys] button:focus").count()
    assert p.locator(CHOICES).evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    assert all(b.bounding_box()["height"] >= 44 for b in keys.all())
    p.after_key = lambda data: data.update(keys=dict(id=Q2, text=screen.replace("◉ Red  ○", "○ Red  ◉")))
    keys.nth(1).click()
    p.wait_for_selector("[data-choice-waiting]:has-text('◉ Blue')")
    p.wait_for_selector("[data-terminal-keys] button:enabled")
    p.after_key = lambda data: (data.pop("keys"), data.pop("waiting"))
    keys.nth(2).click()
    p.locator("[data-terminal-keys]").wait_for(state="hidden")
    assert p.actions == [(CLAUDE, "terminal-key", dict(target="b"*24, screen=Q1, key="Down")),
                         (CLAUDE, "terminal-key", dict(target="b"*24, screen=Q2, key="Enter"))]
