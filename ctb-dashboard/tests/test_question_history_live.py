"""A new page, a second tab, editing a draft, and a history longer than 12 replies."""

from urllib.parse import parse_qs, urlsplit

import pytest
from test_reading_live import ASK, READER, board, show  # noqa: F401

BOX = ASK + ' textarea'
CHAT = ASK + ' [data-chat]'
TARGET = '[data-question-target]'


def pair(n, **changes):
    return {'id':n, 'question':f'보존 질문 {n}', 'answer':f'서버 답변 {n}',
            'html':f'<p>서버 답변 <b>{n}</b></p>', 'provider':'codex',
            'version':'vthreeanswered', 'model':'gpt-test', 'excerpt':'', **changes}


@pytest.fixture
def history(board):
    p = board
    p.messages = [pair(i) for i in range(1, 25)]
    p.page_requests = []
    p.pause_history = False
    p.holding_history = []
    p.archived = 0

    def publish():
        summary = dict(count=len(p.messages) - p.archived, last=p.messages[-1]['id'], archived=p.archived)
        p.turns[2]['conversation'] = summary
        return summary

    def pages(r):
        path = urlsplit(r.request.url)
        assert r.request.headers['x-ctb-secret'] == 'test-token'
        assert '/codex_alpha/turns/three/questions' in path.path
        query = parse_qs(path.query)
        p.page_requests.append(r.request.method)
        if r.request.method == 'POST':
            body = r.request.post_data_json
            assert body['version'] == 'vthreeanswered' and body['last'] == p.messages[-1]['id']
            assert body['action'] in ('archive', 'restore')
            p.archived = len(p.messages) if body['action'] == 'archive' else 0
        items = [x for x in p.messages[p.archived:] if x['id'] < int(query.get('before', [999])[0])]
        snapshot = dict(summary=publish(), older=len(items) > 20, items=items[-20:])
        if p.pause_history:
            p.holding_history.append((r, snapshot))
            return
        r.fulfill(json=snapshot)

    def send(r):
        body = r.request.post_data_json
        p.questions.append(body)
        msg = pair(len(p.messages)+1, question=body['question'], model=body['model'], saved=True)
        p.messages.append(msg)
        publish()
        r.fulfill(json=msg)

    publish()
    p.publish = publish
    p.route('**/turns/*/questions*', pages)
    p.route('**/turns/three/question', send)
    return p


def enter(p, width=1380):
    show(p, width)
    p.wait_for_selector(READER + ' td')
    p.keyboard.press('Control+/')
    p.wait_for_selector(CHAT + ' :text("서버 답변")')


@pytest.mark.parametrize('width', [390, 1380])
def test_long_history_reload_export_archive_and_restore(history, width):
    p = history
    enter(p, width)
    assert p.input_value(TARGET) == 'three' and '서버 답변 24' in p.inner_text(CHAT)
    assert p.locator(CHAT + ' .rd-chat-question').count() == 20
    assert '문답 3개' in p.text_content('[data-scope]')
    assert '보존 질문 24' in p.text_content('[data-material]')
    assert '보존 질문 21' not in p.text_content('[data-material]')
    assert '보존 질문' not in p.evaluate('JSON.stringify(localStorage)')
    p.click('[data-older-questions]')
    p.wait_for_selector(CHAT + ' :text-is("보존 질문 1")')
    assert p.locator(CHAT + ' .rd-chat-question').count() == 24
    assert not p.is_visible('[data-older-questions]')
    p.fill(BOX, '보내는 질문')
    p.keyboard.press('Enter')
    p.wait_for_selector(CHAT + ' :text("25")')
    assert len(p.questions) == 1
    assert [h['question'] for h in p.questions[0]['history']] == [f'보존 질문 {n}' for n in (22,23,24)]
    assert p.locator(CHAT + ' .rd-chat-question').count() == 25
    p.reload()
    show(p, width)
    p.wait_for_selector(READER + ' td')
    if not p.is_visible(ASK):
        p.keyboard.press('Control+/')
    p.wait_for_selector(CHAT + ' :text-is("보내는 질문")')
    assert p.locator(CHAT + ' :text-is("보내는 질문")').count() == 1
    with p.expect_download() as download:
        p.click('[data-export-chat]')
    copy = download.value.path().read_text()
    assert '보존 질문 1\n' in copy and '서버 답변 25' in copy and '<p>' not in copy
    p.click('[data-clear-chat]')
    p.wait_for_selector('[data-restore-chat]')
    assert '보내는 질문' not in p.inner_text(CHAT)
    p.click('[data-restore-chat]')
    p.wait_for_selector(CHAT + ' :text-is("보내는 질문")')
    assert not p.is_checked('[data-include]')
    assert not p.ctb_keys and len(p.questions) == 1


def test_imported_history_is_labelled_and_sharing_does_not_cross_boundaries(history):
    p = history
    p.messages[-1] = pair(24, imported=True, excerpt='일부 인용')
    enter(p)
    assert '복구' in p.inner_text(CHAT) and '일부 인용' in p.inner_text(CHAT)
    assert not p.is_checked('[data-include]')
    assert '보존 질문 24' not in p.text_content('[data-material]')
    p.check('[data-include]')
    assert '보존 질문 24' in p.text_content('[data-material]')
    p.click('[data-provider="claude"]')
    assert not p.is_checked('[data-include]')
    assert not p.questions


def test_switching_results_while_loading_never_mixes_history_or_steals_a_draft(history):
    p = history
    p.pause_history = True
    show(p)
    p.wait_for_selector(READER + ' td')
    p.keyboard.press('Control+/')
    p.wait_for_function("document.querySelector('[data-ask-send]').disabled")
    p.fill(BOX, '초안 A')
    assert p.is_disabled('[data-ask-send]')
    p.select_option(TARGET,'one')
    p.fill(BOX, '초안 B')
    p.pause_history = False
    assert p.holding_history
    for r, data in p.holding_history:
        r.fulfill(json=data)
    p.wait_for_timeout(100)
    assert p.input_value(BOX) == '초안 B' and '보존 질문' not in p.inner_text(CHAT)
    p.select_option(TARGET,'three')
    p.wait_for_selector(CHAT + ' :text("서버 답변")')
    assert p.input_value(BOX) == '초안 A' and not p.questions


def test_second_tab_addition_updates_an_open_conversation_without_resetting_a_draft(history):
    p = history
    enter(p)
    p.fill(BOX, '앞 선택 뒤')
    p.locator(BOX).evaluate('e=>e.setSelectionRange(2,4)')
    p.locator(CHAT).evaluate('c=>c.scrollTop=159')
    p.messages.append(pair(25, provider='claude', question='다른 창에서 추가한 문답'))
    p.publish()
    p.evaluate("document.querySelector('[data-history-refresh]').click()")
    p.wait_for_selector(CHAT + ' :text-is("다른 창에서 추가한 문답")')
    assert not p.is_checked('[data-include]')
    assert p.input_value(BOX) == '앞 선택 뒤'
    assert p.locator(BOX).evaluate('e=>[e.selectionStart,e.selectionEnd]') == [2,4]
    assert p.locator(CHAT).evaluate('c=>Math.abs(c.scrollTop-159)<2')
    assert not p.questions and not p.ctb_keys


def test_unsaved_reply_stays_visible_and_warns_instead_of_silent_loss(board):
    p = board
    p.route('**/turns/three/question', lambda r:r.fulfill(json={'saved':False, 'answer':'오직 여기 남은 답변'}))
    show(p)
    p.wait_for_selector(READER + ' td')
    p.keyboard.press('Control+/')
    p.fill(BOX, '대화 보존 테스트')
    p.keyboard.press('Enter')
    p.wait_for_selector(CHAT + ' :text("오직 여기")')
    assert '저장' in p.inner_text('[data-ask-status]')
    assert p.is_visible('[data-export-chat]')
    assert not p.ctb_keys


@pytest.mark.parametrize('width', [390, 1380])
def test_reload_returns_to_old_target_draft_and_provider_but_back_is_respected(board, width):
    p = board
    show(p, width)
    p.wait_for_selector(READER + ' td')
    p.keyboard.press('Control+/')
    p.select_option(TARGET, 'one')
    p.click('[data-provider="claude"]')
    p.select_option('[data-model]', 'opus')
    p.select_option('[data-effort]', 'max')
    p.fill(BOX, '길게 작성하던 추가 질문')
    p.locator(BOX).evaluate("e=>e.setSelectionRange(3,7)")
    p.reload()
    show(p, width)
    p.wait_for_selector(BOX + ':enabled')
    assert p.input_value(TARGET) == 'one'
    assert p.input_value(BOX) == '길게 작성하던 추가 질문'
    assert p.locator(BOX).evaluate('e=>[e.selectionStart,e.selectionEnd]') == [3,7]
    assert p.input_value('[data-model]') == 'opus'
    assert p.input_value('[data-effort]') == 'max'
    assert '길게 작성하던' not in p.evaluate('JSON.stringify(localStorage)')
    p.keyboard.press('Control+/')
    assert not p.is_visible(ASK)
    p.reload()
    show(p, width)
    p.wait_for_selector(READER + ' td')
    assert not p.is_visible(ASK)
    p.keyboard.press('Control+/')
    p.select_option(TARGET, 'one')
    assert p.input_value(BOX) == '길게 작성하던 추가 질문'
    p.click('[data-ask-send]')
    p.wait_for_selector(CHAT + ' strong')
    assert '길게 작성하던' not in p.evaluate('JSON.stringify(sessionStorage)')
    assert len(p.questions) == 1 and not p.ctb_keys


def test_reload_during_a_send_restores_the_saved_reply_once_without_resubmitting(history):
    p = history
    enter(p)
    requests = []
    p.route('**/turns/three/question', lambda r: requests.append(r))
    p.fill(BOX,'전송 중에 새로고침')
    p.keyboard.press('Enter')
    p.wait_for_selector('[data-ask-send]:has-text("답변 대기")')
    p.reload()
    show(p)
    p.wait_for_selector(BOX + ':enabled')
    assert len(requests) == 1
    assert p.input_value(BOX) == '전송 중에 새로고침'
    assert '확인' in p.inner_text('[data-ask-status]')
    p.messages.append(pair(25, question='전송 중에 새로고침', model=''))
    p.publish()
    p.evaluate("document.querySelector('[data-history-refresh]').click()")
    p.wait_for_selector(CHAT + ' :text-is("전송 중에 새로고침")')
    assert p.input_value(BOX) == ''
    assert '전송 중에 새로고침' not in p.evaluate('JSON.stringify(sessionStorage)')
    assert not p.questions and len(requests) == 1 and not p.ctb_keys


def test_new_unsent_side_drafts_clear_on_lost_authorization(board):
    p = board
    show(p)
    p.wait_for_selector(READER + ' td')
    p.keyboard.press('Control+/')
    p.fill(BOX, '임시 기밀 입력')
    assert '임시 기밀 입력' in p.evaluate('JSON.stringify(sessionStorage)')
    p.reject = True
    p.evaluate("document.querySelector('[data-history-refresh]').click()")
    p.wait_for_function("!localStorage.getItem('ctb.controlToken')")
    assert '임시 기밀 입력' not in p.evaluate('JSON.stringify(sessionStorage)')
    assert not p.questions and not p.ctb_keys


DIALOG = '#ctb-handoff'
SESSION = '[data-handoff-session]'
MATERIAL = '[data-handoff-material]'
INSTRUCTION = '[data-handoff-task]'
CONFIRM = '[data-handoff-confirm]'


@pytest.mark.parametrize('width', [390, 1380])
def test_handoff_is_explicit_targets_only_an_agent_and_preserves_both_drafts(history, width):
    p = history
    outgoing = []

    def handler(r):
        outgoing.append((r.request.url, r.request.post_data_json, r.request.headers.get('x-ctb-secret')))
        return r.fulfill(json={'status':'sent'})

    p.route('**/api/sessions/*/handoff',handler)
    show(p,width,'claude_beta')
    p.fill('.con-input', '대상 세션에 쓰던 지시')
    enter(p, width)
    p.fill(BOX, '보내지 않은 개인 초안')
    p.click('[data-handoff]')
    p.wait_for_selector(DIALOG + '[open]')
    assert p.input_value(SESSION) == 'codex_alpha'
    assert 'shell' not in p.text_content(SESSION)
    assert not outgoing and p.is_disabled(CONFIRM)
    assert '서버 답변 24' in p.input_value(MATERIAL)
    assert '서버 답변 23' not in p.input_value(MATERIAL)
    assert '보내지 않은' not in p.input_value(MATERIAL)
    assert '최종 결과' not in p.input_value(MATERIAL)
    p.keyboard.press('Escape')
    assert p.is_visible(ASK) and not p.is_visible(DIALOG) and not outgoing
    p.click('[data-handoff]')
    p.select_option(SESSION,'claude_beta')
    p.select_option('[data-handoff-scope]', 'all')
    p.wait_for_function("document.querySelector('[data-handoff-material]').value.includes('보존 질문 1\\n')")
    assert '서버 답변 24' in p.input_value(MATERIAL)
    p.fill(MATERIAL,'직접 검토한 문답')
    p.fill(INSTRUCTION,'이 오류를 고쳐 줘.')
    p.keyboard.press('Enter')
    assert not outgoing and not p.questions and not p.ctb_keys
    p.click(CONFIRM)
    p.wait_for_selector(READER + ':has-text("최종 결과 other")')
    assert len(outgoing) == 1
    url, body, token = outgoing[0]
    assert token == 'test-token' and url.endswith('/api/sessions/claude_beta/handoff')
    assert body == {'target':'a'*24, 'instruction':'이 오류를 고쳐 줘.', 'context':'직접 검토한 문답'}
    assert p.input_value('.con-input') == '대상 세션에 쓰던 지시'
    p.keyboard.press('Control+Tab')
    p.wait_for_selector(BOX + ':enabled')
    assert p.input_value(BOX) == '보내지 않은 개인 초안'
    assert not p.ctb_keys


def test_handoff_refusal_preserves_preview_and_does_not_retry(history):
    p = history
    requests = []

    def refusal(r):
        requests.append(r.request.post_data_json)
        return r.fulfill(status=409, json={'detail':'대상이 변경되었습니다.'})

    p.route('**/api/sessions/*/handoff',refusal)
    enter(p)
    p.click('[data-handoff]')
    p.select_option(SESSION,'claude_alpha')
    p.fill(INSTRUCTION,'확인할 것')
    p.click(CONFIRM)
    p.wait_for_selector(DIALOG + ' :text("대상이 변경")')
    assert len(requests) == 1 and p.input_value(INSTRUCTION) == '확인할 것'
    assert p.input_value(TARGET) == 'three'
    assert p.is_disabled(CONFIRM)
    assert not p.questions and not p.ctb_keys


def test_link_opens_exact_side_conversation_once_and_cannot_send_anything(history):
    p = history
    p.goto('http://ctb.test/?session=codex_alpha&turn=three&view=questions')
    p.wait_for_selector(CHAT + ' :text-is("보존 질문 24")')
    assert p.input_value(TARGET) == 'three'
    assert p.url == 'http://ctb.test/' and not p.ctb_keys and not p.questions
    p.keyboard.press('Control+/')
    p.reload()
    p.wait_for_selector(READER + ' td')
    assert not p.is_visible(ASK)
    p.goto('http://ctb.test/?session=codex_alpha&turn=invalid&view=questions')
    p.wait_for_selector(READER + ' td')
    assert not p.is_visible(ASK) and not any('invalid' in h[0] for h in p.hits)


def test_reload_restores_the_open_conversation_even_if_the_queue_starts_elsewhere(history):
    p = history
    enter(p)
    p.evaluate("history.replaceState(history.state,'','/')")
    p.fill(BOX,'앞의 작업 계속')
    p.locator(CHAT).evaluate('e=>e.scrollTop=302')
    p.evaluate("localStorage.setItem('ctb_last_session','claude_beta')")
    p.reload()
    p.wait_for_selector(CHAT + ' :text-is("보존 질문 24")')
    assert p.input_value(BOX) == '앞의 작업 계속'
    assert p.locator(CHAT).evaluate('e=>Math.abs(e.scrollTop-302)<2')
    assert not p.ctb_keys and not p.questions


def test_simultaneous_reply_from_another_tab_is_included_once_before_this_reply(history):
    p = history
    enter(p)
    held = []
    p.route('**/turns/three/question', lambda r: held.append(r))
    p.fill(BOX,'이 탭에서 동시에 보낸 질문')
    p.keyboard.press('Enter')
    p.wait_for_selector('[data-ask-send]:has-text("답변 대기")')
    other = pair(25, question='다른 탭에서 먼저 저장된 문답')
    mine = pair(26, question='이 탭에서 동시에 보낸 질문', model='')
    p.messages.extend([other, mine])
    held.pop().fulfill(json={**mine, 'saved':True})
    p.wait_for_selector(CHAT + ' b:text-is("26")')
    p.publish()
    p.evaluate("document.querySelector('[data-history-refresh]').click()")
    p.wait_for_selector(CHAT + ' :text-is("다른 탭에서 먼저 저장된 문답")')
    assert p.locator(CHAT + ' .rd-chat-question').all_text_contents()[-2:] == [other['question'], mine['question']]
    assert p.locator(CHAT + ' b:text-is("26")').count() == 1
    assert '다른 탭에서 먼저 저장된 문답' in p.text_content('[data-material]')


def test_transient_history_error_can_be_retried_without_dropping_the_draft(history):
    p = history
    p.route('**/turns/three/questions',lambda r:r.fulfill(status=503, json={'detail':'일시적인 기록 오류'}), times=1)
    show(p)
    p.wait_for_selector(READER + ' td')
    p.keyboard.press('Control+/')
    p.wait_for_selector('[data-retry-questions]')
    p.fill(BOX,'입력하던 문장')
    assert '일시적인 기록 오류' in p.inner_text('[data-ask-status]')
    p.click('[data-retry-questions]')
    p.wait_for_selector(CHAT + ' :text-is("보존 질문 24")')
    assert p.input_value(BOX) == '입력하던 문장' and not p.questions
    assert not p.is_visible('[data-retry-questions]') and not p.ctb_keys


def test_changed_result_keeps_old_replies_visible_but_requires_opt_in_to_send_them(history):
    p = history
    enter(p)
    assert p.is_checked('[data-include]')
    p.turns[2]['version'] = 'replacement'
    p.evaluate("document.querySelector('[data-history-refresh]').click()")
    p.wait_for_selector(CHAT + ' .rd-meta:has-text("이전 버전")')
    assert '서버 답변 24' in p.inner_text(CHAT)
    assert not p.is_checked('[data-include]')
    p.fill(BOX, '바뀐 내용만 설명해 줘.')
    p.keyboard.press('Enter')
    p.wait_for_selector(CHAT + ' b:text-is("25")')
    assert p.questions[0]['history'] == [] and p.questions[0]['version'] == 'replacement'
