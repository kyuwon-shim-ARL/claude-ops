"""Native terminal answers and custom answers in the panel share the same inbox."""
import pytest

from test_console_codex_questions_live import ANSWERING
from test_reading_live import board, show  # noqa: F401
from test_session_tools_live import (  # noqa: F401
    ALERT, CHOICES, CLAUDE, CODEX, Q1, Q2, KEY, publish_wait, tools,
)

OTHER = '[data-choice-other]'
NOTE = 'textarea[data-choice-text]'
SEND = '[data-choice-send]'


@pytest.mark.parametrize("width", [390, 1380])
def test_custom_radio_answer_survives_toggle_poll_and_validation_then_sends_once(tools, width):  # noqa: F811
    p = tools
    show(p, width)
    p.click(ALERT)
    first, second = p.locator(CHOICES + " fieldset").all()
    first.locator(OTHER).click()
    note = first.locator(NOTE)
    assert note.evaluate("el=>el===document.activeElement")
    note.fill("  ")
    assert p.is_disabled(SEND)
    note.fill("  Aside 브라우저예요.\nPC 버전입니다. ")
    assert not p.actions and p.is_enabled(SEND)
    first.locator('input[value="1"]').click()
    assert not note.is_visible()
    first.locator(OTHER).click()
    assert note.input_value().strip() == "Aside 브라우저예요.\nPC 버전입니다."
    second.locator('input[value="0"]').click()
    with p.expect_response("**/controls"):
        p.click("[data-choice-refresh]")
    assert "Aside" in note.input_value()
    assert note.evaluate("el=> el.clientWidth > 160 && el.getBoundingClientRect().right <= innerWidth")
    assert "Aside" not in p.evaluate("JSON.stringify([localStorage,sessionStorage])")
    p.reject_action = True
    p.click(SEND)
    p.wait_for_selector('[data-choice-message].su-error')
    assert "Aside" in note.input_value()
    p.reject_action = False
    p.click(SEND)
    p.wait_for_selector(CHOICES + ':has-text("보냈습니다")')
    assert p.actions[-1] == (CODEX, "answer-choice", dict(target=KEY, answers=[
        dict(id=Q1, text="Aside 브라우저예요.\nPC 버전입니다."), dict(id=Q2, options=[0])]))
    assert len(p.actions) == 2 and not p.is_visible(NOTE)


def test_custom_and_checked_claude_answers_compose_and_clear_together(tools):  # noqa: F811
    p = tools
    show(p, name=CLAUDE)
    p.click(ALERT)
    first, second = p.locator(CHOICES + " fieldset").all()
    first.locator(OTHER).click()
    first.locator(NOTE).fill("자유 답변")
    assert p.is_disabled(SEND)
    second.locator('input[value="1"]').click()
    second.locator(OTHER).click()
    assert p.is_disabled(SEND)
    second.locator(NOTE).fill("한 항목 더")
    p.click('[data-choice-clear]')
    assert not p.locator(CHOICES + ' input:checked').count() and not p.actions
    first.locator('input[value="0"]').click()
    second.locator(OTHER).click()
    assert not second.locator(NOTE).input_value()
    second.locator(NOTE).fill("항목 추가")
    second.locator('input[value="0"]').click()
    p.click(SEND)
    p.wait_for_selector(CHOICES + ':has-text("보냈습니다")')
    assert p.actions[-1][2]['answers'] == [dict(id=Q1, options=[0]),dict(id=Q2, options=[0], text="항목 추가")]


@pytest.mark.parametrize("failed", [True, False])
def test_terminal_submit_rechecks_without_board_count_change_and_preserves_other_draft(tools, failed):  # noqa: F811
    p = tools
    p.ctb_log, p.ctb_log_hash = ANSWERING, 'native'
    publish_wait(p, CODEX, 'working', 2)
    show(p)
    p.wait_for_selector(CHOICES + " fieldset")
    p.click("[data-read-toggle]")
    first, second = p.locator(CHOICES + " fieldset").all()
    first.locator('input[value="0"]').click()
    second.locator(OTHER).click()
    second.locator(NOTE).fill("남아 있어야 합니다")
    keys = []

    def route(r):
        keys.append(r.request.post_data_json["key"])
        r.fulfill(status=409 if failed else 200, json={})

    p.route('**/api/sessions/*/key', route)
    with p.expect_response('**/key'):
        p.click('[data-qkey=Enter]')
    if failed:
        p.wait_for_timeout(350)
        assert p.locator(CHOICES + " fieldset").count() == 2
        assert p.is_enabled(SEND)
    else:
        # First controls response may precede Codex writing its answer.
        p.wait_for_timeout(100)
        p.data[CODEX]["choices"].pop(0)
        p.wait_for_function("document.querySelectorAll('#ctb-choices fieldset').length===1",timeout=1700)
        assert p.locator(CHOICES + " legend").inner_text().endswith("어떤 결과를 확인할까요?")
        assert p.locator("#ctb-tab-choices b").text_content() == "1"
        assert "보내기" in p.inner_text(SEND) and "1개" in p.inner_text(SEND)
        assert p.is_enabled(SEND)
    assert p.locator(CHOICES+" textarea:visible").input_value() == "남아 있어야 합니다"
    assert not p.actions and keys == ['Enter']


def test_refresh_while_composing_retires_only_submitted_id_and_keeps_caret(tools):  # noqa: F811
    p = tools
    show(p)
    p.click(ALERT)
    p.locator(OTHER).nth(1).click()
    field = p.locator(NOTE + ':visible')
    field.fill("작성 중인 답변")
    field.evaluate("e => e.setSelectionRange(1, 3)")
    p.data[CODEX]["choices"].pop(0)
    p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    p.wait_for_function("document.querySelectorAll('#ctb-choices fieldset').length===1")
    assert field.evaluate("el => el === document.activeElement && el.selectionStart===1 && el.selectionEnd===3")
    assert field.input_value() == "작성 중인 답변"
    p.data[CODEX]["choices"].clear()
    p.click("[data-choice-refresh]")
    p.wait_for_selector(CHOICES + " fieldset", state="detached")
    assert not p.is_visible(SEND) and not p.actions


def test_codex_text_only_question_starts_with_editor_and_accepts_blank_other_questions(tools):  # noqa: F811
    p = tools
    p.data[CODEX]["choices"][0]["options"] = []
    publish_wait(p,CODEX,"working",2)
    show(p)
    note = p.locator(CHOICES + ' fieldset').first.locator(NOTE)
    note.wait_for()
    assert note.evaluate('el=>el===document.activeElement')
    assert not p.locator(CHOICES + ' fieldset').first.locator('input').count()
    assert p.is_disabled(SEND)
    note.fill('글로만 답하는 경우')
    p.click(SEND)
    p.wait_for_selector(CHOICES + ':has-text("보냈습니다")')
    assert p.actions[-1][2]['answers'] == [dict(id=Q1, text="글로만 답하는 경우")]
    assert p.locator(CHOICES + ' fieldset').count()==1


def test_last_question_answered_on_main_does_not_keep_a_stale_prompt(tools):  # noqa: F811
    p = tools
    p.ctb_log, p.ctb_log_hash = ANSWERING, 'native'
    p.data[CODEX]["choices"].pop()
    publish_wait(p, CODEX, 'working', 1)
    show(p)
    p.wait_for_selector(CHOICES + " fieldset")
    p.click("[data-read-toggle]")
    def route(r):
        p.data[CODEX].update(choices=[], terminal_questions=0)
        r.fulfill(json={})
    p.route('**/api/sessions/*/key',route)
    p.click('[data-qkey=Enter]')
    p.wait_for_selector(CHOICES + " fieldset", state="detached", timeout=1650)
    assert not p.is_visible(SEND) and not p.is_visible(ALERT)
    assert '대기 중인 질문이 있습니다' not in p.inner_text(CHOICES)
    assert '메인에서 처리한 질문' in p.inner_text(CHOICES)
    assert not p.actions
