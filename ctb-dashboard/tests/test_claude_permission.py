"""Approval requests that Claude Code reports itself, whatever its dialog says."""

import json
import os
import pty
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ctb_dashboard import claude_permission as reported, claude_permission_hook, codex_approval, server
from ctb_dashboard.state_detector import SessionState
from test_session_models import A, API, CLAUDE, control  # noqa: F401
from test_terminal_prompt import BASH

HOOK = claude_permission_hook.__file__
COMMAND = "rm -f screens/* && python3 tools/e2e.py > /tmp/demo/e2e.log"
# A dialog in words and a layout nothing here has seen before.
NEW = ("● Bash(older command)\n" + "─"*60 + "\n Shell\n │ rm -f screens/* && python3 tools/e2e.py\n │ > /tmp/demo/e2e.log\n\n"
       " Go ahead?\n   ◉ Sure   ○ Nope\n space to flip · return to accept\n")
UNKNOWN = "─"*60 + "\n Pick a colour for this workspace\n   ◉ Red   ○ Blue\n space to flip · return to accept\n"


@pytest.fixture()
def fake(control, monkeypatch):  # noqa: F811
    monkeypatch.setattr(codex_approval, "_offers", {})
    monkeypatch.setattr(reported, "_seen", {})
    monkeypatch.setattr(reported, "WAIT", .3)
    control.screen, control.state = NEW, SessionState.WAITING_INPUT
    folder = Path(os.environ["CTB_CLAUDE_PERMISSION_DIR"])
    folder.mkdir()
    control.pid = os.getpid()
    started = Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19]
    control.n = 0

    def ask(command=COMMAND, agent="", tool="Bash", age=0, **data):
        control.n += 1
        uid = f"{control.n:024x}"
        data = data or {"command": command, "description": "Run the check"}
        (folder / (uid + ".json")).write_text(json.dumps({
            "id": uid, "pane": "%7", "pid": control.pid, "started": started, "hook": os.getpid(),
            "created": time.time() - age + control.n/1000, "tool": tool, "input": data,
            "agent": agent, "agent_type": agent and "general-purpose"}))
        return uid

    control.ask, control.folder = ask, folder
    control.answers = lambda: {p.stem[-1]: p.read_text() for p in folder.glob("*.answer")}
    return control


def pick(fake, number, key=None):
    data = fake.get(A)
    return fake.client.post(API + A + "/terminal-choice", json=dict(
        target=data["target"], prompt=key or data["prompt"]["id"], pick=number))


@pytest.mark.parametrize("number,word", [(1, "allow"), (2, "deny")])
def test_an_unreadable_dialog_is_answered_without_a_key(fake, monkeypatch, number, word):
    uid = fake.ask(agent="a1")
    card = fake.get(A)["prompt"]
    assert "보조 에이전트" in card["title"] and COMMAND in card["text"]
    assert [o["label"] for o in card["options"]] == ["이번만 허용", "거절"]
    written = []
    real = reported._reply

    def reply(record, behavior):   # the hook picks it up and leaves
        real(record, behavior)
        written.append(behavior)
        (fake.folder / (uid + ".json")).unlink()
    monkeypatch.setattr(reported, "_reply", reply)
    assert pick(fake, number).json() == {"status": "chosen"}
    assert written == [word] and not fake.log


def test_a_silent_hook_is_not_answered_twice(fake):
    fake.ask()
    key = fake.get(A)["prompt"]["id"]
    assert pick(fake, 1).json() == {"status": "unconfirmed"}
    assert "id" not in fake.get(A)["prompt"] and pick(fake, 1, key).status_code == 409


def test_a_readable_dialog_keeps_its_own_options(fake):
    fake.screen = BASH
    fake.ask("touch probe1.txt && curl -sI https://example.com")
    assert len(fake.get(A)["prompt"]["options"]) > 2


def test_a_request_accepted_in_the_terminal_goes_away(fake):
    fake.ask()
    assert fake.get(A)["prompt"]
    fake.screen = "● Bash(" + COMMAND + ")\n  ⎿  Running…\n" + CLAUDE
    assert not fake.get(A)["prompt"] and not fake.answers()
    assert not fake.get(A)["prompt"] and fake.answers() == {"1": ""}   # the hook may leave


def test_a_settled_request_never_stands_in_for_the_next_dialog(fake):
    fake.ask("make old")
    fake.ask()          # the same agent moved on
    assert COMMAND in fake.get(A)["prompt"]["text"] and fake.answers() == {"1": ""}
    # Another agent's settled command is still in the transcript, above the dialog.
    fake.ask("older command", agent="b")
    assert COMMAND in fake.get(A)["prompt"]["text"]
    fake.screen = UNKNOWN
    assert not fake.get(A)["prompt"]


def test_a_dialog_that_is_not_up_yet_is_not_given_up(fake):
    fake.screen = CLAUDE
    fake.ask(agent="a")
    for _ in range(4):
        assert not fake.get(A)["prompt"]
    assert not fake.answers()
    fake.ask(agent="b", age=90)
    fake.get(A), fake.get(A)
    assert fake.answers() == {"2": ""}


@pytest.mark.parametrize("change", [{"pid": 1}, {"pane": "%8"}, {"started": "1"}, {"hook": 2**22 + 1}, {"created": None}])
def test_a_request_of_another_process_or_a_dead_hook_is_ignored(fake, change):
    path = fake.folder / (fake.ask() + ".json")
    path.write_text(json.dumps({**json.loads(path.read_text()), **change}))
    assert not fake.get(A)["prompt"]


def test_other_tools_show_what_they_would_do(fake):
    fake.screen = "─"*40 + "\n Fetch\n url: https://example.com/a\n Go?\n"
    fake.ask(tool="WebFetch", url="https://example.com/a", prompt="요약")
    card = fake.get(A)["prompt"]
    assert card["title"] == "웹 페이지 읽기 승인" and "prompt: 요약" in card["text"]


def test_the_board_and_the_phone_learn_of_it(fake, monkeypatch):
    fake.ask()
    assert list(server._permission_requests([A, "codex_demo"])) == [A]
    fake.screen = CLAUDE
    assert not server._permission_requests([A])


# --- keys for a dialog nobody can read --------------------------------------

def press(fake, key, screen=None):
    data = fake.get(A)
    return fake.client.post(API + A + "/terminal-key", json=dict(
        target=data["target"], screen=screen or data["keys"]["id"], key=key))


def test_an_unknown_dialog_can_be_worked_by_hand(fake, monkeypatch):
    fake.screen = UNKNOWN
    data = fake.get(A)
    assert "Pick a colour" in data["keys"]["text"] and not data["prompt"]
    from ctb_dashboard import cli_controls as cli
    after = {"Down": UNKNOWN.replace("◉ Red   ○", "○ Red   ◉"), "Enter": CLAUDE}
    monkeypatch.setattr(cli, "press", lambda pane, key: (fake.log.append(key), setattr(fake, "screen", after[key])))
    assert press(fake, "Down").json() == {"status": "pressed"}
    old = data["keys"]["id"]
    assert press(fake, "Enter", old).status_code == 409 and fake.log == ["Down"]
    assert press(fake, "Enter").json() == {"status": "pressed"}
    assert "keys" not in fake.get(A)


def test_keys_never_reach_the_input_box_or_other_keys(fake):
    fake.screen = UNKNOWN
    data = fake.get(A)
    body = dict(target=data["target"], screen=data["keys"]["id"], key="Enter")
    for bad in ("C-c", "y", "Enter; ls"):
        assert fake.client.post(API + A + "/terminal-key", json={**body, "key": bad}).status_code == 422
    fake.screen = CLAUDE.replace("❯ ", "❯ rm -rf draft")
    assert fake.client.post(API + A + "/terminal-key", json=body).status_code == 409 and not fake.log
    assert server.app.dependency_overrides == {}


def test_a_running_clock_does_not_invalidate_the_screen(fake):
    fake.screen = UNKNOWN + " ✻ 12s · blocks in 1:59\n"
    key = fake.get(A)["keys"]["id"]
    fake.screen = UNKNOWN + " ✽ 14s · blocks in 1:57\n"
    assert fake.get(A)["keys"]["id"] == key


# --- the hook itself, under a stand-in for Claude ----------------------------

STAND_IN = """
import os, subprocess, sys
name, hook, *rest = sys.argv[1:]
open('/proc/self/comm', 'w').write(name)
p = subprocess.Popen(['/bin/sh', '-c', '/usr/bin/python3 -I -S ' + hook + ' 2>/dev/null || true'],
                     stdin=open(os.environ['ASK']), stdout=open(os.environ['OUT'], 'w'))
sys.exit(p.wait())
"""


@pytest.fixture()
def claude(tmp_path):
    started = []

    def run(name="claude", *args, tool="Bash", pane="%7"):
        (tmp_path / "ask").write_text(json.dumps({
            "hook_event_name": "PermissionRequest", "tool_name": tool, "tool_input": {"command": COMMAND}}))
        env = {**os.environ, "ASK": str(tmp_path / "ask"), "OUT": str(tmp_path / "out"), "TMUX_PANE": pane}
        pid, fd = pty.fork()    # its own terminal, in the foreground
        if not pid:
            os.execve(sys.executable, [sys.executable, "-c", STAND_IN, name, HOOK, *args], env)
        started.append((pid, fd))
        return pid

    run.folder = Path(os.environ["CTB_CLAUDE_PERMISSION_DIR"])
    run.files = lambda: sorted(p.name for p in run.folder.glob("*")) if run.folder.exists() else []
    run.out = lambda: (tmp_path / "out").read_text()

    def until(check, wait=5):
        end = time.monotonic() + wait
        while not check() and time.monotonic() < end:
            time.sleep(.02)
        assert check()
    run.until = until
    yield run
    for pid, fd in started:
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.close(fd)


@pytest.mark.parametrize("behavior", ["allow", "deny", ""])
def test_the_hook_waits_answers_and_cleans_up(claude, behavior):
    pid = claude()
    claude.until(lambda: any(f.endswith(".json") for f in claude.files()))
    record, = reported.records()
    assert record["pid"] == pid and record["input"]["command"] == COMMAND and not claude.out()
    assert (claude.folder / (record["id"] + ".json")).stat().st_mode & 0o777 == 0o600
    reported._reply(record, behavior)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0
    assert claude.files() == []
    if behavior:
        output = json.loads(claude.out())["hookSpecificOutput"]
        assert output["hookEventName"] == "PermissionRequest" and output["decision"]["behavior"] == behavior
        assert output["decision"].get("interrupt", False) == (behavior == "deny")
    else:
        assert claude.out() == ""


@pytest.mark.parametrize("args", [dict(name="python"), dict(tool="AskUserQuestion"), dict(tool="ExitPlanMode"), dict(pane="")])
def test_the_hook_never_holds_up_anything_else(claude, args):
    pid = claude(**args)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0
    assert claude.out() == "" and claude.files() == []


def test_a_headless_claude_is_not_held_up(claude):
    pid = claude("claude", "-p")
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0 and claude.files() == []


def test_a_stopped_hook_leaves_nothing_behind(claude):
    claude()
    claude.until(lambda: any(f.endswith(".json") for f in claude.files()))
    os.kill(reported.records()[0]["hook"], signal.SIGTERM)
    claude.until(lambda: claude.files() == [])
    assert claude.out() == ""


def test_the_hook_runs_without_any_package():
    result = subprocess.run(["/usr/bin/python3", "-I", "-S", HOOK], input="not json", capture_output=True, text=True)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
