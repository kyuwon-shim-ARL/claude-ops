"""Codex CLI sessions beside Claude Code ones (phase 1: see and drive them).

Every screen here is a real capture of codex-cli 0.167.0 in a tmux pane
(tests/fixtures/codex/). Codex draws no ───── rules around its input, marks the
input line with '›', and keeps that input box on screen WHILE it works -- so
'is there an input box' says nothing about idle, and the only working signal is
the "Working (12s • esc to interrupt)" status line.
"""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import ctb_dashboard.server as _srv
from ctb_dashboard import session_input as si
from ctb_dashboard.sessions import agent_of, get_all_claude_sessions
from ctb_dashboard.state_detector import SessionState, SessionStateAnalyzer

FIX = Path(__file__).parent / "fixtures" / "codex"


def fixture(name: str) -> str:
    return (FIX / name).read_text()


# --- discovery -------------------------------------------------------------

def test_agent_is_told_from_the_session_name():
    assert agent_of("claude_demo") == "claude"
    assert agent_of("codex_demo") == "codex"
    assert agent_of("codex") == "codex"
    # Not a prefix match on arbitrary words, and never raises on odd input.
    assert agent_of("notcodex") == "claude"
    assert agent_of("") == "claude"


def test_codex_sessions_are_listed_beside_claude_ones():
    out = "claude_a\ncodex_b\nnotes\nclaude-multi-monitor\nclaude-telegram-bridge\n"
    done = subprocess.CompletedProcess(args="", returncode=0, stdout=out, stderr="")
    with patch("subprocess.run", return_value=done):
        assert get_all_claude_sessions(sort_by_mtime=False) == ["claude_a", "codex_b"]


def test_poll_entries_carry_the_agent(monkeypatch):
    monkeypatch.setattr(_srv, "get_all_claude_sessions", lambda: ["claude_a", "codex_b"])
    monkeypatch.setattr(_srv, "get_sessions_activity", lambda: {})
    monkeypatch.setattr(_srv, "load_context_by_tmux_session", lambda: {})
    monkeypatch.setattr(_srv, "shell_sessions", lambda *a, **k: set())
    monkeypatch.setattr(_srv, "get_session_path", lambda name: f"/tmp/{name}")
    monkeypatch.setattr(_srv, "_probe_session",
                        lambda name: (name, "idle", f"/tmp/{name}", None, None, "",
                                      None, None, None, "", "", "screen"))
    by_name = {s["name"]: s for s in _srv._poll_sessions()["sessions"]}
    assert by_name["claude_a"]["agent"] == "claude"
    assert by_name["codex_b"]["agent"] == "codex"


def test_probing_a_codex_pane_does_not_borrow_claude_context(monkeypatch):
    """work_context is read from Claude Code's transcript for the pane's cwd; a
    codex session in the same directory must not inherit another agent's."""
    analyzer = SessionStateAnalyzer()
    screen = fixture("working_2.txt")
    monkeypatch.setattr(analyzer, "get_screen_content", lambda *a, **k: screen)
    monkeypatch.setattr(_srv, "_state_analyzer", analyzer)
    monkeypatch.setattr(_srv, "get_session_path", lambda name: "/tmp/x")
    called = []
    monkeypatch.setattr(analyzer, "extract_work_context",
                        lambda path: called.append(path) or "claude things")
    entry = _srv._probe_session("codex_probe")
    assert entry[1] == "working"
    assert called == []
    assert not entry[5]              # work_context
    assert entry[3] is None          # context_percent: nothing to read yet


# --- state detection -------------------------------------------------------

@pytest.mark.parametrize("name,expected", [
    ("idle_fresh.txt", SessionState.IDLE),
    ("idle_after_turn.txt", SessionState.IDLE),
    ("interrupted_idle.txt", SessionState.IDLE),
    ("working_1.txt", SessionState.WORKING),
    ("working_2.txt", SessionState.WORKING),
    ("approval_command.txt", SessionState.WAITING_INPUT),
    ("trust_prompt.txt", SessionState.WAITING_INPUT),
    # Text typed (or pasted) into the box is not work in flight.
    ("multiline_in_box.txt", SessionState.IDLE),
    ("long_paste_in_box.txt", SessionState.IDLE),
    # tui.status_line is user-configured and items drop when the pane is narrow:
    # the footer here has no cwd ("Context 99% left · weekly 99% left · …").
    ("idle_statusline_no_cwd.txt", SessionState.IDLE),
    ("working_statusline_no_cwd.txt", SessionState.WORKING),
    # codex-cli 0.176 rules the box above and below, and the footer sits right
    # under the bottom rule with no blank row. idle_0176_ruled is a real screen
    # (generative-antibiotic-pa, 2026-12-11); the _synth ones are that screen
    # with a status line, or typed text, put in.
    ("idle_0176_ruled.txt", SessionState.IDLE),
    ("working_0176_ruled_synth.txt", SessionState.WORKING),
    ("typed_0176_ruled_synth.txt", SessionState.IDLE),
    # codex-cli 0.176 (2026-12-14): questions queued for the user while the turn
    # runs stay WORKING; the answer view replaces the box and waits on the user.
    ("working_0176_queued_questions.txt", SessionState.WORKING),
    ("question_0176_answering.txt", SessionState.WAITING_INPUT),
])
def test_codex_state_from_a_real_screen(monkeypatch, name, expected):
    analyzer = SessionStateAnalyzer()
    monkeypatch.setattr(analyzer, "get_screen_content",
                        lambda *a, **k: fixture(name))
    assert analyzer.get_state("codex_demo", use_cache=False) == expected


def test_claude_sessions_never_reach_the_codex_rules(monkeypatch):
    """The rule set is picked by agent, not blended."""
    import ctb_dashboard.codex_state as cs
    monkeypatch.setattr(cs, "detect_codex_state",
                        lambda screen: pytest.fail("codex rules ran for a claude session"))
    analyzer = SessionStateAnalyzer()
    monkeypatch.setattr(analyzer, "get_screen_content",
                        lambda *a, **k: fixture("working_2.txt"))
    analyzer.get_state("claude_demo", use_cache=False)


def test_an_old_working_line_in_scrollback_is_not_work():
    """The status line is live, not history: once the turn ends the pane shows
    'Worked for ...' and a stale 'Working' far up must not keep it busy."""
    from ctb_dashboard.codex_state import detect_codex_state
    stale = ("• Working (3s • esc to interrupt)\n" + "\n".join(f"line {i}" for i in range(30))
             + "\n› Ask Codex to do anything\n\n  GPT-6-Astra default · /tmp\n")
    assert detect_codex_state(stale) == SessionState.IDLE


def test_a_reply_that_mentions_the_phrases_is_not_a_prompt():
    from ctb_dashboard.codex_state import detect_codex_state
    chatty = ("• You can press enter to confirm or esc to cancel in most dialogs.\n"
              "  Worked for 3s\n› Ask Codex to do anything\n\n  GPT-6-Astra default · /tmp\n")
    assert detect_codex_state(chatty) == SessionState.IDLE


# --- is codex running in this pane ----------------------------------------

def _ps(rows):
    body = "".join(f"{pid} {ppid} {comm}\n" for pid, ppid, comm in rows)
    return MagicMock(returncode=0, stdout=body, stderr="")


def _pid(pid):
    return MagicMock(returncode=0, stdout=pid + "\n", stderr="")


def test_codex_under_the_pane_is_found():
    """The shim execs node, which spawns the real 'codex' binary: pane command
    reads 'node', the process tree has the answer."""
    rows = [("100", "1", "node"), ("101", "100", "codex")]
    with patch("subprocess.run", side_effect=[_pid("100"), _ps(rows)]):
        assert si.pane_has_codex("codex_demo") is True


def test_a_bare_node_pane_is_not_codex():
    rows = [("100", "1", "node")]
    with patch("subprocess.run", side_effect=[_pid("100"), _ps(rows)]):
        assert si.pane_has_codex("codex_demo") is False


def test_claude_gate_does_not_accept_codex():
    rows = [("100", "1", "bash"), ("101", "100", "codex")]
    with patch("subprocess.run", side_effect=[_pid("100"), _ps(rows)]):
        assert si.pane_has_claude("claude_demo") is False


# --- sending a prompt: where the text sits in Codex's box -----------------

def test_the_codex_box_is_the_last_prompt_line_to_the_foot(monkeypatch):
    monkeypatch.setattr(si, "_capture", lambda name: fixture("multiline_in_box.txt"))
    box = si._box_text("codex_demo")
    assert "firstlineofalongnote" in box and "secondlineofthenote" in box


def test_a_footer_without_a_cwd_is_still_the_footer():
    """The footer is found by where it sits (a blank row under the box, then an
    indented row), not by what it says: with a custom status line or a narrow
    pane it shows no path, and for a moment it is only an Esc hint."""
    from ctb_dashboard import codex_state as cs
    for name in ("idle_statusline_no_cwd.txt", "working_statusline_no_cwd.txt"):
        lines = fixture(name).rstrip().split("\n")
        box = cs.input_index(lines)
        foot = cs.footer_index(lines, box)
        assert foot is not None and "Context" in lines[foot], name
        assert cs._layout_is_live(lines, box), name
    hint = "\u203a Ask Codex to do anything\n\n  esc again to edit previous message\n"
    lines = hint.rstrip().split("\n")
    assert cs.footer_index(lines, 0) == 2 and cs._layout_is_live(lines, 0)


def test_a_dialogs_key_hint_is_not_a_footer(monkeypatch):
    """An approval menu's first row starts with the box marker too; the row under
    it is the dialog's key hint, and reading that as a footer would make the
    menu text look like a draft."""
    from ctb_dashboard import codex_state as cs
    lines = fixture("approval_command.txt").rstrip().split("\n")
    assert cs.footer_index(lines, cs.input_index(lines)) is None
    monkeypatch.setattr(si, "_capture", lambda name: fixture("approval_command.txt"))
    assert si._box_text("codex_demo") is None


def test_a_dead_layout_with_a_shell_prompt_under_it_is_not_live():
    from ctb_dashboard import codex_state as cs
    dead = fixture("working_statusline_no_cwd.txt").rstrip() + "\n[user@host dir]$ \n"
    lines = dead.rstrip().split("\n")
    assert not cs._layout_is_live(lines, cs.input_index(lines))
    assert cs.detect_codex_state(dead) == SessionState.IDLE


def test_a_submitted_prompt_in_the_transcript_is_not_the_box(monkeypatch):
    """After Enter the text is above, as '› list the files...'; the box is the
    placeholder line at the foot."""
    monkeypatch.setattr(si, "_capture", lambda name: fixture("idle_after_turn.txt"))
    assert not si._still_ours(si._box_text("codex_demo"), "summarizethemin")


def test_a_long_paste_is_recognised_as_ours(monkeypatch):
    monkeypatch.setattr(si, "_capture", lambda name: fixture("long_paste_in_box.txt"))
    assert si._still_ours(si._box_text("codex_demo"), "neverappears")


def test_claude_box_reading_is_unchanged(monkeypatch):
    screen = "x\n" + "─" * 40 + "\n❯ hello there\n" + "─" * 40 + "\n"
    monkeypatch.setattr(si, "_capture", lambda name: screen)
    assert si._box_text("claude_demo") == "hellothere"


def test_a_ruled_box_has_its_footer_under_the_bottom_rule():
    """codex-cli 0.176 draws the box between two rules and puts the footer
    straight under the bottom one. Read as "no blank row, so no footer", every
    such session was dead -- cf refused to hand off (codex=DEAD/none)."""
    from ctb_dashboard import codex_state as cs
    for name in ("idle_0176_ruled.txt", "working_0176_ruled_synth.txt", "typed_0176_ruled_synth.txt"):
        lines = fixture(name).rstrip().split("\n")
        box = cs.input_index(lines)
        foot = cs.footer_index(lines, box)
        assert foot is not None and "Context" in lines[foot], name
        assert cs._layout_is_live(lines, box), name
        end = cs.box_end_index(lines, box)
        assert end is not None and end < foot
        assert not any(l.startswith("\u2500") for l in lines[box:end]), name


def test_the_ruled_box_text_leaves_the_rule_out(monkeypatch):
    monkeypatch.setattr(si, "_capture", lambda name: fixture("typed_0176_ruled_synth.txt"))
    assert si._box_text("codex_demo") == "hellotheresecondline"
