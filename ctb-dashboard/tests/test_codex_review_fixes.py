"""Review round on the Codex phase-1 branch: each test pins one finding.

Screens are real captures of codex-cli 0.167.0 (tests/fixtures/codex/); the
synthetic ones are built by editing a capture, never from imagination.
"""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import ctb_dashboard.server as _srv
from ctb_dashboard import session_input as si
from ctb_dashboard import session_restore as sr
from ctb_dashboard.codex_state import detect_codex_state
from ctb_dashboard.session_create import CreateError
from ctb_dashboard.sessions import agent_of, get_all_claude_sessions
from ctb_dashboard.state_detector import SessionState

FIX = Path(__file__).parent / "fixtures" / "codex"
W, I, A = SessionState.WORKING, SessionState.IDLE, SessionState.WAITING_INPUT


def fx(name):
    return (FIX / name).read_text()


def _input_index(text):
    lines = text.split("\n")
    return lines, max(i for i, line in enumerate(lines) if line.startswith("›"))


# --- 2. the header is the reasoning heading, not always "Working" -----------

@pytest.mark.parametrize("name", [
    "working_reasoning_heading.txt",    # "• Verifying the queens count (27s • esc to interrupt)"
    "working_reasoning_heading_2.txt",  # "• Running the compact read (39s ...)" + a Tip line above the box
])
def test_a_reasoning_heading_in_place_of_working_is_still_working(name):
    assert detect_codex_state(fx(name)) == W


def test_the_word_working_is_not_what_decides():
    text = fx("working_1.txt").replace("Working (9s", "Inspecting the repo (9s")
    assert detect_codex_state(text) == W


def test_a_longer_timer_form_is_working():
    text = fx("working_1.txt").replace("(9s", "(1m 05s")
    assert detect_codex_state(text) == W


# --- 3. a killed codex must not stay WORKING ---------------------------------

def test_codex_killed_mid_turn_with_a_shell_prompt_below_is_idle():
    assert detect_codex_state(fx("working_1.txt") + "\nuser@host:~/proj$ ") == I


def test_killed_while_an_approval_dialog_was_up_is_idle_too():
    assert detect_codex_state(fx("approval_command.txt") + "\nuser@host:~/proj$ ") == I


def test_text_in_the_box_that_looks_like_a_status_line_is_not_work():
    idle = fx("multiline_in_box.txt").replace(
        "  second line of the note", "  Working (3s • esc to interrupt)")
    assert detect_codex_state(idle) == I


def test_a_dead_codex_pane_at_a_shell_is_idle_in_the_probe(monkeypatch):
    from ctb_dashboard.state_detector import SessionStateAnalyzer
    analyzer = SessionStateAnalyzer()
    monkeypatch.setattr(analyzer, "get_screen_content", lambda *a, **k: fx("working_1.txt"))
    monkeypatch.setattr(_srv, "_state_analyzer", analyzer)
    monkeypatch.setattr(_srv, "get_session_path", lambda n: "/tmp/x")
    monkeypatch.setattr(_srv, "pane_command", lambda n: "bash")
    monkeypatch.setattr(_srv, "pane_has_codex", lambda n: False)
    assert _srv._probe_session("codex_gone")[1] == "idle"
    # ... and a pane that still runs codex under a shell keeps its state.
    monkeypatch.setattr(_srv, "pane_has_codex", lambda n: True)
    assert _srv._probe_session("codex_live")[1] == "working"


# --- 4. the status line sits above queued rows, popups and long drafts -------

def test_queued_messages_between_status_and_box():
    assert detect_codex_state(fx("working_queued.txt")) == W


def test_the_slash_popup_between_status_and_box():
    assert detect_codex_state(fx("working_slash_popup.txt")) == W


def test_a_long_draft_under_the_marker_does_not_hide_the_status_line():
    lines, i = _input_index(fx("working_1.txt"))
    lines[i] = "› draft line 1"
    for n in range(2, 12):
        lines.insert(i + n - 1, f"  draft line {n}")
    assert detect_codex_state("\n".join(lines)) == W


def test_a_turn_end_marker_between_stale_status_and_box_means_idle():
    lines, i = _input_index(fx("working_1.txt"))
    lines.insert(i, "  Worked for 9s • 6:26 PM")
    assert detect_codex_state("\n".join(lines)) == I


# --- 5. the box ends at the footer, which shows the cwd ----------------------

def test_a_prompt_ending_in_the_cwd_tail_is_not_still_in_the_box(monkeypatch):
    """The footer shows the cwd, in full when it fits ('... · /home/u/claude-ops');
    the old reading kept the footer in the box, so a submitted prompt ending in
    the cwd tail looked unsent and got extra Enters -- one could accept an
    approval dialog."""
    screen = "\n".join(
        "  GPT-6-Astra default · /home/kyuwon/projects/claude-ops" if "GPT-6-Astra" in line else line
        for line in fx("idle_after_turn.txt").split("\n"))
    monkeypatch.setattr(si, "_capture", lambda name: screen)
    assert not si._still_ours(si._box_text("codex_demo"), "claude-ops")


def test_a_draft_with_a_blank_line_is_read_to_its_end(monkeypatch):
    lines, i = _input_index(fx("multiline_in_box.txt"))
    lines[i + 1:i + 1] = ["", "  after the blank line"]
    monkeypatch.setattr(si, "_capture", lambda name: "\n".join(lines))
    assert "aftertheblankline" in si._box_text("codex_demo")


# --- 1. focusing a codex card must never type a Claude command ---------------

class _Tmux:
    """Records subprocess.run calls made by the focus path."""

    def __init__(self, pane="0 bash 4242 /tmp/proj"):
        self.pane, self.calls = pane, []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        out = self.pane if argv[:2] == ["tmux", "display-message"] else ""
        return MagicMock(returncode=0, stdout=out, stderr="")

    def started(self):
        return [c for c in self.calls
                if c[:2] == ["tmux", "respawn-pane"]
                or (c[:2] == ["tmux", "send-keys"] and "Enter" in c)]


@pytest.mark.parametrize("pane", ["0 bash 4242 /tmp/proj", "1 bash 4242 /tmp/proj"])
def test_focus_never_starts_claude_in_a_codex_session(monkeypatch, pane):
    tmux = _Tmux(pane)
    monkeypatch.setattr(_srv.subprocess, "run", tmux)
    monkeypatch.setattr(_srv, "_pane_runs_agent", lambda n: False)
    assert _srv._start_claude_if_absent("codex_demo") is False
    assert tmux.started() == []


def test_focus_still_starts_claude_at_a_bare_shell(monkeypatch):
    tmux = _Tmux("0 bash 4242 /tmp/proj")
    monkeypatch.setattr(_srv.subprocess, "run", tmux)
    monkeypatch.setattr(_srv, "_pane_runs_agent", lambda n: False)
    assert _srv._start_claude_if_absent("claude_demo") is True
    assert tmux.started()


def test_focus_does_not_type_over_a_codex_running_under_a_claude_named_shell(monkeypatch):
    tmux = _Tmux("0 bash 4242 /tmp/proj")
    monkeypatch.setattr(_srv.subprocess, "run", tmux)
    monkeypatch.setattr(_srv, "_pane_runs_agent", lambda n: True)
    assert _srv._start_claude_if_absent("claude_demo") is False
    assert tmux.started() == []


def test_the_focus_toast_strips_codex_prefix_too():
    html = (Path(_srv.__file__).parent / "templates" / "index.html").read_text()
    start = html.index("function focusSession")
    body = html[start:start + 2500]
    assert "name.replace(/^claude[_-]/" not in body
    assert "name.replace(/^(?:claude|codex)[_-]/" in body


# --- 6. restore cannot bring a codex session back (yet) ----------------------

def test_restore_refuses_a_codex_session_with_a_clear_message(tmp_path, monkeypatch):
    p = str(tmp_path / "h.json")
    d = tmp_path / "proj"
    d.mkdir()
    launched = []
    monkeypatch.setattr(sr, "launch_session", lambda *a, **k: launched.append(a))
    sr.record(p, {"session": "codex_proj", "path": str(d)})
    with pytest.raises(CreateError) as e:
        sr.restore_last(p, live=set)
    assert launched == []
    assert "Codex" in e.value.message
    # Refused once, not forever: it must not wedge the older entries behind it.
    assert sr.peek(p) == []


# --- 7. the shell-send guards look for either agent --------------------------

def test_the_guard_sees_codex_under_any_session_name(monkeypatch):
    monkeypatch.setattr(_srv, "pane_has_claude", lambda n: False)
    monkeypatch.setattr(_srv, "pane_has_codex", lambda n: True)
    assert _srv._pane_runs_agent("claude_demo") is True
    assert _srv._pane_runs_agent("codex_demo") is True


# --- 8. discovery and the process walk ---------------------------------------

def _ps(rows):
    return MagicMock(returncode=0, stdout="".join(f"{p} {pp} {c}\n" for p, pp, c in rows), stderr="")


def _pid(pid):
    return MagicMock(returncode=0, stdout=pid + "\n", stderr="")


@pytest.mark.parametrize("comm", ["codex", "claude"])
def test_an_agent_that_is_the_panes_own_process_is_found(comm):
    with patch("subprocess.run", side_effect=[_pid("100"), _ps([("100", "1", comm)])]):
        assert si.pane_has_agent("codex_demo") is True


def test_a_node_repl_as_the_panes_own_process_is_not_an_agent():
    with patch("subprocess.run", side_effect=[_pid("100"), _ps([("100", "1", "node")])]):
        assert si.pane_has_agent("codex_demo") is False


@pytest.mark.parametrize("name,agent", [
    ("codex", "codex"), ("codex_a", "codex"), ("codex-a", "codex"),
    ("codexplorer", "claude"), ("codexa", "claude"),
])
def test_codex_is_a_whole_word_prefix(name, agent):
    assert agent_of(name) == agent


NAMES = ["claude_a", "claude-multi-monitor", "claude-monitor", "claude-telegram-bridge",
         "claude", "claudette", "notes", "codex_b", "codex", "codexplorer", "gpupool_setup-4650"]


def test_the_claude_subset_of_discovery_equals_the_old_claude_filter():
    done = subprocess.CompletedProcess([], 0, "\n".join(NAMES) + "\n", "")
    with patch("subprocess.run", return_value=done):
        found = get_all_claude_sessions(sort_by_mtime=False)
    old = [n for n in NAMES if n.startswith("claude")
           and n not in ("claude-multi-monitor", "claude-monitor", "claude-telegram-bridge")]
    assert [n for n in found if agent_of(n) == "claude"] == old
    assert [n for n in found if agent_of(n) == "codex"] == ["codex_b", "codex"]
