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
              _srv._completion_notes, _srv._claude_hook_decided):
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

    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir()
    monkeypatch.setenv("CTB_CLAUDE_HOOK_DIR", str(hook_dir))
    # The pane's shell is pid 100; PID is the Claude under it. Only /proc and tmux
    # are stubbed -- the hook files, the heartbeat and the published file are real.
    tmux = {"fails": False}
    monkeypatch.setattr(claude_hook, "_pane_query",
                        lambda name, fmt: None if tmux["fails"] else "%9 100")
    monkeypatch.setattr(claude_hook, "_is_claude", lambda pid: False)
    monkeypatch.setattr(claude_hook, "_stat", lambda pid: (
        ["S", "100"] + ["0"] * 17 + ["5"] if pid in (PID, PID + 1) else None))
    monkeypatch.setattr(_srv, "claude_hook_lookup", claude_hook.lookup)
    alive = tmp_path / "claude-completions.json.alive"

    class R:
        screen = SessionState.IDLE

        def hook(self, pid=PID, event="Stop", t=None, **fields):
            rec = {"pid": pid, "event": event, "t": t or time.time() - 55,
                   "last_stop_t": time.time() - 55, "bg_present": True, "crons_present": True}
            rec.update(fields)
            (hook_dir / ("9.%d.json" % pid)).write_text(json.dumps(rec))

        def unmanage(self):
            (hook_dir / ("9.%d.json" % PID)).unlink()

        def beat(self, age=0):
            alive.write_text("")
            os.utime(alive, (time.time() - age, time.time() - age))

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
            return {s["name"]: s for s in _srv._poll_sessions()["sessions"]}[NAME]

        def screen_completion(self, end=SessionState.IDLE):
            self.screen = SessionState.WORKING
            self.poll()
            self.screen = end
            _srv._working_hold[NAME] = time.time() - 60       # past the 8 s hold
            return self.poll()

    r = R()
    r.tmux = tmux
    r.hook()
    r.beat()
    r.sent = sent
    yield r
    for d in (_srv._working_hold, _srv._completion_times, _srv._completion_sources,
              _srv._working_since, _srv._claude_hook_applied, _srv._claude_hook_managed,
              _srv._completion_notes, _srv._claude_hook_decided):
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
    rig.unmanage()
    rig.publish()                              # a stale decision of some earlier Claude
    rig.screen_completion()
    assert [n for n, _ in rig.sent] == [NAME]


def test_a_published_decision_is_ignored_without_a_hook_managed_session(rig):
    rig.unmanage()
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
        rec = {"pid": pid, "event": "Stop", "t": 1000.0, "last_stop_t": 1000.0,
               "bg_present": True, "crons_present": True}
        rec.update(fields)
        (tmp_path / ("9.%d.json" % pid)).write_text(json.dumps(rec))

    procs["write"] = write
    return procs


def pid_of(name="claude_h"):
    managed = claude_hook.lookup(name)
    return managed.pid if managed else None


def test_the_pane_claude_child_of_the_shell_is_hook_managed(hooks):
    hooks["ppid"][200], hooks["start"][200] = 100, 5
    hooks["write"](200)
    assert pid_of() == 200


def test_a_hook_file_of_a_dead_or_foreign_pid_is_ignored(hooks):
    hooks["write"](300)                               # no such process
    hooks["ppid"][400], hooks["start"][400] = 999, 5  # alive, but another pane's child
    hooks["write"](400)
    assert pid_of() is None


def test_the_oldest_child_is_the_pane_claude_not_a_nested_one(hooks):
    for pid, started in ((200, 5), (210, 9)):
        hooks["ppid"][pid], hooks["start"][pid] = 100, started
        hooks["write"](pid)
    assert pid_of() == 200


def test_a_pane_that_is_claude_itself_counts_only_its_own_file(hooks):
    hooks["claude"].add(100)
    hooks["ppid"][200], hooks["start"][200] = 100, 5
    hooks["write"](200)
    assert pid_of() is None
    hooks["write"](100)
    assert pid_of() == 100


def test_a_stop_that_cannot_say_whats_pending_is_not_hook_managed(hooks):
    hooks["ppid"][200], hooks["start"][200] = 100, 5
    hooks["write"](200, bg_present=False)
    assert pid_of() is None


def test_an_unreadable_pane_is_a_failed_lookup_not_an_unmanaged_one(hooks, monkeypatch):
    monkeypatch.setattr(claude_hook, "_pane_query", lambda name, fmt: None)
    with pytest.raises(claude_hook.LookupFailed):
        claude_hook.lookup("claude_h")


def test_a_missing_hook_dir_is_unmanaged_but_an_unreadable_one_is_a_failure(hooks, monkeypatch, tmp_path):
    monkeypatch.setenv("CTB_CLAUDE_HOOK_DIR", str(tmp_path / "missing"))
    assert claude_hook.lookup("claude_h") is None
    monkeypatch.setattr(os, "listdir", lambda d: (_ for _ in ()).throw(PermissionError()))
    with pytest.raises(claude_hook.LookupFailed):
        claude_hook.lookup("claude_h")


def test_the_dashboard_judges_the_shared_hook_records_like_the_monitor():
    fixtures = os.path.join(os.path.dirname(__file__), "fixtures", "claude_hook")
    expected = json.load(open(os.path.join(fixtures, "expected.json")))
    assert expected
    for name, (valid, managed) in expected.items():
        got = claude_hook.judge(os.path.join(fixtures, name))
        assert got[:2] == (valid, managed), name


def test_the_published_file_is_reread_only_when_it_changes(tmp_path, monkeypatch):
    path = tmp_path / "c.json"
    monkeypatch.setenv("CTB_CLAUDE_COMPLETIONS_FILE", str(path))
    path.write_text('{"a": {"stop_t": 1}}')
    opened = []
    real_open = open
    monkeypatch.setattr(claude_hook, "open",
                        lambda *a, **k: opened.append(a) or real_open(*a, **k), raising=False)
    for _ in range(3):
        assert claude_hook.published() == {"a": {"stop_t": 1}}
    assert len(opened) == 1                    # the cache served the other two
    path.write_text('{"a": {"stop_t": 2}}')    # same size, new content
    st = os.stat(path)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
    assert claude_hook.published() == {"a": {"stop_t": 2}}
    assert len(opened) == 2


def test_a_replaced_file_of_the_same_size_and_mtime_is_reread(tmp_path, monkeypatch):
    path = tmp_path / "c.json"
    monkeypatch.setenv("CTB_CLAUDE_COMPLETIONS_FILE", str(path))
    path.write_text('{"a": 1}')
    assert claude_hook.published() == {"a": 1}
    stamp = os.stat(path).st_mtime_ns
    other = tmp_path / "other.json"
    other.write_text('{"a": 2}')
    os.utime(other, ns=(stamp, stamp))
    os.replace(other, path)                    # new inode, same size and mtime
    assert claude_hook.published() == {"a": 2}


def test_the_heartbeat_ages_out(tmp_path, monkeypatch):
    monkeypatch.setenv("CTB_CLAUDE_COMPLETIONS_FILE", str(tmp_path / "c.json"))
    now = time.time()
    assert not claude_hook.monitor_alive(now)
    alive = tmp_path / "c.json.alive"
    alive.write_text("")
    assert claude_hook.monitor_alive(now)
    os.utime(alive, (now - 30, now - 30))
    assert not claude_hook.monitor_alive(now)


# --- review fixes -------------------------------------------------------------

def test_a_waiting_input_screen_completion_of_a_hook_managed_session_still_pushes(rig):
    """A permission prompt or a turn ending on a question: the monitor alerts it
    from the screen and absorbs the Stop, so no hook 'done' will follow."""
    entry = rig.screen_completion(end=SessionState.WAITING_INPUT)
    assert entry["state"] == SessionState.WAITING_INPUT.value and entry["completion_source"] == "screen"
    assert [n for n, _ in rig.sent] == [NAME]
    rig.poll()
    assert len(rig.sent) == 1


def test_the_hook_done_after_a_waiting_push_still_pushes(rig):
    rig.screen_completion(end=SessionState.WAITING_INPUT)
    rig.screen = SessionState.IDLE
    rig.publish()
    rig.poll()
    assert len(rig.sent) == 2


def test_a_stale_heartbeat_falls_back_to_the_screen_push_and_warns_once(rig, caplog):
    rig.beat(age=60)
    with caplog.at_level("WARNING"):
        entry = rig.screen_completion()
        rig.poll()
    assert entry["hook_managed"] is False
    assert [n for n, _ in rig.sent] == [NAME]
    assert len([r for r in caplog.records if "heartbeat" in r.getMessage()]) == 1


def test_a_fresh_heartbeat_defers_to_the_monitor(rig):
    rig.beat(age=5)
    rig.screen_completion()
    assert rig.sent == []


def test_the_decision_applies_even_while_this_screen_still_reads_working(rig):
    stop = rig.publish()
    rig.screen = SessionState.WORKING
    entry = rig.poll()
    assert entry["completed_at"] == stop
    assert len(rig.sent) == 1


def test_a_newer_hook_event_after_the_decision_supersedes_it(rig):
    rig.publish(decided_ago=30)
    rig.hook(event="UserPromptSubmit", t=time.time() - 5, last_stop_t=time.time() - 90)
    assert rig.poll()["completed_at"] is None
    assert rig.sent == []


def test_a_cap_decision_survives_expiry_and_its_late_stop_time(rig):
    stop = rig.publish(stop_t=time.time() - 1900, kind="cap", note="⏳ 대기")
    rig.poll()
    entry = rig.poll()
    assert entry["completed_at"] == stop       # not expired by its age
    assert len(rig.sent) == 1


def test_a_decision_expires_on_its_own_clock(rig):
    rig.publish(stop_t=time.time() - 1900, kind="cap", decided_ago=10)
    rig.poll()
    _srv._claude_hook_decided[NAME] = time.time() - _srv._FRESH_TTL - 1
    assert rig.poll()["completed_at"] is None


def test_a_failed_lookup_keeps_the_last_known_managed_state(rig):
    rig.screen_completion()                    # learns the session is managed
    assert rig.sent == []
    rig.tmux["fails"] = True
    entry = rig.poll()
    assert entry["hook_managed"] is True
    rig.poll()
    assert rig.sent == []                      # no false screen push


def test_a_lookup_that_never_succeeded_stays_unmanaged(rig):
    rig.tmux["fails"] = True
    entry = rig.screen_completion()
    assert not entry["hook_managed"]
    assert [n for n, _ in rig.sent] == [NAME]


def test_an_unknown_stop_flips_the_session_to_unmanaged(rig):
    rig.screen_completion()
    rig.hook(bg_present=False)
    entry = rig.poll()
    assert entry["hook_managed"] is False
