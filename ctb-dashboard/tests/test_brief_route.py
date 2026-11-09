"""/api/sessions/{name}/brief: token-gated like /api/stt, because it spends
quota and sends screen content off the machine."""

import asyncio

import pytest
from fastapi.testclient import TestClient

import ctb_dashboard.server as _srv
from ctb_dashboard import brief
from ctb_dashboard.server import app

_SECRET = "control-secret-under-test"
_H = {"X-CTB-Secret": _SECRET}
_URL = "/api/sessions/claude_ops/brief"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(_srv, "_CONTROL_SECRET", _SECRET)
    # Nothing here may reach real tmux, and the shared limiter's window must
    # not make a test's result depend on which ran before it.
    monkeypatch.setattr(_srv, "is_shell_session", lambda name: False)
    monkeypatch.setattr(_srv, "pane_command", lambda name: "claude")
    monkeypatch.setattr(_srv, "pane_has_claude", lambda name: False)
    monkeypatch.setattr(_srv._rate_limiter, "allow", lambda: True)
    monkeypatch.setattr(_srv, "_screen_for_brief", lambda name: "a screen")
    monkeypatch.setattr(brief, "summarize", lambda screen: "끝났습니다.")
    return TestClient(app)


def test_without_token_is_rejected(client):
    assert client.post(_URL).status_code == 403


def test_bad_name_is_422(client):
    assert client.post("/api/sessions/a%20b/brief", headers=_H).status_code == 422


def test_shell_session_is_refused(client, monkeypatch):
    # A shell screen can hold a password mid-typing; it must not leave the box.
    monkeypatch.setattr(_srv, "is_shell_session", lambda name: True)
    monkeypatch.setattr(brief, "summarize", lambda s: pytest.fail("shell screen was sent"))
    r = client.post(_URL, headers=_H)
    assert r.status_code == 422
    assert "shell" in r.json()["detail"].lower()


def test_returns_the_text(client):
    r = client.post(_URL, headers=_H)
    assert r.status_code == 200
    assert r.json() == {"text": "끝났습니다."}


def test_summarizer_receives_the_screen(client, monkeypatch):
    seen = {}
    monkeypatch.setattr(brief, "summarize", lambda s: seen.setdefault("s", s) and "ok")
    client.post(_URL, headers=_H)
    assert seen["s"] == "a screen"


def test_brief_error_is_502(client, monkeypatch):
    def boom(screen):
        raise brief.BriefError("claude exited 1")
    monkeypatch.setattr(brief, "summarize", boom)
    assert client.post(_URL, headers=_H).status_code == 502


def test_unmarked_bash_pane_is_refused(client, monkeypatch):
    # A hand-started bash session carries no @ctb_shell mark; its pane command
    # is what gives it away.
    monkeypatch.setattr(_srv, "pane_command", lambda name: "bash")
    monkeypatch.setattr(brief, "summarize", lambda s: pytest.fail("bash screen was sent"))
    assert client.post(_URL, headers=_H).status_code == 422


def test_claude_launched_from_bash_is_allowed(client, monkeypatch):
    monkeypatch.setattr(_srv, "pane_command", lambda name: "bash")
    monkeypatch.setattr(_srv, "pane_has_claude", lambda name: True)
    assert client.post(_URL, headers=_H).status_code == 200


@pytest.mark.parametrize("cmd", ["node", "vim", "mysql", "python3", "less"])
def test_a_non_agent_program_in_the_pane_is_refused(client, monkeypatch, cmd):
    # The gate is positive: a node REPL or a mysql prompt is not a shell, but its
    # screen is no more fit to leave the machine than a shell's.
    monkeypatch.setattr(_srv, "pane_command", lambda name: cmd)
    monkeypatch.setattr(brief, "summarize", lambda s: pytest.fail(f"{cmd} screen was sent"))
    assert client.post(_URL, headers=_H).status_code == 422


def test_codex_pane_is_allowed_by_its_process_tree(client, monkeypatch):
    # The npm shim makes the pane command 'node'; only the tree says codex.
    monkeypatch.setattr(_srv, "pane_command", lambda name: "node")
    monkeypatch.setattr(_srv, "pane_has_codex", lambda name: True)
    assert client.post("/api/sessions/codex_ops/brief", headers=_H).status_code == 200


def test_a_pane_command_of_codex_or_claude_is_allowed(client, monkeypatch):
    for cmd in ("codex", "claude"):
        monkeypatch.setattr(_srv, "pane_command", lambda name, c=cmd: c)
        assert client.post(_URL, headers=_H).status_code == 200


def test_tmux_failure_is_refused(client, monkeypatch):
    # Fail closed: not knowing what the pane is must not mean "send it".
    monkeypatch.setattr(_srv, "pane_command", lambda name: None)
    monkeypatch.setattr(brief, "summarize", lambda s: pytest.fail("unknown pane was sent"))
    assert client.post(_URL, headers=_H).status_code == 422


def test_second_brief_while_one_runs_is_429(client, monkeypatch):
    monkeypatch.setattr(_srv, "_brief_gate", asyncio.Semaphore(0))
    monkeypatch.setattr(brief, "summarize", lambda s: pytest.fail("ran concurrently"))
    r = client.post(_URL, headers=_H)
    assert r.status_code == 429
    assert "already running" in r.json()["detail"]


def test_gate_is_released_after_a_failure(client, monkeypatch):
    def boom(screen):
        raise brief.BriefError("x")
    monkeypatch.setattr(brief, "summarize", boom)
    assert client.post(_URL, headers=_H).status_code == 502
    monkeypatch.setattr(brief, "summarize", lambda s: "ok")
    assert client.post(_URL, headers=_H).status_code == 200


def test_summarize_runs_off_the_event_loop(client, monkeypatch):
    def fake(screen):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        return "ok"
    monkeypatch.setattr(brief, "summarize", fake)
    assert client.post(_URL, headers=_H).status_code == 200


def test_cli_stderr_is_not_returned(client, monkeypatch):
    def boom(screen):
        raise brief.BriefError("claude exited 1: secret-ish stderr")
    monkeypatch.setattr(brief, "summarize", boom)
    r = client.post(_URL, headers=_H)
    assert r.status_code == 502
    assert "secret-ish" not in r.text
