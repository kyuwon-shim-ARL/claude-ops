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

    for suffix in ("controls", "model", "answer-choice"):
        p.route("**/api/sessions/*/" + suffix, route)
    yield p
    assert not p.ctb_keys and not p.questions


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
    assert not panel.locator("img").count() and not p.is_visible("[data-choice-empty]")
    assert not p.is_visible("[data-choice-send]") and not p.locator(CHOICES+" input").count()
    assert panel.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    p.click("[data-review-command]")
    p.wait_for_selector(".con-well")
    assert p.inner_text("[data-read-toggle]") == "보던 답변"
    p.click("[data-read-toggle]")
    p.wait_for_selector(READER+" td")
    assert not p.actions and not p.ctb_keys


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
    p.click(READER + " .su-usage summary")
    assert "gpt-older" in p.inner_text(READER)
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


def test_switching_to_a_waiting_session_focuses_the_question_above_an_empty_draft(tools):
    p = tools
    show(p)
    publish_wait(p, CLAUDE, 'waiting')
    p.evaluate("window.ctbConsole.open('claude_alpha', true)")
    first = p.locator(CHOICES + ' input').first
    first.wait_for()
    assert first.evaluate('i => i === document.activeElement')
    assert not p.actions and p.is_visible(READER)
