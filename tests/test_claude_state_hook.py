"""claude_state_hook.py: Claude Code hook payload in, one per-pane state file out."""

import json
import os
import subprocess
import sys
import time

import pytest

HOOK = os.path.join(os.path.dirname(__file__), "..", "claude_ctb", "hooks", "claude_state_hook.py")


def run_hook(payload, state_dir, pane="%42", raw=None, launcher=None):
    """Run the hook the way Claude does (through a shell), return (rc, stdout, stderr)."""
    env = {k: v for k, v in os.environ.items() if k != "TMUX_PANE"}
    env["CTB_CLAUDE_HOOK_DIR"] = str(state_dir)
    if pane is not None:
        env["TMUX_PANE"] = pane
    data = raw if raw is not None else json.dumps(payload)
    cmd = f"{sys.executable} -I -S {HOOK} || true"
    argv = [launcher or "/bin/sh", "-c", cmd]
    p = subprocess.run(argv, input=data, capture_output=True, text=True, env=env, timeout=10)
    return p.returncode, p.stdout, p.stderr


def files(state_dir):
    return sorted(f for f in os.listdir(state_dir) if f.endswith(".json"))


def record(state_dir):
    (name,) = files(state_dir)
    with open(os.path.join(state_dir, name)) as f:
        return name, json.load(f)


def prompt(text, sid="s1"):
    return {"hook_event_name": "UserPromptSubmit", "session_id": sid, "prompt": text,
            "cwd": "/x", "transcript_path": "/t.jsonl"}


def stop(bg=(), crons=(), active=False, drop=()):
    p = {"hook_event_name": "Stop", "session_id": "s1", "stop_hook_active": active,
         "background_tasks": list(bg), "session_crons": list(crons),
         "last_assistant_message": "done", "cwd": "/x", "transcript_path": "/t.jsonl"}
    for k in drop:
        p.pop(k)
    return p


def test_prompt_writes_a_file_named_for_pane_and_pid(tmp_path):
    rc, out, err = run_hook(prompt("fix the bug"), tmp_path)
    assert (rc, out) == (0, "")
    name, rec = record(tmp_path)
    # Run through `sh -c` from this test process: no claude ancestor, so the
    # hook falls back to the shell's parent -- this process.
    assert name == "42.%d.json" % os.getpid()
    assert rec["pid"] == os.getpid()
    assert rec["event"] == "UserPromptSubmit"
    assert rec["start_origin"] == "human"
    assert rec["session_id"] == "s1"
    assert rec["last_start_t"] == rec["t"]
    assert rec["last_human_t"] == rec["t"]
    assert rec["last_stop_t"] is None


def test_the_claude_ancestor_names_the_file(tmp_path):
    # A shell whose process name is "claude" stands in for Claude Code.
    fake = tmp_path / "bin" / "claude"
    fake.parent.mkdir()
    fake.symlink_to("/bin/sh")
    state = tmp_path / "state"
    pidfile = tmp_path / "pid"
    env = dict(os.environ, CTB_CLAUDE_HOOK_DIR=str(state), TMUX_PANE="%7")
    # `timeout` sits between: the fallback (parent unless it is a shell) would
    # name timeout's pid, so only the name check finds the claude grandparent.
    cmd = f"echo $$ > {pidfile}; timeout 5 {sys.executable} -I -S {HOOK} || true"
    subprocess.run([str(fake), "-c", cmd], input=json.dumps(prompt("hi")),
                   capture_output=True, text=True, env=env, timeout=10, check=True)
    claude_pid = int(pidfile.read_text())
    assert files(state) == ["7.%d.json" % claude_pid]


@pytest.mark.parametrize("text,origin", [
    ("please refactor", "human"),
    ("<task-notification>\n<task-id>b1</task-id>", "task-notification"),
    ("  <task-notification><status>completed</status>", "task-notification"),
    ('<channel source="peer">hello</channel>', "other-auto"),
    ("<teammate-message from=x>hi</teammate-message>", "other-auto"),
    ("<scheduled-task>run report</scheduled-task>", "other-auto"),
    ("<b>bold</b> is html", "human"),
])
def test_prompt_origin_is_classified(tmp_path, text, origin):
    run_hook(prompt(text), tmp_path)
    _, rec = record(tmp_path)
    assert rec["start_origin"] == origin


def test_an_automatic_prompt_does_not_move_last_human_t(tmp_path):
    run_hook(prompt("go"), tmp_path)
    _, first = record(tmp_path)
    run_hook(prompt("<task-notification>x"), tmp_path)
    _, rec = record(tmp_path)
    assert rec["last_human_t"] == first["last_human_t"]
    assert rec["last_start_t"] > first["last_start_t"]


def test_plain_stop(tmp_path):
    run_hook(prompt("go"), tmp_path)
    run_hook(stop(), tmp_path)
    _, rec = record(tmp_path)
    assert rec["event"] == "Stop"
    assert rec["last_stop_t"] == rec["t"]
    assert rec["last_start_t"] < rec["last_stop_t"]
    assert rec["stop_hook_active"] is False
    assert (rec["bg_present"], rec["bg_count"], rec["bg"]) == (True, 0, [])
    assert (rec["crons_present"], rec["crons_count"]) == (True, 0)
    assert rec["pending_since_t"] is None


def test_stop_with_background_tasks(tmp_path):
    bg = [{"id": "b1", "type": "shell", "status": "running", "description": "npm test " * 30},
          {"id": "b2", "type": "agent", "status": "running", "description": "explore"}]
    run_hook(stop(bg=bg, crons=[{"id": "c"}]), tmp_path)
    _, rec = record(tmp_path)
    assert rec["bg_count"] == 2 and rec["crons_count"] == 1
    assert rec["bg"][0]["type"] == "shell"
    assert len(rec["bg"][0]["description"]) <= 80
    assert rec["bg"][1] == {"type": "agent", "description": "explore"}
    assert rec["pending_since_t"] == rec["t"]


def test_pending_since_survives_wakeups_and_clears_on_a_clean_stop(tmp_path):
    bg = [{"type": "shell", "status": "running", "description": "x"}]
    run_hook(stop(bg=bg), tmp_path)
    _, first = record(tmp_path)
    run_hook(prompt("<task-notification>x"), tmp_path)
    run_hook(stop(bg=bg), tmp_path)
    _, rec = record(tmp_path)
    assert rec["pending_since_t"] == first["pending_since_t"]
    run_hook(stop(), tmp_path)
    _, rec = record(tmp_path)
    assert rec["pending_since_t"] is None


def test_a_human_prompt_clears_pending_since(tmp_path):
    run_hook(stop(bg=[{"type": "shell"}]), tmp_path)
    run_hook(prompt("what now"), tmp_path)
    _, rec = record(tmp_path)
    assert rec["pending_since_t"] is None


def test_absent_keys_are_recorded_as_unknown(tmp_path):
    run_hook(stop(drop=("background_tasks", "session_crons")), tmp_path)
    _, rec = record(tmp_path)
    assert rec["bg_present"] is False and rec["crons_present"] is False
    assert rec["bg_count"] is None and rec["crons_count"] is None


def test_stop_hook_active_is_recorded(tmp_path):
    run_hook(stop(active=True), tmp_path)
    _, rec = record(tmp_path)
    assert rec["stop_hook_active"] is True


def test_no_tmux_pane_writes_nothing(tmp_path):
    rc, out, err = run_hook(prompt("go"), tmp_path, pane=None)
    assert (rc, out, err) == (0, "", "")
    assert files(tmp_path) == []


@pytest.mark.parametrize("raw", ["", "not json", "[1,2]", '{"hook_event_name": 5}', "\x00\xff"])
def test_garbage_stdin_exits_0_silently(tmp_path, raw):
    rc, out, err = run_hook(None, tmp_path, raw=raw)
    assert (rc, out, err) == (0, "", "")


def test_an_unhandled_event_writes_nothing(tmp_path):
    rc, out, _ = run_hook({"hook_event_name": "PreToolUse", "session_id": "s"}, tmp_path)
    assert (rc, out) == (0, "")
    assert files(tmp_path) == []


def test_unwritable_state_dir_exits_0_silently(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    rc, out, err = run_hook(prompt("go"), blocker / "sub")
    assert (rc, out, err) == (0, "", "")


def test_the_write_is_atomic_no_temp_files_left(tmp_path):
    for _ in range(3):
        run_hook(prompt("go"), tmp_path)
        run_hook(stop(), tmp_path)
    assert [f for f in os.listdir(tmp_path) if not f.endswith((".json", ".lock"))] == []
    assert len(files(tmp_path)) == 1


def test_a_corrupt_previous_file_is_replaced(tmp_path):
    run_hook(prompt("go"), tmp_path)
    name, _ = record(tmp_path)
    (tmp_path / name).write_text("{not json")
    run_hook(stop(), tmp_path)
    _, rec = record(tmp_path)
    assert rec["event"] == "Stop"


def test_stale_temp_files_are_swept(tmp_path):
    # (7) A hook killed by its timeout mid-write leaves its temp file behind.
    old = tmp_path / "tmpdead.tmp"
    old.write_text("{")
    fresh = tmp_path / "tmpfresh.tmp"
    fresh.write_text("{")
    t = time.time() - 2 * 86400
    os.utime(old, (t, t))
    run_hook(prompt("go"), tmp_path)        # a new state file triggers the sweep
    assert not old.exists()
    assert fresh.exists()
