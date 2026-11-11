"""codex_hook.py: the script Codex runs on its lifecycle events.

Run as a subprocess with the system python, exactly as Codex does
(`python3 -I -S <file>`): the script must work with no site-packages and no
import of this package.
"""

import fcntl
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import ctb_dashboard

HOOK = Path(ctb_dashboard.__file__).parent / "codex_hook.py"
PANE = "%77"


def _run(tmp_path, event, turn_id="t1", pane=PANE, stdin=None):
    env = {k: v for k, v in os.environ.items() if k != "TMUX_PANE"}
    env["CTB_CODEX_HOOK_DIR"] = str(tmp_path)
    if pane:
        env["TMUX_PANE"] = pane
    payload = stdin if stdin is not None else json.dumps(
        {"hook_event_name": event, "session_id": "s1",
         **({"turn_id": turn_id} if turn_id else {})})
    return subprocess.run(["/usr/bin/python3", "-I", "-S", str(HOOK)], input=payload,
                          capture_output=True, text=True, env=env, timeout=20)


def _files(tmp_path):
    return sorted(tmp_path.glob("77.*.json"))


def _state(tmp_path):
    """The one state file; the hook's parent here is this pytest process."""
    (path,) = _files(tmp_path)
    assert path.name == f"77.{os.getpid()}.json"
    return json.loads(path.read_text())


@pytest.mark.parametrize("event,state", [
    ("UserPromptSubmit", "working"), ("PreToolUse", "working"),
    ("PostToolUse", "working"), ("PermissionRequest", "waiting"),
    ("Stop", "idle"), ("Interrupt", "idle"),
])
def test_each_event_maps_to_a_state(tmp_path, event, state):
    r = _run(tmp_path, event)
    assert r.returncode == 0 and r.stdout == ""
    assert _state(tmp_path)["state"] == state


def test_session_start_is_idle_without_a_turn(tmp_path):
    _run(tmp_path, "SessionStart", turn_id=None)
    assert _state(tmp_path)["state"] == "idle"


def test_session_end_deletes_the_state(tmp_path):
    _run(tmp_path, "UserPromptSubmit")
    _run(tmp_path, "SessionEnd", turn_id=None)
    assert _files(tmp_path) == []


def test_session_end_leaves_another_codex_in_the_same_pane_alone(tmp_path):
    """A nested `codex exec` ending must not erase the outer session's state."""
    other = tmp_path / "77.424242.json"
    other.write_text("{}")
    _run(tmp_path, "UserPromptSubmit")
    _run(tmp_path, "SessionEnd", turn_id=None)
    assert _files(tmp_path) == [other]


def test_the_record_carries_what_the_reader_needs(tmp_path):
    _run(tmp_path, "UserPromptSubmit")
    _run(tmp_path, "Stop")
    rec = _state(tmp_path)
    assert rec["event"] == "Stop" and rec["turn_id"] == "t1" and rec["session_id"] == "s1"
    assert isinstance(rec["pid"], int) and rec["t"] > 0
    assert rec["last_stop_t"] == rec["t"]


def test_interrupt_is_not_a_completion(tmp_path):
    _run(tmp_path, "UserPromptSubmit")
    _run(tmp_path, "Interrupt")
    assert _state(tmp_path).get("last_stop_t") is None


def test_no_pane_means_nothing_is_written(tmp_path):
    r = _run(tmp_path, "UserPromptSubmit", pane=None)
    assert r.returncode == 0 and r.stdout == ""
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("stdin", ["", "not json", "[1, 2]", "null"])
def test_garbage_input_is_swallowed(tmp_path, stdin):
    r = _run(tmp_path, "x", stdin=stdin)
    assert r.returncode == 0 and r.stdout == ""


def test_a_late_working_event_of_an_interrupted_turn_is_dropped(tmp_path):
    """Codex runs hooks concurrently: PostToolUse of a turn can land after its
    Interrupt. Honouring it would pin the card on WORKING for good."""
    _run(tmp_path, "PreToolUse", turn_id="A")
    _run(tmp_path, "Interrupt", turn_id="A")
    _run(tmp_path, "PostToolUse", turn_id="A")
    assert _state(tmp_path)["state"] == "idle"
    # ... while the next turn is unaffected.
    _run(tmp_path, "UserPromptSubmit", turn_id="B")
    assert _state(tmp_path)["state"] == "working"


def test_a_working_event_without_a_turn_is_ignored(tmp_path):
    _run(tmp_path, "PreToolUse", turn_id=None)
    assert _files(tmp_path) == []


def test_concurrent_hooks_never_leave_a_torn_file(tmp_path):
    events = ["PreToolUse", "PostToolUse", "PermissionRequest", "Stop"] * 5
    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(lambda e: _run(tmp_path, e), events))
    assert all(r.returncode == 0 for r in results)
    assert _state(tmp_path)["state"] in ("working", "waiting", "idle")
    # An ended turn can never be resurrected whatever the interleaving.
    _run(tmp_path, "Stop", turn_id="Z")
    _run(tmp_path, "PreToolUse", turn_id="Z")
    assert _state(tmp_path)["state"] == "idle"


def test_session_start_sweeps_old_files_of_dead_processes(tmp_path):
    dead = subprocess.Popen(["true"])
    dead.wait()
    old = time.time() - 2 * 86400
    stale = tmp_path / f"77.{dead.pid}.json"
    stale.write_text("{}")
    os.utime(stale, (old, old))
    alive_but_old = tmp_path / f"77.{os.getpid()}.json"
    alive_but_old.write_text("{}")
    os.utime(alive_but_old, (old, old))
    young_dead = tmp_path / f"78.{dead.pid}.json"
    young_dead.write_text("{}")
    _run(tmp_path, "SessionStart", turn_id=None)
    assert not stale.exists()
    assert young_dead.exists(), "only files older than a day go"
    assert json.loads(alive_but_old.read_text())["event"] == "SessionStart"


def test_a_held_lock_costs_a_moment_not_a_hang(tmp_path):
    """Codex waits for the hook; losing one update beats stalling the agent."""
    lock = open(tmp_path / f"77.{os.getpid()}.lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        started = time.monotonic()
        r = _run(tmp_path, "UserPromptSubmit")
        assert time.monotonic() - started < 3
    finally:
        lock.close()
    assert r.returncode == 0 and r.stdout == ""
    assert _files(tmp_path) == []


def test_the_state_file_is_found_by_the_dashboards_own_reader(tmp_path):
    """Round trip with nothing stubbed: the filename the hook writes is the one
    the reader derives from the pid it finds in the pane."""
    from ctb_dashboard.codex_state import hook_state_path, read_hook_state
    _run(tmp_path, "UserPromptSubmit")
    _run(tmp_path, "Stop")
    hook = read_hook_state(hook_state_path(PANE, os.getpid(), str(tmp_path)))
    assert hook is not None and hook.state == "idle" and hook.completed
    assert read_hook_state(hook_state_path(PANE, os.getpid() + 1, str(tmp_path))) is None


def _deployed_command():
    cfg = json.loads((HOOK.parents[3] / "deploy" / "codex-hooks.json").read_text())["hooks"]
    return cfg["Stop"][0]["hooks"][0]["command"]


def test_a_missing_hook_file_cannot_block_codex(tmp_path):
    """python3 on a missing file exits 2, which Codex reads as "block". The
    deployed command goes through a shell, so it must swallow that."""
    command = _deployed_command().replace(
        "/home/kyuwon/.claude-ops/bin/codex_hook.py", str(tmp_path / "gone.py"))
    assert "gone.py" in command
    r = subprocess.run(["sh", "-c", command], input="{}", capture_output=True,
                       text=True, timeout=20)
    assert r.returncode == 0 and r.stdout == ""


def test_the_installer_refuses_to_clobber_a_different_hooks_file(tmp_path):
    """Run against a scratch HOME, never the real one."""
    installer = HOOK.parents[3] / "deploy" / "install-codex-hooks.sh"
    env = {**os.environ, "HOME": str(tmp_path)}
    (tmp_path / ".codex").mkdir()
    mine = tmp_path / ".codex" / "hooks.json"
    mine.write_text('{"hooks": {}}')
    r = subprocess.run(["bash", str(installer)], env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode != 0 and mine.read_text() == '{"hooks": {}}'
    assert not (tmp_path / ".claude-ops" / "bin" / "codex_hook.py").exists()

    r = subprocess.run(["bash", str(installer), "--force"], env=env,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    deployed = tmp_path / ".claude-ops" / "bin" / "codex_hook.py"
    assert deployed.read_bytes() == HOOK.read_bytes()
    assert os.stat(deployed).st_mode & 0o777 == 0o755
    assert str(deployed) in mine.read_text()
    assert "Trust all and continue" in r.stdout

    again = subprocess.run(["bash", str(installer)], env=env, capture_output=True, text=True, timeout=30)
    assert again.returncode == 0, "re-running with identical content is not a clobber"


def test_the_deployed_command_lives_outside_the_checkout():
    assert "/home/kyuwon/.claude-ops/bin/codex_hook.py" in _deployed_command()


def test_the_deploy_file_registers_exactly_the_events_the_script_maps():
    """Codex clamps Interrupt and SessionEnd to 3s, so every hook asks for 3."""
    cfg = json.loads((HOOK.parents[3] / "deploy" / "codex-hooks.json").read_text())["hooks"]
    assert set(cfg) == {"SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest",
                        "PostToolUse", "Stop", "Interrupt", "SessionEnd"}
    for groups in cfg.values():
        (hook,) = groups[0]["hooks"]
        assert hook["timeout"] == 3
        assert hook["command"] == _deployed_command()


def test_the_codex_pid_is_found_through_the_shell_codex_puts_between(tmp_path):
    """The deployed command runs under `sh -c ... || true`, so the hook's own
    parent is a shell and the Codex binary is one level up."""
    fake = tmp_path / "bin" / "codex"
    fake.parent.mkdir()
    fake.symlink_to("/usr/bin/python3")
    state = tmp_path / "state"
    env = {**os.environ, "TMUX_PANE": PANE, "CTB_CODEX_HOOK_DIR": str(state)}
    script = (
        "import subprocess, sys, os;"
        "cmd = '/usr/bin/python3 -I -S %s 2>/dev/null || true' % sys.argv[1];"
        "subprocess.run(['sh', '-c', cmd], input=b'{\"hook_event_name\": \"UserPromptSubmit\", "
        "\"turn_id\": \"t\"}', env=os.environ);"
        "print(os.getpid())"
    )
    out = subprocess.run([str(fake), "-c", script, str(HOOK)], env=env,
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    codex_pid = out.stdout.strip()
    assert [p.name for p in state.glob("*.json")] == [f"77.{codex_pid}.json"]
