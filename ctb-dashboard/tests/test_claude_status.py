"""Claude's own report decides its state; the screen only fills in."""

import json
import os
import subprocess
import time
from types import SimpleNamespace

import pytest

from ctb_dashboard import claude_hook, claude_status, server
from ctb_dashboard.state_detector import SessionState

IDLE, WORKING, WAITING = SessionState.IDLE, SessionState.WORKING, SessionState.WAITING_INPUT
NAME = "claude_alpha"


@pytest.mark.parametrize("screen,status,age,expected", [
    (IDLE, "busy", 0, WORKING),                 # the screen has no spinner yet
    (IDLE, "shell", 240, WORKING),              # answered, a background check will wake it
    (IDLE, "shell", 7200, IDLE),                # a dev server is not work
    (WORKING, "shell", 7200, IDLE),
    (WORKING, "idle", 60, IDLE),                # an old spinner left on the screen
    (WORKING, "idle", 1, WORKING),              # the two change at different moments
    (IDLE, "waiting", 60, WAITING),             # a dialog in words nobody knows
    (IDLE, "waiting", 1, IDLE),
    (WAITING, "busy", 60, WAITING),             # a background agent asks
    (WAITING, "idle", 60, WAITING),
    (SessionState.CONTEXT_LIMIT, "busy", 60, SessionState.CONTEXT_LIMIT),
    (WORKING, "something new", 60, WORKING),
])
def test_the_report_and_the_screen(screen, status, age, expected):
    assert claude_status.combine(screen, (status, 1000.0 - age), 1000.0) == expected
    assert claude_status.combine(screen, None, 1000.0) == screen


@pytest.fixture
def probe(monkeypatch):
    for table in ("_completion_times", "_completion_sources", "_working_hold", "_working_since"):
        monkeypatch.setattr(server, table, {})
    monkeypatch.setattr(server, "get_session_path", lambda name: None)
    fake = SimpleNamespace(screen=IDLE, report=None)
    monkeypatch.setattr(server._state_analyzer, "get_state", lambda *a, **k: fake.screen)
    monkeypatch.setattr(server._state_analyzer, "get_screen_content", lambda *a, **k: "")
    monkeypatch.setattr(server, "_claude_status", lambda name: fake.report)
    fake.run = lambda: server._probe_session(NAME)
    return fake


def test_a_background_command_keeps_the_card_working_and_unfinished(probe):
    probe.report = ("busy", time.time() - 60)
    assert probe.run()[1] == "working"
    probe.report = ("shell", time.time() - 60)
    row = probe.run()
    assert row[1] == "working" and row[11] == "status" and row[7]
    assert NAME not in server._completion_times
    probe.report = ("idle", time.time() - 60)
    probe.run()
    assert NAME in server._completion_times


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(claude_status, "_table", (-9.0, {}))
    (tmp_path / "sessions").mkdir()
    me = os.getpid()
    lines = [f"11 %7 {me} {NAME}", f"01 %8 {me} {NAME}", "11 %9 1 claude_other"]
    monkeypatch.setattr(claude_status.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, "\n".join(lines) + "\n", ""))
    monkeypatch.setattr(claude_hook, "_is_claude", lambda pid: pid == me)

    def write(pane="%7", pid=me, **change):
        row = {"pid": pid, "procStart": claude_hook._stat(me)[19], "status": "busy",
               "statusUpdatedAt": 5000, "tmux": f"{NAME}:@1.{pane}", **change}
        (tmp_path / "sessions" / f"{pid}-{pane}.json").write_text(json.dumps(row))
    write.folder = tmp_path / "sessions"
    return write


def test_the_report_of_the_active_pane_is_read(registry):
    registry()
    registry("%8", status="idle")
    (registry.folder / "broken.json").write_text("{")
    (registry.folder / "old.json").write_text(json.dumps({"pid": os.getpid()}))
    assert claude_status.of(NAME) == ("busy", 5.0) and claude_status.of("claude_other") is None


@pytest.mark.parametrize("change", [{"procStart": "1"}, {"tmux": None}, {"statusUpdatedAt": None}])
def test_a_leftover_or_incomplete_report_is_ignored(registry, change):
    registry(**change)
    assert claude_status.of(NAME) is None


def test_no_registry_leaves_the_screen_to_decide(registry):
    registry.folder.rmdir()
    assert claude_status.of(NAME) is None
