"""Private, read-only search over side conversations and their live sources."""

# ruff: noqa: F811 -- pytest imports the chat fixture into this module.
from pathlib import Path

from test_result_questions import BASE, chat  # noqa: F401

from ctb_dashboard import answer_source, question_store, questions, server, turns

SEARCH = '/api/question-search'


def save(chat, text, answer, *, session='claude_test', **values):
    _, url, body, _ = chat
    req = questions.Question(**{**body, 'question':text, **values})
    return question_store.record(server._STATE_DIR, session, url.split('/')[-1], req, answer)['id']


def test_search_is_private_and_does_not_create_history_or_run_a_model(chat, monkeypatch):
    client, url, _, recorder = chat
    calls = []
    monkeypatch.setattr(server, '_audit', lambda *args: calls.append(args))
    assert client.post(SEARCH, json={}, headers={'X-CTB-Secret':''}).status_code == 403
    assert client.post(SEARCH, json={}).json()['items'] == []
    assert not (Path(server._STATE_DIR) / 'questions').exists()
    key = save(chat, '검토 초안', '답변에만 있는 **임계값** <script>alert(1)</script>', effort='high')
    detail = f'{url}/questions/{key}'
    assert client.get(detail, headers={'X-CTB-Secret':''}).status_code == 403
    assert client.get(detail.replace('claude_test', 'claude_other')).status_code == 404
    other = client.get(BASE).json()['turns'][0]['id']
    assert client.get(f'{BASE}/{other}/questions/{key}').status_code == 404
    for query in ('검토', '임계값', 'SUMmary', '통계 결과', 'TEST 임계값', 'gpt-test'):
        res = client.post(SEARCH, json={'query':query})
        assert res.status_code == 200 and res.headers['cache-control'] == 'no-store'
        hit, = res.json()['items']
        assert hit['id'] == key and hit['session'] == 'claude_test' and hit['turn'] == url.split('/')[-1]
        assert hit['number'] == '#2' and hit['request'] == '통계 결과'
        assert hit['question'] == '검토 초안' and 'answer' not in hit and 'html' not in hit
    request_hit, = client.post(SEARCH, json={'query':'통계'}).json()['items']
    assert request_hit['match'] == 'request' and '통계' in request_hit['preview']
    assert client.post(SEARCH, json={'query':'unrelated'}).json()['items'] == []
    view = client.get(detail)
    assert view.headers['cache-control'] == 'no-store'
    assert '<strong>임계값</strong>' in view.json()['html'] and '<script>' not in view.json()['html']
    assert view.json()['effort'] == 'high'
    assert not recorder.exists() and '임계값' not in str(calls)
    for bad in ({'before':-1}, {'query':'x' * 4000}, {'session':'../bad'}, {'unsafe':True}):
        assert client.post(SEARCH, json=bad).status_code == 422


def test_search_checks_each_transcript_once_and_never_exposes_detached_replies(chat, monkeypatch):
    client, url, _, _ = chat
    key = save(chat, '대화 A', '답변 A')
    save(chat, '대화 B', '답변 B', session='claude_second')
    save(chat, '대화 C', '답변 C', session='claude_second')
    save(chat, '노출 금지', '비공개', session='claude_gone')
    save(chat, '연결 끊김', '비공개', session='claude_reused')
    calls = []
    listing = turns.listing

    def checked(name, *args, **kwargs):
        calls.append(name)
        if name == 'claude_gone':
            raise answer_source.AnswerError(404, 'absent')
        data = listing(name, *args, **kwargs)
        if name == 'claude_reused':
            data['turns'] = data['turns'][:1]
        return data

    monkeypatch.setattr(turns, 'listing', checked)
    r = client.post(SEARCH, json={})
    assert [x['question'] for x in r.json()['items']] == ['대화 C','대화 B','대화 A']
    assert len(calls) == len(set(calls)) == 4 and '비공개' not in r.text
    calls.clear()
    hit, = client.post(SEARCH, json={'session':'claude_test'}).json()['items']
    assert calls == ['claude_test'] and hit['id'] == key
    # A reused name must not reopen an old search hit.
    monkeypatch.setattr(turns, 'require_turn', lambda *args: checked('claude_gone'))
    assert client.get(f'{url}/questions/{key}').status_code == 404


def test_search_pages_match_inside_long_answers_and_keep_archives_separate(chat):
    client, url, body, _ = chat
    ids = [save(chat, f'설명 {n}', '긴 내용 ' * 500 + '정확한 단어 보고서' + '뒷부분 ' * 500)
           for n in range(question_store.PAGE_SIZE + 2)]
    first = client.post(SEARCH, json={'query':'정확한'}).json()
    assert first['more'] and len(first['items']) == question_store.PAGE_SIZE
    assert all(0 <= row['preview'].find('정확한') < 22 and len(row['preview']) < 210 for row in first['items'])
    rest = client.post(SEARCH, json={'query':'정확한', 'before':first['items'][-1]['id']}).json()
    assert not rest['more'] and [r['id'] for r in first['items']+rest['items']] == ids[::-1]
    change = {'action':'archive','version':body['version'],'last':ids[-1]}
    assert client.post(url+'/questions', json=change).status_code == 200
    assert client.post(SEARCH,json={}).json()['items'] == []
    assert client.get(f'{url}/questions/{ids[0]}').status_code == 404
    archived = client.post(SEARCH, json={'archived':True}).json()['items']
    assert archived[0]['id'] == ids[-1]
    assert client.get(f'{url}/questions/{ids[0]}?archived=true').status_code == 200
    assert client.get(url+'/questions').json()['items'] == []
