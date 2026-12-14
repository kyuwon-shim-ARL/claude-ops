"""Queued Codex questions in the sessions API and the phone push for them."""

from pathlib import Path

import pytest

import ctb_dashboard.server as _srv
from ctb_dashboard.state_detector import SessionState, SessionStateAnalyzer

FIX = Path(__file__).parent / "fixtures" / "codex"
NAMES = ["claude_a", "codex_q"]


@pytest.fixture
def rig(monkeypatch, tmp_path):
    sent = []
    screens = {"codex_q": "", "claude_a": (FIX / "working_0176_queued_questions.txt").read_text()}
    monkeypatch.setattr(_srv, "get_all_claude_sessions", lambda: NAMES)
    monkeypatch.setattr(_srv, "get_sessions_activity", lambda: {})
    monkeypatch.setattr(_srv, "load_context_by_tmux_session", lambda: {})
    monkeypatch.setattr(_srv, "shell_sessions", lambda *a, **k: set())
    monkeypatch.setattr(_srv, "get_session_path", lambda n: "/tmp/x")
    monkeypatch.setattr(_srv, "_probe_session",
                        lambda n: (n, "working", "/tmp/x", None, None, "", None, None, None, "", "",
                                   "screen"))
    monkeypatch.setattr(_srv, "pinned_session_names", lambda: {"codex_q"})
    monkeypatch.setattr(_srv, "_push_unsent_drafts", lambda s: None)
    monkeypatch.setattr(_srv, "_PUSHED_PATH", str(tmp_path / "pushed.json"))
    monkeypatch.setattr(_srv, "_PUSHED_Q_PATH", str(tmp_path / "pushed-q.json"))
    monkeypatch.setattr(_srv, "_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(_srv, "_TS_PERSIST_PATH", str(tmp_path / "ts.json"))
    monkeypatch.setattr(_srv, "_prev_session_timestamps", {})
    monkeypatch.setattr(_srv.push, "notify",
                        lambda name, body, title=None: sent.append((name, title, body)) or 1)
    analyzer = SessionStateAnalyzer()
    monkeypatch.setattr(analyzer, "get_screen_content", lambda n, *a, **k: screens[n])
    monkeypatch.setattr(_srv, "_state_analyzer", analyzer)
    _srv._pushed_questions.clear()

    class R:
        pass
    r = R()
    r.sent, r.screens = sent, screens
    r.poll = lambda: {s["name"]: s for s in _srv._poll_sessions()["sessions"]}
    r.ask = lambda n: r.screens.update(codex_q=_screen(n))
    yield r
    _srv._pushed_questions.clear()


def _screen(n: int) -> str:
    if n == 0:
        return "• working (3s • esc to interrupt)\n" + "─" * 40 + "\n› hi\n" + "─" * 40 + "\n  Context 9% left"
    word = "question" if n == 1 else "questions"
    return ("• working (3s • esc to interrupt)\n\n• Queued follow-up inputs\n  ? %d %s\n"
            "    shift+← to answer\n" % (n, word)
            + "─" * 40 + "\n› hi\n" + "─" * 40 + "\n  Context 9% left")


def test_codex_entry_carries_the_question_count_and_claude_does_not(rig):
    rig.ask(2)
    by = rig.poll()
    assert by["codex_q"]["questions"] == 2
    assert "questions" not in by["claude_a"]      # a claude pane showing the notice is not a codex one


def test_no_notice_is_zero(rig):
    rig.ask(0)
    assert rig.poll()["codex_q"]["questions"] == 0


def test_open_answer_view_keeps_the_total(rig):
    rig.screens["codex_q"] = (FIX / "question_0176_answering.txt").read_text()
    assert rig.poll()["codex_q"]["questions"] == 2


def test_push_is_sent_once_per_rise(rig):
    seq = [(0, 0), (2, 1), (2, 1), (3, 2), (0, 2), (1, 3)]
    for n, pushes in seq:
        rig.ask(n)
        rig.poll()
        assert len(rig.sent) == pushes, (n, rig.sent)
    assert rig.sent[0] == ("codex_q", "❓ q", "질문 2개가 답을 기다립니다")
    assert rig.sent[-1][2] == "질문 1개가 답을 기다립니다"


def test_a_steady_count_survives_a_restart_without_ringing(rig):
    rig.ask(2)
    rig.poll()
    assert len(rig.sent) == 1
    reloaded = _srv._load_pushed_questions()
    assert reloaded == {"codex_q": 2}
    _srv._pushed_questions.clear()
    _srv._pushed_questions.update(reloaded)
    rig.poll()
    assert len(rig.sent) == 1


def test_unpinned_sessions_do_not_push(rig, monkeypatch):
    monkeypatch.setattr(_srv, "pinned_session_names", lambda: set())
    rig.ask(2)
    rig.poll()
    assert rig.sent == []
