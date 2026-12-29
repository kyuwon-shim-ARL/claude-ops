"""Use the shipped UI and routes, with a local transcript and a model double."""

from urllib.parse import urlsplit

import pytest
from test_reading_live import ASK, READER, board, show  # noqa: F401
from test_result_listen_live import AUDIO
from test_result_questions import chat  # noqa: F401

from ctb_dashboard import question_store as store
from ctb_dashboard import questions, server

BOX = ASK + " textarea"
SCOPE = ASK + " [data-scope]"
DIALOG = "#ctb-context"
SESSION = "claude_alpha"


@pytest.fixture
def side(board, chat, monkeypatch):  # noqa: F811
    p = board
    p.set_default_timeout(5500)
    p.models_called = []
    p.previews = []
    p.sent = []
    # The offline page fixture does not fetch the external theme script.
    p.add_init_script("window.tailwind = {}")
    p.errors = []
    p.delay = False
    p.delayed = []
    p.drop = False
    p.on("pageerror", lambda error: p.errors.append(str(error)))
    client = chat[0]
    p.base = "/api/sessions/" + SESSION + "/turns"
    turn = client.get(p.base).json()["turns"][-1]
    p.turn_url = p.base + "/" + turn["id"]
    p.client = client
    p.version = turn["version"]

    def seed(i, *, excerpt="", answer="", provider="claude"):
        req = questions.Question(
            question=f"메모 {i}번은?", provider=provider, version=p.version, excerpt=excerpt
        )
        return store.record(server._STATE_DIR, SESSION, turn["id"], req, answer or f"{i}번 답변")["id"]

    def model(req, data, origin=None):
        p.models_called.append(data)
        return f"검토 {len(p.models_called)} [S1] [S2] [S999]"

    def api(route):
        req = route.request
        assert req.headers.get("x-ctb-secret") == "test-token"
        parts = urlsplit(req.url)
        path = parts.path + ("?" + parts.query if parts.query else "")
        response = client.request(
            req.method,
            path,
            content=req.post_data,
            headers={"Content-Type": "application/json", "Sec-Fetch-Mode": "cors"},
        )
        if path.endswith("/context"):
            p.previews.append(response.json())
        if path.endswith("/question"):
            p.sent.append(req.post_data_json)
            if p.delay:
                p.delayed.append((route, response))
                return
            if p.drop:
                return route.abort("failed")
        route.fulfill(status=response.status_code, json=response.json())

    monkeypatch.setattr(questions, "_run", model)
    monkeypatch.setattr(questions.turns, "origin", lambda name, provider: {"session": "s", "cwd": "/", "model": ""})
    p.route("**/api/sessions/*/turns**", api)
    p.seed = seed
    yield p
    assert not p.errors
    assert not p.ctb_keys


def start(p, width=1280, height=800):
    show(p, width, SESSION)
    p.set_viewport_size({"width": width, "height": height})
    p.wait_for_selector(READER + " .rd-prose")
    p.keyboard.press("Control+/")
    p.wait_for_selector(ASK + " [data-context-ready]")


def test_main_model_update_rebuilds_the_preview_and_does_not_retarget_a_send(side):
    p = side
    main = dict(provider="claude", current="opus", effort="max", target="c"*24, choices=[],
                models=[dict(id=k, label=k.capitalize(), efforts=[]) for k in ("sonnet","opus")])
    p.route("**/claude_alpha/controls", lambda r: r.fulfill(json=main))
    start(p)
    p.wait_for_function("document.querySelector('[data-effort]').value === 'max'")
    p.wait_for_selector(ASK + " [data-context-ready]")
    original = p.previews[-1]["fingerprint"]
    p.fill(BOX, "새 모델로 보내기")
    main.update(current="sonnet", effort="high")
    with p.expect_response("**/context"):
        p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    p.wait_for_selector(ASK + " [data-context-ready]")
    assert original != p.previews[-1]["fingerprint"] and not p.models_called
    selected = p.previews[-1]["fingerprint"]
    p.delay = True
    p.click("[data-ask-send]")
    p.wait_for_selector("[data-ask-send]:has-text('대기')")
    main.update(current="opus", effort="low")
    p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    p.wait_for_selector('#ctb-session-model:has-text("Opus")')
    assert p.input_value('[data-model]') == "sonnet" and p.is_disabled('[data-follow-model]')
    route, response = p.delayed.pop()
    assert response.status_code == 200
    route.fulfill(json=response.json())
    p.wait_for_selector('[data-chat] .rd-meta:has-text("sonnet · high")')
    assert len(p.sent) == 1 and p.sent[0]["context"]["fingerprint"] == selected
    assert p.sent[0]["model"] == "sonnet" and p.sent[0]["effort"] == "high"
    assert p.input_value("[data-model]") == "opus" and p.input_value("[data-effort]") == "low"


def ready(p, included):
    p.wait_for_function(
        """n => document.querySelector('#ctb-questions [data-context-ready]')?.dataset.contextReady === String(n)""",
        arg=included,
    )


def test_choose_first_quote_even_when_paged_and_inspect_before_sending(side):
    p = side
    for i in range(1, 26):
        p.seed(i, excerpt=f"단서 {i}번")
    start(p)
    ready(p, 0)
    assert "25쌍 제외" in p.inner_text(SCOPE)
    p.check("[data-extend]")
    ready(p, 25)
    p.click("[data-older-questions]")
    p.click('[data-attach-pair="1"]')
    assert "단서 1번" in p.inner_text(DIALOG)
    p.click("[data-pin-pair]")
    ready(p, 25)
    p.click("[data-context-preview] summary")
    assert "단서 1번" in p.inner_text("[data-material]")
    assert "단서 25번" in p.inner_text("[data-material]")
    p.click("[data-context-preview] summary")
    count = len(p.previews)
    p.focus(BOX)
    p.keyboard.type("test")
    p.fill(BOX, "첫 단서와 끝 단서를 비교해 줘")
    p.dispatch_event(BOX, "keydown", {"key": "Enter", "isComposing": True})
    assert len(p.previews) == count and not p.models_called
    p.keyboard.press("Enter")
    p.wait_for_selector('[data-reference="S1"]')
    assert len(p.models_called) == 1
    data = p.models_called[0]
    assert len(data["history"]) == 25
    assert data["history"][0]["excerpt"] == "단서 1번"
    assert data["history"][-1]["excerpt"] == "단서 25번"
    assert p.sent[0]["history"] == [] and p.sent[0]["context"]["selection"]["pins"] == [{"id": 1}]
    ready(p, 0)
    assert not p.locator("[data-unpin]").count()


@pytest.mark.parametrize("width,height", [(1280, 800), (390, 844)])
def test_cited_source_returns_to_same_editor_and_invalid_reference_stays_inert(side, width, height):
    p = side
    p.evaluate(AUDIO)
    start(p, width, height)
    p.fill(BOX, "현재 근거는?")
    p.keyboard.press("Enter")
    p.wait_for_selector('[data-reference="S2"]')
    assert not p.locator('[data-reference="S999"]').count()
    assert "확인 불가" in p.inner_text(ASK + " [data-chat]")
    p.click("[data-speak-reply]")
    speech = p.evaluate("[spoken.length, cancelled]")
    assert speech[0] == 1
    p.fill(BOX, "계속 작성하던 질문")
    p.eval_on_selector(BOX, "n => n.setSelectionRange(3,6)")
    scroll = p.eval_on_selector(ASK + " [data-chat]", "n => n.scrollTop")
    p.click('[data-reference="S2"]')
    p.wait_for_selector("[data-whole-source]")
    assert "보낸 구간" in p.inner_text(DIALOG)
    p.click("[data-whole-source]")
    assert p.locator(DIALOG + " mark").count() == 2
    assert p.eval_on_selector(DIALOG, "n => n.scrollWidth <= n.clientWidth + 1")
    p.keyboard.press("Escape")
    assert p.is_visible(BOX) and not p.is_visible(DIALOG)
    assert p.input_value(BOX) == "계속 작성하던 질문"
    assert p.evaluate("[spoken.length, cancelled]") == speech
    assert p.eval_on_selector(ASK + " [data-chat]", "n => n.scrollTop") == scroll
    assert p.eval_on_selector(BOX, "n => [n.selectionStart,n.selectionEnd]") == [3, 6]
    assert p.eval_on_selector(ASK, "n => n.scrollWidth <= n.clientWidth + 1")
    assert len(p.models_called) == 1


def test_search_and_pin_just_one_range_and_reset_inclusion(side):
    p = side
    p.seed(1, excerpt="해당 표", answer="🐱" * 16000 + "고친 값 27" + "나" * 15000)
    start(p)
    p.fill(BOX, "고친 값")
    p.click("[data-open-context]")
    p.click('[data-hit-pair="1"]')
    p.wait_for_selector("[data-pin-answer]")
    p.eval_on_selector(
        "[data-pin-answer]",
        """n => {
        let i = n.value.indexOf('고친 값')
        n.setSelectionRange(i, i + 7)
        n.dispatchEvent(new Event("select"))
    }""",
    )
    p.click("[data-pin-pair]")
    ready(p, 1)
    assert p.previews[-1]["sources"][-1]["text"] == "고친 값 27"
    p.uncheck("[data-include]")
    ready(p, 0)
    assert not p.locator("[data-unpin]").count()
    p.check("[data-include]")
    ready(p, 0)
    assert not p.is_checked("[data-extend]")
    p.click("[data-open-context]")
    p.click("[data-manual-quote]")
    p.fill("[data-quote-input]", "직접 인용문")
    p.click("[data-use-quote]")
    ready(p, 0)
    p.click("[data-ask-send]")
    p.wait_for_selector('[data-reference="S2"]')
    assert p.models_called[0]["excerpt"] == "직접 인용문"
    assert p.models_called[0]["history"] == []


def test_ten_normal_sends_no_confirmation_and_no_reused_consent_on_switch(side):
    p = side
    p.seed(1, excerpt="첫 범위")
    start(p)
    p.check("[data-extend]")
    for i in range(1, 11):
        ready(p, i)
        p.fill(BOX, f"일반 문답 {i}")
        assert not p.is_visible("[data-share-confirm]")
        p.keyboard.press("Enter")
        ready(p, i + 1)
    assert len(p.models_called) == 10
    p.click(ASK + " [data-provider=codex]")
    ready(p, 0)
    assert not p.is_checked("[data-extend]")
    p.click('[data-attach-pair="1"]')
    p.click("[data-pin-pair]")
    ready(p, 1)
    p.fill(BOX, "다른 공급자에 전달")
    p.keyboard.press("Enter")
    assert len(p.models_called) == 10 and p.is_disabled("[data-ask-send]")
    p.check("[data-share-confirm]")
    p.click("[data-ask-send]")
    ready(p, 0)
    assert len(p.models_called) == 11
    assert not p.is_checked("[data-share-confirm]") and not p.locator("[data-unpin]").count()


def change_elsewhere(p, action):
    page = p.client.get(p.turn_url + "/questions").json()
    summary = page["summary"]
    result = p.client.post(
        p.turn_url + "/questions",
        json={
            "action": action,
            "version": p.version,
            "generation": summary.get("generation", 0),
            "last": summary["last"],
        },
    )
    assert result.status_code == 200


def test_other_tab_archive_restore_prevents_stale_send_and_needs_reapproval(side):
    p = side
    p.seed(1)
    start(p)
    ready(p, 1)
    p.fill(BOX, "작성 중인 질문")
    change_elsewhere(p, "archive")
    change_elsewhere(p, "restore")
    p.keyboard.press("Enter")
    ready(p, 0)
    assert p.input_value(BOX) == "작성 중인 질문"
    assert not p.is_checked("[data-include]") and not p.models_called
    p.check("[data-include]")
    ready(p, 1)
    p.click("[data-ask-send]")
    p.wait_for_selector('[data-reference="S1"]')
    assert len(p.models_called) == 1 and len(p.models_called[0]["history"]) == 1
    p.reload()
    show(p, name=SESSION)
    p.wait_for_selector(ASK + ' [data-context-ready="0"]')
    assert not p.is_checked("[data-include]")


def test_lost_response_is_recovered_by_its_number_not_replayed(side):
    p = side
    start(p)
    p.drop = True
    p.fill(BOX, "연결 중단")
    p.keyboard.press("Enter")
    p.wait_for_selector("[data-ask-status] button")
    assert len(p.models_called) == 1
    p.keyboard.press("Enter")
    assert len(p.models_called) == 1
    p.reload()
    show(p, name=SESSION)
    p.wait_for_selector('[data-reference="S2"]')
    assert p.input_value(BOX) == ""
    assert len(p.models_called) == 1
    assert p.locator("[data-chat] [data-exchange]").count() == 1


def test_delayed_reply_cannot_steal_the_other_session_editor(side):
    p = side
    start(p)
    p.delay = True
    p.fill(BOX, "늦을 질문")
    p.keyboard.press("Enter")
    p.wait_for_selector("[data-ask-send]:disabled")
    with p.expect_request("**/api/sessions/claude_beta/turns*"):
        p.evaluate("ctbConsole.open('claude_beta')")
    p.fill(".con-input", "다른 세션의 편집기")
    assert p.delayed and len(p.models_called) == 1
    for route, response in p.delayed:
        route.fulfill(json=response.json())
    p.wait_for_function("!JSON.stringify(sessionStorage).includes('늦을 질문')")
    assert p.evaluate("ctbConsole._state.session") == "claude_beta"
    assert p.input_value(".con-input") == "다른 세션의 편집기"
    assert p.locator(".con-input").evaluate("n => document.activeElement === n")
    p.evaluate("ctbConsole.open('claude_alpha')")
    p.wait_for_selector('[data-reference="S2"]')
    assert p.locator("[data-exchange]").count() == 1


def test_unsaved_reply_can_be_exported_but_not_reused(side, monkeypatch):
    from ctb_dashboard import question_context
    from ctb_dashboard.answer_source import AnswerError

    def unavailable(*args):
        raise AnswerError(503, "unavailable")

    monkeypatch.setattr(question_context, "_complete", unavailable)
    p = side
    start(p)
    p.fill(BOX, "저장 실패 시험")
    p.keyboard.press("Enter")
    p.wait_for_selector('[data-ask-status]:has-text("내보내세요")')
    assert p.is_disabled("[data-clear-chat]")
    assert not p.locator("[data-attach-pair]").count()
    with p.expect_download() as saved:
        p.click("[data-export-chat]")
    assert "검토 1" in saved.value.path().read_text()
    assert len(p.models_called) == 1
    assert p.client.get(p.turn_url + "/questions").json()["items"] == []


def test_unicode_draft_counts_characters_and_typing_does_not_trigger_preview(side):
    p = side
    start(p)
    before = len(p.previews)
    p.fill(BOX, "📝" * 2999 + "마")
    assert p.input_value(BOX) == "📝" * 2999 + "마" and not p.is_disabled("[data-ask-send]")
    p.fill(BOX, "다" * 3001)
    assert p.input_value(BOX) == "다" * 3001 and p.is_disabled("[data-ask-send]")
    p.keyboard.press("Enter")
    assert not p.models_called and len(p.previews) == before
    p.fill(BOX, "🐱" * 2999 + "끝")
    p.keyboard.press("Enter")
    p.wait_for_selector('[data-reference="S2"]')
    assert p.models_called[0]["question"] == "🐱" * 2999 + "끝"


def test_provider_pause_keeps_archived_and_imported_history_exportable(side, monkeypatch):
    p = side
    p.seed(1, answer="긴 답변" * 5000, excerpt="과거 인용")
    store.recover(
        server._STATE_DIR,
        SESSION,
        p.turn_url.rsplit("/", 1)[1],
        p.version,
        [dict(provider="codex", model="", question="복원한 질문", answer="복구한 원문")],
    )
    change_elsewhere(p, "archive")
    monkeypatch.setenv("CTB_QUESTION_CONTEXT_DISABLED", "claude")
    start(p)
    p.click("[data-restore-chat]")
    p.wait_for_selector('[data-chat] :text("복구한 원문")')
    ready(p, 0)
    assert not p.is_visible("[data-include]") and not p.is_visible("[data-extend]")
    assert not p.locator("[data-attach-pair]").count()
    with p.expect_download() as saved:
        p.click("[data-export-chat]")
    body = saved.value.path().read_text()
    assert "복구한 원문" in body and "과거 인용" in body and body.count("긴 답변") == 5000
    p.fill(BOX, "현재 결과만")
    p.keyboard.press("Enter")
    p.wait_for_selector('[data-reference="S1"]')
    assert len(p.models_called) == 1 and p.models_called[0]["history"] == []
