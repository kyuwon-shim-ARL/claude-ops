"""Question work belongs to its exact result, even on a quick session switch."""

import pytest
from test_reading_live import ASK, LIST, PANEL, READER, board, show, turn  # noqa: F401

BOX = ASK + ' textarea'
MAIN = '.con-input'
TARGET = '[data-question-target]'


def begin(p, width=1380):
    show(p, width)
    p.wait_for_selector(READER + ' td')
    p.fill(MAIN, '본 작업')
    p.keyboard.press('Control+/')
    p.wait_for_selector(BOX + ':enabled')


def page_focus(p, selector):
    return p.locator(selector).evaluate('e => document.activeElement === e')


def other(p, draft=''):
    names = p.locator('[data-switch-session]').evaluate_all('rows => rows.map(r => r.dataset.switchSession)')
    p.keyboard.press('Control+' + str(names.index('claude_alpha') + 1))
    p.wait_for_selector(READER + ':has-text("최종 결과 other")')
    assert not p.is_visible(ASK) and p.input_value(MAIN) == draft


def back(p):
    p.keyboard.press('Control+Tab')
    p.wait_for_selector(BOX + ':enabled')


def test_question_input_is_work_and_sending_stops_the_clock_until_the_answer(board):
    p = board
    begin(p)
    p.evaluate('ctbConsole._advanceGaze(310000);ctbConsole._gaze.typedAt = 0')
    p.fill(BOX, '이 값은 어떻게 계산했어?')
    before = p.evaluate('ctbConsole._gazeMs()')
    p.wait_for_timeout(1250)
    assert p.evaluate('ctbConsole._gazeMs()') == before
    p.defer = True
    p.keyboard.press('Enter')
    p.wait_for_selector('[data-ask-send]:has-text("대기")')
    assert p.evaluate('ctbConsole._gazeMs()') == 0
    assert p.get_attribute('#ctb-console .ctb-gaze', 'data-gaze-level') == '0'
    p.evaluate('ctbConsole._gaze.typedAt -= 30000')
    p.wait_for_timeout(1250)
    assert p.evaluate('ctbConsole._gazeMs()') == 0
    p.held.pop().fulfill(json={'answer': '새 답변'})
    p.wait_for_selector('[data-chat]:has-text("새 답변")')
    p.evaluate('ctbConsole._gaze.typedAt -= 30000')
    p.wait_for_timeout(1250)
    assert p.evaluate('ctbConsole._gazeMs()') > 0
    assert not p.ctb_keys and len(p.questions) == 1


def test_editing_only_a_side_draft_never_counts_as_a_skipped_visit(board):
    p = board
    show(p)
    p.wait_for_selector(READER + ' td')
    p.click('[data-open-questions]')
    p.fill(BOX, '초안만 작성')
    p.evaluate('ctbConsole._backdateVisit(10000)')
    other(p)
    assert not p.evaluate("""JSON.parse(localStorage.getItem('ctb_passes') || '[]')
                             .some(x => x.name === 'codex_alpha')""")
    assert not p.questions and not p.ctb_keys


@pytest.mark.parametrize('width', [390, 1380])
def test_return_restores_exact_question_model_and_caret_even_after_a_new_answer(board, width):
    p = board
    begin(p, width)
    p.select_option(TARGET, 'one')
    p.click('[data-provider="claude"]')
    p.select_option('[data-model]', 'opus')
    p.fill(BOX, '앞 질문 끝')
    p.locator(BOX).evaluate("e => e.setSelectionRange(2,4,'backward')")
    other(p)
    p.turns[-1] = turn('four', '새 답변 도착')
    p.fill(MAIN, '다른 세션 작업')
    back(p)
    assert p.input_value(TARGET) == 'one' and '최종 결과 one' in p.text_content(READER)
    assert p.input_value('[data-model]') == 'opus'
    assert p.get_attribute('[data-provider=claude]', 'aria-pressed') == 'true'
    assert p.input_value(BOX) == '앞 질문 끝' and p.input_value(MAIN) == '본 작업'
    assert page_focus(p, BOX)
    assert p.locator(BOX).evaluate('b => [b.selectionStart,b.selectionEnd,b.selectionDirection]') == [2,4,'backward']
    p.keyboard.insert_text('내용')
    assert p.input_value(BOX) == '앞 내용 끝'
    assert '앞 내용 끝' not in p.evaluate('JSON.stringify(localStorage)')
    p.keyboard.press('Control+/')
    assert not p.is_visible(PANEL) and page_focus(p, MAIN)
    other(p, '다른 세션 작업')
    p.keyboard.press('Control+Tab')
    p.wait_for_selector(READER + ' td')
    assert not p.is_visible(ASK)
    assert not p.questions and not p.ctb_keys


def test_two_conversations_and_search_escape_keep_their_own_cursors(board):
    p = board
    begin(p)
    p.fill(BOX, '원래 질문')
    p.locator(BOX).evaluate('e => e.setSelectionRange(1,1)')
    p.keyboard.press('Control+f')
    p.fill('[aria-controls="ctb-search-list"]', 'beta')
    p.keyboard.press('Escape')
    assert page_focus(p, BOX)
    p.keyboard.press('Control+f')
    p.fill('[aria-controls="ctb-search-list"]', 'claude:beta')
    p.keyboard.press('Enter')
    p.wait_for_selector(READER + ':has-text("최종 결과 other")')
    p.keyboard.press('Control+/')
    p.fill(BOX, '별개 초안')
    back(p)
    assert page_focus(p, BOX) and p.input_value(BOX) == '원래 질문'
    assert p.locator(BOX).evaluate('e=>e.selectionStart') == 1
    back(p)
    assert page_focus(p, BOX) and p.input_value(BOX) == '별개 초안'
    assert p.input_value(TARGET) == 'other'
    assert not p.questions and not p.ctb_keys


def test_background_answer_returns_to_its_own_thread_without_hijacking_another(board):
    p = board
    begin(p)
    p.defer = True
    p.fill(BOX, '첫 세션 질문')
    p.keyboard.press('Enter')
    p.wait_for_selector('[data-ask-send]:has-text("대기")')
    other(p)
    p.fill(MAIN, '계속 입력')
    p.evaluate('ctbConsole._gaze.typedAt = 0')
    p.wait_for_timeout(1200)
    assert p.evaluate('ctbConsole._gazeMs()') > 0
    p.held.pop().fulfill(json={'answer':'첫 세션에만 도착'})
    p.wait_for_timeout(100)
    assert page_focus(p, MAIN) and '첫 세션에만 도착' not in p.inner_text('#ctb-console')
    back(p)
    p.wait_for_selector('[data-chat]:has-text("첫 세션에만 도착")')
    assert page_focus(p, BOX) and p.input_value(BOX) == ''
    assert len(p.questions) == 1 and not p.ctb_keys


def test_a_replaced_result_never_inherits_a_question_or_its_draft(board):
    p = board
    begin(p)
    p.fill(BOX, '이전 자료 비공개')
    other(p)
    p.turns = [turn('new', '완전히 다른 요청')]
    p.keyboard.press('Control+Tab')
    p.wait_for_selector(READER + ':has-text("최종 결과 new")')
    assert not p.is_visible(ASK) and '이전 자료 비공개' not in p.input_value(BOX)
    p.keyboard.press('Control+/')
    p.wait_for_selector(BOX + ':enabled')
    assert not p.input_value(BOX) and p.input_value(TARGET) == 'new'
    assert not p.questions and not p.ctb_keys


def test_main_editor_keeps_its_selection_if_work_continued_beside_the_question(board):
    p = board
    begin(p)
    p.fill(BOX, '별도 질문')
    p.fill(MAIN, '앞 내용 뒤')
    p.locator(MAIN).evaluate('e => e.setSelectionRange(2,4)')
    other(p)
    back(p)
    assert page_focus(p, MAIN)
    p.keyboard.insert_text('수정')
    assert p.input_value(MAIN) == '앞 수정 뒤'
    assert p.input_value(BOX) == '별도 질문' and not p.ctb_keys


def test_switch_keeps_question_and_result_scroll_and_back_returns_to_filtered_list(board):
    p = board
    p.turns = [turn(str(n), '검증 요청 ' + str(n)) for n in range(36)]
    detail = {**p.turns[9], 'answer': '긴 답변', 'html': '<p>긴 답변</p>' * 80,
              'context': {'request':'검증 요청 9', 'answer':'긴 답변'}}
    p.route('**/turns/9', lambda r: r.fulfill(json=detail))
    p.route('**/turns/9/question', lambda r: r.fulfill(json={
        'answer':'또 다른 답변', 'html':'<p>또 다른 답변</p>' * 80, 'provider':'codex'}))
    show(p)
    p.click('[data-open-requests]')
    p.fill('#ctb-history-search', '검증')
    p.click('[data-turn="9"]')
    p.wait_for_selector(READER + ' :text("긴 답변")')
    p.locator('[data-history]').evaluate('el => el.scrollTop=234')
    p.click('[data-panel-question]')
    p.fill(BOX, '첫 질문')
    p.keyboard.press('Enter')
    p.wait_for_selector('[data-chat] :text("또 다른 답변")')
    p.fill(BOX, '두 번째 질문')
    p.locator('[data-chat]').evaluate('el => el.scrollTop=134')
    p.locator(READER + ' .rd-scroll').evaluate('el => el.scrollTop=343')
    other(p)
    back(p)
    p.wait_for_selector(READER + ' :text("긴 답변")')
    assert p.input_value(BOX) == '두 번째 질문'
    assert abs(p.locator('[data-chat]').evaluate('el => el.scrollTop') - 134) < 2
    assert abs(p.locator(READER + ' .rd-scroll').evaluate('el => el.scrollTop') - 343) < 2
    p.click('[data-panel-back]')
    assert p.is_visible(LIST) and p.input_value('#ctb-history-search') == '검증'
    assert abs(p.locator('[data-history]').evaluate('el => el.scrollTop') - 234) < 2


def test_return_to_changed_question_requires_review_and_does_not_resend(board):
    p = board
    begin(p)
    p.select_option(TARGET, 'four')
    p.wait_for_selector(BOX + ':enabled')
    p.fill(BOX, '바뀌기 전 질문')
    other(p)
    p.turns[-1] = turn('four', '정확도를 확인해 줘.', 'answered')
    back(p)
    p.wait_for_selector('[data-review-change]')
    assert p.input_value(BOX) == '바뀌기 전 질문'
    p.keyboard.press('Enter')
    assert not p.questions and not p.ctb_keys
    p.click('[data-review-change]')
    p.click('[data-ask-send]')
    p.wait_for_selector('[data-chat] strong')
    assert len(p.questions) == 1 and p.questions[0]['version'] == 'vfouranswered'


def test_rapid_return_before_browser_back_event_and_manual_dismissal(board):
    p = board
    begin(p)
    p.fill(BOX, '빠르게 왕복')
    p.evaluate("""() => {
        ctbConsole.open('claude_alpha',true);
        ctbConsole.open('codex_alpha',true);
        ctbConsole.open('claude_alpha',true);
        ctbConsole.open('codex_alpha',true);
    }""")
    p.wait_for_selector(BOX + ':enabled')
    p.wait_for_function('!!history.state?.ctbResult')
    assert p.input_value(BOX) == '빠르게 왕복' and page_focus(p, BOX)
    p.go_back()
    p.wait_for_selector('#ctb-figures')
    assert not p.is_visible(ASK) and not p.ctb_keys
    other(p)
    p.keyboard.press('Control+Tab')
    p.wait_for_selector(READER + ' td')
    assert not p.is_visible(ASK)


def test_a_slow_return_never_steals_the_caret_from_a_new_main_edit(board):
    p = board
    begin(p)
    p.fill(BOX, '준비한 질문')
    other(p)
    held = []
    p.route('**/codex_alpha/turns*', lambda r: held.append(r))
    p.keyboard.press('Control+Tab')
    p.wait_for_selector('.rd-empty')
    p.fill(MAIN, '직접 본문으로 돌아옴')
    held.pop().fulfill(json={'turns':p.turns, 'revision':'next'})
    p.wait_for_selector(READER + ' td')
    assert p.input_value(BOX) == '준비한 질문' and page_focus(p, MAIN)
    assert not p.ctb_keys and not p.questions


def test_a_temporary_question_does_not_open_the_library_in_a_folded_session(board):
    p = board
    show(p)
    p.wait_for_selector(READER + ' td')
    other(p)
    if not p.is_visible(PANEL):
        p.click('#ctb-artifacts-toggle')
    p.click('#ctb-artifacts-toggle')
    assert not p.is_visible(PANEL)
    p.keyboard.press('Control+Tab')
    p.wait_for_selector(READER + ' td')
    p.keyboard.press('Control+/')
    p.fill(BOX, '질문')
    other(p)
    assert not p.is_visible(PANEL)
    back(p)
    assert p.input_value(BOX) == '질문'
    assert p.evaluate("localStorage.getItem('ctb.artifacts.open')") == '0'
