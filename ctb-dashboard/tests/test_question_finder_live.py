"""Chromium through the private router to SQLite, without any real session."""

from urllib.parse import urlsplit

import pytest
from test_reading_live import ASK, READER, board, show  # noqa: F401
from test_result_questions import BASE, chat  # noqa: F401

from ctb_dashboard import question_store, questions, server

FIND = '#ctb-question-finder'
INPUT = FIND + ' [data-find-text]'
HITS = FIND + ' [data-hit]'
VIEW = FIND + ' [data-find-detail]'


@pytest.fixture
def finder(board, chat):
    p = board
    client, _, body, recorder = chat
    first, current = client.get(BASE).json()['turns']
    p.found_turn = first['id']
    p.terms = []
    p.set_default_timeout(4500)

    def put(name, turn, text, answer):
        q = questions.Question(**{**body, 'version':turn['version'], 'question':text, 'effort':'high'})
        return question_store.record(server._STATE_DIR, name, turn['id'], q, answer)['id']

    p.old = put('claude_beta', first, '이전에 물은 질문', '긴 답변 ' * 160 + '**고유어**와 설명')
    for n in range(22):
        put('claude_beta', first, f'기억할 문답 {n}', '둘째 세션의 답변')
    p.here = put('claude_alpha', current, '어제의 계산식은?', '정확도 **0.95** 확인')
    other = put('claude_alpha', first, '보관한 질문', '아카이브 답변')
    change = question_store.HistoryChange(action='archive', version=first['version'], last=other)
    question_store.page(server._STATE_DIR, 'claude_alpha', first['id'], change=change)

    def api(route):
        req = route.request
        location = urlsplit(req.url)
        assert req.headers.get('x-ctb-secret') == 'test-token'
        if location.path == '/api/question-search':
            assert not location.query
            p.terms.append(req.post_data_json)
        elif location.path.endswith('/context'):
            # Opening the composer now includes a private read-only preview.
            # The finder must never attach a hit or submit a question.
            assert req.method == 'POST' and not location.query
            if not getattr(p, "explicit_attach", False):
                assert not req.post_data_json['selection']['pins']
            assert not req.post_data_json.get('question')
        else:
            assert req.method == 'GET'
        path = location.path + ('?' + location.query if location.query else '')
        response = client.request(req.method, path, content=req.post_data, headers={'Content-Type':'application/json'})
        return route.fulfill(status=response.status_code, json=response.json())

    p.route('**/api/question-search*', api)
    p.route('**/api/sessions/*/turns**', api)
    yield p
    assert not recorder.exists() and not p.ctb_keys and not p.questions


def begin(p, width):
    show(p, width, name='claude_alpha')
    p.wait_for_selector(READER + ' .rd-prose')


@pytest.mark.parametrize('width', [320, 390, 1380])
def test_finder_from_chat_previews_then_jumps_to_the_exact_older_exchange(finder, width):
    p = finder
    begin(p, width)
    p.fill('.con-input','본 작업 초안')
    p.keyboard.press('Control+/')
    p.fill(ASK + ' textarea','이어서 쓸 초안')
    p.click('[data-find-questions]')
    p.wait_for_selector(HITS)
    assert p.locator(HITS).count() == 20 and '어제의 계산식' in p.locator(HITS).first.inner_text()
    assert p.locator(FIND).evaluate('e => e.scrollWidth <= e.clientWidth && e.getBoundingClientRect().right <= innerWidth')
    p.click('[data-find-more]')
    p.wait_for_function("document.querySelectorAll('[data-hit]').length === 24")
    p.fill(INPUT,'고유어')
    p.wait_for_selector(HITS + ' mark:text("고유어")')
    assert p.locator(HITS).count() == 1 and 'beta' in p.locator(HITS).inner_text()
    p.click(HITS)
    p.wait_for_selector(VIEW + ' strong:has-text("고유어")')
    assert '이전에 물은 질문' in p.inner_text(VIEW)
    assert p.evaluate("ctbConsole._state.session") == 'claude_alpha'
    assert '고유어' not in p.url + p.evaluate('JSON.stringify(localStorage)+JSON.stringify(sessionStorage)')
    assert p.input_value(ASK + ' textarea') == '이어서 쓸 초안'
    p.click('[data-find-open]')
    p.wait_for_selector(f'[data-exchange="{p.old}"][data-found]')
    assert p.evaluate("ctbConsole._state.session") == 'claude_beta'
    assert p.input_value('[data-question-target]') == p.found_turn
    assert p.locator('[data-found]').evaluate("""n=>{
        const b=n.getBoundingClientRect(), a=n.closest('[data-chat]').getBoundingClientRect();
        return b.top>=a.top-2 && b.top<a.bottom;
    }""")
    assert not p.is_visible(FIND)
    p.keyboard.press('Control+Tab')
    p.wait_for_selector(ASK + ' textarea:enabled')
    assert p.input_value(ASK+' textarea') == '이어서 쓸 초안' and p.input_value('.con-input') == '본 작업 초안'


def test_find_shortcut_scope_and_escape_preserve_the_active_session(finder):
    p = finder
    begin(p, 1380)
    p.focus('.con-input')
    p.keyboard.press('Alt+/')
    p.wait_for_selector(INPUT + ':focus')
    p.click('[data-find-current]')
    p.wait_for_function("document.querySelectorAll('[data-hit]').length === 1")
    p.fill(INPUT, '없을 단어')
    p.wait_for_selector(FIND + ' :text("일치하는 문답")')
    p.fill(INPUT,'계산식')
    p.wait_for_selector(HITS + ' mark')
    p.keyboard.press('Enter')
    p.wait_for_selector(VIEW + ' strong:text("0.95")')
    p.keyboard.press('Escape')
    assert not p.is_visible(FIND) and p.evaluate('ctbConsole._state.session') == 'claude_alpha'
    assert p.locator('.con-input').evaluate('e=>e===document.activeElement')
    assert not p.text_content(VIEW)
    p.keyboard.press('Control+Shift+.')
    p.click('[data-open-thread]')
    p.wait_for_selector(ASK + ' [data-chat]:has-text("어제의 계산식")')
    p.click('[data-panel-back]')
    assert p.is_visible('[data-open-thread]')


def test_retry_empty_request_search_in_qa_and_read_on_mobile(finder):
    p = finder
    begin(p, 390)
    p.keyboard.press('Control+Shift+.')
    p.fill('#ctb-history-search', '고유어')
    p.click('[data-find-in-questions]')
    p.wait_for_selector(HITS + ' mark:text("고유어")')
    assert p.input_value(INPUT) == '고유어'
    p.click(HITS)
    p.wait_for_selector(VIEW + ' strong')
    p.click('[data-find-back]')
    assert p.input_value(INPUT) == '고유어'
    p.click('[data-find-close]')
    assert p.input_value('#ctb-history-search') == '고유어'
    assert p.evaluate("ctbConsole._state.session") == 'claude_alpha'


def test_hiding_or_losing_authorization_clears_private_preview(finder):
    p = finder
    begin(p, 1380)
    p.keyboard.press('Alt+/')
    p.wait_for_selector(VIEW + ' strong:text("0.95")')
    p.route('**/api/question-search', lambda r:r.fulfill(status=403, json={'detail':'invalid'}))
    p.fill(INPUT,'초안')
    p.wait_for_selector(FIND, state='hidden')
    assert not p.input_value(INPUT) and not p.text_content(VIEW) and not p.locator(HITS).count()
    assert not p.evaluate("localStorage.getItem('ctb.controlToken')")


def test_finder_keyboard_preview_and_archive_never_switch_or_restore(finder):
    p = finder
    begin(p, 1380)
    p.keyboard.press('Alt+/')
    p.wait_for_selector(VIEW + ' strong:text("0.95")')
    p.keyboard.press('ArrowDown')
    p.keyboard.press('ArrowDown')
    p.wait_for_selector(VIEW + ' h3:text("기억할 문답 21")', timeout=1500)
    assert p.locator(HITS).nth(1).evaluate('b=>b===document.activeElement')
    p.click('[data-find-archived]')
    p.wait_for_selector(VIEW + ' h3:text("보관한 질문")')
    assert p.locator(HITS).count() == 1 and not p.is_visible('[data-find-open]')
    p.click('[data-find-archived]')
    p.wait_for_selector(VIEW + ' strong:text("0.95")')
    assert '보관한 질문' not in p.inner_text(FIND)
    assert p.evaluate('ctbConsole._state.session') == 'claude_alpha'


def test_late_preview_does_not_replace_a_new_search_or_survive_close(finder):
    p = finder
    begin(p, 1380)
    held = []
    p.route(f'**/questions/{p.here}', lambda r:held.append(r))
    p.keyboard.press('Alt+/')
    p.wait_for_selector(HITS)
    p.fill(INPUT,'고유어')
    p.wait_for_selector(VIEW + ' strong:has-text("고유어")')
    assert len(held) == 1
    held.pop().fulfill(json={'question':'느린 질문', 'answer':'늦은 답변'})
    p.wait_for_timeout(60)
    assert '늦은 답변' not in p.inner_text(VIEW)
    p.keyboard.press('Escape')
    assert not p.text_content(VIEW)


def test_finder_only_attaches_an_explicit_hit_from_the_current_result(finder):
    p = finder
    begin(p, 1280)
    p.keyboard.press('Control+/')
    p.fill(ASK + ' textarea', '지금 질문')
    p.wait_for_selector(ASK + ' [data-context-ready]')
    p.click('[data-find-questions]')
    p.wait_for_selector('[data-find-attach]')
    p.fill(INPUT, '고유어')
    p.wait_for_selector(VIEW + ' strong:has-text("고유어")')
    assert not p.is_visible('[data-find-attach]')
    p.fill(INPUT, '계산식')
    p.wait_for_selector(VIEW + ' strong:text("0.95")')
    p.click('[data-find-attach]')
    assert not p.is_visible(FIND) and p.is_visible('#ctb-context')
    assert not p.locator('[data-unpin]').count()
    p.explicit_attach = True
    p.click('[data-pin-pair]')
    p.wait_for_selector(ASK + ' [data-context-ready="1"]')
    assert p.input_value(ASK + ' textarea') == '지금 질문'
    assert p.is_visible('[data-share-confirm]')
