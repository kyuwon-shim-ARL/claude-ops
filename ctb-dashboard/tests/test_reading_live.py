"""The real console, private synthetic transcripts and no outside network."""

from urllib.parse import urlsplit

import live_board
import pytest
from live_board import _session, open_board

DOCK = '#ctb-request-dock'
READER = '#ctb-reader'
TOGGLE = '[data-read-toggle]'
PANEL = '#ctb-artifacts'
LIST = '#ctb-requests'
ASK = '#ctb-questions'


def turn(idx, prompt, status='answered', *steers):
    return {'id': idx, 'version': 'v' + idx + status, 'status': status, 'finished': '',
            'requests': [{'id': idx + str(i), 'text': text, 'time': '2026-12-14T03:00:00Z'}
                         for i, text in enumerate([prompt, *steers])]}


@pytest.fixture
def board(monkeypatch):
    sessions = [_session(n) for n in ('codex_alpha', 'claude_alpha', 'claude_beta')]
    sessions.append(dict(_session('claude_shell'), shell=True))
    monkeypatch.setattr(live_board, 'SESSIONS', sessions)
    with open_board(theme='dark') as p:
        p.set_default_timeout(3000)
        p.hits, p.questions, p.held = [], [], []
        p.levels = {
            'codex': {'': ['low', 'high'], 'gpt-test': ['low', 'high', 'persistent']},
            'claude': {'': ['low', 'high'], 'sonnet': ['low', 'high'], 'opus': ['low', 'high', 'max']},
        }
        p.defer = p.reject = False
        p.question_session = {}
        p.turns = [turn('one', '지난주 실험을 요약해 줘.'), turn('two', '수치 검토', 'stopped'),
                   turn('three', '이 모델을 비교해 줘.', 'answered', 'F1도 포함해 줘.'),
                   {**turn('four', '정확도를 확인해 줘.', 'pending'), 'plan': {'done': 1, 'total': 4}}]

        def route(r):
            target = urlsplit(r.request.url)
            name = target.path.split('/')[3]
            p.hits.append((target.path, r.request.headers.get('x-ctb-secret'), target.query))
            if p.reject:
                return r.fulfill(status=403, json={'detail': 'invalid'})
            if target.path.endswith('/question'):
                p.questions.append(r.request.post_data_json)
                if p.defer:
                    p.held.append(r)
                    return
                return r.fulfill(json={'provider': p.questions[-1]['provider'], 'answer': '확인한 값은 0.95',
                                       'html': '<p>확인한 값은 <strong>0.95</strong></p>'})
            turns = p.turns if name == 'codex_alpha' else [turn('other', '다른 세션')]
            if target.path.endswith('/turns'):
                return r.fulfill(json={'turns': turns, 'revision': 'r1', 'model_efforts':p.levels,
                                       'question_session':p.question_session.get(name),
                                       'effort_timeouts': {'max':600, 'persistent':600},
                                       'models': {'codex': ['gpt-test'], 'claude': ['sonnet', 'opus']}})
            uid = target.path.split('/')[-1]
            row = next(t for t in turns if t['id'] == uid)
            answer = '최종 결과 ' + uid if row['status'] == 'answered' else ''
            return r.fulfill(json={**row, 'answer': answer, 'html': '<p>' + answer + '</p>'
                                   '<table><tr><td>0.95</td></tr></table><a href="javascript:bad()">참조</a>',
                                   'context': {'request': '\n\n'.join(x['text'] for x in row['requests']),
                                               'answer': answer, 'shortened': False}})

        p.route('**/api/sessions/*/turns**', route)
        p.route('**/api/sessions/*/artifacts**', lambda r: r.fulfill(json={'workspace': 'test', 'items': []}))
        yield p


def show(p, width=1380, name='codex_alpha'):
    p.set_viewport_size({'width': width, 'height': 850})
    p.evaluate('n => window.ctbConsole.open(n)', name)
    p.wait_for_selector(DOCK + ' [data-open-questions]')


def test_library_has_only_two_tabs_and_toggle_closes_either_view(board):
    p = board
    show(p)
    toggle = '#ctb-artifacts-toggle'
    p.click(toggle)
    tabs = p.locator(PANEL + ' [role=tab]')
    assert tabs.all_inner_texts() == ['그림·표', '요청 목록']
    tabs.first.focus()
    p.keyboard.press('ArrowRight')
    assert p.is_visible(LIST) and p.get_attribute(toggle, 'aria-expanded') == 'true'
    p.keyboard.press('ArrowRight')
    assert p.is_visible('#ctb-figures') and not p.is_visible(ASK)
    p.keyboard.press('End')
    assert p.is_visible(LIST)
    p.click(toggle)
    assert not p.is_visible(PANEL) and p.get_attribute(toggle, 'aria-expanded') == 'false'
    p.click(toggle)
    assert p.is_visible(LIST)
    p.click('[data-open-questions]')
    assert p.is_visible(ASK) and not p.is_visible(PANEL + ' [role=tablist]')
    assert p.get_attribute(toggle, 'aria-expanded') == 'true'
    p.click(toggle)
    assert not p.is_visible(PANEL)
    p.click(toggle)
    assert p.is_visible(LIST)


@pytest.mark.parametrize('width', [390, 1280])
def test_ask_from_either_library_tab_uses_the_readers_target(board, width):
    p = board
    show(p, width)
    p.wait_for_selector(READER + ' td')
    p.click('#ctb-artifacts-toggle')
    ask = p.locator(PANEL + ' [data-panel-question]')
    assert ask.is_visible() and '이 결과에 질문' in ask.inner_text()
    assert ask.get_attribute('aria-keyshortcuts') == 'Control+/'
    assert 'Ctrl+/' in ask.get_attribute('title')
    assert ask.evaluate('b => b.scrollWidth <= b.clientWidth && b.getBoundingClientRect().bottom <= innerHeight')
    ask.click()
    assert not ask.is_visible() and p.input_value('[data-question-target]') == 'three'
    p.fill(ASK + ' textarea', '다음 검증은?')
    p.click('[data-panel-back]')
    assert p.is_visible('#ctb-figures')
    p.click('#ctb-tab-requests')
    p.fill('#ctb-history-search', '모델')
    ask.click()
    assert p.input_value(ASK + ' textarea') == '다음 검증은?'
    p.keyboard.press('Control+/')
    assert p.is_visible(LIST) and p.input_value('#ctb-history-search') == '모델'
    assert not p.questions and not p.ctb_keys


def test_question_toggle_restores_the_editor_and_separate_drafts(board):
    p = board
    show(p)
    p.wait_for_selector(READER + ' td')
    box = p.locator('.con-input')
    ask = p.locator(ASK + ' textarea')
    preference = p.evaluate("localStorage.getItem('ctb.artifacts.open')")
    box.fill('본문 초안')
    box.press('Control+/')
    assert ask.is_visible() and ask.evaluate('e => e === document.activeElement')
    ask.fill('질문 초안')
    ask.press('Control+/')
    assert not p.is_visible(PANEL) and box.evaluate('e => e === document.activeElement')
    assert p.evaluate("localStorage.getItem('ctb.artifacts.open')") == preference
    assert box.input_value() == '본문 초안'
    p.click('[data-open-requests]')
    p.fill('#ctb-history-search', '모델')
    p.keyboard.press('Control+/')
    assert ask.input_value() == '질문 초안'
    p.keyboard.press('Control+/')
    assert p.is_visible(LIST) and p.evaluate('document.activeElement.id') == 'ctb-history-search'
    p.fill('#ctb-history-search', '')
    p.click('[data-turn="four"]')
    assert '이 요청에 질문' in p.inner_text('[data-panel-question]')
    p.keyboard.press('Control+/')
    assert p.input_value('[data-question-target]') == 'four' and not ask.input_value()
    assert not p.questions and not p.ctb_keys


def test_question_toggle_does_not_target_an_empty_session_or_swallow_slash(board):
    p = board
    p.turns = []
    p.evaluate("window.ctbConsole.open('codex_alpha')")
    p.click('#ctb-artifacts-toggle')
    p.click('#ctb-tab-requests')
    p.wait_for_selector('.rd-empty')
    p.keyboard.press('Control+/')
    assert p.is_visible('.rd-empty') and not p.is_visible('[data-panel-question]')
    p.focus('.con-input')
    p.keyboard.press('/')
    assert p.input_value('.con-input') == '/' and not p.ctb_keys


def test_conversation_back_restores_filtered_history_position_and_draft(board):
    p = board
    p.turns = [turn(str(idx), '검증 요청 ' + str(idx)) for idx in range(32)]
    show(p)
    p.click('[data-open-requests]')
    p.click('[data-order]')
    p.fill('#ctb-history-search', '검증')
    p.click('[data-status="answered"]')
    p.click('[data-turn="16"]')
    p.wait_for_selector(READER + ':has-text("최종 결과 16")')
    top = p.eval_on_selector('[data-history]', 'e => e.scrollTop')
    assert top > 0
    p.click('[data-open-questions]')
    p.wait_for_selector(ASK + ' textarea:enabled')
    assert p.input_value('[data-question-target]') == '16'
    assert not p.is_visible('[role=tablist]') and not p.is_visible(LIST)
    assert '요청 목록' in p.inner_text('[data-panel-back]')
    p.fill(ASK + ' textarea', '이 결과에 대한 질문')
    p.click('[data-panel-back]')
    assert p.is_visible(LIST) and not p.is_visible(ASK)
    assert p.input_value('#ctb-history-search') == '검증'
    assert p.get_attribute('[data-status="answered"]', 'aria-pressed') == 'true'
    assert p.locator('[data-turn]').first.get_attribute('data-turn') == '0'
    assert p.get_attribute('[data-turn="16"]', 'aria-current') == 'true'
    assert p.eval_on_selector('[data-history]', 'e => e.scrollTop') == top
    assert p.evaluate("document.activeElement.id") == 'ctb-tab-requests'
    p.click('[data-open-questions]')
    assert p.input_value(ASK + ' textarea') == '이 결과에 대한 질문'
    p.keyboard.press('Escape')
    assert p.is_visible(LIST) and not p.questions and not p.ctb_keys


def test_phone_browser_back_restores_the_selected_library_without_history_growth(board):
    p = board
    show(p, 390)
    p.click('[data-open-requests]')
    p.click('[data-turn="one"]')
    p.wait_for_selector(READER + ':has-text("최종 결과 one")')
    address, depth = p.url, p.evaluate("history.length")
    p.click('[data-open-questions]')
    p.fill(ASK + ' textarea', '아직 전송하지 않은 질문')
    assert p.url == address and p.evaluate('history.length') == depth + 1
    p.go_back()
    p.wait_for_selector(LIST)
    assert p.get_attribute('#ctb-tab-requests', 'aria-selected') == 'true'
    p.click('[data-turn="one"]')
    p.click('[data-open-questions]')
    assert p.input_value(ASK + ' textarea') == '아직 전송하지 않은 질문'
    assert p.evaluate('history.length') == depth + 1
    p.click('[data-panel-back]')
    p.wait_for_selector(LIST)
    p.wait_for_function('() => !history.state?.ctbResult')
    assert not p.ctb_keys and not p.questions


def test_back_keeps_following_latest_unless_another_answer_arrived_during_chat(board):
    p = board
    show(p)
    p.wait_for_selector(READER + ':has-text("최종 결과 three")')
    p.click('[data-open-questions]')
    p.click('[data-panel-back]')
    assert p.is_disabled('[data-read-latest]')
    p.turns[-1] = turn('four', '정확도를 확인해 줘.', 'answered')
    p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    p.wait_for_selector(READER + ':has-text("최종 결과 four")')
    p.click('[data-open-questions]')
    p.fill(ASK + ' textarea', '이 값의 기준은?')
    p.turns.append(turn('five', '다음 질문'))
    p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    p.wait_for_selector('[data-read-banner]:has-text("더 최근")')
    assert p.input_value('[data-question-target]') == 'four'
    p.click('[data-panel-back]')
    assert '최종 결과 four' in p.inner_text(READER)
    p.click('[data-read-latest]')
    p.wait_for_selector(READER + ':has-text("최종 결과 five")')


def test_shrinking_to_overlay_brings_keyboard_focus_into_the_panel(board):
    p = board
    show(p)
    p.click('[data-open-requests]')
    p.focus('.con-input')
    p.set_viewport_size({'width': 390, 'height': 775})
    p.wait_for_selector(PANEL + '[aria-modal=true]')
    assert p.evaluate('document.activeElement.id') == 'ctb-tab-requests'
    p.keyboard.press('Escape')
    assert not p.is_visible(PANEL) and not p.ctb_keys


@pytest.mark.parametrize('width', [320, 390, 948, 1440])
def test_reading_actions_stay_above_the_composer_and_do_not_repeat_prompt(board, width):
    p = board
    show(p, width)

    def above_composer():
        dock = p.locator(DOCK).bounding_box()
        row = p.locator('.con-inrow').bounding_box()
        assert p.locator(DOCK).evaluate('e=>e.scrollWidth <= e.clientWidth')
        assert 0 <= row['y'] - dock['y'] - dock['height'] <= 18

    p.wait_for_selector(READER + ' td')
    assert p.locator('button:visible:has-text("이 결과에 질문")').count() == 1
    assert not p.is_visible(DOCK + ' [data-request]')
    above_composer()
    assert p.locator(DOCK).bounding_box()['y'] > p.locator(READER).bounding_box()['y']
    assert p.is_visible(TOGGLE) and p.is_visible('[data-copy-result]')
    p.click('[data-open-questions]')
    assert p.is_visible(ASK) and not p.is_visible('#ctb-figures')
    assert '그림·표' in p.inner_text('[data-panel-back]')
    p.click('[data-panel-back]')
    assert p.is_visible('#ctb-figures') and not p.is_visible(ASK)
    if width < 940:
        assert p.locator('.con-main').evaluate('e=>e.inert')
        p.click(PANEL + ' [data-close]')
        assert not p.locator('.con-main').evaluate('e=>e.inert')
    p.click(TOGGLE)
    assert p.is_visible('[data-request]') and p.is_visible('.con-well')
    assert p.is_visible('[data-request] b:text("내 요청")')
    above_composer()
    p.click('[data-request]')
    expanded = p.locator('[data-full-request]').bounding_box()
    assert 0 <= expanded['y'] < expanded['y'] + expanded['height'] <= p.locator(DOCK).bounding_box()['y']


def test_panel_shortcut_preserves_main_draft_and_does_not_toggle_queue(board):
    p = board
    show(p)
    box = p.locator('.con-input')
    box.fill('작성 중인 지시')
    before = p.is_visible('#ctb-console-queue')
    assert 'Ctrl+Shift+`' in p.get_attribute('#ctb-artifacts-toggle', 'title')
    p.keyboard.press('Control+Shift+Backquote')
    assert p.is_visible('#ctb-figures') and p.is_visible('#ctb-console-queue') == before
    assert box.evaluate('e => document.activeElement === e')
    p.keyboard.type('!')
    p.keyboard.press('Control+Shift+Backquote')
    assert not p.is_visible(PANEL) and box.input_value() == '작성 중인 지시!'
    assert box.evaluate('e => document.activeElement === e')
    p.click('[data-open-requests]')
    p.fill('#ctb-history-search', '모델')
    p.keyboard.press('Alt+Shift+Backquote')
    assert not p.is_visible(PANEL)
    p.keyboard.press('Control+Shift+Backquote')
    assert p.is_visible(LIST) and p.input_value('#ctb-history-search') == '모델'
    p.click('[data-open-questions]')
    p.fill(ASK + ' textarea', '추가로 궁금한 점')
    p.keyboard.press('Control+Shift+Backquote')
    assert not p.is_visible(PANEL)
    p.click('[data-open-questions]')
    assert p.input_value(ASK + ' textarea') == '추가로 궁금한 점'
    assert not p.ctb_keys and not p.questions


def test_overlay_shortcut_ignores_repeat_composition_and_help(board):
    p = board
    show(p, 390)
    btn = p.locator('#ctb-artifacts-toggle')
    btn.focus()
    for flags in ({'isComposing': True}, {'repeat': True}, {'altKey': True}):
        btn.dispatch_event('keydown', {'key': '~', 'code': 'Backquote', 'ctrlKey': True,
                                       'shiftKey': True, **flags})
        assert not p.is_visible(PANEL)
    p.keyboard.press('Control+Shift+Backquote')
    assert p.is_visible(PANEL) and p.locator('.con-main').evaluate('e=>e.inert')
    p.keyboard.press('Control+Shift+Backquote')
    assert not p.is_visible(PANEL) and not p.locator('.con-main').evaluate('e=>e.inert')
    p.set_viewport_size({'width': 1420, 'height': 850})
    p.click('#ctb-console [aria-label="단축키 도움말"]')
    assert 'Ctrl+Shift+`' in p.inner_text('#con-help-panel')
    p.keyboard.press('Control+Shift+Backquote')
    assert not p.is_visible(PANEL) and not p.ctb_keys


@pytest.mark.parametrize('width', [390, 1440])
def test_results_default_to_latest_and_follow_completed_answers(board, width):
    p = board
    show(p, width)
    p.wait_for_selector(READER + ':has-text("최종 결과 three")')
    assert not p.is_visible('.con-well') and not p.is_visible('.con-tray')
    assert p.inner_text(TOGGLE) == '전체 보기' and p.get_attribute(TOGGLE, 'aria-pressed') == 'true'
    assert p.is_visible('[data-read-banner]') and p.is_visible('.con-input')
    p.turns[-1] = turn('four', '정확도를 확인해 줘.', 'answered')
    p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    p.wait_for_selector(READER + ':has-text("최종 결과 four")')
    assert not p.is_visible('[data-read-banner]')
    assert not p.ctb_keys and not p.questions


def test_toggle_is_local_to_one_session_and_resets_on_page_reload(board):
    p = board
    show(p)
    p.wait_for_selector(READER + ' td')
    p.fill('.con-input', '작성 중')
    p.click(TOGGLE)
    assert p.inner_text(TOGGLE) == '결과만' and p.get_attribute(TOGGLE, 'aria-pressed') == 'false'
    assert p.is_visible('.con-well') and p.is_visible('.con-tray')
    p.click('[data-open-requests]')
    p.turns[-1] = turn('four', '새로 완성된 요청')
    p.click('[data-history-refresh]')
    p.wait_for_selector('[data-turn=four]:has-text("새로 완성된 요청")')
    assert p.is_visible('.con-well') and not p.is_visible(READER)
    show(p, name='claude_alpha')
    p.wait_for_selector(READER + ':has-text("최종 결과 other")')
    show(p)
    p.wait_for_selector('[data-request]:has-text("새로 완성된 요청")')
    assert not p.is_visible(READER) and p.input_value('.con-input') == '작성 중'
    p.click(TOGGLE)
    p.wait_for_selector(READER + ':has-text("최종 결과 four")')
    show(p, name='claude_beta')
    show(p)
    p.wait_for_selector(READER + ':has-text("최종 결과 four")')
    p.click(TOGGLE)
    p.reload()
    show(p)
    p.wait_for_selector(READER + ':has-text("최종 결과 four")')


def test_empty_session_follows_its_first_request_when_it_arrives(board):
    p = board
    p.turns = []
    p.set_viewport_size({'width': 1440, 'height': 850})
    p.evaluate("window.ctbConsole.open('codex_alpha')")
    p.click('#ctb-artifacts-toggle')
    p.click('[data-view=requests]')
    p.wait_for_selector('.rd-empty:has-text("아직 없습니다")')
    assert p.is_visible('.con-well') and not p.is_visible(READER)
    p.turns = [turn('first', '첫 요청', 'pending')]
    p.click('[data-retry]')
    p.wait_for_selector(READER + ':has-text("답변을 기다리고 있습니다")')
    assert '첫 요청' in p.inner_text(READER)
    p.turns = [turn('first', '첫 요청')]
    p.click('[data-history-refresh]')
    p.wait_for_selector(READER + ':has-text("최종 결과 first")')


def test_slow_history_does_not_flash_the_log_or_override_a_manual_choice(board):
    p = board
    held = []
    p.route('**/codex_alpha/turns', lambda r: held.append(r))
    p.evaluate("window.ctbConsole.open('codex_alpha')")
    p.wait_for_selector('.con-well [data-line]', state='attached')
    assert not p.is_visible('.con-well')
    p.click(TOGGLE)
    assert p.is_visible('.con-well')
    held.pop().fulfill(json={'turns': p.turns, 'revision': 'arrived'})
    p.wait_for_selector('[data-request]:has-text("확인해")')
    assert p.is_visible('.con-well') and not p.is_visible(READER)
    p.click(TOGGLE)
    p.wait_for_selector(READER + ':has-text("최종 결과 three")')


def test_native_question_shortcut_opens_terminal_from_results(board):
    p = board
    p.evaluate("window.ctbSessionAll.find(x=>x.name==='codex_alpha').questions=2")
    show(p)
    p.wait_for_selector(READER + ' td')
    with p.expect_response('**/codex_alpha/key'):
        p.click('.con-qbar [data-qkey="S-Left"]')
    p.wait_for_selector('.con-well')
    assert not p.is_visible(READER) and p.ctb_keys[-1]['key'] == 'S-Left'


def test_open_native_question_is_revealed_before_offering_submit(board):
    from test_console_codex_questions_live import ANSWERING
    p = board
    p.ctb_log = ANSWERING
    show(p, 375)
    p.wait_for_selector(READER + ' td')
    p.wait_for_selector('.con-qbar button')
    assert not p.is_visible('.con-qbar [data-qkey="Enter"]')
    p.click('.con-qbar button:has-text("질문 보기")')
    p.wait_for_selector('.con-qbar [data-qkey="Enter"]')
    assert p.is_visible('.con-well') and not p.ctb_keys
    p.click(TOGGLE)
    assert not p.is_visible('.con-qbar [data-qkey="Enter"]') and not p.ctb_keys


def test_request_reader_navigation_and_full_console(board):
    p = board
    show(p)
    p.click(TOGGLE)
    p.click('[data-request]')
    assert p.is_visible('[data-full-request]')
    p.keyboard.press('Escape')
    assert not p.is_visible('[data-full-request]')
    p.click(TOGGLE)
    p.wait_for_selector(READER + ' td')
    assert not p.is_visible('.con-well') and 'ordinary output' not in p.inner_text(READER)
    assert not p.is_visible('.con-tray') and p.is_visible('.con-send')
    assert '최종 결과 three' in p.inner_text(READER)
    assert '이 모델을 비교해 줘.' in p.inner_text(READER) and 'F1도 포함' in p.inner_text(READER)
    assert '진행 중' in p.inner_text(READER)
    assert not p.query_selector(READER + ' a[href^="javascript"]')
    p.click('[data-read-prev]')
    p.wait_for_selector(READER + ':has-text("최종 결과 one")')
    p.click('[data-read-next]')
    p.wait_for_selector(READER + ':has-text("최종 결과 three")')
    p.click('[data-read-toggle]')
    assert p.is_visible('.con-well') and not p.is_visible(READER)
    assert 'ordinary output' in p.inner_text('.con-well')
    assert p.is_visible('.con-tray') and p.is_visible('.con-send')
    assert all(token == 'test-token' and 'test-token' not in args for _, token, args in p.hits)


def test_history_filter_sort_resizable_tab_and_waiting_result(board):
    p = board
    show(p)
    p.click('[data-open-requests]')
    rows = p.locator(LIST + ' [data-turn]')
    assert rows.count() == 4
    assert p.inner_text('[data-status="all"]') == '전체 5'
    assert p.inner_text('[data-status="answered"]') == '답변 있음 3'
    assert '3 / 5' in p.inner_text('[data-history-count]')
    assert '정확도' in rows.first.inner_text() and '1/4' in rows.first.inner_text()
    assert p.is_visible('#ctb-artifacts-grip')
    p.click('[data-order]')
    assert '지난주' in rows.first.inner_text()
    p.click('[data-status="answered"]')
    assert rows.count() == 2
    p.fill('#ctb-history-search', 'F1')
    assert rows.count() == 1
    p.fill('#ctb-history-search', '')
    p.click('[data-status="attention"]')
    rows.first.click()
    assert '중단' in p.inner_text(READER) and not p.is_visible(READER + ' td')
    p.click('[data-status="pending"]')
    rows.first.click()
    assert '정확도' in p.inner_text(READER) and '최종 결과 three' not in p.inner_text(READER)
    assert p.inner_text('[data-open-questions] span') == '이 요청에 질문'
    p.turns[-1] = turn('four', '정확도를 확인해 줘.', 'answered')
    p.click('[data-history-refresh]')
    p.wait_for_selector(READER + ':has-text("최종 결과 four")')
    assert p.inner_text('[data-open-questions] span') == '이 결과에 질문'
    p.click('[data-view="artifacts"]')
    p.wait_for_selector(PANEL + ' [data-empty]:has-text("아직")')
    assert not p.is_visible(LIST) and p.is_visible(READER)
    p.click('[data-view="requests"]')
    assert p.is_visible(LIST)


def test_side_questions_do_not_send_to_the_terminal_and_preserve_drafts(board):
    p = board
    show(p)
    p.fill('.con-input', '본 작업 초안')
    p.wait_for_selector(READER + ' td')
    p.evaluate("""() => {const sel = window.getSelection(), range = document.createRange();
        range.selectNodeContents(document.querySelector('#ctb-reader td'));
        sel.removeAllRanges(); sel.addRange(range);}""")
    p.click('[data-open-questions]')
    p.wait_for_selector(ASK + ' textarea:enabled')
    assert p.get_attribute('[data-provider="codex"]', 'aria-pressed') == 'true'
    p.click('[data-provider="claude"]')
    p.select_option('[data-model]', 'opus')
    p.click(ASK + ' summary')
    assert '최종 결과 three' in p.inner_text('[data-material]') and '0.95' in p.inner_text('[data-material]')
    p.click(ASK + ' summary')
    box = p.locator(ASK + ' textarea')
    box.fill('어떻게 계산했어?')
    box.press('Shift+Enter')
    assert '\n' in box.input_value() and not p.questions
    box.press('Enter')
    p.wait_for_selector(ASK + ' strong:text("0.95")')
    first, = p.questions
    assert first == {'provider': 'claude', 'model': 'opus', 'question': '어떻게 계산했어?',
                     'excerpt': '0.95', 'history': [], 'version': 'vthreeanswered'}
    box.fill('더 설명해 줘.')
    p.select_option('[data-question-target]', 'one')
    assert not box.input_value() and '0.95' not in p.inner_text('[data-chat]')
    p.select_option('[data-question-target]', 'three')
    assert box.input_value() == '더 설명해 줘.'
    p.wait_for_selector(ASK + ' textarea:enabled')
    p.click('[data-ask-send]')
    p.wait_for_function("document.querySelectorAll('#ctb-questions [data-chat] strong').length >= 2")
    assert p.questions[-1]['history'] == [{'question': '어떻게 계산했어?', 'answer': '확인한 값은 0.95'}]
    assert p.input_value('.con-input') == '본 작업 초안'
    assert not p.ctb_keys and not any(path.endswith('/prompt') for path in p.ctb_requests)
    assert '어떻게 계산' not in p.evaluate('JSON.stringify(localStorage)')


@pytest.mark.parametrize('width', [320, 390, 1380])
def test_question_effort_tracks_model_and_is_locked_only_during_send(board, width):
    p = board
    show(p, width)
    p.wait_for_selector(READER + ' td')
    p.keyboard.press('Control+/')
    effort = p.locator(ASK + ' [data-effort]')
    assert effort.is_visible() and effort.input_value() == ''
    assert '추론 강도' in effort.get_attribute('aria-label')
    assert effort.locator('option').evaluate_all('opts => opts.map(o=>o.value)') == ['', 'low', 'high']
    assert p.locator(ASK + ' .rd-model').evaluate('e => e.scrollWidth <= e.clientWidth')
    p.select_option('[data-model]', 'gpt-test')
    effort.select_option('persistent')
    assert p.locator(ASK + ' [data-model]').bounding_box()['width'] >= 120
    assert p.locator(ASK + ' [data-provider=codex] svg').is_visible()
    assert p.locator(ASK + ' [data-provider=claude] svg').is_visible()
    assert '10분' in p.text_content('[data-ask-hint]')
    p.fill(ASK + ' textarea', '더 깊이 살펴줘')
    p.select_option('[data-question-target]', 'one')
    assert effort.input_value() == 'persistent' and p.input_value('[data-model]') == 'gpt-test'
    p.select_option('[data-question-target]', 'three')
    assert effort.input_value() == 'persistent'
    p.defer = True
    p.click('[data-ask-send]')
    p.wait_for_selector('[data-ask-send]:has-text("대기")')
    assert effort.is_disabled() and p.is_disabled('[data-model]')
    assert p.questions[0]['effort'] == 'persistent' and p.questions[0]['model'] == 'gpt-test'
    p.held.pop().fulfill(json={'answer': '처리 완료', 'effort': 'persistent'})
    p.wait_for_selector('[data-chat] .rd-meta:has-text("persistent")')
    assert effort.is_enabled() and effort.input_value() == 'persistent'
    p.select_option('[data-model]', '')
    assert effort.input_value() == ''
    assert '10분' not in p.text_content('[data-ask-hint]')
    effort.select_option('high')
    p.click('[data-provider=claude]')
    assert effort.input_value() == ''
    p.select_option('[data-model]', 'opus')
    effort.select_option('max')
    assert not p.is_checked('[data-include]')
    assert not p.ctb_keys and not any(path.endswith('/model') for path in p.ctb_requests)


def test_question_with_no_levels_available_keeps_the_default_call(board):
    p = board
    p.levels = {}
    show(p)
    p.click('[data-open-questions]')
    assert not p.is_visible(ASK + ' [data-effort]')
    p.fill(ASK + ' textarea', '기본으로 질문')
    p.click('[data-ask-send]')
    p.wait_for_selector(ASK + ' strong:text("0.95")')
    assert 'effort' not in p.questions[0]


def test_session_switch_ignores_late_question_and_shell_never_reads(board):
    p = board
    show(p)
    p.defer = True
    p.click('[data-open-questions]')
    p.fill(ASK + ' textarea', '오래 걸리는 질문')
    p.click('[data-ask-send]')
    p.wait_for_selector('[data-ask-send]:disabled')
    assert len(p.held) == 1
    p.evaluate("window.ctbConsole.open('claude_alpha')")
    p.wait_for_selector(READER + ' [data-original]:has-text("다른 세션")')
    p.held.pop().fulfill(json={'provider': 'codex', 'answer': 'wrong', 'html': '<p>wrong</p>'})
    p.wait_for_timeout(100)
    assert 'wrong' not in p.inner_text('#ctb-console')
    assert '오래 걸리는' not in p.inner_text('#ctb-console')
    p.evaluate("window.ctbConsole.open('claude_shell')")
    assert not p.is_visible(PANEL) and not p.is_visible(DOCK) and not p.is_visible(READER)
    assert not any('/claude_shell/' in req for req, *_ in p.hits)


def test_phone_list_returns_to_answer_and_ask_overlay_takes_keys(board):
    p = board
    show(p, 375)
    assert not p.is_visible(PANEL)
    p.click('[data-open-requests]')
    assert p.locator('.con-main').evaluate('n=>n.inert')
    p.click('[data-turn="one"]')
    p.wait_for_selector(READER + ':has-text("최종 결과 one")')
    assert not p.is_visible(PANEL)
    assert p.locator(DOCK).evaluate('n=>n.scrollWidth<=n.clientWidth')
    p.click('[data-open-questions]')
    p.fill(ASK + ' textarea', '폰에서 추가 질문')
    p.keyboard.press('ArrowUp')
    p.keyboard.press('Escape')
    assert not p.is_visible(PANEL) and p.is_visible(READER)
    assert not p.ctb_keys
    p.keyboard.press('Escape')
    assert not p.is_visible(READER) and p.is_visible('.con-well')


def test_scroll_matches_request_and_target_stays_pinned_during_reply(board):
    p = board
    spacer = '\n'.join(f'• 답변 {i}' for i in range(36))
    p.ctb_log = f'› 지난주 실험을 요약해 줘.\n{spacer}\n› 이 모델을 비교해 줘.\n{spacer}\n› 정확도를 확인해 줘.\n• 작업 중\n› '
    show(p)
    p.click(TOGGLE)
    p.wait_for_selector('.con-well [data-line]')
    p.eval_on_selector('.con-well', 'n=>n.scrollTop=0')
    p.wait_for_selector('[data-request]:has-text("지난주")')
    p.click('[data-read-toggle]')
    p.wait_for_selector(READER + ':has-text("최종 결과 one")')
    p.turns[-1] = turn('four', '정확도를 확인해 줘.', 'answered')
    p.click('[data-open-requests]')
    p.click('[data-history-refresh]')
    p.wait_for_timeout(100)
    assert '최종 결과 one' in p.inner_text(READER)
    p.click('[data-read-latest]')
    p.wait_for_selector(READER + ':has-text("최종 결과 four")')


def test_prior_questions_cross_providers_only_when_chosen_and_opt_out_sticks(board):
    p = board
    show(p)
    p.click('[data-open-questions]')
    box = p.locator(ASK + ' textarea')

    def send(text):
        box.fill(text)
        box.press('Enter')
        p.wait_for_function("document.querySelector('#ctb-questions textarea').value === ''")

    send('첫 질문')
    p.click('[data-provider="claude"]')
    assert not p.is_checked('[data-include]')
    send('다른 모델에 대한 질문')
    assert p.questions[-1]['history'] == []
    p.check('[data-include]')
    send('앞 문답도 같이 보자')
    assert len(p.questions[-1]['history']) == 2
    p.uncheck('[data-include]')
    send('문답 없이')
    assert not p.questions[-1]['history'] and not p.is_checked('[data-include]')
    send('제외 유지')
    assert not p.is_checked('[data-include]')
    p.click('[data-clear-chat]')
    assert '첫 질문' not in p.inner_text('[data-chat]')


def test_draft_survives_a_context_change_and_requires_review(board):
    p = board
    show(p)
    p.click('[data-open-questions]')
    p.select_option('[data-question-target]', 'four')
    p.fill(ASK + ' textarea', '지금까지 근거는?')
    assert p.input_value('[data-question-target]') == 'four'
    assert '요청 내용만' in p.inner_text('[data-chat]')
    p.turns[-1] = turn('four', '정확도를 확인해 줘.', 'answered')
    p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    p.wait_for_selector(READER + ':has-text("최종 결과 four")')
    p.locator(ASK + ' textarea').press('Enter')
    assert '요청 내용만' not in p.inner_text('[data-chat]')
    assert p.is_visible('[data-review-change]') and not p.questions
    assert p.input_value(ASK + ' textarea') == '지금까지 근거는?'
    p.click('[data-review-change]')
    assert '최종 결과 four' in p.inner_text('[data-material]')
    p.click('[data-ask-send]')
    p.wait_for_selector(ASK + ' strong:text("0.95")')
    assert p.questions[-1]['version'] == 'vfouranswered'


def test_revoked_token_clears_request_result_and_side_chat(board):
    p = board
    show(p)
    p.click('[data-open-questions]')
    p.fill(ASK + ' textarea', 'private')
    p.click('[data-ask-send]')
    p.wait_for_selector(ASK + ' strong:text("0.95")')
    p.click('[data-panel-back]')
    p.click('[data-view="requests"]')
    p.reject = True
    p.click('[data-history-refresh]')
    p.wait_for_selector('.rd-empty [data-retry]:has-text("토큰")')
    assert not p.is_visible(DOCK) and not p.is_visible(READER)
    assert not p.text_content('[data-original]') and not p.text_content('[data-chat]')
    assert not p.evaluate("localStorage.getItem('ctb.controlToken')")


def test_retry_question_after_error_and_no_duplicate_requests(board):
    p = board
    show(p)
    p.defer = True
    p.click('[data-open-questions]')
    box = p.locator(ASK + ' textarea')
    box.fill('두 번 보내지 마')
    box.press('Enter')
    box.press('Enter')
    p.wait_for_timeout(100)
    assert len(p.held) == 1 and len(p.questions) == 1
    p.held.pop().fulfill(status=502, json={'detail': '사용 한도 도달'})
    p.wait_for_selector('[data-ask-status]:has-text("한도")')
    assert box.input_value() == '두 번 보내지 마'
    p.defer = False
    p.click('[data-provider="claude"]')
    p.click('[data-ask-send]')
    p.wait_for_selector(ASK + ' strong:text("0.95")')
    assert [entry['provider'] for entry in p.questions] == ['codex', 'claude']


def test_side_question_keeps_focus_and_keyboard_shortcuts_in_the_panel(board):
    p = board
    show(p, 390)
    p.click('[data-open-questions]')
    box = p.locator(ASK + ' textarea')
    box.fill('입력 중')
    box.press('Control+Shift+f')
    assert box.evaluate("n => n === document.activeElement")
    assert not p.evaluate("window.ctbConsole._state.held")
    assert not p.ctb_keys and not p.questions
    p.keyboard.press('Escape')
    assert not p.is_visible(PANEL)


def test_drop_on_question_field_cannot_upload_to_live_session(board):
    p = board
    show(p)
    p.click('[data-open-questions]')
    p.wait_for_selector(ASK + ' textarea:enabled')
    p.eval_on_selector(ASK + ' textarea', """n => {
        const data = new DataTransfer();
        data.items.add(new File(['private'], 'note.txt', {type:'text/plain'}));
        for (const type of ['dragenter', 'dragover', 'drop'])
          n.dispatchEvent(new DragEvent(type, {bubbles:true, cancelable:true, dataTransfer:data}));
    }""")
    p.wait_for_timeout(120)
    assert not p.ctb_uploads and not p.questions


def test_existing_previous_request_shortcut_tracks_landing_and_result_mode(board):
    p = board
    block = '\n'.join('• 분석 결과 ' + str(i) for i in range(40))
    p.ctb_log = f'› 지난주 실험을 요약해 줘.\n{block}\n› 이 모델을 비교해 줘.\n{block}\n› 정확도를 확인해 줘.\n• 작업 중\n› '
    show(p)
    p.click(TOGGLE)
    p.wait_for_selector('.con-well [data-line]')
    p.keyboard.press('Control+;')
    p.wait_for_selector('.con-landed:has-text("모델")')
    p.wait_for_selector('[data-request]:has-text("이 모델을")')
    p.click('[data-read-toggle]')
    p.wait_for_selector(READER + ':has-text("최종 결과 three")')
    p.keyboard.press('Control+;')
    p.wait_for_selector(READER + ':has-text("최종 결과 one")')
    p.keyboard.press("Control+'")
    assert p.is_visible('.con-well') and not p.is_visible(READER)


def test_inline_visual_siblings_do_not_move_the_request_boundaries(board):
    p = board
    block = '\n'.join('• 정리 ' + str(i) for i in range(40))
    p.ctb_log = f'› 지난주 실험을 요약해 줘.\n{block}\n› 이 모델을 비교해 줘.\n{block}\n› 정확도를 확인해 줘.\n• 작업 중\n› '
    show(p)
    p.click(TOGGLE)
    p.wait_for_selector('.con-well [data-line]')
    p.eval_on_selector('.con-well', """tail => {
        const extra = document.createElement('div');
        extra.style.height='400px';
        const target = tail.querySelector('[data-line="41"]');
        target.before(extra);
        tail.scrollTop += extra.getBoundingClientRect().top - tail.getBoundingClientRect().top + 20;
    }""")
    p.wait_for_selector('[data-request]:has-text("지난주")')


def test_session_link_lands_once_on_the_requested_answer_without_sending_input(board):
    p = board
    target = 'abc123' * 4
    p.turns[0]['id'] = target
    p.goto('http://ctb.test/?session=codex_alpha&turn=' + target)
    p.wait_for_selector(READER + ' td')
    assert '최종 결과 ' + target in p.inner_text(READER)
    assert 'turn=' not in p.url and not p.ctb_keys
    p.click('[data-read-latest]')
    p.wait_for_selector(READER + ' :text("최종 결과 three")')
    p.goto('http://ctb.test/?session=codex_alpha&turn=' + 'f' * 24)
    p.wait_for_selector(READER + ' :text("최종 결과 three")')
    assert not any('f' * 24 in hit[0] for hit in p.hits)
    assert not p.ctb_keys


@pytest.mark.parametrize("clipboard", ["secure", "event", "plain"])
def test_copy_header_and_inline_use_the_displayed_result_including_past_answers(board, clipboard):
    p = board
    p.evaluate("""path => {
      window.copies = [];
      const stub = path === 'secure' ? {write:async ([item]) => {
        const text = await (await item.getType('text/plain')).text();
        const html = await (await item.getType('text/html')).text();
        copies.push({text,html});
      }} : path === 'plain' ? {writeText:async text => copies.push({text})} : undefined;
      Object.defineProperty(navigator,'clipboard',{value:stub, configurable:true});
      window.ClipboardItem = class {constructor(items){this.getType = k => items[k];}};
      document.execCommand = command => {
        if (command !== 'copy' || path !== 'event') return false;
        const result = {};
        const e = new Event('copy', {cancelable:true});
        Object.defineProperty(e,'clipboardData',{value:{setData:(k,v)=>result[k]=v}});
        document.dispatchEvent(e);
        if (e.defaultPrevented) copies.push({text:result['text/plain'],html:result['text/html']});
        return e.defaultPrevented;
      };
    }""", clipboard)
    show(p)
    p.wait_for_selector(READER + " td")
    assert not p.locator('[aria-label="화면 내용 복사"]').count()
    header = p.locator('#ctb-console [aria-label="보고 있는 답변 복사"]')
    header.click()
    p.click('[data-read-prev]')
    p.wait_for_selector(READER + ' [data-final] p:text("최종 결과 one")')
    header.click()
    p.click('[data-copy-result]')
    p.wait_for_function("copies.length===3")
    results = p.evaluate("copies")
    assert [r["text"] for r in results] == ["최종 결과 three", "최종 결과 one", "최종 결과 one"]
    if clipboard != "plain":
        assert all("<table>" in r["html"] and r["text"] in r["html"] for r in results)
    assert not any(u.endswith("/answer") for u in p.ctb_requests)
    p.click(TOGGLE)
    assert p.is_visible('[aria-label="마지막 답변 복사"]')


def test_copy_cannot_fall_back_to_last_answer_while_loading_or_pending(board):
    p = board
    held = []
    p.route("**/turns/one", lambda r: held.append(r))
    show(p)
    p.wait_for_selector(READER + " td")
    p.click('[data-read-prev]')
    header = p.locator('[aria-label="보고 있는 답변 복사"]')
    assert header.is_disabled(timeout=1100)
    p.click('[data-open-requests]')
    p.click('[data-turn="four"]')
    p.wait_for_selector(READER + ' [data-final]:has-text("답변을 기다리고")')
    assert header.is_disabled() and p.is_disabled("[data-copy-result]")
    header.evaluate("b => b.click()")
    assert not any(u.endswith("/answer") for u in p.ctb_requests)
    assert held
    held[0].fulfill(json={**p.turns[0], "answer":"이전 답변", "html":"<p>이전 답변</p>"})
    assert header.is_disabled()
