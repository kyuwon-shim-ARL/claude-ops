"""The phone push for a Claude session follows the monitor's hook-based decision (#28)."""

import json
import os
import time

import pytest

import ctb_dashboard.server as _srv
from ctb_dashboard import claude_hook
from ctb_dashboard.state_detector import SessionState, SessionStateAnalyzer

NAME = "claude_h"
PID = 4242


@pytest.fixture
def rig(monkeypatch, tmp_path):
    for d in (_srv._working_hold, _srv._completion_times, _srv._completion_sources,
              _srv._working_since, _srv._claude_hook_applied, _srv._claude_hook_managed,
              _srv._completion_notes):
        d.clear()
    sent = []
    path = tmp_path / "claude-completions.json"
    monkeypatch.setenv("CTB_CLAUDE_COMPLETIONS_FILE", str(path))
    monkeypatch.setattr(_srv, "pinned_session_names", lambda: {NAME})
    monkeypatch.setattr(_srv, "_PUSHED_PATH", str(tmp_path / "pushed.json"))
    monkeypatch.setattr(_srv, "_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(_srv.push, "notify",
                        lambda name, body, title=None: sent.append((name, body)) or 1)
    monkeypatch.setattr(_srv, "_push_unsent_drafts", lambda session_list: None)
    monkeypatch.setattr(_srv, "get_session_path", lambda n: "/tmp/x")
    monkeypatch.setattr(_srv, "_prev_session_timestamps", {})
    monkeypatch.setattr(_srv, "get_all_claude_sessions", lambda: [NAME])
    monkeypatch.setattr(_srv, "get_sessions_activity", lambda: {})
    monkeypatch.setattr(_srv, "load_context_by_tmux_session", lambda: {})
    monkeypatch.setattr(_srv, "shell_sessions", lambda *a, **k: set())
    monkeypatch.setattr(_srv, "_TS_PERSIST_PATH", str(tmp_path / "ts.json"))
    _srv._pushed_completions.clear()

    class R:
        screen = SessionState.IDLE
        managed = PID                     # pid of the hook-managed Claude, or None

        def publish(self, stop_t=None, kind="done", note="", decided_ago=10, pid=PID):
            stop_t = stop_t or time.time() - 55
            path.write_text(json.dumps({NAME: {
                "stop_t": stop_t, "kind": kind, "note": note,
                "decided_at": time.time() - decided_ago, "pid": pid, "pane": "%9"}}))
            return stop_t

        def poll(self):
            analyzer = SessionStateAnalyzer()
            monkeypatch.setattr(analyzer, "get_state", lambda *a, **k: self.screen)
            monkeypatch.setattr(analyzer, "get_screen_content", lambda *a, **k: "")
            monkeypatch.setattr(_srv, "_state_analyzer", analyzer)
            monkeypatch.setattr(_srv, "claude_hook_pid", lambda n: self.managed)
            return {s["name"]: s for s in _srv._poll_sessions()["sessions"]}[NAME]

        def screen_completion(self):
            self.screen = SessionState.WORKING
            self.poll()
            self.screen = SessionState.IDLE
            _srv._working_hold[NAME] = time.time() - 60       # past the 8 s hold
            return self.poll()

    r = R()
    r.sent = sent
    yield r
    for d in (_srv._working_hold, _srv._completion_times, _srv._completion_sources,
              _srv._working_since, _srv._claude_hook_applied, _srv._claude_hook_managed,
              _srv._completion_notes):
        d.clear()
    _srv._pushed_completions.clear()


def test_a_published_completion_of_a_hook_managed_session_pushes_once(rig):
    stop = rig.publish()
    entry = rig.poll()
    assert entry["completed_at"] == stop and entry["completion_source"] == "hook"
    assert [n for n, _ in rig.sent] == [NAME]
    rig.poll()
    rig.poll()
    assert len(rig.sent) == 1


def test_a_second_published_stop_pushes_again(rig):
    rig.publish(stop_t=time.time() - 120)
    rig.poll()
    rig.publish(stop_t=time.time() - 50)
    rig.poll()
    assert len(rig.sent) == 2


def test_a_screen_only_completion_of_a_hook_managed_session_does_not_push(rig):
    entry = rig.screen_completion()
    assert entry["completed_at"] and entry["completion_source"] == "screen"   # the card still shows it
    assert rig.sent == []
    rig.poll()
    assert rig.sent == []


def test_the_published_decision_after_a_screen_completion_pushes_once(rig):
    rig.screen_completion()
    stop = rig.publish()
    entry = rig.poll()
    assert entry["completed_at"] == stop
    assert len(rig.sent) == 1


def test_a_session_without_a_current_hook_keeps_the_screen_push(rig):
    rig.managed = None
    rig.publish()                              # a stale decision of some earlier Claude
    rig.screen_completion()
    assert [n for n, _ in rig.sent] == [NAME]


def test_a_published_decision_is_ignored_without_a_hook_managed_session(rig):
    rig.managed = None
    rig.publish()
    entry = rig.poll()
    assert entry["completed_at"] is None and rig.sent == []


def test_an_old_decision_does_not_push(rig):
    rig.publish(decided_ago=_srv._FRESH_TTL + 5)
    assert rig.poll()["completed_at"] is None
    assert rig.sent == []


def test_a_decision_of_another_claude_process_does_not_push(rig):
    rig.publish(pid=PID + 1)
    assert rig.poll()["completed_at"] is None
    assert rig.sent == []


def test_a_cap_decision_pushes_with_its_note(rig):
    rig.publish(stop_t=time.time() - 1900, kind="cap",
                note="⏳ 백그라운드 작업 2개 실행 중 — 31분째 대기")
    rig.poll()
    assert len(rig.sent) == 1
    assert "백그라운드 작업 2개 실행 중" in rig.sent[0][1]


def test_work_resuming_clears_the_pushed_completion_card(rig):
    rig.publish()
    rig.poll()
    rig.screen = SessionState.WORKING
    assert rig.poll()["completed_at"] is None
    rig.screen = SessionState.IDLE
    entry = rig.poll()                             # the screen's own end of the new stretch
    assert entry["completion_source"] == "screen"  # the old decision is not re-applied
    assert len(rig.sent) == 1


def test_a_restart_does_not_repush_a_published_decision(rig):
    rig.publish()
    rig.poll()
    _srv._claude_hook_applied.clear()
    _srv._completion_times.clear()
    _srv._pushed_completions.clear()
    _srv._pushed_completions.update(_srv._load_pushed_completions())
    rig.poll()
    assert len(rig.sent) == 1


# --- which pid is the pane's Claude (mirrors claude_hook_state) ------------------

@pytest.fixture
def hooks(monkeypatch, tmp_path):
    monkeypatch.setenv("CTB_CLAUDE_HOOK_DIR", str(tmp_path))
    monkeypatch.setattr(claude_hook, "_pane_query", lambda name, fmt: "%9 100")
    procs = {"claude": set(), "ppid": {}, "start": {}}
    monkeypatch.setattr(claude_hook, "_is_claude", lambda pid: pid in procs["claude"])
    monkeypatch.setattr(claude_hook, "_stat", lambda pid: (
        ["S", str(procs["ppid"][pid])] + ["0"] * 17 + [str(procs["start"][pid])]
        if pid in procs["ppid"] else None))

    def write(pid, **fields):
        rec = {"pid": pid, "event": "Stop", "bg_present": True, "crons_present": True}
        rec.update(fields)
        (tmp_path / ("9.%d.json" % pid)).write_text(json.dumps(rec))

    procs["write"] = write
    return procs


def test_the_pane_claude_child_of_the_shell_is_hook_managed(hooks):
    hooks["ppid"][200], hooks["start"][200] = 100, 5
    hooks["write"](200)
    assert claude_hook.hook_pid("claude_h") == 200


def test_a_hook_file_of_a_dead_or_foreign_pid_is_ignored(hooks):
    hooks["write"](300)                               # no such process
    hooks["ppid"][400], hooks["start"][400] = 999, 5  # alive, but another pane's child
    hooks["write"](400)
    assert claude_hook.hook_pid("claude_h") is None


def test_the_oldest_child_is_the_pane_claude_not_a_nested_one(hooks):
    for pid, started in ((200, 5), (210, 9)):
        hooks["ppid"][pid], hooks["start"][pid] = 100, started
        hooks["write"](pid)
    assert claude_hook.hook_pid("claude_h") == 200


def test_a_pane_that_is_claude_itself_counts_only_its_own_file(hooks):
    hooks["claude"].add(100)
    hooks["ppid"][200], hooks["start"][200] = 100, 5
    hooks["write"](200)
    assert claude_hook.hook_pid("claude_h") is None
    hooks["write"](100)
    assert claude_hook.hook_pid("claude_h") == 100


def test_a_stop_that_cannot_say_whats_pending_is_not_hook_managed(hooks):
    hooks["ppid"][200], hooks["start"][200] = 100, 5
    hooks["write"](200, bg_present=False)
    assert claude_hook.hook_pid("claude_h") is None


def test_no_pane_or_no_hook_dir_is_not_hook_managed(hooks, monkeypatch, tmp_path):
    monkeypatch.setattr(claude_hook, "_pane_query", lambda name, fmt: None)
    assert claude_hook.hook_pid("claude_h") is None
    monkeypatch.setattr(claude_hook, "_pane_query", lambda name, fmt: "%9 100")
    monkeypatch.setenv("CTB_CLAUDE_HOOK_DIR", str(tmp_path / "missing"))
    assert claude_hook.hook_pid("claude_h") is None


def test_the_published_file_is_reread_only_when_it_changes(tmp_path, monkeypatch):
    path = tmp_path / "c.json"
    monkeypatch.setenv("CTB_CLAUDE_COMPLETIONS_FILE", str(path))
    assert claude_hook.published() == {}
    path.write_text('{"a": {"stop_t": 1}}')
    assert claude_hook.published() == {"a": {"stop_t": 1}}
    path.write_text("{broken")
    assert claude_hook.published() == {}
