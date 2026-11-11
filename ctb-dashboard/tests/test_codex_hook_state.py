"""Reading the hook's state file, and deciding between it and the screen."""

import json
import logging
from unittest.mock import MagicMock, patch

import pytest

import ctb_dashboard.session_input as si
from ctb_dashboard.codex_state import (
    BACKSTOP_S, HookState, combine, hook_state_path, read_hook_state)
from ctb_dashboard.state_detector import SessionState

W, A, I = SessionState.WORKING, SessionState.WAITING_INPUT, SessionState.IDLE


def _write(tmp_path, pid=500, state="working", t=1000.0, **extra):
    path = hook_state_path("%9", pid, str(tmp_path))
    rec = {"state": state, "event": "PreToolUse", "pid": pid, "t": t,
           "last_stop_t": None, "last_work_t": t, **extra}
    with open(path, "w") as f:
        json.dump(rec, f)
    return path


# --- read_hook_state ---------------------------------------------------------

def test_a_missing_file_is_no_hook(tmp_path):
    assert read_hook_state(hook_state_path("%9", 500, str(tmp_path))) is None


def test_a_torn_file_is_no_hook(tmp_path):
    path = hook_state_path("%9", 500, str(tmp_path))
    open(path, "w").write("{ nope")
    assert read_hook_state(path) is None


def test_the_pid_is_part_of_the_file_name(tmp_path):
    """Pane ids and pids get reused; the file is looked up by the pid of the
    Codex now in the pane, so another process's file is simply not found."""
    _write(tmp_path, pid=499)
    assert read_hook_state(hook_state_path("%9", 500, str(tmp_path))) is None
    assert read_hook_state(hook_state_path("%9", 499, str(tmp_path))) is not None


def test_a_file_whose_record_names_another_pid_is_no_hook(tmp_path):
    path = _write(tmp_path, pid=500)
    rec = json.load(open(path))
    rec["pid"] = 1
    json.dump(rec, open(path, "w"))
    assert read_hook_state(path) is None


def test_a_matching_file_is_read(tmp_path):
    path = _write(tmp_path, state="idle", t=1000.0, last_stop_t=1000.0)
    hook = read_hook_state(path)
    assert hook == HookState(state="idle", t=1000.0, last_stop_t=1000.0, last_work_t=1000.0)


def test_an_unknown_state_is_no_hook(tmp_path):
    assert read_hook_state(_write(tmp_path, state="dancing")) is None


# --- pid lineage in the process walk ----------------------------------------

def _ps(rows):
    return MagicMock(returncode=0, stdout="".join(f"{p} {pp} {c}\n" for p, pp, c in rows), stderr="")


def _pid(pid):
    return MagicMock(returncode=0, stdout=pid + "\n", stderr="")


def test_pane_id_and_codex_pid_come_from_one_tmux_call_and_the_process_walk():
    rows = [("100", "1", "bash"), ("101", "100", "node"), ("102", "101", "codex")]
    calls = [MagicMock(returncode=0, stdout="%12 100\n", stderr=""), _ps(rows)]
    with patch("subprocess.run", side_effect=calls) as run:
        assert si.pane_codex("codex_demo") == ("%12", 102)
    assert run.call_count == 2


def test_no_codex_means_no_pane_codex():
    calls = [MagicMock(returncode=0, stdout="%12 100\n", stderr=""), _ps([("100", "1", "bash")])]
    with patch("subprocess.run", side_effect=calls):
        assert si.pane_codex("codex_demo") is None
    with patch("subprocess.run", return_value=MagicMock(returncode=1, stdout="", stderr="")):
        assert si.pane_codex("codex_demo") is None


# --- combine -----------------------------------------------------------------

def _hook(state, t=1000.0):
    return HookState(state=state, t=t, last_stop_t=None, last_work_t=t)


@pytest.mark.parametrize("screen,hook,expect", [
    (A, "idle", (A, "screen")),
    (A, "working", (A, "screen")),
    (W, "idle", (W, "screen")),
    (W, "waiting", (W, "screen")),
    (I, None, (I, "screen")),
    (I, "working", (W, "hook")),
    (I, "waiting", (A, "hook")),
    (I, "idle", (I, "hook")),
])
def test_the_screen_wins_unless_it_reads_idle(screen, hook, expect):
    h = _hook(hook) if hook else None
    assert combine(screen, h, screen_idle_since=1000.0, now=1001.0) == expect


def test_a_screen_idle_for_too_long_over_a_working_hook_gives_up(caplog):
    """No Stop ever came (a dropped event): the screen has read IDLE the whole
    time, so stop believing the hook. Measured on the screen's idleness, not the
    hook's age -- a long turn with a quiet hook is not stale."""
    hook = _hook("working", t=1000.0)
    with caplog.at_level(logging.WARNING):
        got = combine(I, hook, screen_idle_since=2000.0, now=2000.0 + BACKSTOP_S, name="codex_a")
    assert got == (I, "screen")
    assert "backstop" in caplog.text.lower()
    assert combine(I, hook, screen_idle_since=2000.0, now=2000.0 + BACKSTOP_S - 1) == (W, "hook")


def test_an_old_hook_event_is_still_believed_if_the_screen_only_just_went_idle():
    """>5 minutes of WORKING on screen, then the stream starts: the hook event
    is old but the screen has been idle for a second."""
    old = _hook("working", t=1000.0)
    assert combine(I, old, screen_idle_since=5000.0, now=5001.0) == (W, "hook")


def test_the_backstop_is_logged_once_per_hook_event(caplog):
    hook = _hook("working", t=1234.5)
    with caplog.at_level(logging.WARNING):
        for i in range(5):
            combine(I, hook, screen_idle_since=0.0, now=BACKSTOP_S + 10 + i, name="codex_once")
        combine(I, _hook("working", t=1300.0), screen_idle_since=0.0, now=BACKSTOP_S + 20,
                name="codex_once")
    assert caplog.text.lower().count("backstop") == 2


def test_an_idle_hook_is_never_subject_to_the_backstop():
    assert combine(I, _hook("idle"), screen_idle_since=0.0, now=10_000.0) == (I, "hook")
