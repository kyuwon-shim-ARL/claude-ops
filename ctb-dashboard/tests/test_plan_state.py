"""A session's plan: being written, waiting for the go-ahead, or neither."""

import json
import os
import time
from datetime import datetime, timezone

import pytest

from ctb_dashboard import brief, plan_state as plans, server, turns
from ctb_dashboard.plan_state import PLANNING, READY

PLAN = "기획서 뽑아줘. 검증기준 완료기준 보이도록"
LONG = "# 기획서\n" + "단계별 작업과 완료 기준. " * 60


@pytest.mark.parametrize("text", [
    PLAN, "개선안 기획해줘", "제안대로 기획안 가져와줘", "전체 기획을 업데이트해보자", "/plan 로그인"])
def test_a_request_for_a_plan(text):
    assert plans.wants_plan(text) and not plans.orders_work(text)


@pytest.mark.parametrize("text", [
    "기획대로 모두 진행.", "응 진행해줘", "모두 수행해줘", "10건씩 나눠서 백필 시작해줘", "기획대로 해줘. 버튼도 붙여줘"])
def test_an_order_to_carry_it_out(text):
    assert plans.orders_work(text) and not plans.wants_plan(text)


@pytest.mark.parametrize("text", [
    "이 기획대로 진행할 경우 내 개입이 언제 필요할까?", "검증 기준이 이걸로 충분해?", "기획이 뭐가 달라졌어?"])
def test_a_question_about_the_plan_is_neither(text):
    assert not plans.orders_work(text) and not plans.wants_plan(text)


def model(monkeypatch, *verdicts):
    """Answers in turn; an exception instance is raised instead."""
    asked = []

    def ask(system, text):
        asked.append((system, text))
        verdict = verdicts[min(len(asked), len(verdicts)) - 1]
        if isinstance(verdict, Exception):
            raise verdict
        return verdict

    monkeypatch.setattr(brief, "ask", ask)
    return asked


def test_the_model_decides_whether_the_answer_is_the_plan(monkeypatch):
    model(monkeypatch, "기획서를 완성했다.\nYES")
    assert plans.after(PLAN, LONG, None) == READY
    model(monkeypatch, "아직 조사 중이다.\nNO")
    assert plans.after(PLAN, LONG, None) == PLANNING


def test_without_the_model_the_rules_decide(monkeypatch):
    model(monkeypatch, brief.BriefError("down"))
    assert plans.after(PLAN, LONG, None) == READY
    assert plans.after(PLAN, "조사부터 하겠습니다.", None) == PLANNING
    assert plans.after("그건 왜 그래?", "이유는 이렇습니다.", READY) == READY


def test_a_plan_still_under_review_does_not_wait_for_the_user(monkeypatch):
    asked = model(monkeypatch, "YES")
    for end in ("비평 셋이 돌아오면 수렴시켜 가져오겠습니다. 검증 결과가 오면 고칩니다.",
                "architect의 재검토는 아직 진행 중입니다."):
        assert plans.after(PLAN, LONG + end, None) == PLANNING
    assert not asked


def test_a_go_ahead_needs_no_model(monkeypatch):
    asked = model(monkeypatch, "NO")
    assert plans.after("기획대로 모두 진행.", "완료했습니다.", READY) is None
    assert plans.after("버튼 색 바꿔줘", "바꿨습니다.", None) is None
    assert not asked


# --- the watcher, on real transcript files ---------------------------------

NAME = "claude_alpha"


def stamp(ago=0.0):
    return datetime.fromtimestamp(time.time() - ago, timezone.utc).isoformat().replace("+00:00", "Z")


class Session:
    def __init__(self, tmp_path, monkeypatch, name=NAME):
        self.path, self.name = str(tmp_path / (name + ".jsonl")), name
        self.saved = str(tmp_path / "plans.json")
        self.watcher = plans.Watcher(self.saved)
        monkeypatch.setattr(turns, "_source", lambda n: (self.path, True))
        self.n = 0

    def add(self, *rows):
        with open(self.path, "a") as fh:
            fh.writelines(json.dumps(r) + "\n" for r in rows)

    def ask(self, text, ago=0.0):
        if self.name.startswith("codex_"):
            self.n += 1
            self.add({"timestamp": stamp(ago), "type": "event_msg", "payload": {"type": "task_started", "turn_id": str(self.n)}},
                     {"timestamp": stamp(ago), "type": "event_msg", "payload": {"type": "user_message", "message": text}})
        else:
            self.add({"timestamp": stamp(ago), "type": "user", "message": {"content": text}})

    def answer(self, text, ago=0.0):
        self.n += 1
        if self.name.startswith("codex_"):
            self.add({"timestamp": stamp(ago), "type": "event_msg",
                      "payload": {"type": "task_complete", "turn_id": str(self.n - 1), "last_agent_message": text}})
        else:
            self.add({"timestamp": stamp(ago), "type": "assistant", "message": {
                "id": f"m{self.n}", "stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}})

    def look(self):
        entry = {"name": self.name, "state": "idle"}
        self.watcher.tick([entry])
        for _ in range(200):
            if not self.watcher.busy:
                break
            time.sleep(0.01)
        self.watcher.tick([entry])
        view = self.watcher.view(self.name)
        return view and view["state"]


@pytest.fixture(params=[NAME, "codex_alpha"])
def session(request, tmp_path, monkeypatch):
    return Session(tmp_path, monkeypatch, request.param)


def test_request_plan_question_and_go(session, monkeypatch):
    model(monkeypatch, "YES")
    session.ask(PLAN)
    assert session.look() == PLANNING
    session.answer(LONG)
    assert session.look() == READY
    since = session.watcher.view(session.name)["since"]
    model(monkeypatch, "NO")
    session.ask("완료 기준이 왜 95%야?")
    assert session.look() is None   # the answer is being written: nobody waits for the person
    session.answer("그 이유는 이렇습니다.")
    assert session.look() == READY
    assert session.watcher.view(session.name)["since"] == since  # still the same wait
    session.ask("기획서에 비용도 추가해줘")
    assert session.look() == PLANNING
    model(monkeypatch, "YES")
    session.answer(LONG + "비용")
    assert session.look() == READY
    session.ask("좋아 진행해줘")
    assert session.look() is None
    session.answer("모두 끝냈습니다.")
    assert session.look() is None


def test_a_working_session_is_never_shown_as_waiting(tmp_path, monkeypatch):
    # Also without a new request, when a background job woke it up.
    s = Session(tmp_path, monkeypatch)
    model(monkeypatch, "YES")
    s.ask(PLAN)
    assert s.look() == PLANNING and s.watcher.view(NAME, "working")["state"] == PLANNING
    s.answer(LONG)
    assert s.look() == READY
    assert s.watcher.view(NAME, "working") is None and s.watcher.view(NAME, "idle")["state"] == READY


def test_the_tag_holds_until_the_verdict_is_in(tmp_path, monkeypatch):
    s = Session(tmp_path, monkeypatch)
    s.ask(PLAN)
    assert s.look() == PLANNING
    gate = __import__("threading").Event()
    monkeypatch.setattr(brief, "ask", lambda *_: (gate.wait(5), "YES")[1])
    s.answer(LONG)
    s.watcher.tick([{"name": NAME, "state": "idle"}])
    assert s.watcher.view(NAME)["state"] == PLANNING
    gate.set()
    assert s.look() == READY


def test_old_turns_do_not_hold_up_a_new_answer(tmp_path, monkeypatch):
    import threading
    gate = threading.Event()
    monkeypatch.setattr(brief, "ask", lambda system, text: ("옛" in text and gate.wait(5), "YES")[1])
    names = [f"claude_old{i}" for i in range(4)] + [NAME]
    sessions = {n: Session(tmp_path, monkeypatch, n) for n in names}
    monkeypatch.setattr(turns, "_source", lambda n: (sessions[n].path, True))
    for name, s in sessions.items():
        ago = 0 if name == NAME else 9000
        s.ask(PLAN if name == NAME else "옛 " + PLAN, ago)
        s.answer(LONG, ago)
    watcher, entries = sessions[NAME].watcher, [{"name": n, "state": "idle"} for n in names]
    try:
        watcher.tick(entries)
        for _ in range(200):
            if NAME not in watcher.busy:
                break
            time.sleep(0.01)
        watcher.tick(entries)
        assert watcher.view(NAME)["state"] == READY and len(watcher.busy) == 4
    finally:
        gate.set()


def test_a_plan_approved_inside_its_own_turn_may_be_at_work(tmp_path, monkeypatch):
    s = Session(tmp_path, monkeypatch)
    s.ask(PLAN)
    s.add({"timestamp": stamp(), "type": "assistant", "message": {"id": "q", "stop_reason": "tool_use", "content": [
        {"type": "tool_use", "id": "t1", "name": "ExitPlanMode", "input": {}}]}})
    assert s.look() == PLANNING
    s.add({"timestamp": stamp(), "type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": "approved"}]}})
    assert s.look() is None


def test_a_plan_approved_and_carried_out_in_one_turn_leaves_no_tag(tmp_path, monkeypatch):
    s = Session(tmp_path, monkeypatch)
    s.ask(PLAN)
    s.add({"timestamp": stamp(), "type": "assistant", "message": {"id": "q", "stop_reason": "tool_use", "content": [
              {"type": "tool_use", "id": "t1", "name": "AskUserQuestion", "input": {}}]}},
          {"timestamp": stamp(), "type": "user", "message": {"content": [
              {"type": "tool_result", "tool_use_id": "t1", "content": "A와 B 모두 진행"}]}})
    model(monkeypatch, "NO")
    s.answer("모두 만들어 반영했습니다. " * 30)
    assert s.look() is None
    s.ask("방금 답변은 왜 결과 보기에 안 나와?")
    assert s.look() is None


def test_a_question_settled_while_the_plan_is_under_review_keeps_the_tag(monkeypatch):
    model(monkeypatch, "NO")
    assert plans.after(PLAN, "범위를 정했습니다. 검토 결과가 오면 가져오겠습니다.", None, decided=True) == PLANNING
    model(monkeypatch, "YES")
    assert plans.after(PLAN, LONG, None, decided=True) == READY


def test_a_restart_neither_judges_nor_reminds_again(tmp_path, monkeypatch):
    asked = model(monkeypatch, "YES")
    s = Session(tmp_path, monkeypatch)
    s.ask(PLAN, ago=1300)
    s.answer(LONG, ago=1200)
    assert s.look() == READY and len(asked) == 1
    assert s.watcher.due(NAME, time.time())
    assert not s.watcher.due(NAME, time.time())
    s.watcher = plans.Watcher(s.saved)
    assert s.look() == READY and len(asked) == 1
    assert not s.watcher.due(NAME, time.time())
    assert "완료 기준" not in open(s.saved).read()


def test_no_reminder_before_fifteen_minutes_or_after_an_hour(tmp_path, monkeypatch):
    model(monkeypatch, "YES")
    s = Session(tmp_path, monkeypatch)
    s.ask(PLAN, ago=100)
    s.answer(LONG, ago=60)
    assert s.look() == READY
    now = time.time()
    assert not s.watcher.due(NAME, now)
    assert not s.watcher.due(NAME, now + 3600)
    assert s.watcher.due(NAME, now + 900)


def test_a_working_session_is_looked_up_again_soon(tmp_path, monkeypatch):
    s = Session(tmp_path, monkeypatch)
    clock, looked = [1000.0], []
    monkeypatch.setattr(plans.time, "time", lambda: clock[0])
    monkeypatch.setattr(turns, "_source", lambda n: looked.append(n) or (s.path, True))
    for state, later, calls in (("working", 0, 1), ("working", 5, 1), ("working", 11, 2), ("idle", 0, 3), ("idle", 30, 3)):
        clock[0] += later
        s.watcher._source(NAME, state)
        assert len(looked) == calls


def test_a_failed_listing_forgets_nothing_and_an_ended_session_is_dropped(tmp_path, monkeypatch):
    model(monkeypatch, "YES")
    s = Session(tmp_path, monkeypatch)
    s.ask(PLAN)
    s.answer(LONG)
    assert s.look() == READY
    s.watcher.tick([])
    assert s.watcher.view(NAME)
    s.watcher.tick([{"name": "claude_other", "state": "idle", "shell": True}])
    assert s.watcher.view(NAME) is None and json.load(open(s.saved)) == {}


def test_an_unreadable_record_starts_over(tmp_path, monkeypatch):
    s = Session(tmp_path, monkeypatch)
    with open(s.saved, "w") as fh:
        fh.write('{"claude_alpha": {"unit": "x"}, "b": 3}')
    s.ask(PLAN)
    assert s.look() == PLANNING


# --- pushes -----------------------------------------------------------------

@pytest.fixture
def sent(monkeypatch, tmp_path):
    out = []
    monkeypatch.setattr(server.push, "notify", lambda name, body, title="": out.append(title) or 1)
    monkeypatch.setattr(server, "_pushed_completions", {})
    monkeypatch.setattr(server, "_save_pushed_completions", lambda: None)
    return out


def card(plan, ago=1.0):
    return {"name": NAME, "state": "idle", "agent": "claude", "completed_at": time.time() - ago, "plan": plan}


def test_the_completion_push_waits_for_the_verdict_and_goes_once(sent):
    entry = card({"state": PLANNING, "since": None})
    server._push_completions([entry])
    assert sent == []
    entry["plan"] = {"state": READY, "since": entry["completed_at"] + 0.4}
    server._push_completions([entry])
    server._push_completions([entry])
    assert sent == ["📋 alpha · 기획서 완료 · 수행 대기"]


def test_a_slow_verdict_does_not_hold_the_push_for_good(sent):
    server._push_completions([card({"state": PLANNING, "since": None}, ago=30)])
    assert sent == ["✅ alpha"]


def test_an_answer_about_a_waiting_plan_is_an_ordinary_completion(sent):
    server._push_completions([card({"state": READY, "since": time.time() - 900})])
    assert sent == ["✅ alpha"]


def test_the_reminder_skips_a_session_that_is_busy_or_asking(sent, monkeypatch):
    monkeypatch.setattr(server._plans, "due", lambda name, now: True)
    entry = card({"state": READY, "since": 1.0})
    server._push_plan_reminders([dict(entry, state="working"), dict(entry, waiting_id="x")])
    assert sent == []
    server._push_plan_reminders([entry])
    assert sent == ["⏰ alpha · 수행 대기 15분"]


def test_the_stream_notices_a_changed_plan():
    entry = card(None)
    assert server._content_hash([entry]) != server._content_hash([dict(entry, plan={"state": READY, "since": 1.0})])
