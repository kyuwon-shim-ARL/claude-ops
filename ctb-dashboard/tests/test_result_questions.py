"""Use local dummy CLIs. No API credentials or live prompts are needed."""

import json
import sqlite3
import sys
from pathlib import Path
from subprocess import Popen

import pytest
from fastapi.testclient import TestClient

from ctb_dashboard import answer_source, questions, server

BASE = '/api/sessions/claude_test/turns'


def user(text):
    return {'type': 'user', 'message': {'content': text}}


def reply(text):
    return {'type': 'assistant', 'message': {'stop_reason': 'end_turn', 'content': text}}


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setattr(server, '_CONTROL_SECRET', 'key')
    monkeypatch.setenv('CTB_CONTROL_SECRET', 'hidden')
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN', 'hidden')
    monkeypatch.setenv('CODEX_HOME', str(tmp_path))
    (tmp_path / 'AGENTS.md').write_text('private instructions')
    (tmp_path / 'auth.json').write_text('dummy login')
    monkeypatch.setattr(server._question_limiter, 'allow', lambda: True)
    monkeypatch.setattr(server._project_read_limiter, 'allow', lambda: True)
    (tmp_path / 'models_cache.json').write_text(json.dumps({'models': [
        {'slug': 'gpt-test', 'visibility': 'list', 'supported_in_api': True,
         'supported_reasoning_levels': [{'effort': 'low'}, {'effort': 'high'}, {'effort': 'persistent'}]},
        {'slug': 'gpt-hidden', 'visibility': 'hide', 'supported_in_api': True},
        {'slug': '--other-argument', 'visibility': 'list', 'supported_in_api': True},
    ]}))
    log = tmp_path / 'current.jsonl'
    rows = [user('unrelated'), reply('hidden'), user('통계 결과'), reply('summary ' * 4000)]
    log.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    monkeypatch.setattr(answer_source, 'claude_transcript', lambda name, **kw: (str(log), False))
    client = TestClient(server.app, headers={'X-CTB-Secret': 'key'})
    recorder = tmp_path / 'call.json'
    executable = tmp_path / 'dummy'
    for key in ('CTB_CLAUDE_BIN', 'CTB_CODEX_BIN'):
        monkeypatch.setenv(key, str(executable))
    executable.write_text(f"#!{sys.executable}\n" + """
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
data = {'args': args, 'env': list(os.environ), 'cwd': os.getcwd(), 'input': json.load(sys.stdin)}
if 'exec' in args:
    home = Path(os.environ['CODEX_HOME'])
    data['config_home'] = str(home)
    data['has_instructions'] = (home / 'AGENTS.md').exists()
    data['login_only'] = (home / 'auth.json').is_symlink() and (home / 'auth.json').read_text() == 'dummy login'
Path(__file__).with_name('call.json').write_text(json.dumps(data))
if 'exec' in args:
    Path(args[args.index('--output-last-message') + 1]).write_text('**codex** <img src=x onerror=alert(1)>')
    print('untrusted diagnostics')
else:
    print(json.dumps({'result': '**claude**', 'is_error': False}))
""")
    executable.chmod(0o700)
    current = client.get(BASE).json()['turns'][-1]
    url = BASE + '/' + current['id']
    body = {'question': '이유가 뭐죠?', 'provider': 'codex', 'model': 'gpt-test',
            'version': current['version'], 'excerpt': 'summary', 'history': [{'question': 'q', 'answer': 'a'}]}
    return client, url, body, recorder


@pytest.mark.parametrize('provider,model', [('codex', 'gpt-test'), ('claude', 'sonnet')])
def test_private_question_only_previews_selected_turn(chat, provider, model, monkeypatch):
    client, url, body, recorder = chat
    body.update(provider=provider, model=model)
    calls = []
    monkeypatch.setattr(server, '_audit', lambda *args: calls.append(args))
    models = client.get(BASE).json()['models']
    assert models['codex'] == ['gpt-test'] and 'sonnet' in models['claude']
    context = client.get(url).json()['context']
    assert context['shortened']
    r = client.post(url + '/question', json=body)
    assert r.status_code == 200 and r.json()['provider'] == provider
    assert f'<strong>{provider}</strong>' in r.json()['html']
    assert '<img' not in r.json()['html'] and 'diagnostics' not in r.text
    assert len(calls) == 1 and calls[0][3] is True and body['question'] not in str(calls)
    sent = json.loads(recorder.read_text())
    assert sent['input'] == {'request': context['request'], 'answer': context['answer'],
                             **{k: body[k] for k in ('question', 'excerpt', 'history')}}
    assert 'hidden' not in str(sent['input']) and 'unrelated' not in str(sent['input'])
    assert not Path(sent['cwd']).exists()
    assert not {'TELEGRAM_BOT_TOKEN', 'CTB_CONTROL_SECRET', 'CODEX_THREAD_ID', 'TMUX'} & set(sent['env'])
    args = sent['args']
    assert '--effort' not in args and not any(a.startswith('model_reasoning_effort=') for a in args)
    assert '이유가' not in str(args) and '통계 결과' not in str(args)
    assert model == args[args.index('--model') + 1]
    if provider == 'codex':
        assert args[0] == 'exec' and args[-1] == '-'
        assert {'--ephemeral', '--ignore-user-config', '--ignore-rules', 'shell_tool',
                'unified_exec', 'apps', 'plugins', 'hooks', 'read-only'} <= set(args)
        assert 'resume' not in args
        assert not sent['has_instructions'] and sent['login_only']
        assert not Path(sent['config_home']).exists()
        assert (recorder.parent / 'auth.json').read_text() == 'dummy login'
    else:
        assert {'--no-session-persistence', '--strict-mcp-config', '--disable-slash-commands',
                '--safe-mode'} <= set(args)
        assert args[args.index('--tools') + 1] == ''


def test_effort_catalog_uses_common_levels_for_the_default_model(chat):
    client, _, _, recorder = chat
    cache = recorder.with_name('models_cache.json')
    catalog = json.loads(cache.read_text())
    catalog['models'].append({'slug': 'gpt-other', 'visibility': 'list', 'supported_in_api': True,
                              'supported_reasoning_levels': [{'effort': 'high'}, {'effort': 'low'}]})
    cache.write_text(json.dumps(catalog))
    levels = client.get(BASE).json()['model_efforts']
    assert levels['codex'] == {'': ['low', 'high'], 'gpt-test': ['low', 'high', 'persistent'],
                               'gpt-other': ['high', 'low']}
    assert levels['claude'][''] == levels['claude']['opus'] == ['low', 'medium', 'high', 'xhigh', 'max']
    cache.unlink()
    assert client.get(BASE).json()['model_efforts']['codex'] == {'': []}


@pytest.mark.parametrize('provider,model,effort', [
    ('codex', 'gpt-test', 'persistent'), ('codex', '', 'high'),
    ('claude', 'opus', 'max'), ('claude', '', 'low'),
])
def test_sidebar_effort_goes_to_the_cli_and_history_only(chat, provider, model, effort):
    client, url, body, recorder = chat
    response = client.post(url + '/question', json={**body, 'provider':provider, 'model':model, 'effort':effort})
    assert response.status_code == 200 and response.json()['effort'] == effort
    row, = client.get(url + '/questions').json()['items']
    assert (row['model'], row['effort']) == (model, effort)
    sent = json.loads(recorder.read_text())
    assert 'effort' not in sent['input']
    args = sent['args']
    assert ('--model' in args) == bool(model)
    if provider == 'codex':
        setting = f'model_reasoning_effort="{effort}"'
        assert args[args.index(setting) - 1] == '-c' and '--effort' not in args
    else:
        assert args[args.index('--effort') + 1] == effort and '-c' not in args


def test_unknown_effort_never_runs_the_cli(chat):
    client, url, body, recorder = chat
    for changes in ({'effort':'ultra'}, {'effort':'--model'}, {'effort':'hello\nworld'},
                    {'provider':'claude', 'model':'opus', 'effort':'persistent'}):
        assert client.post(url + '/question', json={**body, **changes}).status_code == 422
    assert not recorder.exists()
    assert not client.get(url + '/questions').json()['items']


def test_deep_question_wait_matches_browser_budget_without_extending_defaults(chat, monkeypatch):
    client, url, body, _ = chat
    waits = []
    communicate = Popen.communicate

    def track(proc, *args, **kwargs):
        waits.append(kwargs['timeout'])
        return communicate(proc, *args, **kwargs)

    monkeypatch.setattr(Popen, 'communicate', track)
    for effort in ('', 'high', 'persistent'):
        assert client.post(url + '/question', json={**body, 'effort':effort}).status_code == 200
    limits = client.get(BASE).json()['effort_timeouts']
    assert waits == [120, 120, limits['persistent']]
    assert limits['persistent'] == limits['ultra'] == limits['max'] == 600


def test_sidebar_effort_preserves_existing_history(chat):
    client, url, body, _ = chat
    path = Path(server._STATE_DIR) / 'questions' / 'history.sqlite3'
    # Start the upgraded server with the old schema and a real existing row.
    path.parent.mkdir(parents=True, mode=0o700)
    path.touch(mode=0o600)
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE exchanges (
            id INTEGER PRIMARY KEY, session TEXT NOT NULL, turn TEXT NOT NULL,
            version TEXT NOT NULL, created TEXT, provider TEXT NOT NULL, model TEXT NOT NULL,
            question TEXT NOT NULL, excerpt TEXT NOT NULL, answer TEXT NOT NULL,
            archived INTEGER NOT NULL DEFAULT 0, import_key TEXT UNIQUE)""")
        db.execute("""INSERT INTO exchanges VALUES
            (42,'claude_test',?,?,NULL,'codex','gpt-test','이전 질문','','이전 답변',0,NULL)""",
                   (url.split('/')[-1], body['version']))
    db.close()
    old, = client.get(url + '/questions').json()['items']
    assert old['effort'] == '' and old['answer'] == '이전 답변' and old['id'] == 42
    assert client.post(url + '/question', json={**body, 'effort':'high'}).json()['saved']
    assert [r['effort'] for r in client.get(url + '/questions').json()['items']] == ['', 'high']


def test_no_silent_retargeting_or_implicit_retries(chat, monkeypatch):
    client, url, body, recorder = chat
    endpoint = url + '/question'
    assert client.post(endpoint, json=body, headers={'X-CTB-Secret': ''}).status_code == 403
    for invalid in ({'provider': 'bad'}, {'model': 'gpt-hidden'}, {'question': '   '}, {'question': 'X' * 5000},
                    {'answer': 'override'}, {'history': body['history'] * 5}, {'model': '--bad'}):
        assert client.post(endpoint, json={**body, **invalid}).status_code == 422
    assert client.post(endpoint, json={**body, 'version': '0' * 24}).status_code == 409
    assert client.post(BASE + '/missing/question', json=body).status_code == 404
    monkeypatch.setattr(server._question_limiter, 'allow', lambda: False)
    assert client.post(endpoint, json=body).status_code == 429
    assert not recorder.exists()


def test_runner_timeout_releases_slot_and_diagnostics_stay_private(chat, monkeypatch):
    client, url, body, recorder = chat
    executable = recorder.with_name('dummy')
    executable.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(10)")
    monkeypatch.setattr(questions, 'TIMEOUT', .2)
    assert client.post(url + '/question', json=body).status_code == 504
    executable.write_text(f"#!{sys.executable}\nimport sys\nsys.exit('private detail 429')")
    result = client.post(url + '/question', json=body)
    assert result.status_code == 502 and '한도' in result.text
    assert 'private detail' not in result.text


def test_durable_history_is_private_and_bound_to_the_exact_live_request(chat, monkeypatch):
    client, url, body, recorder = chat
    listing = client.get(BASE).json()
    saved = client.post(url + '/question', json=body).json()
    assert saved['id'] > 0 and saved['saved'] is True
    records = url + '/questions'
    assert client.get(records, headers={'X-CTB-Secret': ''}).status_code == 403
    assert client.get(records.replace('claude_test', 'claude_other')).json()['items'] == []
    assert client.get(BASE + '/' + listing['turns'][0]['id'] + '/questions').json()['items'] == []
    again = TestClient(server.app, headers={'X-CTB-Secret': 'key'})
    response = again.get(records)
    assert response.headers['Cache-Control'] == 'no-store'
    page = response.json()
    assert not page['older']
    row, = page['items']
    assert row['id'] == saved['id'] and row['answer'] == saved['answer']
    assert row['question'] == body['question'] and row['excerpt'] == body['excerpt']
    assert row['version'] == body['version'] and row['model'] == 'gpt-test'
    assert '<strong>codex</strong>' in row['html'] and '<img' not in row['html']
    assert row['created'] and not row['imported']
    assert 'history' not in row and 'request' not in row
    changed = again.get(BASE, params={'since':listing['revision']}).json()
    assert changed['revision'] != listing['revision']
    assert changed['turns'][-1]['conversation'] == page['summary']
    assert body['question'] not in str(changed)
    assert again.get(BASE, params={'since':changed['revision']}).json() == {'unchanged':True}
    db = Path(server._STATE_DIR) / 'questions' / 'history.sqlite3'
    assert db.stat().st_mode & 0o777 == 0o600 and db.parent.stat().st_mode & 0o777 == 0o700
    # Exact session name is insufficient when the live transcript changes.
    new = recorder.with_name('replacement.jsonl')
    new.write_text(json.dumps(user('different')) + '\n')
    monkeypatch.setattr(answer_source, 'claude_transcript', lambda name, **kw: (str(new), True))
    assert again.get(records).status_code == 404
    assert not again.get(BASE).json()['turns'][0].get('conversation')


def test_long_conversation_pages_archive_and_recover_without_deleting(chat, monkeypatch):
    client, url, body, recorder = chat
    monkeypatch.setattr(questions, '_run', lambda req, data: req.question + ' 응답')
    records = url + '/questions'
    for i in range(27):
        r = client.post(url + '/question', json={**body, 'question':f'질문 {i}'})
        assert r.status_code == 200
    latest = client.get(records).json()
    assert latest['older'] and 3 <= len(latest['items']) < 27
    first = client.get(records, params={'before':latest['items'][0]['id']}).json()
    assert not first['older']
    assert [row['question'] for row in first['items'] + latest['items']] == [f'질문 {i}' for i in range(27)]
    archive = {'version':body['version'], 'action':'archive', 'last':latest['items'][-1]['id']}
    assert client.post(records, json=archive, headers={'X-CTB-Secret': ''}).status_code == 403
    assert client.post(records, json={**archive, 'version':'0' * 24}).status_code == 409
    assert client.post(records, json={**archive, 'action':'delete'}).status_code == 422
    cleared = client.post(records, json=archive).json()
    assert not cleared['items'] and cleared['summary']['archived'] == 27
    assert not client.get(records).json()['items']
    sent = client.post(url + '/question', json={**body, 'question':'새 질문'}).json()
    assert client.post(records, json=archive).status_code == 409
    restored = client.post(records, json={**archive, 'action':'restore', 'last':sent['id']}).json()
    assert restored['summary']['count'] == 28 and restored['summary']['archived'] == 0
    assert restored['items'][-1]['question'] == '새 질문'
    assert restored['items'][-2]['question'] == '질문 26'


def test_listening_explanations_and_errors_are_not_silently_added_to_the_chat(chat):
    client, url, body, recorder = chat
    r = client.post(url + '/question', json={**body, 'purpose':'explanation'})
    assert r.status_code == 200
    assert client.post(url + '/question', json={**body, 'model':'bad'}).status_code == 422
    assert not client.get(url + '/questions').json()['items']


def test_store_failure_keeps_visible_reply_and_does_not_rewrite_another_file(chat, tmp_path):
    client, url, body, recorder = chat
    state = Path(server._STATE_DIR)
    folder = state / 'questions'
    folder.mkdir(parents=True, mode=0o700)
    untouched = tmp_path / 'another-file'
    untouched.write_bytes(b'')
    (folder / 'history.sqlite3').symlink_to(untouched)
    r = client.post(url + '/question', json=body)
    assert r.status_code == 200 and r.json()['answer'] and r.json()['saved'] is False
    assert untouched.read_bytes() == b''
    assert client.get(url + '/questions').status_code == 503
    assert client.get(BASE).json()['turns'][-1]['conversation']['unavailable']
    assert client.get(url).json()['answer']


def test_local_recovery_is_idempotent_and_rejects_a_partial_batch(chat):
    from ctb_dashboard import question_store
    client, url, body, recorder = chat
    uid = url.split('/')[-1]
    args = (server._STATE_DIR, 'claude_test', uid, body['version'])
    item = {'question':'제공한 원문', 'answer':'**복구** <script>warning()</script>',
            'provider':'codex', 'model':'gpt-test'}
    with pytest.raises(ValueError):
        question_store.recover(*args, [item, {**item, 'answer':''}])
    assert client.get(url + '/questions').json()['items'] == []
    assert question_store.recover(*args, [item] * 7) == 7
    assert question_store.recover(*args, [item] * 7) == 0
    page = client.get(url + '/questions').json()
    assert len(page['items']) == 7 and page['summary']['count'] == 7
    assert all(p['imported'] and not p['created'] and '<script>' not in p['html'] for p in page['items'])
    assert not recorder.exists()


def test_two_writers_do_not_lose_earlier_replies_or_erase_other_results(chat):
    from concurrent.futures import ThreadPoolExecutor
    from ctb_dashboard import question_store
    client, url, body, recorder = chat
    uid = url.split('/')[-1]

    def write(i):
        req = questions.Question(**{**body, 'question':f'질문 {i}'})
        return question_store.record(server._STATE_DIR, 'claude_test', uid, req, '답' + str(i))

    with ThreadPoolExecutor(max_workers=2) as pool:
        out = list(pool.map(write, range(16)))
    assert len({p['id'] for p in out}) == 16
    rows = client.get(url + '/questions').json()['items']
    assert {p['question'] for p in rows} == {f'질문 {i}' for i in range(16)}
    assert [p['id'] for p in rows] == sorted(p['id'] for p in out)
    assert all(p['answer'] == '답' + p['question'].split(' ')[1] for p in rows)


def test_server_keeps_completed_reply_if_the_client_disappears(chat, monkeypatch):
    import asyncio
    from threading import Event
    from types import SimpleNamespace

    client, url, body, recorder = chat
    uid = url.split('/')[-1]
    started, finish = Event(), Event()

    def slow(*args):
        started.set()
        assert finish.wait(4)
        return '탭이 사라진 뒤 도착한 답변'

    monkeypatch.setattr(questions, '_run', slow)

    async def cancel():
        task = asyncio.create_task(server.result_question('claude_test', uid, questions.Question(**body),
                                                          SimpleNamespace(client=None)))
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        finish.set()
    asyncio.run(cancel())  # joins the outstanding to_thread worker
    row, = client.get(url + '/questions').json()['items']
    assert row['answer'] == '탭이 사라진 뒤 도착한 답변'
