"""is_pane_being_viewed: a completion the user is watching happen is not news."""

import subprocess
import time
from unittest.mock import patch

import pytest

from claude_ctb.monitoring import multi_monitor as mm
from claude_ctb.monitoring.multi_monitor import MultiSessionMonitor, is_pane_being_viewed
from claude_ctb.utils.session_state import SessionState


def _run(clients="", pane="1 1", clients_rc=0, pane_rc=0, calls=None):
    """Stand in for subprocess.run: list-clients then display-message."""
    def fake(cmd, **kw):
        if calls is not None:
            calls.append(cmd)
        if "list-clients" in cmd:
            return subprocess.CompletedProcess(cmd, clients_rc, clients, "")
        return subprocess.CompletedProcess(cmd, pane_rc, pane + "\n", "")
    return fake


def _viewed(**kw):
    with patch.object(mm.subprocess, "run", _run(**kw)):
        return is_pane_being_viewed("claude_x")


def test_attached_active_and_recent_is_viewed():
    assert _viewed(clients="%d\n" % (time.time() - 5)) is True


def test_the_most_recent_of_several_clients_counts():
    now = time.time()
    assert _viewed(clients="%d\n%d\n" % (now - 9000, now - 3)) is True


def test_another_pane_active_is_not_viewed():
    assert _viewed(clients="%d\n" % time.time(), pane="0 1") is False


def test_another_window_active_is_not_viewed():
    assert _viewed(clients="%d\n" % time.time(), pane="1 0") is False


def test_attached_but_idle_for_ten_minutes_is_not_viewed():
    assert _viewed(clients="%d\n" % (time.time() - 600)) is False


def test_the_idle_limit_is_configurable(monkeypatch):
    monkeypatch.setenv("CTB_VIEWED_ACTIVITY_S", "900")
    assert _viewed(clients="%d\n" % (time.time() - 600)) is True


def test_no_clients_is_not_viewed():
    assert _viewed(clients="") is False


def test_no_clients_skips_the_second_tmux_call():
    calls = []
    _viewed(clients="", calls=calls)
    assert len(calls) == 1


@pytest.mark.parametrize("kw", [{"clients_rc": 1}, {"pane_rc": 1}])
def test_a_tmux_error_is_not_viewed(kw):
    assert _viewed(clients="%d\n" % time.time(), **kw) is False


def test_an_exception_is_not_viewed():
    def boom(*a, **k):
        raise subprocess.TimeoutExpired("tmux", 5)
    with patch.object(mm.subprocess, "run", boom):
        assert is_pane_being_viewed("claude_x") is False


def test_garbage_output_is_not_viewed():
    assert _viewed(clients="not-a-number\n") is False


# --- applied to Claude completions -------------------------------------------

class TestClaudeCompletionSuppression:
    def setup_method(self):
        self.m = MultiSessionMonitor()
        self.s = "test_viewed"
        self.m.notification_sent[self.s] = False
        self.m.last_notification_time[self.s] = 0
        self.m.last_screen_change_time[self.s] = time.time() - 600

    def _decide(self, current, viewed):
        self.m.last_state[self.s] = SessionState.WORKING
        with patch.object(self.m, "get_session_state", return_value=current), \
             patch.object(self.m.state_analyzer, "get_current_screen_only", return_value="x\n"), \
             patch.object(mm, "is_pane_being_viewed", return_value=viewed):
            return self.m.should_send_completion_notification(self.s)[0]

    def test_a_viewed_completion_is_suppressed(self):
        assert self._decide(SessionState.IDLE, viewed=True) is False

    def test_an_unviewed_completion_notifies(self):
        assert self._decide(SessionState.IDLE, viewed=False) is True

    def test_a_viewed_request_for_input_still_notifies(self):
        assert self._decide(SessionState.WAITING_INPUT, viewed=True) is True

    def test_a_suppressed_completion_is_not_retried_every_poll(self):
        assert self._decide(SessionState.IDLE, viewed=True) is False
        self.m.last_state[self.s] = SessionState.IDLE
        assert self._decide(SessionState.IDLE, viewed=False) is False
