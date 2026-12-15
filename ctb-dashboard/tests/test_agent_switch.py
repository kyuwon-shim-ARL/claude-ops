"""The second agent gets its own pane, in exactly the same checkout."""

import subprocess

import pytest
from ctb_dashboard import server, session_create
from fastapi.testclient import TestClient

AUTH = {"X-CTB-Secret": "agents"}
client = TestClient(server.app)


@pytest.fixture
def panes(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    project = root / "lab"
    wt = project / ".claude" / "worktrees" / "topic"
    (wt / "src").mkdir(parents=True)
    monkeypatch.setenv("CTB_PROJECTS_ROOT", str(root))
    monkeypatch.setattr(server, "_CONTROL_SECRET", "agents")
    records = {"claude_lab": ("", project), "codex_lab_wt_topic": ("", wt / "src")}
    launched = []

    def tmux(argv, **_):
        assert argv[:4] == ["tmux", "display-message", "-p", "-t"]
        assert argv[4].startswith("=") and argv[4].endswith(":")
        name = argv[4][1:-1]
        if name not in records:
            return subprocess.CompletedProcess(argv, 0, "\t\t\n")
        shell, path = records[name]
        return subprocess.CompletedProcess(argv, 0, f"{name}\t{shell}\t{path}\n")

    def launch(name, path):
        launched.append((name, path))
        records[name] = ("", path)

    monkeypatch.setattr(session_create, "_run", tmux)
    monkeypatch.setattr(session_create, "launch_session", launch)
    return records, launched, project, wt


def peer(name, **kwargs):
    return client.post(f"/api/sessions/{name}/peer", headers=AUTH, **kwargs)


def test_reuses_peer_without_restarting_either_agent(panes):
    records, launches, project, _ = panes
    url = "/api/sessions/claude_lab/peer"
    assert client.post(url).status_code == 403
    assert launches == []
    r = peer("claude_lab")
    assert r.status_code == 200, r.text
    assert r.json() == {"session": "codex_lab", "status": "created"}
    assert peer("claude_lab").json() == {"session": "codex_lab", "status": "exists"}
    assert peer("codex_lab").json() == {"session": "claude_lab", "status": "exists"}
    assert launches == [("codex_lab", project)]
    assert records["claude_lab"] == ("", project)


def test_subfolder_of_worktree_is_paired_at_the_worktree_root(panes):
    _, launches, _, wt = panes
    assert peer("codex_lab_wt_topic").status_code == 200
    assert launches == [("claude_lab_wt_topic", wt)]


def test_no_shell_wrong_directory_prefix_or_creation_of_missing_checkout(panes, tmp_path):
    records, launches, project, wt = panes
    records["codex_lab"] = ("1", project)
    assert peer("claude_lab").status_code == 409
    assert peer("codex_lab").status_code == 409
    records["codex_lab"] = ("", wt)
    assert peer("claude_lab").status_code == 409
    records["codex_lab"] = ("", tmp_path)
    assert peer("codex_lab").status_code == 409
    records["codex_lab"] = ("", project / ".claude" / "trash" / "topic")
    records["codex_lab"][1].mkdir(parents=True)
    assert peer("codex_lab").status_code == 409
    records["codex_lab_wt_lost"] = ("", wt.parent / "lost")
    assert peer("codex_lab_wt_lost").status_code == 409
    assert not (wt.parent / "lost").exists()
    assert peer("claude_la").status_code == 404
    for name in ["foo", "claude_lab:0", "claude-multi-monitor"]:
        assert peer(name).status_code == 422
    assert not launches
