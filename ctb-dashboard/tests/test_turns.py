"""Conversation history must never pair a prompt with a neighbouring task."""

import json
import os

import pytest
from fastapi.testclient import TestClient

from ctb_dashboard import answer_source, question_store, server, turns
from ctb_dashboard.answer_source import AnswerError

STAMP = '2026-12-14T03:10:00.000Z'
SESSION = 'codex_alpha'
BASE = '/api/sessions/codex_alpha/turns'


def event(kind, **payload):
    return {'type': 'event_msg', 'payload': {'type': kind, **payload}}


def item(kind, text):
    return event('item_completed', item={'type': kind, 'content': [{'type': 'text', 'text': text}]})


def response(text, phase='final_answer', role='assistant'):
    return {'type': 'response_item', 'payload': {'type': 'message', 'role': role, 'phase': phase,
                                                'content': [{'type': 'output_text', 'text': text}]}}


def user(text, **props):
    return {'type': 'user', 'message': {'content': text}, **props}


def assistant(text, stop='end_turn', mid='id', **props):
    return {'type': 'assistant', 'message': {'content': [{'type': 'thinking', 'text': 'hidden'},
                                                        {'type': 'text', 'text': text}],
                                           'stop_reason': stop, 'id': mid}, **props}


def write(path, *rows, mode='a'):
    with path.open(mode) as out:
        for row in rows:
            out.write(json.dumps(dict(timestamp=STAMP, **row), ensure_ascii=False) + '\n')


@pytest.fixture()
def log(monkeypatch, tmp_path):
    path = tmp_path / 'main.jsonl'
    write(path, {'type': 'session_meta', 'payload': {'source': 'cli'}})

    def resolve(name):
        assert name == '=codex_alpha:'
        return '%1', 100, [str(path)]

    monkeypatch.setattr(answer_source, 'owned_codex_rollouts', resolve)
    return path


def test_codex_exact_prompt_and_final_answer_only(log):
    write(log, event('task_started', turn_id='x'),
          response('hidden developer', None, 'developer'), response('hidden system', None, 'user'),
          item('UserMessage', '첫 요청'), item('Reasoning', 'hidden'),
          response('hidden progress', 'commentary'),
          {'type': 'response_item', 'payload': {'type': 'function_call_output', 'output': 'hidden'}},
          event('user_message', message='방향 수정'), response('**완료**\n\n<script>alert(1)</script>'),
          event('task_complete', last_agent_message='not the actual answer'),
          event('task_started', turn_id='y'), item('UserMessage', '다음 요청'),
          response('hidden work', 'commentary'))
    listing = turns.listing(SESSION)
    first, second = listing['turns']
    assert [p['text'] for p in first['requests']] == ['첫 요청', '방향 수정']
    assert first['requests'][0]['time'] == STAMP
    assert 'hidden' not in json.dumps(listing)
    assert first['status'] == 'answered' and second['status'] == 'pending'
    assert 'answer' not in first
    result = turns.detail(SESSION, first['id'])
    assert '<strong>완료</strong>' in result['html'] and '<script' not in result['html']
    assert result['answer'].startswith('**완료**')
    assert 'hidden' not in json.dumps(result)
    assert turns.detail(SESSION, second['id'])['answer'] == ''
    assert turns.listing(SESSION, listing['revision']) == {'unchanged': True}


def test_old_phaseless_and_stopped_or_incomplete_turns(log):
    write(log, event('user_message', message='a'), response('a answer', None))
    first = turns.listing(SESSION)['turns'][0]
    assert first['status'] == 'pending'
    write(log, event('task_complete'), event('task_started'), item('UserMessage', 'b'),
          response('scratch', None), event('turn_aborted'), response('late'),
          event('task_started'), item('UserMessage', 'c'), response('scratch', 'commentary'),
          event('task_complete', last_agent_message='scratch'), event('task_started'),
          item('UserMessage', 'd'), event('task_complete', last_agent_message='d answer'))
    all_turns = turns.listing(SESSION)['turns']
    assert [t['status'] for t in all_turns] == ['answered', 'stopped', 'incomplete', 'answered']
    assert first['id'] == all_turns[0]['id']
    assert first['version'] != all_turns[0]['version']
    assert [turns.detail(SESSION, t['id'])['answer'] for t in all_turns] == ['a answer', '', '', 'd answer']


def test_claude_split_response_wrappers_hooks_and_interrupt(tmp_path, monkeypatch):
    path = tmp_path / 'claude.jsonl'
    running = False

    def transcript(name, **kw):
        assert name == '=claude_alpha:'
        return str(path), running

    monkeypatch.setattr(answer_source, 'claude_transcript', transcript)
    write(path, user('<command-name>/resume</command-name>'), user('hidden', isMeta=True),
          user('hidden', isCompactSummary=True), user('hidden', isSidechain=True),
          user([{'type': 'text', 'text': 'please'}]), user('<task-notification>hidden'),
          assistant('hidden progress', 'tool_use'), user([{'type': 'tool_result', 'content': 'hidden'}]),
          assistant('hidden', isSidechain=True), assistant('one'), assistant('two'),
          user('stop'), user('[Request interrupted by user]'),
          user('try'), assistant('hidden', isApiErrorMessage=True))
    listing = turns.listing('claude_alpha')
    assert 'hidden' not in json.dumps(listing)
    first, interrupted, latest = listing['turns']
    assert [t['status'] for t in (first, interrupted, latest)] == ['answered', 'stopped', 'incomplete']
    assert turns.detail('claude_alpha', first['id'])['answer'] == 'one\n\ntwo'
    running = True
    assert turns.listing('claude_alpha', listing['revision'])['turns'][-1]['status'] == 'pending'


@pytest.fixture
def claude_log(tmp_path, monkeypatch):
    path = tmp_path / "claude.jsonl"
    monkeypatch.setattr(answer_source, "claude_transcript", lambda *a, **kw: (str(path), True))
    return path


def notification():
    return user("<task-notification><result>hidden</result></task-notification>",
                origin={"kind": "task-notification"}, turnOrigin="task_notification")


def queued(text, **fields):
    return {"type": "attachment", "attachment": {
        "type": "queued_command", "commandMode": "prompt", "origin": {"kind": "human"},
        "humanTurn": True, "prompt": text, **fields}}


def test_claude_background_reply_is_a_new_result_without_a_made_up_request(claude_log):
    name = "claude_alpha"
    write(claude_log, user("검토해 줘"), assistant("먼저 확인했습니다.", mid="first"))
    before = turns.listing(name, live=True)
    first, = before["turns"]
    synthetic = assistant("No response requested.", mid="local")
    synthetic["message"]["model"] = "<synthetic>"
    write(claude_log, synthetic, notification(), user("hidden", isCompactSummary=True),
          assistant("hidden", "tool_use", "step"), assistant("hidden", mid="child", isSidechain=True),
          assistant("hidden", mid="error", isApiErrorMessage=True))
    assert turns.listing(name, before["revision"], live=True) == {"unchanged": True}
    write(claude_log, assistant("추가 검토 완료", mid="second"), assistant("보충표", mid="second"))
    changed = turns.listing(name, before["revision"], live=True)
    old, follow = changed["turns"]
    assert old == first and follow["id"] != first["id"] and follow["status"] == "answered"
    assert follow["requests"][0]["kind"] == "followup" and not follow["requests"][0]["text"]
    assert "hidden" not in json.dumps(changed) and "추가 검토" not in str(changed)
    detail = turns.detail(name, follow["id"])
    assert detail["answer"] == "추가 검토 완료\n\n보충표"
    assert not detail["context"]["request"] and "hidden" not in str(detail)
    assert not turns.question_source(name, follow["id"], follow["version"])["request"]
    assert turns.detail(name, first["id"])["answer"] == "먼저 확인했습니다."
    assert turns.selected_answers(name, follow["id"])["answers"][follow["id"]]["answer"] == detail["answer"]
    write(claude_log, notification(), assistant("마지막 결과", mid="third"))
    new = turns.listing(name)
    assert new["turns"][:2] == [first, follow]
    assert turns.detail(name, new["turns"][-1]["id"])["answer"] == "마지막 결과"
    turns._index.cache_clear()
    assert turns.listing(name) == new


def test_claude_queued_human_prompts_reach_their_own_answer(claude_log):
    name = "claude_alpha"
    write(claude_log, user("원래 요청"))
    first, = turns.listing(name)["turns"]
    write(claude_log, queued("추가 지시"), queued("추가 지시"), assistant("처리 완료", mid="one"))
    done, = turns.listing(name)["turns"]
    assert done["id"] == first["id"]
    assert [r["text"] for r in done["requests"]] == ["원래 요청", "추가 지시", "추가 지시"]
    assert len({r["id"] for r in done["requests"]}) == 3
    write(claude_log, notification(), queued("실제 사용자 지시"))
    old, pending = turns.listing(name)["turns"]
    assert old == done and pending["status"] == "pending"
    assert [r["text"] for r in pending["requests"]] == ["실제 사용자 지시"]
    write(claude_log, assistant("후속 지시 처리", mid="two"))
    answer = turns.detail(name, pending["id"])
    assert answer["answer"] == "후속 지시 처리" and answer["context"]["request"] == "실제 사용자 지시"


def test_claude_automatic_messages_are_not_prompts_and_do_not_resurrect_a_stop(claude_log):
    name = "claude_alpha"
    write(claude_log, user("멈출 요청"), user("[Request interrupted by user]"),
          assistant("hidden", mid="late"),
          queued("hidden", origin={"kind": "peer"}), queued("hidden", isMeta=True),
          queued("hidden", commandMode="task-notification"), queued("hidden", humanTurn=False),
          queued("hidden", origin={}), queued("<bash-input>hidden</bash-input>"),
          user("hidden", origin={"kind": "task-notification"}, turnOrigin="task_notification"),
          assistant("백그라운드 결과", mid="task"))
    listing = turns.listing(name)
    stopped, follow = listing["turns"]
    assert stopped["status"] == "stopped" and "hidden" not in str(listing)
    assert follow["requests"][0]["kind"] == "followup"
    assert turns.detail(name, follow["id"])["answer"] == "백그라운드 결과"


def test_claude_repeated_wakeups_do_not_push_human_requests_out_of_history(claude_log, monkeypatch):
    name = "claude_alpha"
    monkeypatch.setattr(turns, "MAX_REQUESTS", 2)
    write(claude_log, user("처음"), assistant("원래 답변", mid="first"))
    for i in range(3):
        write(claude_log, notification(), assistant(f"작업 {i}", mid=f"m{i}"))
    write(claude_log, user("다음"), assistant("다음 답변", mid="next"))
    listing = turns.listing(name)
    assert listing["truncated"]
    first, second, third, last = listing["turns"]
    ids = ",".join(t["id"] for t in (first, second, third, last))
    answers = turns.selected_answers(name, ids)["answers"]
    assert [a["answer"] for a in answers.values()] == ["원래 답변", "작업 1", "작업 2", "다음 답변"]
    sources = question_store._sources(name)
    assert sources[second["id"]] == ("후속 1", "Claude 후속 답변")
    assert sources[last["id"]] == ("#2", "다음")
    write(claude_log, user("마지막"))
    assert [t["id"] for t in turns.listing(name)["turns"][:-1]] == [second["id"], third["id"], last["id"]]


def test_claude_silent_wakeup_does_not_replace_a_real_answer(claude_log):
    name = "claude_alpha"
    write(claude_log, user("첫 요청"), assistant("첫 답변", mid="one"))
    before = turns.listing(name)
    write(claude_log, notification(), assistant("No response requested.", mid="two"))
    assert turns.listing(name, before["revision"]) == {"unchanged": True}
    # A later main-agent answer can also follow a Stop hook without a
    # notification. Its message id distinguishes it from another block.
    write(claude_log, {"type": "system", "subtype": "stop_hook_summary"},
          assistant("후속 답변", mid="three"), assistant("둘째 문단", mid="three"),
          user("이 문구를 그대로 적어 줘."), assistant("No response requested.", mid="four"))
    first, follow, end = turns.listing(name)["turns"]
    assert first == before["turns"][0]
    assert turns.detail(name, follow["id"])["answer"] == "후속 답변\n\n둘째 문단"
    assert turns.detail(name, end["id"])["answer"] == "No response requested."


def test_codex_no_cross_thread_guessing(log, monkeypatch):
    other = log.with_name('other.jsonl')
    write(log, item('UserMessage', 'main'))
    write(other, {'type': 'session_meta', 'payload': {'source': {'subagent': 'agent'}}},
          item('UserMessage', 'hidden'))
    monkeypatch.setenv('CTB_CODEX_HOOK_DIR', str(log.parent))
    monkeypatch.setattr(answer_source, 'owned_codex_rollouts', lambda name: ('%1', 100, [str(log), str(other)]))
    assert turns.listing(SESSION)['turns'][0]['requests'][0]['text'] == 'main'
    write(other, {'type': 'session_meta', 'payload': {'source': 'cli'}}, mode='w')
    with pytest.raises(AnswerError) as err:
        turns.listing(SESSION)
    assert err.value.status == 409
    monkeypatch.setattr(answer_source, 'owned_codex_rollouts', lambda name: ('%1', 100, [str(other)]))
    write(other, {'type': 'session_meta', 'payload': {'source': 'cli', 'parent_thread_id': 'X'}}, mode='w')
    with pytest.raises(AnswerError):
        turns.listing(SESSION)


def test_claude_bash_commands_never_become_requests_or_join_followups(tmp_path, monkeypatch):
    path = tmp_path / "shell.jsonl"
    monkeypatch.setattr(answer_source, "claude_transcript", lambda *args, **kw: (str(path), True))
    name = "claude_alpha"
    command = user("<bash-input>printf example</bash-input>")
    output = user([{"type": "text", "text": "<bash-stdout>example</bash-stdout><bash-stderr></bash-stderr>"}])
    write(path, user("첫 요청"), assistant("첫 답변"), command, output,
          user("<bash-stderr>stderr</bash-stderr>"))
    first, = turns.listing(name)["turns"]
    assert first["status"] == "answered"
    write(path, user("진행 중인 요청"), command, output, user("추가 지시"), assistant("끝", mid="other"))
    old, new = turns.listing(name)["turns"]
    assert old == first and [r["text"] for r in new["requests"]] == ["진행 중인 요청", "추가 지시"]
    assert turns.detail(name, new["id"])["context"]["request"] == "진행 중인 요청\n\n추가 지시"
    assert turns.detail(name, new["id"])["answer"] == "끝"
    write(path, command, output, user("![그림](fig.png) 설명해 줘"), assistant("설명", mid="fig"))
    assert turns.listing(name)["turns"][-1]["requests"][0]["text"].startswith("![그림]")


def test_codex_shell_envelopes_do_not_occupy_result_numbers_or_erase_the_last_answer(log):
    script = "<user_shell_command>\n<command>\npwd\n</command>\n<result>\nexample\n</result>\n</user_shell_command>"
    write(log, event("task_started"), item("UserMessage", "질문"), response("답변"), event("task_complete"))
    before = turns.listing(SESSION)
    write(log, event("task_started"), item("CommandExecution", "pwd"),
          {"type": "response_item", "payload": {"type": "message", "role": "user",
           "content": [{"type": "input_text", "text": script}]}}, event("task_complete"),
          event("user_message", message=script), item("UserMessage", script))
    assert turns.listing(SESSION)["turns"] == before["turns"]
    assert answer_source.codex_answer(log.read_text().splitlines()) == ("답변", False)
    write(log, item("UserMessage", "이 명령을 설명해 줘\n"+script), response("설명"))
    assert len(turns.listing(SESSION)["turns"]) == 2


def test_incremental_only_complete_lines_and_history_bounds(log, monkeypatch):
    monkeypatch.setattr(turns, 'MAX_REQUESTS', 3)
    write(log, item('UserMessage', 'old'), response('old answer'), item('UserMessage', 'new'))
    saved = turns.listing(SESSION)
    uid = saved['turns'][0]['id']
    line = json.dumps(response('new answer')).encode()
    with log.open('ab') as out:
        out.write(line[:40])
    assert turns.listing(SESSION, saved['revision']) == {'unchanged': True}
    with log.open('ab') as out:
        out.write(line[40:] + b'\nBAD\n{}\n{"payload":[]}\n')
    assert turns.listing(SESSION)['turns'][-1]['status'] == 'answered'
    write(log, item('UserMessage', 'more'), item('UserMessage', 'steer'))
    clipped = turns.listing(SESSION)
    assert clipped['truncated'] and clipped['turns'][0]['requests'][0]['text'] == 'new'
    with pytest.raises(AnswerError):
        turns.detail(SESSION, uid)
    other = log.with_name('new.jsonl')
    write(other, {'type': 'session_meta', 'payload': {'source': 'cli'}}, item('UserMessage', 'old'))
    os.replace(other, log)
    refreshed = turns.listing(SESSION)
    assert refreshed['turns'][0]['id'] != uid and not refreshed['truncated']


def test_progress_only_from_recorded_plan(log):
    plan = [{'step': 'check', 'status': 'completed'}, {'step': 'ship', 'status': 'in_progress'}]
    write(log, item('UserMessage', 'a'), response('50/100', 'commentary'),
          {'type': 'response_item', 'payload': {'type': 'function_call', 'name': 'update_plan',
                                                'arguments': json.dumps({'plan': plan})}})
    assert turns.listing(SESSION)['turns'][0]['plan'] == {'done': 1, 'total': 2}


def test_selected_answers_in_one_private_read(log, monkeypatch):
    monkeypatch.setattr(server, '_CONTROL_SECRET', 'test')
    client = TestClient(server.app)
    long_answer = '**내용**\n' + '원문' * 10000
    write(log, item('UserMessage', '첫 요청'), response(long_answer), event('task_complete'),
          event('task_started'), item('UserMessage', '제외'), response('다른 답변'), event('task_complete'),
          event('task_started'), item('UserMessage', '대기'), response('진행 설명', 'commentary'))
    first, _, last = turns.listing(SESSION)['turns']
    query = {'copy': last['id'] + ',' + first['id']}
    assert client.get(BASE, params=query).status_code == 403
    client.headers.update({'X-CTB-Secret': 'test'})
    result = client.get(BASE, params=query)
    assert result.status_code == 200 and 'no-store' in result.headers['cache-control']
    assert result.json() == {'answers': {
        first['id']: {'answer': long_answer, 'version': first['version']},
        last['id']: {'answer': '', 'version': last['version']},
    }}
    assert client.get(BASE, params={'copy': first['id'] + ',' + '0' * 24}).status_code == 409
    for invalid in ['', 'bad', first['id'] + ',' + first['id'], ','.join([first['id']] * 121)]:
        assert client.get(BASE, params={'copy': invalid}).status_code == 422
    monkeypatch.setattr(server._private_read_limiter, 'allow', lambda: False)
    assert client.get(BASE, params=query).status_code == 429


def test_private_read_routes(log, monkeypatch):
    monkeypatch.setattr(server, '_CONTROL_SECRET', 'test')
    client = TestClient(server.app)
    write(log, item('UserMessage', 'hello'), response('ok'))
    assert client.get(BASE).status_code == 403
    assert client.get(BASE + '/first').status_code == 403
    client.headers.update({'X-CTB-Secret': 'test'})
    assert client.get('/api/sessions/codex_alpha:2/turns').status_code == 422
    listing = client.get(BASE)
    assert listing.status_code == 200
    assert 'no-store' in listing.headers['cache-control']
    uid = listing.json()['turns'][0]['id']
    assert client.get(BASE + '/' + uid).json()['answer'] == 'ok'
    assert client.get(BASE + '/missing').status_code == 404
    assert client.get(BASE, params={'since': listing.json()['revision']}).json() == {'unchanged': True}
    monkeypatch.setattr(server._private_read_limiter, 'allow', lambda: False)
    assert client.get(BASE).status_code == 429


def test_model_preference_scope_follows_the_transcript_and_not_just_the_session_name(log):
    write(log, item("UserMessage", "one"), response("answer"))
    initial = turns.listing(SESSION, live=True)
    scope = initial["question_session"]
    assert len(scope) == 24 and int(scope, 16) > 0 and str(log) not in str(initial)
    write(log, item("UserMessage", "two"), response("answer"))
    turns._index.cache_clear()
    assert turns.listing(SESSION, live=True)["question_session"] == scope
    log.rename(log.with_suffix(".old"))
    write(log, {"type":"session_meta", "payload":{"source":"cli"}}, item("UserMessage","one"))
    assert turns.listing(SESSION, live=True)["question_session"] != scope


def test_use_live_claude_registration_with_pane_and_process_checks(tmp_path, monkeypatch):
    from test_answer_source import _fake_proc, _tmux_for

    proc = tmp_path / 'proc'
    _fake_proc(proc, {100: ('bash', 1, 1), 101: ('claude', 100, 5)})
    config = tmp_path / 'claude'
    (config / 'sessions').mkdir(parents=True)
    project = config / 'projects' / 'same-project'
    project.mkdir(parents=True)
    write(project / 'active.jsonl', user('active'))
    write(project / 'newer.jsonl', user('hidden'))
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(config))
    monkeypatch.setenv('CTB_CLAUDE_HOOK_DIR', str(tmp_path / 'no-hooks'))
    original = answer_source.claude_transcript
    monkeypatch.setattr(answer_source, 'claude_transcript', lambda name, **kw: original(
        name, tmux=_tmux_for(), proc_root=str(proc), **kw))
    reg = config / 'sessions' / '101.json'
    data = {'sessionId': 'active', 'tmux': 'claude_alpha:@5.%7', 'pid': 101, 'procStart': '5',
            'status': 'running'}
    reg.write_text(json.dumps(data))
    current, = turns.listing('claude_alpha')['turns']
    assert current['requests'][0]['text'] == 'active' and current['status'] == 'pending'
    for mismatch in ({'pid': 201}, {'procStart': 3}, {'tmux': 'claude_alpha:@5.%8'},
                     {'tmux': 'claude_other:@5.%7'}, {'sessionId': '../active'}):
        reg.write_text(json.dumps({**data, **mismatch}))
        with pytest.raises(AnswerError):
            turns.listing('claude_alpha')
    reg.write_text(json.dumps(data))
    ambiguous = project.parent / 'different-project'
    ambiguous.mkdir()
    write(ambiguous / 'active.jsonl', user('wrong project'))
    with pytest.raises(AnswerError) as error:
        turns.listing('claude_alpha')
    assert error.value.status == 409


def test_multiple_primary_rollouts_require_live_pane_hook(tmp_path, monkeypatch):
    from test_answer_source import _fake_proc, _tmux_for, _hook

    proc = tmp_path / 'proc'
    _fake_proc(proc, {100: ('bash', 1, 1), 101: ('codex', 100, 5)})
    day = tmp_path / 'sessions' / '2026' / '12' / '14'
    day.mkdir(parents=True)
    for fd, sid in enumerate(['active', 'other', 'child'], 4):
        path = day / ('rollout-' + sid + '.jsonl')
        write(path, {'type': 'session_meta', 'payload': {'source': 'cli', 'id': sid,
                                                        'parent_thread_id': 'active' if sid == 'child' else None}},
              item('UserMessage', sid))
        os.symlink(path, proc / '101' / 'fd' / str(fd))
    monkeypatch.setenv('CTB_CODEX_HOOK_DIR', str(tmp_path / 'hooks'))
    original = answer_source.owned_codex_rollouts
    monkeypatch.setattr(answer_source, 'owned_codex_rollouts', lambda name: original(
        name, tmux=_tmux_for(), proc_root=str(proc)))
    _hook(tmp_path / 'hooks', '%7', 101, 'active')
    entry, = turns.listing(SESSION)['turns']
    assert entry['requests'][0]['text'] == 'active'
    for bad_sid in ('child', 'not-open'):
        _hook(tmp_path / 'hooks', '%7', 101, bad_sid)
        with pytest.raises(AnswerError):
            turns.listing(SESSION)


def test_live_summary_changes_without_retargeting_conversation_or_leaking_tools(log, monkeypatch):
    monkeypatch.setattr(server, '_CONTROL_SECRET', 'test')
    client = TestClient(server.app, headers={'X-CTB-Secret': 'test'})
    write(log, event("task_started", turn_id="t"), item('UserMessage', '표 정리'))
    before = client.get(BASE).json()
    row = before["turns"][0]
    write(log, item("Reasoning", "hidden"), response("hidden", "analysis"),
          response("hidden", "commentary", "developer"),
          dict(type="response_item", payload=dict(type="function_call", name="exec", arguments="hidden")),
          dict(type="response_item", payload=dict(type="function_call_output", output="hidden")),
          response("표를 읽고 있습니다.", "commentary"),
          response("두 표를 대조하고 있습니다.", "commentary"),
          dict(type="response_item", payload=dict(type="function_call", name="update_plan",
               arguments=json.dumps(dict(plan=[dict(step="준비", status="completed"),
                                        dict(step="셀 비교", status="in_progress")])))))
    r = client.get(BASE, params={'since': before["revision"]})
    assert "no-store" in r.headers["cache-control"]
    active = r.json()["turns"][0]
    assert active["version"] == row["version"]
    assert active["progress"] == dict(text="두 표를 대조하고 있습니다.", time=STAMP, step="셀 비교")
    assert active["plan"] == dict(done=1, total=2)
    assert "hidden" not in str(active)
    assert "progress" not in turns.detail(SESSION, row["id"])
    assert turns.context(SESSION, row["id"], row["version"])["answer"] == ""
    write(log, event("user_message", message="추가 요청"))
    assert "progress" not in client.get(BASE).json()["turns"][0]
    write(log, response("문장 " * 400, "commentary"))
    assert len(client.get(BASE).json()["turns"][0]["progress"]["text"]) <= 360
    write(log, response("최종", "final_answer"))
    finished = client.get(BASE).json()["turns"][0]
    assert finished["status"] == "answered" and "progress" not in finished


@pytest.mark.parametrize('end,status', [('turn_aborted', 'stopped'), ('task_complete', 'incomplete')])
def test_last_progress_only_in_selected_unfinished_detail(log, monkeypatch, end, status):
    monkeypatch.setattr(server, '_CONTROL_SECRET', 'test')
    client = TestClient(server.app, headers={'X-CTB-Secret': 'test'})
    write(log, item('UserMessage', '표 대조'), response('첫 표 확인', 'commentary'),
          item('Reasoning', 'hidden'), response('hidden', 'analysis'),
          response('두 번째 표 확인', 'commentary'),
          {'type': 'response_item', 'payload': {'type': 'function_call_output', 'output': 'hidden'}},
          event(end), event('task_started'), item('UserMessage', '다음 요청'), response('다음 답변'))
    listing = client.get(BASE).json()
    row, other = listing['turns']
    uid = row['id']
    assert row['status'] == status and '표 확인' not in str(listing)
    detail = client.get(BASE + '/' + uid).json()
    assert detail['last_progress'] == {'text': '두 번째 표 확인', 'time': STAMP}
    assert 'hidden' not in str(detail) and '첫 표 확인' not in str(detail)
    assert detail['answer'] == detail['html'] == detail['context']['answer'] == ''
    assert 'last_progress' not in turns.detail(SESSION, other['id'])
    assert '표 확인' not in str(turns.question_source(SESSION, uid, row['version']))
    assert '표 확인' not in str(turns.selected_answers(SESSION, uid))


def test_claude_progress_exposes_only_public_text_and_active_todo(tmp_path, monkeypatch):
    path = tmp_path / "claude.jsonl"
    monkeypatch.setattr(turns, "_source", lambda name: (str(path), True))
    interim = assistant("먼저 표를 확인합니다.", stop="tool_use")
    interim["message"]["content"].extend([
        dict(type="tool_use", name="Bash", input=dict(command="hidden")),
        dict(type="tool_use", name="TodoWrite", input=dict(todos=[
             dict(content="다음 순서", status="pending"),
             dict(content="표 점검", activeForm="표 점검 중", status="in_progress")]))])
    write(path, user("표 정리"), interim, assistant("hidden", stop=None, isSidechain=True))
    live = turns.listing("claude_alpha", live=True)["turns"][0]
    assert live["plan"] == dict(done=0, total=2)
    assert live["progress"] == dict(text="먼저 표를 확인합니다.", time=STAMP, step="표 점검 중")
    assert "hidden" not in str(live)
    write(path, user("[Request interrupted by user]"))
    ended = turns.listing("claude_alpha", live=True)["turns"][0]
    assert "progress" not in ended and ended["status"] == "stopped"
    detail = turns.detail("claude_alpha", ended["id"])
    assert detail["last_progress"] == live["progress"] and "hidden" not in str(detail)
    assert detail["answer"] == "" and not detail["context"]["answer"]


def test_latest_answer_arrives_with_the_list_and_matches_its_own_read(log, monkeypatch):
    monkeypatch.setattr(server, '_CONTROL_SECRET', 'test')
    client = TestClient(server.app, headers={'X-CTB-Secret': 'test'})
    assert 'latest' not in client.get(BASE, params={'latest': 1}).json()
    write(log, item('UserMessage', 'a'), response('**첫 답변**'), event('task_complete'),
          event('task_started'), item('UserMessage', 'b'), response('진행', 'commentary'))
    plain = client.get(BASE).json()
    data = client.get(BASE, params={'latest': 1}).json()
    first = data['turns'][0]
    # A running request does not displace the last finished answer.
    assert data['latest'] == client.get(BASE + '/' + first['id']).json()
    assert '<strong>첫 답변</strong>' in data['latest']['html']
    # Asking for it does not change what counts as a changed list.
    assert 'latest' not in plain and data['revision'] == plain['revision']
    again = client.get(BASE, params={'latest': 1, 'since': data['revision']}).json()
    assert again == {'unchanged': True, 'latest': data['latest']}


def test_console_reads_do_not_spend_the_unauthenticated_project_budget(log, monkeypatch):
    monkeypatch.setattr(server, '_CONTROL_SECRET', 'test')
    client = TestClient(server.app, headers={'X-CTB-Secret': 'test'})
    monkeypatch.setattr(server._project_read_limiter, 'allow', lambda: False)
    # Two tabs, thirty switches a minute, five reads each.
    assert {client.get(BASE).status_code for _ in range(300)} == {200}
