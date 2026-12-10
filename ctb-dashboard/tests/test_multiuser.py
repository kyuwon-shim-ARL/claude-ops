"""Several Linux users on one server, each with their own clone.

Nothing the dashboard writes or reads may live in a place a second user would
collide on: a fixed /tmp name belongs to whoever created it first.
"""

import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from ctb_dashboard import brief, server

REPO = Path(__file__).resolve().parents[2]
INSTALL = REPO / "deploy" / "install-dashboard.sh"
FIREWALL = REPO / "deploy" / "firewall-8420.sh"


# --- focus signal / legacy paths -------------------------------------------

def test_focus_signal_lives_in_the_state_dir_not_tmp():
    # conftest redirects the attribute for every test, so read the source default.
    src = (Path(server.__file__)).read_text()
    assert '"/tmp/ctb-focus-signal.json"' not in src
    assert server._focus_signal_default().startswith(server._STATE_DIR + os.sep)


def test_state_dir_follows_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CTB_STATE_DIR", raising=False)
    import importlib
    mod = importlib.reload(server)
    try:
        assert mod._focus_signal_default() == str(tmp_path / ".claude-ops" / "focus-signal.json")
    finally:
        monkeypatch.undo()
        importlib.reload(server)


def test_focus_signal_write_creates_the_state_dir(monkeypatch, tmp_path):
    path = tmp_path / "fresh" / "focus-signal.json"
    monkeypatch.setattr(server, "_FOCUS_SIGNAL_PATH", str(path))
    server._write_focus_signal("s1")
    assert '"s1"' in path.read_text()


def _fake_stat(monkeypatch, uid):
    real = os.stat

    def stat(p, *a, **k):
        r = real(p, *a, **k)
        return os.stat_result((r.st_mode, r.st_ino, r.st_dev, r.st_nlink,
                               uid, r.st_gid, r.st_size, r.st_atime,
                               r.st_mtime, r.st_ctime))
    monkeypatch.setattr(server.os, "stat", stat)


def test_legacy_file_of_another_uid_is_ignored(monkeypatch, tmp_path):
    f = tmp_path / "legacy.json"
    f.write_text('{"Q1":["x"],"Q2":[],"Q3":[],"Q4":[]}')
    _fake_stat(monkeypatch, os.getuid() + 1)
    assert server._read_legacy_pinned(str(f)) is None
    assert server._legacy_is_mine(str(f)) is False


def test_legacy_file_of_my_uid_is_read(monkeypatch, tmp_path):
    f = tmp_path / "legacy.json"
    f.write_text('{"Q1":["x"],"Q2":[],"Q3":[],"Q4":[]}')
    assert server._read_legacy_pinned(str(f))["Q1"] == ["x"]


def test_legacy_timestamps_of_another_uid_are_ignored(monkeypatch, tmp_path):
    f = tmp_path / "ts.json"
    f.write_text('{"a": %f}' % (time.time()))
    monkeypatch.setattr(server, "_TS_PERSIST_PATH", str(tmp_path / "missing.json"))
    monkeypatch.setattr(server, "_LEGACY_TS_PATH", str(f))
    assert server._load_timestamps() != {}
    _fake_stat(monkeypatch, os.getuid() + 1)
    assert server._load_timestamps() == {}


# --- brief fallback ---------------------------------------------------------

def test_brief_fallback_is_under_the_current_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(brief.shutil, "which", lambda name: None)
    assert brief._binary() == str(tmp_path / ".npm-global" / "bin" / "claude")


def test_brief_prefers_claude_on_path(monkeypatch):
    monkeypatch.setattr(brief.shutil, "which", lambda name: "/opt/x/claude")
    assert brief._binary() == "/opt/x/claude"


def test_no_user_name_hardcoded_in_dashboard_sources():
    root = Path(server.__file__).parent
    bad = [p.name for p in root.glob("*.py") if "/home/kyuwon" in p.read_text()]
    assert bad == []


# --- port -------------------------------------------------------------------

def test_port_in_use_message_names_the_knob():
    msg = server.port_in_use_message(8420)
    assert "CTB_BIND_PORT" in msg and "8420" in msg


def test_run_server_exits_clearly_when_the_port_is_taken(monkeypatch, caplog):
    monkeypatch.setattr(server.shutil, "which", lambda n: "/usr/bin/tmux")
    monkeypatch.setattr(server, "_kill_previous_on_port", lambda p: None)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        with pytest.raises(SystemExit) as e:
            server.run_server("127.0.0.1", port)
    assert e.value.code == 78
    assert "CTB_BIND_PORT" in caplog.text


def test_previous_dashboard_of_another_uid_is_not_even_tried(monkeypatch):
    killed = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="999\n", stderr=""))
    monkeypatch.setattr(server, "_cmdline", lambda pid: "/x/bin/ctb-dashboard")
    monkeypatch.setattr(server, "_pid_uid", lambda pid: os.getuid() + 1)
    monkeypatch.setattr(server.os, "kill", lambda pid, sig: killed.append(pid))
    server._kill_previous_on_port(8420)
    assert killed == []


# --- firewall script --------------------------------------------------------

def _run_firewall(args, env_extra, tmp_path):
    empty = tmp_path / "empty-bin"
    empty.mkdir(exist_ok=True)
    env = {"PATH": str(empty), "HOME": str(tmp_path), **env_extra}
    return subprocess.run(["/bin/bash", str(FIREWALL), *args], env=env,
                          capture_output=True, text=True)


def test_firewall_script_defaults_to_8420(tmp_path):
    r = _run_firewall([], {}, tmp_path)
    assert "8420" in r.stdout


def test_firewall_script_takes_a_port_argument(tmp_path):
    r = _run_firewall(["8431"], {}, tmp_path)
    assert "8431" in r.stdout and "8420" not in r.stdout


def test_firewall_script_takes_the_port_from_env(tmp_path):
    r = _run_firewall([], {"CTB_BIND_PORT": "8432"}, tmp_path)
    assert "8432" in r.stdout


# --- install script ---------------------------------------------------------

def _clone_with_script(tmp_path):
    clone = tmp_path / "clone"
    (clone / "deploy").mkdir(parents=True)
    (clone / "ctb-dashboard").mkdir()
    shutil.copy(INSTALL, clone / "deploy" / "install-dashboard.sh")
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "uv").write_text("#!/bin/sh\n")
    (fake / "uv").chmod(0o755)
    # A systemctl that only leaves a marker: proves whether the script called it.
    (fake / "systemctl").write_text(f"#!/bin/sh\ntouch {tmp_path}/systemctl-called\n")
    (fake / "systemctl").chmod(0o755)
    return clone, fake


def _install(tmp_path, *args, port=None):
    clone, fake = _clone_with_script(tmp_path)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {"PATH": f"{fake}:/usr/bin:/bin", "HOME": str(home)}
    if port:
        env["CTB_BIND_PORT"] = port
    r = subprocess.run(["bash", str(clone / "deploy" / "install-dashboard.sh"), *args],
                       env=env, capture_output=True, text=True)
    return r, home, clone, fake


def test_install_dry_run_renders_for_this_home_and_writes_nothing(tmp_path):
    r, home, clone, fake = _install(tmp_path, "--dry-run", port="8431")
    assert r.returncode == 0, r.stderr
    assert str(home) in r.stdout
    assert str(clone / "ctb-dashboard") in r.stdout
    assert f"{fake}/uv run ctb-dashboard" in r.stdout
    assert "CTB_BIND_PORT=8431" in r.stdout
    # tmp_path itself embeds the pytest runner's login name; strip it first.
    assert "kyuwon" not in r.stdout.replace(str(tmp_path), "")
    assert not (home / ".config" / "systemd" / "user" / "ctb-dashboard.service").exists()


def test_install_writes_idempotently_and_does_not_enable(tmp_path):
    r, home, clone, fake = _install(tmp_path)
    unit = home / ".config" / "systemd" / "user" / "ctb-dashboard.service"
    assert r.returncode == 0, r.stderr
    first = unit.read_text()
    assert "kyuwon" not in first.replace(str(tmp_path), "")
    r2 = subprocess.run(["bash", str(clone / "deploy" / "install-dashboard.sh")],
                        env={"PATH": f"{fake}:/usr/bin:/bin", "HOME": str(home)},
                        capture_output=True, text=True)
    assert r2.returncode == 0 and unit.read_text() == first
    assert not (tmp_path / "systemctl-called").exists()


def test_install_enable_calls_systemctl(tmp_path):
    r, home, clone, fake = _install(tmp_path, "--enable")
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "systemctl-called").exists()


# --- two users, one box -----------------------------------------------------

def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _tmp_ctb():
    return {p for p in os.listdir("/tmp") if p.startswith("ctb-")}


def test_two_instances_with_different_homes_and_ports(tmp_path):
    before = _tmp_ctb()
    procs = []
    try:
        for i in (1, 2):
            home = tmp_path / f"u{i}"
            home.mkdir()
            (home / "tmux").mkdir()
            port = _free_port()
            env = {
                "PATH": os.environ["PATH"], "HOME": str(home),
                "TMUX_TMPDIR": str(home / "tmux"),
                "CTB_BIND_PORT": str(port), "CTB_BIND_HOST": "127.0.0.1",
                "PYTHONPATH": str(Path(server.__file__).parents[1]),
            }
            p = subprocess.Popen([sys.executable, "-m", "ctb_dashboard.server"], env=env,
                                 cwd=str(home), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            procs.append((p, port, home))
        for p, port, home in procs:
            deadline = time.time() + 30
            ok = False
            while time.time() < deadline and p.poll() is None:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                        ok = r.status == 200
                        break
                except Exception:
                    time.sleep(0.3)
            assert ok, p.stdout.read().decode() if p.poll() is not None else "no answer"
    finally:
        for p, _, _ in procs:
            p.terminate()
        for p, _, _ in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
    assert _tmp_ctb() - before == set()
