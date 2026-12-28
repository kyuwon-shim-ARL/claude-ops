"""Copy selected turn pairs, without switching the result or touching a real terminal."""

from urllib.parse import parse_qs, urlsplit

import pytest
from test_reading_live import LIST, READER, board, show  # noqa: F401
from test_reading_live import turn

COPY = '[data-copy-turns]'
CHECKED = '[data-select-turn]:checked'


@pytest.fixture
def history(board):  # noqa: F811
    p = board
    p.batches = []
    p.held_copy = []
    p.copy_wait = False
    p.copy_stale = False

    def batch(r):
        assert r.request.method == 'GET'
        assert r.request.headers['x-ctb-secret'] == 'test-token'
        ids = parse_qs(urlsplit(r.request.url).query)['copy'][0].split(',')
        p.batches.append(ids)
        if p.copy_wait:
            p.held_copy.append(r)
            return
        r.fulfill(json={'answers': {
            t['id']: {'version': 'changed' if p.copy_stale else t['version'],
                      'answer': ('**결과** ' + t['id']) if t['status'] == 'answered' else ''}
            for t in p.turns if t['id'] in ids
        }})

    p.route('**/turns?copy=*', batch)
    p.evaluate("""() => {
        window.writes = [];
        Object.defineProperty(navigator, 'clipboard', {configurable:true,
            value:{writeText:async text => {window.writes.push(text)}}});
    }""")
    show(p)
    p.wait_for_selector(READER + ' td')
    p.fill('.con-input', '다음 요청 초안')
    p.click('[data-open-requests]')
    yield p
    assert not p.ctb_keys and not p.questions


def test_range_sorted_and_grouped_then_toggle_individuals_and_copy_by_keyboard(history):
    p = history
    p.click('[data-turn=one]')
    p.wait_for_selector(READER + ':has-text("최종 결과 one")')
    p.click('[data-turn=three]', modifiers=['Shift'])
    assert p.locator(CHECKED).count() == 3
    assert p.get_attribute('[data-turn=one]', 'aria-current') == 'true'
    p.click(COPY)
    p.wait_for_function('writes.length === 1')
    expected = ('## 요청 #1\n지난주 실험을 요약해 줘.\n\n### 답변\n**결과** one\n\n---\n\n'
                '## 요청 #2\n수치 검토\n\n### 답변\n[중단됨]\n\n---\n\n'
                '## 요청 #3–4\n이 모델을 비교해 줘.\n\n### 추가 요청\nF1도 포함해 줘.\n\n'
                '### 답변\n**결과** three')
    assert p.evaluate('writes[0]') == expected
    assert p.batches == [['one', 'two', 'three']]
    p.click('[data-turn=two]', modifiers=['Control'])
    p.click('[data-turn=four]', modifiers=['Control'])
    p.keyboard.press('Control+c')
    p.wait_for_function('writes.length === 2')
    copied = p.evaluate('writes[1]')
    assert '수치 검토' not in copied and copied.endswith('### 답변\n[진행 중]')
    assert copied.index('지난주') < copied.index('F1') < copied.index('정확도')
    assert '최종 결과 one' in p.inner_text(READER)
    assert p.input_value('.con-input') == '다음 요청 초안'
    p.keyboard.press('Escape')
    assert not p.is_visible(COPY) and p.is_visible(LIST)


def test_select_only_visible_rows_sort_refresh_and_clear(history):
    p = history
    p.click('[data-status=answered]')
    p.click('[data-turn=three]', modifiers=['Control'])
    p.click('[data-turn=one]', modifiers=['Shift'])
    p.click('[data-order]')
    with p.expect_response('**/turns*'):
        p.click('[data-history-refresh]')
    p.click(COPY)
    p.wait_for_function('writes.length === 1')
    assert p.batches == [['one', 'three']]
    p.fill('#ctb-history-search', 'F1')
    assert p.locator(CHECKED).count() == 1
    p.fill('#ctb-history-search', '')
    assert p.locator(CHECKED).count() == 1
    p.click('[data-clear-turns]')
    assert not p.is_visible(COPY) and p.locator(CHECKED).count() == 0
    p.click('[data-status=all]')
    p.click('[data-turn=four]', modifiers=['Control'])
    p.click('[data-turn=one]', modifiers=['Control'])
    p.click('[data-turn=two]', modifiers=['Control', 'Shift'])
    assert p.locator(CHECKED).count() == 3
    p.click('[data-turn=three]')
    assert not p.is_visible(COPY) and p.is_visible(LIST)


@pytest.mark.parametrize('width,height', [(320, 568), (568, 320), (1380, 850)])
def test_checkbox_on_small_screen_and_http_clipboard_fallback(history, width, height):
    p = history
    p.set_viewport_size(dict(width=width, height=height))
    if not p.is_visible(LIST):
        p.click('[data-open-requests]')
    p.evaluate("""() => {
        Object.defineProperty(navigator, 'clipboard', {value:null});
        document.execCommand = cmd => {
            if (cmd !== 'copy') return false;
            writes.push(document.activeElement.value);
            return true;
        };
    }""")
    p.click('[data-select-turn=one]')
    p.click('[data-select-turn=three]')
    assert p.is_visible(LIST) and p.locator(CHECKED).count() == 2
    assert p.is_visible('[data-status=answered]')
    assert p.locator(LIST).evaluate("""e => e.scrollWidth <= e.clientWidth+1 &&
        e.querySelector('[data-history]').clientHeight >= 48 &&
        e.querySelector('[data-copy-turns]').getBoundingClientRect().bottom <= innerHeight""")
    p.click(COPY)
    p.wait_for_function('writes.length === 1')
    assert '**결과** one' in p.evaluate('writes[0]') and '수치 검토' not in p.evaluate('writes[0]')
    assert p.input_value('.con-input') == '다음 요청 초안'


def test_copy_rejects_changed_or_missing_results_and_can_retry(history):
    p = history
    p.copy_stale = True
    p.click('[data-turn=three]', modifiers=['Control'])
    p.click(COPY)
    p.wait_for_selector('[data-copy-status]:has-text("변경")')
    assert p.evaluate('writes') == []
    p.copy_stale = False
    p.click(COPY)
    p.wait_for_function('writes.length === 1')
    assert p.batches == [['three'], ['three']]


def test_delayed_clipboard_item_and_range_across_a_long_history(history):
    p = history
    p.turns = [turn(str(i), '요청 ' + str(i)) for i in range(120)]
    p.click('[data-history-refresh]')
    p.wait_for_selector('[data-turn="119"]')
    p.evaluate("""() => {
        window.ClipboardItem = class { constructor(formats) { this.formats = formats; } };
        navigator.clipboard.write = async items => {
            const blob = await items[0].formats['text/plain'];
            writes.push(await blob.text());
        };
        delete navigator.clipboard.writeText;
    }""")
    p.click('[data-turn="119"]', modifiers=['Control'])
    p.click('[data-turn="0"]', modifiers=['Shift'])
    p.click(COPY)
    p.wait_for_function('writes.length === 1')
    assert p.batches == [[str(i) for i in range(120)]]
    assert p.evaluate("writes[0].startsWith('## 요청 #1\\n요청 0') && writes[0].endsWith('**결과** 119')")


@pytest.mark.parametrize('change', ['session', 'selection'])
def test_late_copy_cannot_cross_sessions_or_replace_a_new_selection(history, change):
    p = history
    p.copy_wait = True
    p.click('[data-turn=one]', modifiers=['Control'])
    with p.expect_request('**/turns?copy=*'):
        p.click(COPY)
    if change == 'session':
        p.evaluate("window.ctbConsole.open('claude_alpha')")
        p.wait_for_selector(READER + ':has-text("다른 세션")')
    else:
        p.click('[data-clear-turns]')
    p.held_copy[0].fulfill(json={'answers': {'one': {'version': 'voneanswered', 'answer': 'old'}}})
    p.wait_for_timeout(70)
    assert not p.is_visible(COPY) and p.evaluate('writes') == []
