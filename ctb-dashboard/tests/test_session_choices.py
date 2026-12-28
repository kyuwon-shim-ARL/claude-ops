"""Only unresolved questions addressed to the user can drive terminal input."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ctb_dashboard import server, turns
from ctb_dashboard.turns import snapshot as read_snapshot
from test_turns import event, item, write, user
from test_session_models import API, A, C, EMPTY, control  # noqa: F401

TITLE = "보고서의 길이는?"
OPTIONS = ["한 페이지", "두 페이지"]
PAIR = [dict(title=TITLE, options=OPTIONS, hidden="private"), dict(title="표 형식은?", options=["CSV", "Excel"])]


def call(questions=PAIR, name="request_user_input_async"):
    return {"type": "response_item", "payload": {"type": "function_call", "call_id": "c1",
            "name": name, "arguments": json.dumps({"questions": questions})}}


def ack(ok=True):
    return {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1",
            "output": json.dumps({"accepted": ok, "hidden": "private"})}}


@pytest.fixture()
def log(tmp_path, monkeypatch):
    path = tmp_path / "test.jsonl"
    monkeypatch.setattr(turns, "_source", lambda name: (str(path), True))
    write(path, event("task_started"), item("UserMessage", "create"))
    return path


def test_only_acknowledged_current_questions_without_tool_fields(log):
    write(log, call(name="exec"), ack(), call(), ack(False), call([{"title": "bad", "options": "abc"}]), ack(),
          call([dict(title="bad", options=["\x1b[31m", "plain"])]), ack(), call())
    assert not turns.snapshot(C)["choices"]
    write(log, ack(), item("UserMessage", "추가 지시"))
    first, second = turns.snapshot(C)["choices"]
    assert first["title"] == TITLE and first["options"] == OPTIONS
    assert "private" not in str(turns.snapshot(C))
    write(log, call(PAIR[:1]), ack())
    changed = turns.snapshot(C)["choices"][-1]
    assert first["id"] != changed["id"] and changed["title"] == TITLE
    write(log, event("task_complete", last_agent_message="ready"))
    assert len(turns.snapshot(C)["choices"]) == 2
    write(log, event("task_started"), item("UserMessage", "CSV"))
    assert turns.snapshot(C)["choices"] == [changed]
    write(log, event("turn_aborted"))
    assert not turns.snapshot(C)["choices"]


def test_new_topic_hides_stale_and_synthetic_text_never_becomes_a_choice(log):
    write(log, item("UserMessage", json.dumps(call())))
    assert not turns.snapshot(C)["choices"]
    write(log, call(), ack(), event("task_complete"), event("task_started"), item("UserMessage", "unrelated"))
    assert not turns.snapshot(C)["choices"]


def post(fake, name, **data):
    return fake.client.post(API + name + "/answer-choice", json=data)


@pytest.fixture()
def choices(control, monkeypatch):  # noqa: F811
    from ctb_dashboard import cli_controls as cli, session_choices
    monkeypatch.setattr(session_choices, "_recent", {})
    control.state = server.SessionState.WORKING
    control.info["choices"] = [dict(q, id=str(i+2)*24) for i, q in enumerate(PAIR)]
    control.packet = dict(target=control.get()["target"],
                          answers=[dict(id=q["id"], options=[1]) for q in control.info["choices"]])

    def press(pane, key):
        assert pane == "%7"
        control.log.append(key)
        control.screen = EMPTY

    monkeypatch.setattr(cli, "press", press)
    return control


def test_codex_selective_and_batch_reply_revalidated_once(choices):
    d = choices.packet
    assert TestClient(server.app).post(API+C+"/answer-choice", json=d).status_code == 403
    assert post(choices, C, **dict(d, text="arbitrary")).status_code == 422
    for selected in ([d["answers"][0]]*2, [dict(id="1"*24, options=[0])],
                     [dict(d["answers"][0], options=[2])], [dict(d["answers"][1], options=[1, 0])]):
        assert post(choices, C, **dict(d, answers=selected)).status_code in (409, 422)
    choices.screen = EMPTY.replace("› ", "› unfinished ")
    assert post(choices, C, **d).status_code == 409
    assert not choices.log
    choices.screen = EMPTY
    assert post(choices, C, **d).json()["status"] == "sent"
    text, enter = choices.log
    assert TITLE in text and OPTIONS[1] in text and "Excel" in text and enter == "Enter"
    assert "private" not in text and text not in str(choices.audit)
    assert post(choices, C, **d).status_code == 409
    assert len(choices.log) == 2


def test_typed_batch_acknowledges_only_the_sent_questions(log):
    from ctb_dashboard.choice_queue import reply
    write(log, call(), ack())
    q, other = turns.snapshot(C)["choices"]
    write(log, event("user_message", message=reply(q, 0)))
    assert turns.snapshot(C)["choices"] == [other]


@pytest.mark.parametrize("native", [True, False])
def test_choice_preserves_code_for_display_and_still_acknowledges_one_answer(log, native):
    from ctb_dashboard.choice_queue import reply

    prompt = "세 줄을 확인하세요.\n\n```\n첫 줄\n  둘  째\n\t셋째\n```"
    write(log, call([dict(title=prompt.replace("\n", "\r\n")), PAIR[1]]), ack())
    q, other = turns.snapshot(C)["choices"]
    assert q["title_parts"] == [{"text": "세 줄을 확인하세요."}, {"text": "첫 줄\n  둘  째\n\t셋째", "code": True}]
    assert q["title"] == " ".join(prompt.split())
    text = reply(q, text="확인했습니다")
    assert len(text.splitlines()) == 1
    if native:
        entry = dict(questionItemId=["request_user_input_async", "c1", 0], question=prompt, answer="확인했습니다")
        text = "<send_user_message_question_reply>" + json.dumps([entry]) + "</send_user_message_question_reply>"
    write(log, event("user_message", message=text))
    assert turns.snapshot(C)["choices"] == [other]


def test_choice_formats_only_validated_fields_without_changing_option_keys():
    from ctb_dashboard.choice_queue import question

    q = question("k", "A\nB", ["a\nb", "c"], "", descriptions=["first\r\n  next", "bad\x1b"])
    plain = question("k", "A B", ["a b", "c"], "")
    assert q["id"] == plain["id"] and q["options"] == plain["options"]
    assert q["display_options"] == ["a\nb", "c"] and q["descriptions"] == ["first\n  next", ""]
    assert question("k", "A\x1b\nB", [], "") is None
    assert question("k", "OK", ["a\nb", "a b"], "") is None


def fixture(name):
    return (Path(__file__).parent / "fixtures" / ("askq_" + name + ".txt")).read_text()


def test_claude_single_picker_and_permission_prompt_are_different(choices):
    choices.state = server.SessionState.WAITING_INPUT
    choices.info["choices"] = []
    for invalid in ("Enter to confirm\n  1. Yes\n  2. No", fixture("single_focused_text"),
                    fixture("single_unfocused")+"\n$ unrelated", fixture("multiselect")):
        choices.screen = invalid
        assert choices.get(A)["choices"] == []
    choices.screen = fixture("single_unfocused")
    data = choices.get(A)
    q, = data["choices"]
    assert q["options"] == ["Small", "Large"]
    packet = dict(target=data["target"], answers=[dict(id=q["id"], options=[1])])
    choices.screen = choices.screen.replace("Large", "Other")
    assert post(choices, A, **packet).status_code == 409 and not choices.log
    choices.screen = fixture("single_unfocused")
    assert post(choices, A, **packet).json()["status"] == "sent"
    assert choices.log == ["2"]


@pytest.mark.parametrize("display", ["│ 보고서의 길이는?", "│ 보고서의\n│ 길이는?"])
def test_claude_question_gutter_matches_the_recorded_prompt_before_and_during_send(choices, display):
    choices.state = server.SessionState.WAITING_INPUT
    choices.info["choices"] = [dict(id="3"*24, title=TITLE, options=["Small", "Large"], multi=False)]
    choices.screen = fixture("single_unfocused").replace("Pick a size?", display)
    data = choices.get(A)
    assert data["choices"] == choices.info["choices"] and not choices.log
    packet = dict(target=data["target"], answers=[dict(id="3"*24, options=[0])])
    screen = choices.screen
    for changed in (screen.replace("길이는?", "종류는?"), screen.replace("Large", "Medium")):
        choices.screen = changed
        assert post(choices, A, **packet).status_code == 409 and not choices.log
    choices.screen = screen
    assert post(choices, A, **packet).json()["status"] == "sent"
    assert choices.log == ["1"]


def claude_call():
    questions = [dict(header=h, question=q, multiSelect=i == 1, options=[dict(label=v, description="desc")
                 for v in ops]) for i, (h, q, ops) in enumerate((("색", "색상?", ["파랑", "빨강"]),
                 ("크기", "크기는?", ["대", "소"])))]
    return dict(type="assistant", message={"content": [dict(type="tool_use", id="qid", name="AskUserQuestion",
                                                             input=dict(questions=questions))]})


def picker(idx=0, checked=()):
    head = ("☒" if idx else "☐") + " 색  " + ("☒" if checked else "☐") + " 크기"
    options = ["대", "소"] if idx else ["파랑", "빨강"]
    prompt = "크기는?" if idx else "색상?"
    lines = ["─────────────", "←  " + head + "  ✔ Submit  →", prompt]
    for i, label in enumerate(options):
        mark = ("[✔] " if i in checked else "[ ] ") if idx else ""
        lines.append(("❯ " if not i else "  ") + str(i+1) + ". " + mark + label)
    lines += ["  3. [ ] Type something", "     Submit"] if idx else ["  3. Type something."]
    return "\n".join([*lines, "─────────────", "  4. Chat about this",
                      "Enter to select · Tab/Arrow keys to navigate · Esc to cancel"])


REVIEW = """─────────────
←  ☒ 색  ☒ 크기  ✔ Submit  →
Review your answers
 ● 색상?
   → 빨강
 ● 크기는?
   → 대, 소
Ready to submit your answers?
❯ 1. Submit answers
  2. Cancel
"""


@pytest.mark.parametrize("mismatch", [True, False])
def test_claude_batch_verifies_each_tab_and_review(choices, tmp_path, monkeypatch, mismatch):
    from ctb_dashboard import cli_controls as cli
    path = tmp_path / "main.jsonl"
    monkeypatch.setattr(turns, "_source", lambda name: (str(path), True))
    monkeypatch.setattr(turns, "snapshot", read_snapshot)
    write(path, user("test"), claude_call())
    choices.state = server.SessionState.WAITING_INPUT
    choices.screen = picker()
    data = choices.get(A)
    first, second = data["choices"]
    assert second["multi"] and not first["multi"]
    packet = dict(target=data["target"],
                  answers=[dict(id=first["id"], options=[1]), dict(id=second["id"], options=[0, 1])])
    review = REVIEW.replace("빨강", "파랑") if mismatch else REVIEW
    screens = iter([picker(1), picker(1, [0]), picker(1, [0, 1]), review, "done"])

    def step(pane, key):
        assert pane == "%7"
        choices.log.append(key)
        choices.screen = next(screens)
    monkeypatch.setattr(cli, "press", step)
    result = post(choices, A, **packet)
    assert result.status_code == (409 if mismatch else 200)
    assert choices.log == ["2", "1", "2", "Right"] + ([] if mismatch else ["Enter"])


def native_reply(*answers):
    entries = [{"questionItemId": json.dumps(["request_user_input_async", cid, i]), "question":title, "answer":value}
               for cid, i, title, value in answers]
    return '<send_user_message_question_reply>\n' + json.dumps(entries) + '\n</send_user_message_question_reply>'


def input_message(text, role='user'):
    return {'type':'response_item', 'payload':{'type':'message', 'role':role,
            'content':[{'type':'input_text', 'text':text}]}}


@pytest.mark.parametrize("prefix", ["가"*170, "a"+"가"*170, "b"*512, "가"*169+"🙂",
                                    " " + "x  y\n"*102, "a"*510+"  "],
                         ids=["510", "511", "512", "emoji", "multiline", "spaces"])
def test_codex_clipped_title_retires_only_the_exact_receipt_after_reindex(log, prefix):
    # Codex caps the echoed question at a complete UTF-8 character within
    # 512 bytes, before whitespace normalization. Two prompts can share it.
    assert len(prefix.encode()) in (510, 511, 512)
    title = prefix + "끝 문장"
    write(log, call([dict(title=title), dict(title=prefix+"새 질문")]), ack())
    first, second = turns.snapshot(C)["choices"]
    write(log, input_message(native_reply(("earlier", 0, prefix, "답"))),
          input_message(native_reply(("c1", 0, prefix[:-1], "답"))),
          input_message(native_reply(("c1", 0, "z"+prefix[1:], "답"))),
          input_message(native_reply(("c1", 0, prefix, "답")), role="assistant"))
    assert turns.snapshot(C)["choices"] == [first, second]
    write(log, input_message(native_reply(("c1", 0, prefix.replace("\n", " "), "답"))))
    assert turns.snapshot(C)["choices"] == [second]
    turns._index.cache_clear()
    assert turns.snapshot(C)["choices"] == [second]
    write(log, input_message(native_reply(("c1", 1, prefix+"새 질문", "다른 답"))))
    assert turns.snapshot(C)["choices"] == []


def test_no_approximate_match_for_a_nearly_full_question(log):
    prefix = "x"*510
    write(log, call([dict(title=prefix+"ab"), dict(title=prefix+"abc")]), ack())
    before = turns.snapshot(C)["choices"]
    write(log, input_message(native_reply(("c1", 0, prefix, "답"), ("c1", 1, prefix, "답"))))
    assert len(before) == 2 and turns.snapshot(C)["choices"] == before


@pytest.mark.parametrize('kind', ['input_text','user_message','item_completed'])
def test_main_native_reply_removes_only_the_question_with_matching_tool_call_and_index(log, kind):
    write(log, call(), ack())
    first, second = turns.snapshot(C)['choices']
    # A quoted example or a late answer for another request must not retire either one.
    text = native_reply(('c1',0,TITLE,'주관식입니다.'))
    write(log, input_message(text, 'assistant'), input_message('quoted ' + text),
          input_message(native_reply(('prior',0,TITLE,'한 페이지'))),
          input_message(native_reply(('c1',1,TITLE,'한 페이지'))))
    assert turns.snapshot(C)['choices'] == [first, second]
    write(log, {'input_text':input_message(text), 'user_message':event('user_message', message=text),
                'item_completed':item('UserMessage',text)}[kind])
    assert turns.snapshot(C)['choices'] == [second]
    assert 'questionItemId' not in str(turns.listing(C)) and '주관식' not in str(turns.snapshot(C))
    write(log, input_message(text))
    assert turns.snapshot(C)['choices'] == [second]


def test_completed_turn_and_late_native_batch_works_on_reindex(log):
    write(log, call(), ack(), event('task_complete'), input_message(native_reply(
        ('c1',0,TITLE,'보기와 다른 답'),('c1',1,'표 형식은?','Excel'))))
    assert not turns.snapshot(C)['choices']
    turns._index.cache_clear()
    assert not turns.snapshot(C)['choices']


def test_a_side_reply_in_input_text_only_is_reconciled_with_the_same_question(log):
    write(log, call(), ack())
    first, second = turns.snapshot(C)['choices']
    write(log, input_message('「' + TITLE + '」에 대한 답변은 “다른 방법을 추천합니다.”입니다.'))
    assert turns.snapshot(C)['choices'] == [second]


@pytest.mark.parametrize("title,echo", [(TITLE, TITLE), ("가"*170+"나머지", "가"*170)],
                         ids=["short", "clipped"])
def test_native_reply_blocks_a_stale_side_post_before_it_reaches_the_terminal(choices, tmp_path, monkeypatch, title, echo):
    path = tmp_path / "codex.jsonl"
    monkeypatch.setattr(turns, "_source", lambda name: (str(path), True))
    monkeypatch.setattr(turns, "snapshot", read_snapshot)
    write(path, event('task_started'),item('UserMessage','test'),call([dict(PAIR[0], title=title), PAIR[1]]),ack())
    before = choices.get(C)
    q, other = before['choices']
    write(path, input_message(native_reply(('c1',0,echo,'한 페이지'))))
    reply = post(choices, C, target=before['target'], answers=[dict(id=q['id'], options=[1])])
    assert reply.status_code == 409 and not choices.log
    assert choices.get(C)['choices'] == [other]


def test_other_and_normal_codex_answers_are_one_checked_message(choices):
    data = choices.packet
    first, second = data['answers']
    for invalid in (dict(text=' '), dict(text='a\x1b[200~'), dict(text='a' * 3001),
                    dict(text='abc',options=[1]), dict(options=[])):
        assert post(choices, C, target=data['target'], answers=[dict(id=first['id'], **invalid)]).status_code == 422
    assert not choices.log
    body = [dict(id=first['id'], text='  한 페이지 요약 후\n부록은 별도로  '), second]
    assert post(choices,C,target=data['target'],answers=body).json()['status'] == 'sent'
    text, enter = choices.log
    assert enter == 'Enter'
    assert text.splitlines() == ['「보고서의 길이는?」에 대한 답변은 “한 페이지 요약 후 부록은 별도로”입니다.',
                                 '「표 형식은?」에 대한 답변은 “Excel”입니다.']
    assert '부록은' not in str(choices.audit)
    assert post(choices,C,target=data['target'],answers=body).status_code == 409


@pytest.mark.parametrize('wrong', [True, False])
def test_claude_single_other_verifies_text_in_its_own_field_before_enter(choices, monkeypatch, wrong):
    from ctb_dashboard import cli_controls as cli
    choices.state = server.SessionState.WAITING_INPUT
    choices.info["choices"] = []
    choices.screen = fixture("single_unfocused")
    before = choices.get(A)
    q, = before['choices']

    def key(pane, k):
        choices.log.append(k)
        choices.screen = fixture('single_focused_empty') if k == '3' else 'answered'

    def paste(pane, text):
        choices.log.append(text)
        choices.screen = fixture('single_focused_text')
        if wrong:
            choices.screen = choices.screen.replace('중간 크기','잘못 입력')

    monkeypatch.setattr(cli,'press',key)
    monkeypatch.setattr(cli,'paste',paste)
    r = post(choices,A,target=before['target'], answers=[dict(id=q['id'],text='중간 크기')])
    assert r.status_code == (409 if wrong else 200)
    assert choices.log == ['3','중간 크기'] + ([] if wrong else ['Enter'])


@pytest.mark.parametrize("failure", ["", "unchecked", "review"])
def test_claude_other_and_checkbox_require_matching_text_checkmark_and_review(choices, monkeypatch, failure):
    from ctb_dashboard import cli_controls as cli
    choices.state = server.SessionState.WAITING_INPUT
    choices.info["choices"] = [
        dict(id="3"*24, title="색상?", options=["파랑", "빨강"], multi=False),
        dict(id="4"*24, title="크기는?", options=["대", "소"], multi=True)]
    choices.screen = picker()
    data = choices.get(A)
    first, second = data["choices"]
    checked = picker(1, [0]).replace("❯ 1.", "  1.")
    focused = checked.replace("  3.", "❯ 3.")
    filled = focused.replace("[ ] Type something", "[✔] 직접 선택")
    review = REVIEW.replace("대, 소", "대, " + ("다른 내용" if failure == "review" else "직접 선택"))
    screens = iter([picker(1), picker(1, [0]), checked.replace("  2.", "❯ 2."), focused,
                    filled.replace("[✔] 직접", "[ ] 직접") if failure == "unchecked" else filled,
                    filled.replace("❯ 3.", "  3.").replace("     Submit", "❯    Submit"),
                    review, "done"])

    def step(pane, value):
        choices.log.append(value)
        choices.screen = next(screens)
    monkeypatch.setattr(cli, "press", step)
    monkeypatch.setattr(cli, "paste", step)
    packet = dict(target=data["target"], answers=[dict(id=first["id"], options=[1]),
                  dict(id=second["id"], options=[0], text="직접 선택")])
    r = post(choices, A, **packet)
    assert r.status_code == (409 if failure else 200)
    expected = ["2", "1", "Down", "Down", "직접 선택"]
    if failure != "unchecked":
        expected += ["Down", "Enter"]
    assert choices.log == expected + ([] if failure else ["Enter"])


def codex_question(batch, index, focus=0, text=""):
    rows = ["• Queued follow-up inputs", ""]
    question = batch[index]
    count = len(batch)
    if count > 1:
        rows.append(f"  {index+1} of {count}")
    rows.extend(("  "+question["title"], ""))
    if question["options"]:
        for i, option in enumerate(question["options"]+[text or "Other"]):
            rows.append(("  › " if i==focus else "    ") + f"{i+1}. {option}")
    else:
        rows.append("  " + (text or "Type your answer"))
    back = "prev question" if index else "main prompt"
    more = "   shift+← next question" if index+1<count else ""
    return "\n".join([*rows, "", "  enter submit   ^] skip   shift+→ "+back+more])


def codex_notice(count):
    return "• Queued follow-up inputs\n  ? "+str(count)+" questions\n    shift+← to answer\n" + EMPTY


@pytest.mark.parametrize("opened", [False, True])
@pytest.mark.parametrize("changed", ["", "title", "option", "other"])
def test_native_inline_code_matches_the_displayed_question_and_every_option(choices, monkeypatch, opened, changed):
    from ctb_dashboard import cli_controls as cli
    from ctb_dashboard.choice_queue import question

    q = question("k", "상태를 `cat ~/job-a/status`로 확인한 뒤 `node_1`에서 진행할까요?",
                 ["`node_1` 사용 (권장)", "**나중에** 실행"], "")
    choices.info["choices"] = [q]
    displayed = dict(q, title="상태를 cat ~/job-a/status로 확인한 뒤\n  node_1에서 진행할까요?",
                     options=["node_1 사용 (권장)", "나중에 실행"])

    def screen(cursor=0):
        raw = codex_question([displayed], 0, focus=cursor)
        if changed == "title":
            return raw.replace("job-a", "job-b")
        if changed == "option":
            return raw.replace("node_1 사용", "node_2 사용")
        if changed == "other":
            return raw.replace("Other", "기존 입력")
        return raw

    choices.screen = screen() if opened else codex_notice(1)
    if opened:
        choices.state = server.SessionState.WAITING_INPUT

    def step(pane, key):
        choices.log.append(key)
        if key == "Enter":
            choices.info["choices"], choices.screen = [], EMPTY
        else:
            choices.screen = {"S-Left": screen(), "Down": screen(1)}[key]

    monkeypatch.setattr(cli, "press", step)
    response = post(choices, C, target=choices.get(C)["target"], answers=[dict(id=q["id"], options=[1])])
    assert response.status_code == (409 if changed else 200)
    assert choices.log == ([] if opened else ["S-Left"]) + ([] if changed else ["Down", "Enter"])
    if changed:
        assert "확인하지 못해" in response.json()["detail"]
    else:
        assert response.json()["status"] == "sent"


def test_native_markdown_preserves_literal_code_and_typed_answer():
    from ctb_dashboard.choice_queue import question
    from ctb_dashboard.codex_picker import _cursor

    prompt = "확인 ``a`b`` 및 **경로**\n\n```sh\nprintf `word`\n```\n`끝` 질문?"
    q = question("k", prompt, ["`x_y_z`", "닫기"], "")
    answer = "`내 답` **그대로**"
    rendered = dict(q, title="확인 a`b 및 경로\n  printf `word`\n  끝 질문?", options=["x_y_z", "닫기"])
    screen = codex_question([rendered], 0, 2, answer)
    assert _cursor(screen, [q], 0, answer) == 2
    for token, altered in [("a`b", "ab"), ("`word`", "word"), ("x_y_z", "xyz"), (answer, "내 답 그대로")]:
        assert _cursor(screen.replace(token, altered), [q], 0, answer) is None


def test_native_inline_styles_preserve_every_command_and_link_target():
    from ctb_dashboard.choice_queue import question
    from ctb_dashboard.codex_picker import _cursor

    url = "https://example.com/report?a=1&b=2"
    q = question("k", f"**`a ** b`** 또는 [결과]({url}) 확인?",
                 ["_새 작업_ 또는 __상태__", "~~제외~~", r"\`보존\`"], "")
    displayed = dict(q, title=f"a ** b 또는 결과 ({url}) 확인?", options=["새 작업 또는 상태", "제외", "`보존`"])
    screen = codex_question([displayed], 0)
    assert _cursor(screen, [q], 0) == 0
    for token, altered in [("**", ""), ("b=2", "b=3"), (url, ""), ("제외", ""), ("`보존`", "보존")]:
        assert _cursor(screen.replace(token, altered), [q], 0) is None


@pytest.mark.parametrize("title", ["문자 `단독", "a_b_c", "2 * 3 * 4", "문자 ``A`"])
def test_native_unpaired_marks_and_operators_are_not_discarded(title):
    from ctb_dashboard.choice_queue import question
    from ctb_dashboard.codex_picker import _cursor

    q = question("k", title, [], "")
    screen = codex_question([q], 0)
    assert _cursor(screen, [q], 0) == 0
    assert _cursor(screen.replace("`", "").replace("_", "").replace("*", ""), [q], 0) is None


@pytest.mark.parametrize("options", [[], OPTIONS])
def test_native_picker_renders_fences_but_requires_the_entire_code_and_question(options):
    from ctb_dashboard.choice_queue import question
    from ctb_dashboard.codex_picker import _cursor

    code = "first\n  second 'x=y'\nthird"
    prompt = "세 줄입니다.\n\n```sh\n" + code + "\n```\n결과를 보내주세요."
    q = question("k", prompt, options, "")
    raw = codex_question([q], 0)
    screen = raw.replace(q["title"], "세 줄입니다.\n\n" + code + "\n결과를 보내주세요.")
    assert _cursor(raw, [q], 0) == _cursor(screen, [q], 0) == 0
    for value in ("세 줄입니다.", "second 'x=y'", "결과를 보내주세요.", options[-1] if options else "Type your answer"):
        assert _cursor(screen.replace(value, "바뀜"), [q], 0) is None


@pytest.mark.parametrize("rendering", ["link", "bel", "changed", "incomplete", "collapsed", "wrong_count", "short",
                                      "multiline"])
def test_other_submits_only_our_paste_in_the_verified_codex_field(choices, monkeypatch, rendering):
    """tmux -e includes invisible OSC 8 targets. Codex folds pastes over 1,000 characters."""
    from ctb_dashboard import cli_controls as cli

    url = "https://example.test:8420/items/a?x=y#notes"
    text = url + " 이 위치가 맞나요?"
    terminator = "\x07" if rendering == "bel" else "\x1b\\"
    visible = url + "/changed" if rendering == "changed" else url
    end = "" if rendering == "incomplete" else terminator
    field = f"\x1b]8;id=12;{url}{terminator}\x1b[4m{visible}\x1b[0m\x1b]8;;{end} 이 위치가 맞나요?"
    if rendering == "multiline":
        text = field = "첫 문장입니다.\n둘째 문장은 줄을 나눠 주세요."
    if rendering in ("collapsed", "wrong_count", "short"):
        text = "한" * (1000 if rendering == "short" else 1001)
        field = f"[Pasted Content {len(text) + int(rendering == 'wrong_count')} chars]"
    batch = choices.info["choices"] = choices.info["choices"][:1]
    choices.screen = codex_notice(1)
    request = dict(target=choices.get(C)["target"], answers=[dict(id=batch[0]["id"], text=text)])
    states = iter([codex_question(batch, 0, i) for i in range(3)] + [codex_question(batch, 0, 2, field)])

    def step(pane, key):
        choices.log.append(key)
        if key == "Enter":
            choices.screen = EMPTY
            choices.info["choices"] = []
        else:
            choices.screen = next(states)

    monkeypatch.setattr(cli, "press", step)
    monkeypatch.setattr(cli, "paste", step)
    response = post(choices, C, **request)
    assert choices.log[:4] == ["S-Left", "Down", "Down", text]
    if rendering in ("link", "bel", "collapsed", "multiline"):
        assert response.status_code == 200 and response.json()["status"] == "sent"
        assert choices.log[4:] == ["Enter"]
        assert choices.get(C)["choices"] == []
    else:
        assert response.status_code == 409
        assert "Enter" not in choices.log
    assert url not in str(choices.audit)


@pytest.mark.parametrize("changed", ["", "start", "middle", "end", "question", "replaced"])
@pytest.mark.parametrize("separator", ["", "\n"])
def test_scrolled_other_checks_the_whole_paste_before_submitting(choices, monkeypatch, changed, separator):
    from ctb_dashboard import cli_controls as cli

    batch = choices.info["choices"] = choices.info["choices"][:1]
    choices.screen = codex_question(batch, 0)
    choices.state = server.SessionState.WAITING_INPUT
    lines = [f"line{i:02d}" + "가"*20 for i in range(20)]
    text = separator.join(lines)
    packet = dict(target=choices.get(C)["target"], answers=[dict(id=batch[0]["id"], text=text)])
    if changed in ("start", "middle", "end"):
        lines[{"start": 0, "middle": 10, "end": -1}[changed]] += "추가"

    def window(first):
        return codex_question(batch, 0, 2, "\n       ".join(lines[first:first+8]))

    def step(pane, key):
        choices.log.append(key)
        if key == "Down":
            choices.screen = codex_question(batch, 0, choices.log.count("Down"))
        elif key in (text, "End"):
            choices.screen = window(12)
            if key == "End" and changed == "replaced":
                choices.info["choices"] = [dict(batch[0], id="d"*24)]
        elif key == "Home":
            choices.screen = window(0)
            if changed == "question":
                choices.screen = choices.screen.replace(TITLE, "다른 질문")
        elif key == "Enter":
            choices.screen = EMPTY
            choices.info["choices"] = []
        else:
            raise AssertionError(key)

    def move(pane, count):
        if separator and count < 0:
            assert count == -len(text)
            return step(pane, "Home")
        if separator and "Right" in choices.log:
            return step(pane, "End")
        choices.log.append("Right")
        assert 0 < count <= len(text)
        choices.screen = window(5)

    monkeypatch.setattr(cli, "press", step)
    monkeypatch.setattr(cli, "paste", step)
    monkeypatch.setattr(cli, "move_cursor", move)
    response = post(choices, C, **packet)
    assert choices.log[:3] == ["Down", "Down", text]
    assert choices.log.count(text) == 1
    if changed:
        assert response.status_code == 409 and "Enter" not in choices.log
    else:
        assert response.json()["status"] == "sent"
        assert choices.log[3:] == ["Home", "Right", "End", "Enter"]


def test_codex_questions_without_predefined_choices_require_explicit_text(log):
    write(log, call([dict(title="의견이 있나요?"), PAIR[0]]), ack())
    first, second = turns.snapshot(C)["choices"]
    assert first["options"] == [] and second["options"] == OPTIONS
    write(log, input_message(native_reply(('c1',0,first['title'],'제 의견입니다.'))))
    assert turns.snapshot(C)["choices"] == [second]


@pytest.mark.parametrize("change", ["", "title", "wrong_text", "prefilled", "stale"])
def test_live_codex_picker_other_checks_the_exact_question_and_retains_next(choices, monkeypatch, change):
    from ctb_dashboard import cli_controls as cli
    batch = choices.info['choices']
    first, second = batch
    choices.screen = codex_notice(2)
    before = choices.get(C)
    response = "제가 쓰는 브라우저는 Aside입니다."
    position = 0

    def step(pane, value):
        nonlocal position
        choices.log.append(value)
        if value == "S-Left":
            choices.screen = codex_question(batch, 0, text="쓰던 답" if change == "prefilled" else "")
            if change == "title":
                choices.screen = choices.screen.replace(TITLE,"바뀐 질문")
        elif value=="Down":
            position+=1
            choices.screen = codex_question(batch, 0, position)
        elif value==response:
            choices.screen = codex_question(batch, 0, position, "다른 글" if change=="wrong_text" else response)
            if change=="stale":
                choices.info["choices"] = [dict(first,id="7"*24), second]
        elif value=="Enter":
            choices.info["choices"] = [second]
            choices.screen = codex_question([second],0)
        elif value=="S-Right":
            choices.screen = codex_notice(1)
        else:
            raise AssertionError(value)

    monkeypatch.setattr(cli,"press",step)
    monkeypatch.setattr(cli,"paste",step)
    result = post(choices,C,target=before["target"],answers=[dict(id=first["id"],text=response)])
    if change:
        assert result.status_code == 409
        assert "Enter" not in choices.log
        if change in ("prefilled", "title"):
            assert response not in choices.log
    else:
        assert result.json()["status"] == "sent"
        assert choices.log == ["S-Left","Down","Down",response,"Enter","S-Right"]
        assert choices.get(C)["choices"] == [second]


def test_open_native_picker_allows_bulk_sidebar_submission_and_revalidates_the_last_question(choices,monkeypatch):
    from ctb_dashboard import cli_controls as cli
    batch=choices.info['choices']
    first,second=batch
    choices.screen=codex_question(batch, 1)
    choices.state=server.SessionState.WAITING_INPUT
    before=choices.get(C)
    # Submit the first, then match the sole remaining screen without '1 of 1'.
    states=iter([(batch,codex_question(batch,0)), (batch,codex_question(batch,0,1)),
                 ([second],codex_question([second],0)), ([second],codex_question([second],0,1)), ([],EMPTY)])
    def step(pane,key):
        choices.log.append(key)
        choices.info["choices"],choices.screen=next(states)
    monkeypatch.setattr(cli,"press",step)
    packet=dict(target=before["target"],answers=[dict(id=q["id"],options=[1]) for q in batch])
    result=post(choices,C,**packet)
    assert result.json()["status"]=="sent"
    assert choices.log==["S-Right","Down","Enter","Down","Enter"]
    assert choices.get(C)["choices"]==[]


def test_main_picker_retains_historical_request_numbers_and_fingerprint_without_raw_envelope(log):
    before = turns.listing(C)["turns"][0]
    text = native_reply(("c1",0,TITLE,"한 페이지"))
    write(log, call(), ack(), event("user_message",message=text), input_message(text))
    entry = turns.listing(C)["turns"][0]
    assert len(entry["requests"])==2 and entry["id"]==before["id"]
    original, answer = entry["requests"]
    assert TITLE in answer["text"] and "한 페이지" in answer["text"]
    assert "questionItemId" not in str(entry)
    assert entry["version"] == turns._hash([original,dict(answer,text=text)],"","pending")
    assert "questionItemId" not in str(turns.detail(C,entry["id"]))
