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
        self.send_ok = True
        self.sends = []          # notes passed to each completion message
        # This test process plays the Claude in the pane; its parent the pane's shell.
        self.pid = os.getpid()
        self.pane_pid = os.getppid()
        # Which pids count as a Claude process (the pane's shell is not one).
        self.claude_pids = set()
        monkeypatch.setattr(chs, "_is_claude", lambda pid: pid in self.claude_pids)
        self.m = self.new_monitor()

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

    def decide(self, screen=S.IDLE, previous=None, s="claude_x", settle=True):
        """One monitor poll: the decision, then -- as the loop does -- the send."""
        if previous is not None:
            self.m.last_state[s] = previous
        self.m.notification_sent.setdefault(s, False)
        self.m.last_notification_time.setdefault(s, 0)
        if settle and screen != S.WORKING:
            # The screen has read non-WORKING for a while (the hook path's settle window).
            self.m._claude_nonworking_since.setdefault(s, time.time() - 600)
        with patch.object(self.m, "get_session_state", return_value=screen), \
             patch.object(self.m.state_analyzer, "get_current_screen_only", return_value="x\n"), \
             patch.object(self.m.state_analyzer, "detect_quiet_completion", return_value=False), \
             patch.object(mm, "is_pane_being_viewed", lambda n: self.viewed):
            notify = self.m.should_send_completion_notification(s)[0]
        if notify:
            self.send(s)
        return notify

    def send(self, s="claude_x"):
        fake = MagicMock()
        fake.return_value.last_send_queued = False

        def deliver(note=""):
            self.sends.append(note)
            return self.send_ok
        fake.return_value.send_work_completion_notification.side_effect = deliver
        with patch.object(mm, "SmartNotifier", fake), \
             patch.object(mm.session_manager, "get_active_session", return_value="a"), \
             patch.object(mm.session_manager, "switch_session"), \
             patch.object(self.m.state_analyzer, "get_screen_content", return_value=""), \
             patch.object(self.m, "_log_scraping_event"):
            self.m.send_completion_notification(s)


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
    assert "백그라운드 작업 2개 실행 중" in rig.sends[-1]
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


def test_working_screen_after_the_stop_holds_and_supersedes_it(rig):
    # Reading WORKING well after the Stop means work went on after it; only a
    # later Stop can be the completion (see test_blocked_stop_long_continuation).
    rig.stopped(ago=60)
    assert rig.decide(screen=S.WORKING) is False
    assert rig.decide(screen=S.IDLE) is False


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
    assert "백그라운드 작업 3개 실행 중" in rig.sends[-1]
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



# --- review fixes ---------------------------------------------------------------

def test_blocked_stop_long_continuation(rig):
    # (1) The Stop at t-120 was blocked by a Stop hook; Claude has been working
    # since (a continuation fires no UserPromptSubmit). One poll reads IDLE mid-run.
    rig.stopped(ago=120)
    assert rig.decide(screen=S.WORKING) is False
    assert rig.decide(screen=S.IDLE) is False
    # The continuation ends in its own Stop: that one is the completion (its
    # WORKING readings came before it).
    rig.m._claude_working_seen_at["claude_x"] = time.time() - 55
    rig.stopped(ago=50)
    assert rig.decide(screen=S.IDLE) is True


def test_working_right_at_the_stop_does_not_supersede_it(rig):
    # The screen still read WORKING in the poll just before the Stop was written.
    rig.stopped(ago=60)
    rig.m._claude_working_seen_at["claude_x"] = time.time() - 61
    assert rig.decide() is True


def test_a_screen_lagging_behind_the_stop_does_not_supersede_it(rig):
    # Live 2026-11-17 (claude_e2e28): the Stop was written at 14:30:43.7 but the
    # monitor's screen reading stayed WORKING until 14:30:54 -- 11 s of lag from
    # polling and the analyzer's own hold. A 3 s slack threw the completion away.
    rig.stopped(ago=60)
    rig.m._claude_working_seen_at["claude_x"] = time.time() - 60 + 11
    assert rig.decide() is True


def test_work_well_after_the_stop_still_supersedes_it(rig):
    # A blocked Stop's continuation keeps the screen WORKING long past the Stop.
    rig.stopped(ago=60)
    rig.m._claude_working_seen_at["claude_x"] = time.time() - 60 + 40
    assert rig.decide() is False


def test_the_hook_path_needs_the_screen_to_stay_non_working_a_moment(rig):
    rig.stopped(ago=60)
    rig.decide(screen=S.WORKING)            # an old reading; clears the settle window
    rig.m._claude_working_seen_at["claude_x"] = time.time() - 70
    assert rig.decide(screen=S.IDLE, settle=False) is False   # first non-WORKING poll
    rig.m._claude_nonworking_since["claude_x"] = time.time() - 7
    assert rig.decide(screen=S.IDLE, settle=False) is True


def test_unseen_old_stop_after_long_working_screen(rig):
    # (2) The monitor has been up an hour; a session it never evaluated before
    # (new session, or first after install) has a Stop 700s old: announce it.
    rig.m._started_at = time.time() - 3600
    rig.stopped(ago=700)
    rig.m.last_state["claude_x"] = S.WORKING
    assert rig.decide(screen=S.IDLE) is True


def test_a_failed_send_is_retried_after_the_cooldown(rig):
    # (3) Nothing is marked announced until the message went out.
    rig.stopped(ago=60)
    rig.send_ok = False
    assert rig.decide() is True
    assert "stop_t" not in rig.m._claude_hook_alerts.get("claude_x", {})
    rig.send_ok = True
    rig.m.last_notification_time["claude_x"] = 0
    assert rig.decide() is True
    assert len(rig.sends) == 2
    rig.m.last_notification_time["claude_x"] = 0
    assert rig.decide() is False


def test_a_queued_send_counts_as_sent(rig):
    rig.stopped(ago=60)
    with patch.object(rig, "send_ok", False):
        orig = rig.send

        def queued(s="claude_x"):
            fake = MagicMock()
            fake.return_value.last_send_queued = True
            fake.return_value.send_work_completion_notification.return_value = False
            with patch.object(mm, "SmartNotifier", fake), \
                 patch.object(mm.session_manager, "get_active_session", return_value="a"), \
                 patch.object(mm.session_manager, "switch_session"), \
                 patch.object(rig.m, "_log_scraping_event"):
                rig.m.send_completion_notification(s)
        rig.send = queued
        assert rig.decide() is True
        rig.send = orig
    assert rig.m._claude_hook_alerts["claude_x"]["stop_t"]


def test_a_waiting_alert_before_the_stop_is_written_absorbs_that_stop(rig, monkeypatch):
    # (4) The screen asked for input; the async Stop lands a moment later.
    monkeypatch.setenv("CTB_CLAUDE_DONE_GRACE_S", "0")
    now = time.time()
    rig.write(event="UserPromptSubmit", last_start_t=now - 30, last_stop_t=None)
    assert rig.decide(screen=S.WAITING_INPUT, previous=S.WORKING) is True
    rig.stopped(ago=0)
    rig.m.last_notification_time["claude_x"] = 0
    assert rig.decide(screen=S.IDLE) is False
    assert len(rig.sends) == 1


def test_a_waiting_alert_mid_turn_does_not_absorb_the_real_end(rig, monkeypatch):
    # A permission prompt mid-turn; the person answers and the turn goes on.
    monkeypatch.setenv("CTB_CLAUDE_DONE_GRACE_S", "0")
    now = time.time()
    rig.write(event="UserPromptSubmit", last_start_t=now - 30, last_stop_t=None)
    assert rig.decide(screen=S.WAITING_INPUT, previous=S.WORKING) is True
    rig.decide(screen=S.WORKING)
    rig.stopped(ago=0)
    rig.m.last_notification_time["claude_x"] = 0
    assert rig.decide(screen=S.IDLE) is True


def test_an_error_alert_before_the_stop_absorbs_it(rig, monkeypatch):
    monkeypatch.setenv("CTB_CLAUDE_DONE_GRACE_S", "0")
    now = time.time()
    rig.write(event="UserPromptSubmit", last_start_t=now - 30, last_stop_t=None)
    rig.m.last_screen_change_time["claude_x"] = now - 600
    assert rig.decide(screen=S.ERROR, previous=S.WORKING) is True
    rig.stopped(ago=0)
    rig.m.last_notification_time["claude_x"] = 0
    assert rig.decide(screen=S.IDLE) is False


def test_a_claude_pane_only_trusts_its_own_pid(rig):
    # (5) The pane process is Claude itself: a nested `claude -p` it exec'd
    # is its direct child and must not be taken for it.
    rig.claude_pids = {rig.pane_pid}
    rig.stopped(ago=60)                                  # written by a child of the pane
    assert chs.find_current([(PANE, rig.pane_pid)]) is None
    rig.stopped(ago=60, pid=rig.pane_pid)
    assert chs.find_current([(PANE, rig.pane_pid)]).pid == rig.pane_pid


def test_the_oldest_child_is_the_panes_claude(tmp_path, monkeypatch):
    monkeypatch.setenv("CTB_CLAUDE_HOOK_DIR", str(tmp_path))
    monkeypatch.setattr(chs, "_is_claude", lambda pid: False)
    old = subprocess.Popen(["sleep", "30"])
    time.sleep(0.05)
    young = subprocess.Popen(["sleep", "30"])
    try:
        for pid, t in ((old.pid, 1.0), (young.pid, 2.0)):
            (tmp_path / ("9.%d.json" % pid)).write_text(json.dumps(
                {"pid": pid, "event": "Stop", "t": t, "last_stop_t": t}))
        assert chs.find_current([(PANE, os.getpid())]).pid == old.pid
    finally:
        old.kill(); young.kill(); old.wait(); young.wait()


def test_exit_leaves_no_hold_to_fire_on_the_bare_shell(rig):
    # (6) Mid-turn, the screen flickers WORKING -> IDLE while the hook is in charge.
    now = time.time()
    rig.write(event="UserPromptSubmit", last_start_t=now - 30, last_stop_t=None)
    rig.m.last_screen_change_time["claude_x"] = now      # unstable: branch 1 would hold
    assert rig.decide(previous=S.WORKING) is False
    assert "claude_x" not in rig.m._pending_completion
    # /exit: the Claude is gone, so is its hook file; the pane is a bare shell.
    for f in rig.hook_dir.iterdir():
        f.unlink()
    rig.m.last_screen_change_time["claude_x"] = now - 600
    assert rig.decide(screen=S.IDLE) is False


def test_panes_are_the_one_the_screen_logic_reads(rig):
    # (7) tmux resolves `-t <session>` to the active pane, like capture-pane does.
    m = MultiSessionMonitor()
    calls = []

    def fake(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "%5\t123\n", "")
    with patch.object(mm.subprocess, "run", fake):
        assert m._claude_panes("claude_x") == [("%5", 123)]
    assert calls[0][:2] == ["tmux", "display-message"]
    assert "-s" not in calls[0]
    assert calls[0][calls[0].index("-t") + 1] == "claude_x"


# --- published decisions for the dashboard's phone push -------------------------

def published(path):
    return json.loads(path.read_text()) if path.exists() else {}


def test_a_done_decision_is_published(rig, _claude_completions_file):
    rec = rig.stopped(ago=60)
    assert rig.decide() is True
    entry = published(_claude_completions_file)["claude_x"]
    assert entry["kind"] == "done" and entry["stop_t"] == rec["last_stop_t"]
    assert entry["pid"] == rig.pid and entry["pane"] == PANE and entry["note"] == ""
    assert abs(entry["decided_at"] - time.time()) < 5


def test_a_cap_decision_is_published_with_its_note(rig, _claude_completions_file):
    now = time.time()
    rig.stopped(ago=100, bg_count=2, bg=[{"type": "shell", "description": "a"}],
                pending_since_t=now - 1900)
    assert rig.decide() is True
    entry = published(_claude_completions_file)["claude_x"]
    assert entry["kind"] == "cap" and entry["stop_t"] == now - 1900
    assert "백그라운드 작업 2개 실행 중" in entry["note"]


def test_a_pending_pause_publishes_nothing(rig, _claude_completions_file):
    rig.stopped(ago=100, bg_count=1, pending_since_t=time.time() - 100)
    assert rig.decide() is False
    assert published(_claude_completions_file) == {}


def test_publishing_does_not_wait_for_a_viewed_pane(rig, _claude_completions_file):
    rig.viewed = True
    rig.stopped(ago=60)
    assert rig.decide() is False                   # Telegram muted
    assert "claude_x" in published(_claude_completions_file)


def test_publishing_does_not_depend_on_the_telegram_send(rig, _claude_completions_file):
    rig.send_ok = False
    rig.stopped(ago=60)
    assert rig.decide() is True
    assert published(_claude_completions_file)["claude_x"]["kind"] == "done"


def test_publishing_does_not_wait_for_the_cooldown_and_is_idempotent(rig, _claude_completions_file):
    rig.stopped(ago=60)
    rig.m.last_notification_time["claude_x"] = time.time()      # cooldown active
    assert rig.decide() is False
    first = published(_claude_completions_file)["claude_x"]
    time.sleep(0.01)
    rig.decide()
    assert published(_claude_completions_file)["claude_x"] == first   # decided_at kept


def test_a_new_stop_replaces_the_session_entry(rig, _claude_completions_file):
    rig.stopped(ago=60)
    rig.decide()
    rec = rig.stopped(ago=50)
    rig.m.last_notification_time["claude_x"] = 0
    rig.decide()
    assert published(_claude_completions_file)["claude_x"]["stop_t"] == rec["last_stop_t"]


def test_old_entries_are_pruned_and_the_write_is_atomic(rig, _claude_completions_file):
    old = {"stop_t": 1.0, "kind": "done", "note": "", "decided_at": time.time() - 2 * 86400,
           "pid": 1, "pane": "%1"}
    _claude_completions_file.write_text(json.dumps({"claude_old": old}))
    rig.stopped(ago=60)
    rig.decide()
    data = published(_claude_completions_file)
    assert set(data) == {"claude_x"}
    assert [p.name for p in _claude_completions_file.parent.glob("*.tmp")] == []


def test_a_corrupt_completions_file_is_replaced(rig, _claude_completions_file):
    _claude_completions_file.write_text("{not json")
    rig.stopped(ago=60)
    assert rig.decide() is True
    assert "claude_x" in published(_claude_completions_file)


def test_concurrent_publishes_from_session_threads_all_land(_claude_completions_file):
    import threading
    from claude_ctb.monitoring import claude_completions
    threads = [threading.Thread(target=claude_completions.publish,
                                args=("claude_%d" % i, "done", float(i), "", 1, "%1"))
               for i in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(published(_claude_completions_file)) == 20


# --- review fixes: heartbeat, locking, shared record rule ------------------------

def test_the_discovery_cycle_touches_the_heartbeat(_claude_completions_file):
    from claude_ctb.monitoring import claude_completions
    claude_completions.touch_alive()
    age = time.time() - os.stat(claude_completions.alive_path()).st_mtime
    assert 0 <= age < 5


def test_the_monitor_loop_calls_the_heartbeat():
    src = open(mm.__file__).read()
    assert "claude_completions.touch_alive()" in src


def test_publish_takes_a_file_lock_for_the_read_modify_write(_claude_completions_file, monkeypatch):
    import fcntl
    from claude_ctb.monitoring import claude_completions
    calls = []
    real = fcntl.flock
    monkeypatch.setattr(fcntl, "flock", lambda fd, op: calls.append(op) or real(fd, op))
    claude_completions.publish("claude_a", "done", 1.0, "", 1, "%1")
    assert fcntl.LOCK_EX in calls and fcntl.LOCK_UN in calls


FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "fixtures", "claude_hook")
DASHBOARD_FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "..", "ctb-dashboard",
                                     "tests", "fixtures", "claude_hook")


def test_the_shared_hook_records_are_judged_as_expected_by_the_monitor_rule():
    expected = json.load(open(os.path.join(FIXTURE_DIR, "expected.json")))
    for name, (valid, managed) in expected.items():
        rec = chs.read_record(os.path.join(FIXTURE_DIR, name))
        assert (rec is not None) == valid, name
        assert (rec is not None and not rec.stop_unknown) == managed, name


def test_the_dashboard_fixture_copy_is_identical():
    names = sorted(os.listdir(FIXTURE_DIR))
    assert names == sorted(os.listdir(DASHBOARD_FIXTURE_DIR))
    for n in names:
        assert open(os.path.join(FIXTURE_DIR, n), "rb").read() == \
            open(os.path.join(DASHBOARD_FIXTURE_DIR, n), "rb").read(), n
