"""Claude Code 2.1.354 AskUserQuestion panels, captured with local test data."""

import pytest

from ctb_dashboard import cli_controls as cli, server, session_choices, session_input, turns
from ctb_dashboard.session_readiness import classify_readiness, free_text_row
from test_session_choices import post, read_snapshot
from test_session_models import A, EMPTY, control  # noqa: F401
from test_turns import user, write

TABS = "  Ask  개통 범위   서비스 계정   Submit"
SECOND = "  Ask  개통 범위 ✔   서비스 계정   Submit"
CHECKED = "  Ask  개통 범위 ✔   서비스 계정 ✔   Submit"
SINGLE = "  Ask · 서비스 계정"
NAV = "  ↑/↓ to navigate · "
SWITCH = "←/→ to switch · "
SELECT = "enter to select · esc to cancel"
TOGGLE = "space to toggle · esc to cancel"
CONFIRM = "enter to confirm · esc to cancel"
EDIT = "enter to submit · ctrl+g to edit in Vim · esc to cancel"


def panel(tabs, body, footer):
    return "───────────────\n" + tabs + "\n\n" + body + "\n\n" + footer + "\n\n"


FIRST = panel(TABS, """  │ 한 대만 먼저 랩 구성원에게 직접 제출 방식으로 열까요?
  │ 메일 알림은 나중으로 미룹니다.
  ❯ 1. 인턴부터 열기 (Recommended)
       한 명씩 추가합니다.
    2. 처음부터 여러 명
       희망자를 한꺼번에 등록합니다.
    3. 기존 계획 유지
       검증 뒤에 엽니다.
    4. Type something else""", NAV + SWITCH + SELECT)
ACCOUNT = """  어떤 계정을 사용할까요?
  ❯ 1. 개인 계정
       기존 계정
    2. 별도 계정
       새 계정
    3. Type something else"""
NEXT = panel(SECOND, ACCOUNT, NAV + SWITCH + SELECT)
ONE = panel(SINGLE, ACCOUNT, NAV + SELECT)
FOCUSED = panel(SINGLE, ACCOUNT.replace("❯ 1.", "  1.").replace("    3.", "  ❯ 3."), NAV + EDIT)
TYPED = FOCUSED.replace("Type something else", "다른 계정")
BOXES = """  어떤 계정을 사용할까요?
  ❯ 1. [ ] 개인 계정
           기존 계정
    2. [ ] 별도 계정
           새 계정
    3. [ ] Type something else
       Submit"""
MULTI = panel(SINGLE, BOXES, NAV + TOGGLE)
MARKED = BOXES.replace("[ ] 별도", "[✔] 별도")
SUBMIT = MARKED.replace("❯ 1.", "  1.").replace("       Submit", "  ❯    Submit")
REVIEW = panel(CHECKED, """  개통 범위:    처음부터 여러 명
  서비스 계정:  개인 계정

  ❯ 1. Submit answers
    2. Cancel""", NAV + SWITCH + SELECT)


@pytest.fixture
def choices(control, monkeypatch):  # noqa: F811
    monkeypatch.setattr(session_choices, "_recent", {})
    control.state = server.SessionState.WAITING_INPUT
    return control


def recorded(choices, tmp_path, monkeypatch, *, single=False, multi=False):
    questions = [
        dict(header="개통 범위", question="한 대만 먼저 랩 구성원에게 직접 제출 방식으로 열까요? 메일 알림은 나중으로 미룹니다.",
             multiSelect=False, options=[
                 dict(label="인턴부터 열기 (Recommended)", description="한 명씩 추가합니다."),
                 dict(label="처음부터 여러 명", description="희망자를 한꺼번에 등록합니다."),
                 dict(label="기존 계획 유지", description="검증 뒤에 엽니다.")]),
        dict(header="서비스 계정", question="어떤 계정을 사용할까요?", multiSelect=multi, options=[
            dict(label="개인 계정", description="기존 계정"), dict(label="별도 계정", description="새 계정")])]
    block = dict(type="tool_use", id="ask", name="AskUserQuestion",
                 input=dict(questions=questions[1:] if single else questions))
    path = tmp_path / "main.jsonl"
    monkeypatch.setattr(turns, "_source", lambda name: (str(path), True))
    monkeypatch.setattr(turns, "snapshot", read_snapshot)
    write(path, user("test"), dict(type="assistant", message={"content": [block]}))
    choices.screen = MULTI if multi and single else ONE if single else FIRST
    return choices.get(A)


def steps(choices, monkeypatch, *screens):
    remaining = iter(screens)

    def step(pane, key):
        assert pane == "%7"
        choices.log.append(key)
        choices.screen = next(remaining)

    monkeypatch.setattr(cli, "press", step)
    monkeypatch.setattr(cli, "paste", step)


@pytest.mark.parametrize("change", ["", "next", "review", "cursor", "tabs"])
def test_two_tabs_from_transcript_verify_each_page_and_review(choices, tmp_path, monkeypatch, change):
    data = recorded(choices, tmp_path, monkeypatch)
    first, second = data["choices"]
    assert first["header"] == "개통 범위" and second["header"] == "서비스 계정"
    assert data["terminal_questions"] == 2
    assert first["descriptions"][1] == "희망자를 한꺼번에 등록합니다."
    assert not data["empty"] and not data.get("choice_notice") and not choices.log
    nxt = NEXT.replace("개인 계정", "공용 계정") if change == "next" else NEXT
    review = {"review": REVIEW.replace("개인 계정", "별도 계정"),
              "cursor": REVIEW.replace("❯ 1.", "  1.").replace("  2.", "❯ 2."),
              "tabs": REVIEW.replace("계정 ✔", "계정")}.get(change, REVIEW)
    steps(choices, monkeypatch, nxt, review, EMPTY)
    result = post(choices, A, target=data["target"], answers=[
        dict(id=first["id"], options=[1]), dict(id=second["id"], options=[0])])
    assert result.status_code == (409 if change else 200)
    assert choices.log == ["2"] + ([] if change == "next" else ["1"]) + ([] if change else ["Enter"])


def test_wrapping_and_live_footer_beat_an_earlier_composer(choices, tmp_path, monkeypatch):
    data = recorded(choices, tmp_path, monkeypatch)
    assert len(data["choices"]) == 2
    choices.screen = (EMPTY + "\nesc to interrupt\n" + FIRST.replace("   서비스", "\n   서비스")
                      .replace("열기 (Recommended)", "열기\n       (Recommended)").replace(NAV + SWITCH, ""))
    assert choices.get(A)["choices"] == data["choices"]
    assert server._state_analyzer._detect_input_waiting(choices.screen)
    assert not cli.empty("claude", choices.screen, allow_work=True)
    can, reason, _ = classify_readiness(server.SessionState.IDLE, choices.screen, "claude")
    assert not can and reason == "awaiting_choice"


def test_error_words_in_a_real_ask_are_part_of_the_question(monkeypatch):
    screen = ONE.replace("기존 계정", "Permission denied").replace("새 계정", "Error: context window exceeded")
    analyzer = server.SessionStateAnalyzer()
    monkeypatch.setattr(analyzer, "get_screen_content", lambda *args, **kwargs: screen)
    assert analyzer.get_state(A, None, False) == server.SessionState.WAITING_INPUT


@pytest.mark.parametrize("clipped", [
    FIRST.split("    2.")[0] + "  +3 more options\n" + NAV + SWITCH + SELECT,
    "  │ 메일 알림은 나중으로 미룹니다.\n  ❯ 1. 인턴부터 열기 (Recommended)\n"
    " ↑ 5 more lines · +3 more options\n" + SWITCH + SELECT,
])
def test_clipped_question_explains_hidden_options_and_recovers(choices, tmp_path, monkeypatch, clipped):
    data = recorded(choices, tmp_path, monkeypatch)
    choices.screen = clipped
    result = choices.get(A)
    assert not result["choices"] and "크기" in result.get("choice_notice", "")
    assert free_text_row(clipped) is None
    assert post(choices, A, target=data["target"], answers=[
        dict(id=q["id"], options=[0]) for q in data["choices"]]).status_code == 409
    assert not choices.log
    choices.screen = FIRST
    assert choices.get(A)["choices"] == data["choices"]


def test_hidden_rule_only_still_has_the_entire_verified_question(choices, tmp_path, monkeypatch):
    data = recorded(choices, tmp_path, monkeypatch)
    choices.screen = FIRST.split("\n", 1)[1].replace(NAV + SWITCH, " ↑ 1 more line\n  " + SWITCH)
    assert choices.get(A)["choices"] == data["choices"]


def test_only_a_recorded_description_newline_can_render_as_a_replacement_character(choices):
    choices.info["choices"] = [dict(id="4"*24, header="서비스 계정", title="어떤 계정을 사용할까요?",
                                    options=["개인 계정", "별도 계정"], multi=False,
                                    descriptions=["기존 계정\n1. 새로 만들기", "새 계정"])]
    choices.screen = ONE.replace("기존 계정", "기존 계정\ufffd1. 새로 만들기")
    assert choices.get(A)["choices"] == choices.info["choices"]
    choices.screen = choices.screen.replace("새 계정", "새\ufffd계정")
    assert not choices.get(A)["choices"]


def test_unknown_ask_controls_surface_a_notice_but_never_accept_keys(choices, tmp_path, monkeypatch):
    before = recorded(choices, tmp_path, monkeypatch)
    choices.screen = FIRST.replace("enter to select", "enter to open")
    current = choices.get(A)
    assert not current["choices"] and current.get("choice_notice")
    assert free_text_row(choices.screen) is None
    assert post(choices, A, target=before["target"], answers=[
        dict(id=q["id"], options=[0]) for q in before["choices"]]).status_code == 409
    assert not choices.log


@pytest.mark.parametrize("screen", [
    FIRST.replace("기존 계획 유지", "다른 선택"), FIRST.replace("개통 범위", "운영 정책"),
    FIRST.replace("처음부터 여러 명", "처음부터 여러 명\n       제외"),
    FIRST.replace("    3.", "    5."), NEXT, REVIEW, FOCUSED, TYPED,
])
def test_mismatch_or_in_progress_is_visible_without_sending_keys(choices, tmp_path, monkeypatch, screen):
    before = recorded(choices, tmp_path, monkeypatch)
    choices.screen = screen
    current = choices.get(A)
    assert current["choices"] == [] and current.get("choice_notice")
    result = post(choices, A, target=before["target"],
                  answers=[dict(id=q["id"], options=[0]) for q in before["choices"]])
    assert result.status_code == 409 and not choices.log


def test_no_transcript_allows_only_one_complete_single_choice(choices):
    choices.info["choices"] = []
    choices.screen = FIRST
    data = choices.get(A)
    assert not data["choices"] and data.get("choice_notice")
    choices.screen = ONE
    data = choices.get(A)
    q, = data["choices"]
    assert q["title"] == "어떤 계정을 사용할까요?" and q["options"] == ["개인 계정", "별도 계정"]
    choices.screen = ONE + EMPTY
    stale = choices.get(A)
    assert not stale["choices"] and not stale.get("choice_notice") and free_text_row(choices.screen) is None
    assert post(choices, A, target=data["target"], answers=[dict(id=q["id"], options=[0])]).status_code == 409
    assert not choices.log


@pytest.mark.parametrize("wrap", [False, True])
def test_new_other_field_is_checked_before_enter(choices, tmp_path, monkeypatch, wrap):
    data = recorded(choices, tmp_path, monkeypatch, single=True)
    q, = data["choices"]
    assert free_text_row(ONE) == (3, False)
    assert free_text_row(FOCUSED) == free_text_row(TYPED) == (3, True)
    assert free_text_row(MULTI) is None and free_text_row(REVIEW) is None
    assert classify_readiness(choices.state, ONE, "claude")[:2] == (True, "free_text")
    focused = FOCUSED.replace("to cancel", "to\n  cancel") if wrap else FOCUSED
    typed = TYPED.replace("ctrl+g to", "ctrl+g\n  to") if wrap else TYPED
    steps(choices, monkeypatch, focused, typed, EMPTY)
    result = post(choices, A, target=data["target"], answers=[dict(id=q["id"], text="다른 계정")])
    assert result.json()["status"] == "sent" and choices.log == ["3", "다른 계정", "Enter"]


def test_prompt_never_confirms_its_text_in_history_or_another_picker_row(monkeypatch):
    from test_free_text_answer import _Pane
    monkeypatch.setattr(session_input, "_FIELD_TIMEOUT", .03)
    pane = _Pane(monkeypatch, [FOCUSED, "다른 계정\n" + FOCUSED, NEXT.replace("기존 계정", "다른 계정")])
    assert not session_input.send_free_text(A, "다른 계정", 3, False)
    assert pane.sent == [("key", "3"), ("paste", "다른 계정")]


def test_ask_opened_during_a_normal_paste_does_not_receive_a_blind_enter(monkeypatch):
    from test_free_text_answer import _Pane
    pane = _Pane(monkeypatch, [FIRST])
    monkeypatch.setattr(session_input, "_LAND_TIMEOUT", 0)
    assert not session_input._submit_when_landed(A, "이전 입력")
    assert not pane.sent


@pytest.mark.parametrize("lost", [False, True])
def test_single_multi_submit_requires_focus_and_unchanged_checkmarks(choices, tmp_path, monkeypatch, lost):
    data = recorded(choices, tmp_path, monkeypatch, single=True, multi=True)
    q, = data["choices"]
    dest = SUBMIT.replace("[✔]", "[ ]") if lost else SUBMIT
    steps(choices, monkeypatch, panel(SINGLE, MARKED, NAV + TOGGLE), panel(SINGLE, dest, NAV + CONFIRM), EMPTY)
    result = post(choices, A, target=data["target"], answers=[dict(id=q["id"], options=[1])])
    assert result.status_code == (409 if lost else 200)
    assert choices.log == ["2", "Right"] + ([] if lost else ["Enter"])


def test_tabbed_checkboxes_and_text_use_next_even_on_last_question(choices, tmp_path, monkeypatch):
    data = recorded(choices, tmp_path, monkeypatch, multi=True)
    first, second = data["choices"]
    box = BOXES.replace("Submit", "Next")
    marked = box.replace("[ ] 별도", "[✔] 별도")
    moved = marked.replace("❯ 1.", "  1.")
    focus = moved.replace("  3.", "❯ 3.")
    filled = focus.replace("[ ] Type something else", "[✔] 직접 선택")
    dest = filled.replace("❯ 3.", "  3.").replace("       Next", "  ❯    Next")
    edit = NAV + EDIT.replace("submit", "confirm")
    steps(choices, monkeypatch, panel(SECOND, box, NAV + SWITCH + TOGGLE),
          panel(CHECKED, marked, NAV + SWITCH + TOGGLE),
          panel(CHECKED, moved.replace("  2.", "❯ 2."), NAV + SWITCH + TOGGLE),
          panel(CHECKED, focus, edit), panel(CHECKED, filled, edit), panel(CHECKED, dest, NAV + CONFIRM),
          REVIEW.replace("개인 계정", "별도 계정, 직접 선택"), EMPTY)
    result = post(choices, A, target=data["target"], answers=[
        dict(id=first["id"], options=[1]), dict(id=second["id"], options=[1], text="직접 선택")])
    assert result.json()["status"] == "sent"
    assert choices.log == ["2", "2", "Down", "Down", "직접 선택", "Down", "Enter", "Enter"]
