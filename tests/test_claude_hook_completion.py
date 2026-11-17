"""Claude completion alerts decided by the Stop/UserPromptSubmit hook, not the screen (#28)."""

import json
import os
import subprocess
import sys
import time
from unittest.mock import MagicMock, patch

import pytest

from claude_ctb.monitoring import claude_hook_state as chs
from claude_ctb.monitoring import multi_monitor as mm
from claude_ctb.monitoring.multi_monitor import MultiSessionMonitor
from claude_ctb.utils.session_state import SessionState

from test_claude_state_hook import run_hook, prompt as hook_prompt, stop as hook_stop

S = SessionState
PANE = "%9"


class Rig:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp = tmp_path
        self.hook_dir = tmp_path / "hooks"
        self.hook_dir.mkdir()
        monkeypatch.setenv("CTB_CLAUDE_HOOK_DIR", str(self.hook_dir))
        monkeypatch.setenv("NOTIFICATION_COOLDOWN", "180")
        monkeypatch.delenv("CTB_CLAUDE_DONE_GRACE_S", raising=False)
        monkeypatch.delenv("CTB_CLAUDE_PENDING_CAP_S", raising=False)
        self.viewed = False
        self.m = self.new_monitor()
        # This test process plays the Claude in the pane; its parent the pane's shell.
        self.pid = os.getpid()
        self.pane_pid = os.getppid()

    def new_monitor(self):
        m = MultiSessionMonitor()
        m.state_dir = str(self.tmp)
        m._load_claude_hook_alerts()
        m._claude_panes = lambda name: [(PANE, self.pane_pid)]
        return m

    def write(self, pid=None, **fields):
        now = time.time()
        rec = {"pid": pid or self.pid, "event": "Stop", "t": now, "session_id": "s",
               "last_start_t": now - 300, "start_origin": "human", "last_human_t": now - 300,
               "last_stop_t": now, "pending_since_t": None, "stop_hook_active": False,
               "bg_present": True, "bg_count": 0, "bg": [],
               "crons_present": True, "crons_count": 0}
        rec.update(fields)
        if rec["event"] == "Stop":
            rec["t"] = rec["last_stop_t"]
        else:
            rec["t"] = rec["last_start_t"]
        path = self.hook_dir / ("9.%d.json" % rec["pid"])
        path.write_text(json.dumps(rec))
        return rec

    def stopped(self, ago, **fields):
        now = time.time()
        return self.write(last_stop_t=now - ago, last_start_t=now - ago - 60, **fields)

    def decide(self, screen=S.IDLE, previous=None, s="claude_x"):
        if previous is not None:
            self.m.last_state[s] = previous
        self.m.notification_sent.setdefault(s, False)
        self.m.last_notification_time.setdefault(s, 0)
        with patch.object(self.m, "get_session_state", return_value=screen), \
             patch.object(self.m.state_analyzer, "get_current_screen_only", return_value="x\n"), \
             patch.object(self.m.state_analyzer, "detect_quiet_completion", return_value=False), \
             patch.object(mm, "is_pane_being_viewed", lambda n: self.viewed):
            return self.m.should_send_completion_notification(s)[0]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    return Rig(tmp_path, monkeypatch)


# --- pure decision -------------------------------------------------------------

def test_plain_stop_alerts_once_after_the_grace(rig):
    rig.stopped(ago=10)
    assert rig.decide(previous=S.WORKING) is False      # inside the 45s grace
    rig.stopped(ago=50)
    rig.m.last_notification_time["claude_x"] = 0
    assert rig.decide() is True
    rig.m.last_notification_time["claude_x"] = 0        # even with no cooldown
    assert rig.decide() is False                        # once per Stop


def test_the_grace_is_configurable(rig, monkeypatch):
    monkeypatch.setenv("CTB_CLAUDE_DONE_GRACE_S", "5")
    rig.stopped(ago=10)
    assert rig.decide() is True


def test_stop_with_background_tasks_pending_is_a_pause(rig):
    rig.stopped(ago=100, bg_count=1, bg=[{"type": "shell", "description": "x"}],
                pending_since_t=time.time() - 100)
    assert rig.decide(previous=S.WORKING) is False
    # The background task finished and woke Claude; that turn ended clean.
    rig.stopped(ago=60)
    assert rig.decide() is True


def test_pending_crons_are_a_pause(rig):
    rig.stopped(ago=100, crons_count=2, pending_since_t=time.time() - 100)
    assert rig.decide() is False


def test_a_wakeup_after_a_paused_stop_is_not_an_alert(rig):
    now = time.time()
    rig.write(event="Stop", last_stop_t=now - 200, last_start_t=now - 260, bg_count=1,
              pending_since_t=now - 200)
    assert rig.decide() is False
    rig.write(event="UserPromptSubmit", start_origin="task-notification",
              last_start_t=now - 100, last_stop_t=now - 200, bg_count=1,
              pending_since_t=now - 200)
    assert rig.decide() is False


def test_a_new_turn_inside_the_grace_cancels_the_alert(rig):
    now = time.time()
    rig.write(event="UserPromptSubmit", start_origin="task-notification",
              last_stop_t=now - 100, last_start_t=now - 70)
    assert rig.decide() is False


def test_a_stop_hook_continuation_only_lets_the_later_stop_alert(rig):
    # A Stop hook blocked the first Stop; the continuation ended in a second
    # Stop inside the grace. The first never alerts; the second does, once.
    now = time.time()
    first = rig.write(last_stop_t=now - 30, last_start_t=now - 300, stop_hook_active=True)
    assert rig.decide() is False
    second = rig.write(last_stop_t=now - 10, last_start_t=now - 300, stop_hook_active=True)
    assert rig.decide() is False                          # still inside its grace
    second = rig.write(last_stop_t=now - 50, last_start_t=now - 300, stop_hook_active=True)
    assert rig.decide() is True
    assert rig.m._claude_hook_alerts["claude_x"]["stop_t"] == second["last_stop_t"]
    assert first["last_stop_t"] != second["last_stop_t"]
    rig.m.last_notification_time["claude_x"] = 0
    assert rig.decide() is False


def test_a_final_stop_after_a_continuation_alerts_once(rig):
    # OMC persistent mode / ralph: the run's real last Stop carries
    # stop_hook_active=true. Empty task lists and a quiet grace make it a completion.
    rig.stopped(ago=60, stop_hook_active=True)
    assert rig.decide() is True
    rig.m.last_notification_time["claude_x"] = 0
    assert rig.decide() is False


def test_the_cap_fires_once_for_a_long_pause(rig):
    now = time.time()
    rig.stopped(ago=100, bg_count=2, bg=[{"type": "shell", "description": "a"},
                                         {"type": "monitor", "description": "b"}],
                pending_since_t=now - 1900)
    assert rig.decide() is True
    note = rig.m._claude_hook_note.get("claude_x", "")
    assert "백그라운드 작업 2개 실행 중" in note
    rig.m.last_notification_time["claude_x"] = 0
    assert rig.decide() is False
    # A later wake-up stops with the same tasks still pending: same pause, no repeat.
    rig.stopped(ago=60, bg_count=2, pending_since_t=now - 1900)
    assert rig.decide() is False


def test_the_cap_waits_for_its_time(rig, monkeypatch):
    rig.stopped(ago=100, bg_count=1, pending_since_t=time.time() - 600)
    assert rig.decide() is False
    monkeypatch.setenv("CTB_CLAUDE_PENDING_CAP_S", "300")
    assert rig.decide() is True


def test_cooldown_defers_but_does_not_drop(rig):
    rig.stopped(ago=60)
    rig.m.last_notification_time["claude_x"] = time.time() - 30
    assert rig.decide() is False
    rig.m.last_notification_time["claude_x"] = time.time() - 600
    assert rig.decide() is True


def test_a_viewed_pane_is_muted_and_not_retried(rig):
    rig.stopped(ago=60)
    rig.viewed = True
    assert rig.decide() is False
    rig.viewed = False
    assert rig.decide() is False
    assert rig.m.last_notification_time["claude_x"] == 0   # no cooldown started


def test_working_screen_holds_the_alert(rig):
    rig.stopped(ago=60)
    assert rig.decide(screen=S.WORKING) is False
    assert rig.decide(screen=S.IDLE) is True


def test_a_constantly_repainting_screen_does_not_block_the_hook_alert(rig):
    rig.stopped(ago=60)
    rig.m.last_screen_change_time["claude_x"] = time.time()   # changed just now
    assert rig.decide(previous=S.WORKING) is True


def test_screen_completion_is_not_announced_in_hook_mode(rig):
    # Mid-turn: the hook says a prompt started and nothing stopped; the screen
    # reads WORKING -> IDLE (a tool transition). The screen must not alert.
    now = time.time()
    rig.write(event="UserPromptSubmit", last_start_t=now - 30, last_stop_t=now - 900)
    rig.m.last_screen_change_time["claude_x"] = now - 600
    assert rig.decide(previous=S.WORKING) is False


def test_waiting_input_still_comes_from_the_screen(rig):
    now = time.time()
    rig.write(event="UserPromptSubmit", last_start_t=now - 30, last_stop_t=now - 900)
    rig.m.last_screen_change_time["claude_x"] = now - 600
    assert rig.decide(screen=S.WAITING_INPUT, previous=S.WORKING) is True


def test_error_still_comes_from_the_screen(rig):
    now = time.time()
    rig.write(event="UserPromptSubmit", last_start_t=now - 30, last_stop_t=now - 900)
    rig.m.last_screen_change_time["claude_x"] = now - 600
    assert rig.decide(screen=S.ERROR, previous=S.WORKING) is True


def test_absent_keys_fall_back_to_the_screen(rig):
    rig.stopped(ago=60, bg_present=False, bg_count=None, crons_present=False,
                crons_count=None)
    rig.m.last_screen_change_time["claude_x"] = time.time() - 600
    assert rig.decide(previous=S.WORKING) is True        # screen branch 1


def test_absent_keys_fallback_still_needs_the_screen(rig):
    rig.stopped(ago=60, bg_present=False, bg_count=None, crons_present=False,
                crons_count=None)
    rig.m.last_state["claude_x"] = S.IDLE
    assert rig.decide() is False                          # no screen transition


def test_no_hook_file_keeps_the_screen_logic(rig):
    rig.m.last_screen_change_time["claude_x"] = time.time() - 600
    assert rig.decide(previous=S.WORKING) is True


def test_a_file_from_another_claude_is_ignored(rig):
    # pid 1 is alive but is not the pane's Claude (its parent is not the pane's shell).
    rig.stopped(ago=60, pid=1)
    assert rig.decide() is False                          # no hook mode, no transition
    rig.m.last_screen_change_time["claude_x"] = time.time() - 600
    assert rig.decide(previous=S.WORKING) is True         # screen logic as before


def test_a_dead_claudes_file_is_ignored(rig):
    p = subprocess.Popen(["true"])
    p.wait()
    rig.stopped(ago=60, pid=p.pid)
    assert rig.decide() is False


def test_restart_does_not_repeat_an_announced_stop(rig):
    rig.stopped(ago=60)
    assert rig.decide() is True
    rig.m = rig.new_monitor()
    assert rig.decide() is False


def test_restart_does_not_announce_an_old_stop_it_never_saw(rig):
    rig.stopped(ago=3600)
    assert rig.decide() is False


def test_a_recent_stop_missed_while_down_is_announced(rig):
    rig.stopped(ago=120)
    assert rig.decide() is True


def test_waiting_alert_on_a_stopped_turn_absorbs_the_completion(rig, monkeypatch):
    # The turn ended, and the screen reads it as a question (e.g. a numbered
    # list of options): one alert, not a "waiting" and then a "done".
    monkeypatch.setenv("CTB_CLAUDE_DONE_GRACE_S", "0")
    rig.stopped(ago=5)
    assert rig.decide(screen=S.WAITING_INPUT, previous=S.IDLE) is True
    rig.m.last_notification_time["claude_x"] = 0
    assert rig.decide(screen=S.IDLE) is False


def test_cap_note_reaches_the_notifier(rig):
    rig.stopped(ago=100, bg_count=3, pending_since_t=time.time() - 4000)
    assert rig.decide() is True
    fake = MagicMock()
    fake.return_value.send_work_completion_notification.return_value = True
    with patch.object(mm, "SmartNotifier", fake), \
         patch.object(mm.session_manager, "get_active_session", return_value="a"), \
         patch.object(mm.session_manager, "switch_session"), \
         patch.object(rig.m.state_analyzer, "get_screen_content", return_value=""), \
         patch.object(rig.m, "_log_scraping_event"):
        rig.m.send_completion_notification("claude_x")
    kwargs = fake.return_value.send_work_completion_notification.call_args.kwargs
    assert "백그라운드 작업 3개 실행 중" in kwargs["note"]
    assert "claude_x" not in rig.m._claude_hook_note


# --- end to end with the real hook script --------------------------------------

def test_real_hook_files_drive_the_decision(rig, monkeypatch):
    monkeypatch.setenv("CTB_CLAUDE_DONE_GRACE_S", "0")
    run_hook(hook_prompt("go"), rig.hook_dir, pane=PANE)
    assert rig.decide(previous=S.WORKING) is False
    run_hook(hook_stop(bg=[{"type": "shell", "status": "running", "description": "x"}]),
             rig.hook_dir, pane=PANE)
    assert rig.decide() is False
    run_hook(hook_prompt("<task-notification>done"), rig.hook_dir, pane=PANE)
    assert rig.decide() is False
    run_hook(hook_stop(), rig.hook_dir, pane=PANE)
    assert rig.decide() is True
    assert rig.decide() is False


# --- record reading --------------------------------------------------------------

def test_find_current_prefers_the_pane_claude(tmp_path, monkeypatch):
    monkeypatch.setenv("CTB_CLAUDE_HOOK_DIR", str(tmp_path))
    (tmp_path / ("9.%d.json" % os.getpid())).write_text(json.dumps(
        {"pid": os.getpid(), "event": "Stop", "t": 1.0, "last_stop_t": 1.0}))
    (tmp_path / "9.1.json").write_text(json.dumps({"pid": 1, "event": "Stop", "t": 2.0}))
    rec = chs.find_current([(PANE, os.getppid())])
    assert rec is not None and rec.pid == os.getpid()


def test_find_current_rejects_a_renamed_file(tmp_path, monkeypatch):
    monkeypatch.setenv("CTB_CLAUDE_HOOK_DIR", str(tmp_path))
    (tmp_path / ("9.%d.json" % os.getpid())).write_text(json.dumps(
        {"pid": 12345, "event": "Stop", "t": 1.0}))
    assert chs.find_current([(PANE, os.getppid())]) is None


@pytest.mark.parametrize("content", ["", "{", "[]", '{"pid": "x"}'])
def test_find_current_survives_garbage(tmp_path, monkeypatch, content):
    monkeypatch.setenv("CTB_CLAUDE_HOOK_DIR", str(tmp_path))
    (tmp_path / ("9.%d.json" % os.getpid())).write_text(content)
    assert chs.find_current([(PANE, os.getppid())]) is None


def test_cap_note_is_valid_legacy_markdown(rig):
    from markdown_check import legacy_markdown_ok
    rig.stopped(ago=100, bg_count=2, crons_count=1,
                bg=[{"type": "local_bash", "description": "*x_"}, {"type": "a`b[c]"}],
                pending_since_t=time.time() - 4000)
    rec = chs.find_current([(PANE, rig.pane_pid)])
    kind, _, note = chs.decide(rec, time.time(), {})
    assert kind == "cap"
    assert legacy_markdown_ok(note)
    assert "localbash" in note and "예약 작업 1개" in note
