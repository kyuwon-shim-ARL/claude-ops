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
    monkeypatch.setattr(_srv, "_pane_title", lambda n: "")      # no opinion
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


# --- 6. restore brings a codex session back as Codex ---------------------------
# (It used to refuse; Codex restore landed 2026-11-24. The cases below pin the
# new policy -- the full matrix is in test_session_restore.py.)

def test_restore_relaunches_a_codex_session_in_place(tmp_path, monkeypatch):
    p = str(tmp_path / "h.json")
    d = tmp_path / "proj"
    d.mkdir()
    launched = []
    monkeypatch.setattr(sr, "launch_session", lambda *a, **k: launched.append(a))
    sr.record(p, {"session": "codex_proj", "path": str(d)})
    out = sr.restore_last(p, live=set)
    assert out["session"] == "codex_proj"
    assert launched == [("codex_proj", d)]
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


@pytest.mark.parametrize("comm,found", [
    ("codex", "pane_has_codex"), ("claude", "pane_has_claude"),
    # The kernel cuts comm at 15 chars: the musl binary is codex-x86_64-unknown-linux-musl.
    ("codex-x86_64-un", "pane_has_codex"), ("claude.exe", "pane_has_claude"),
])
def test_an_agent_that_is_the_panes_own_process_is_found(comm, found):
    with patch("subprocess.run", side_effect=[_pid("100"), _ps([("100", "1", comm)])]):
        assert getattr(si, found)("codex_demo") is True


@pytest.mark.parametrize("comm", ["node", "codexplorer", "claudette", "codex-auth-chec", "codex-"])
def test_a_lookalike_as_the_panes_own_process_is_not_an_agent(comm):
    for has in (si.pane_has_claude, si.pane_has_codex):
        with patch("subprocess.run", side_effect=[_pid("100"), _ps([("100", "1", comm)])]):
            assert has("codex_demo") is False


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


# --- review round 2 ------------------------------------------------------------

# Completion pushes: a codex turn reads IDLE while its final answer streams.

def _completions(monkeypatch, entries):
    sent = []
    monkeypatch.setattr(_srv, "pinned_session_names", lambda: {e["name"] for e in entries})
    monkeypatch.setattr(_srv.push, "notify", lambda name, body, title=None: sent.append(name) or 1)
    monkeypatch.setattr(_srv, "_pushed_completions", {})
    monkeypatch.setattr(_srv, "_save_pushed_completions", lambda: None)
    _srv._push_completions(entries)
    return sent


def test_a_codex_completion_is_not_pushed_but_a_claude_one_is(monkeypatch):
    entries = [{"name": "codex_demo", "agent": "codex", "completed_at": 1000.0},
               {"name": "claude_demo", "agent": "claude", "completed_at": 1000.0}]
    assert _completions(monkeypatch, entries) == ["claude_demo"]


# Box reading: extra Enters are not free (one could approve an exec dialog).

def _enters(monkeypatch, screen, body):
    keys = []
    monkeypatch.setattr(si, "_capture", lambda name: screen)
    monkeypatch.setattr(si, "_tmux", lambda argv, stdin_text=None: keys.append(argv[-1]))
    monkeypatch.setattr(si, "_LAND_TIMEOUT", 0)
    monkeypatch.setattr(si, "_ENTER_SETTLE", 0)
    si._submit_when_landed("codex_demo", body)
    return keys.count("Enter")


@pytest.mark.parametrize("body", ["y", "do", "anything", "Ask"])
def test_a_short_prompt_is_not_mistaken_for_the_placeholder(monkeypatch, body):
    """The box shows 'Ask Codex to do anything' once the prompt went out; a
    needle like 'y' is inside it, so the prompt looked unsent and got re-sent."""
    assert _enters(monkeypatch, fx("idle_fresh.txt"), body) == 1


def test_a_short_prompt_still_in_the_box_is_retried(monkeypatch):
    screen = fx("idle_fresh.txt").replace("› Ask Codex to do anything", "› y")
    assert _enters(monkeypatch, screen, "y") == si._ENTER_TRIES


def test_an_approval_dialog_is_not_the_composer(monkeypatch):
    """'› 1. Yes, proceed (y)' is a menu row, with no footer under it."""
    monkeypatch.setattr(si, "_capture", lambda name: fx("approval_command.txt"))
    assert si._box_text("codex_demo") is None
    assert _enters(monkeypatch, fx("approval_command.txt"), "1. Yes, proceed (y)") == 1


# Restore: the history row can hold the only pointer to parked work.

def test_restoring_a_codex_session_keeps_its_parked_worktree_row(tmp_path, monkeypatch):
    p = str(tmp_path / "h.json")
    d = tmp_path / "proj"
    d.mkdir()
    monkeypatch.setattr(sr, "launch_session", lambda *a, **k: None)
    (tmp_path / "wt-1").mkdir()
    trash = str(tmp_path / "wt-1")
    sr.record(p, {"session": "codex_proj", "path": str(d), "trashed_to": trash})
    with pytest.raises(CreateError) as e:
        sr.restore_last(p, live=set)
    assert trash in e.value.message
    assert [r["trashed_to"] for r in sr.peek(p)] == [trash]


# Narrow panes truncate the status line.

def _clip(text, cols):
    lines = [line.rstrip() for line in text.split("\n")]
    return "\n".join(line if len(line) <= cols else line[:cols - 1] + "…" for line in lines)


@pytest.mark.parametrize("name", ["working_1.txt", "working_queued.txt"])
def test_a_status_line_cut_at_30_columns_is_still_working(name):
    clipped = _clip(fx(name), 30)
    assert "esc to interrupt" not in clipped
    assert detect_codex_state(clipped) == W


def test_the_narrow_capture_fixture_is_working():
    """working_1.txt cut to 30 columns: the status line loses its 'esc to interrupt'."""
    assert "interr…" in fx("working_narrow.txt")
    assert detect_codex_state(fx("working_narrow.txt")) == W


def test_a_cut_status_line_of_a_killed_codex_is_idle():
    assert detect_codex_state(_clip(fx("working_1.txt"), 30) + "\nuser@host:~/proj$ ") == I


def test_a_timed_bullet_in_the_transcript_is_not_a_status_line():
    text = fx("idle_after_turn.txt").replace(
        "› Ask Codex to do anything", "• Command timed out (30s)\n› Ask Codex to do anything")
    assert detect_codex_state(text) == I


# The brief gate falls back to the process tree only for a shell or the node shim.

@pytest.mark.parametrize("cmd,tree,ok", [
    ("claude", False, True), ("codex", False, True),
    ("bash", True, True), ("-zsh", True, True), ("node", True, True),
    ("bash", False, False), ("node", False, False),
    ("mysql", True, False), ("vim", True, False), (None, True, False),
])
def test_the_brief_gate_trusts_the_process_tree_only_behind_a_shell_or_node(monkeypatch, cmd, tree, ok):
    monkeypatch.setattr(_srv, "pane_command", lambda n: cmd)
    monkeypatch.setattr(_srv, "_pane_runs_agent", lambda n: tree)
    assert _srv._pane_is_agent("claude_demo") is ok


# --- review round 3 -------------------------------------------------------------

@pytest.mark.parametrize("prose", [
    "• I split it into (2 small modules and",
    "• The suite takes a while (3 minutes on CI, which is why the",
    "  • step one (5s",
    "• Search foo (2 matches…",
])
def test_a_wrapped_prose_bullet_above_the_box_is_not_work(prose):
    text = fx("idle_after_turn.txt").replace(
        "› Ask Codex to do anything", prose + "\n› Ask Codex to do anything")
    assert detect_codex_state(text) == I


def test_an_error_ended_turn_is_idle_not_work():
    lines, i = _input_index(fx("working_1.txt"))
    lines.insert(i, "■ stream error: disconnected")
    assert detect_codex_state("\n".join(lines)) == I


@pytest.mark.parametrize("header", [
    "• Working (1h 02m 05s • esc to interrupt)", "• Working (4m 05s • esc to interrupt)",
    "• Working (9s…", "• Working (9s"])
def test_the_timer_forms_of_a_real_status_line_are_work(header):
    text = fx("working_1.txt").replace(
        "• Working (9s • esc to interrupt) · 1 background terminal running · /ps to view · /stop to close", header)
    assert header in text
    assert detect_codex_state(text) == W


# A lead '!' stays in the text for codex: its box shows '!ls', so the needle must too.

def test_a_codex_prompt_starting_with_a_bang_is_retried_while_stuck(monkeypatch):
    keys = []
    box = fx("idle_fresh.txt").replace("› Ask Codex to do anything", "› !ls")
    monkeypatch.setattr(si, "_capture", lambda name: box)
    monkeypatch.setattr(si, "_tmux", lambda argv, stdin_text=None: keys.append(argv))
    monkeypatch.setattr(si, "_LAND_TIMEOUT", 0)
    monkeypatch.setattr(si, "_ENTER_SETTLE", 0)
    assert si.send_prompt("codex_demo", "!ls") is False
    assert [k for k in keys if k[-1] == "Enter"].__len__() == si._ENTER_TRIES


# A parked (trashed) codex worktree comes home and is relaunched, newest first.

def test_a_parked_codex_row_is_restored_before_an_older_claude_row(tmp_path, monkeypatch):
    p = str(tmp_path / "h.json")
    old, parked = tmp_path / "old", tmp_path / "parked"
    for d in (old, parked):
        d.mkdir()
    home = tmp_path / "home"
    launched, moved = [], []
    monkeypatch.setattr(sr, "launch_session", lambda name, cwd: launched.append(name))
    monkeypatch.setattr(sr, "_untrash", lambda t, o: moved.append((t, o)))
    sr.record(p, {"session": "claude_old", "path": str(old)})
    sr.record(p, {"session": "codex_new", "path": str(home), "trashed_to": str(parked),
                  "trashed_from": str(home)})
    out = sr.restore_last(p, live=set)
    assert out["session"] == "codex_new" and launched == ["codex_new"]
    assert moved == [(str(parked), str(home))]
    assert [r["session"] for r in sr.peek(p)] == ["claude_old"]


def test_a_parked_codex_row_whose_home_is_taken_raises_and_stays(tmp_path, monkeypatch):
    p = str(tmp_path / "h.json")
    parked = tmp_path / "parked"
    parked.mkdir()
    monkeypatch.setattr(sr, "launch_session", lambda *a: pytest.fail("must not launch"))
    sr.record(p, {"session": "codex_new", "path": str(tmp_path), "trashed_to": str(parked)})
    with pytest.raises(CreateError) as e:
        sr.restore_last(p, live=set)
    assert str(parked) in e.value.message
    assert len(sr.peek(p)) == 1


def test_a_codex_row_whose_trash_is_gone_relaunches_in_its_directory(tmp_path, monkeypatch):
    p = str(tmp_path / "h.json")
    launched = []
    monkeypatch.setattr(sr, "launch_session", lambda name, cwd: launched.append((name, cwd)))
    sr.record(p, {"session": "codex_new", "path": str(tmp_path), "trashed_to": str(tmp_path / "gone")})
    out = sr.restore_last(p, live=set)
    assert out["session"] == "codex_new" and launched == [("codex_new", tmp_path)]
    assert sr.peek(p) == []


@pytest.mark.parametrize("cmd,ok", [("claude.exe", True), ("codex-x86_64-un", True),
                                    ("codex-auth-chec", False), ("mysql", False)])
def test_the_brief_gate_fast_path_uses_the_same_comm_names(monkeypatch, cmd, ok):
    monkeypatch.setattr(_srv, "pane_command", lambda n: cmd)
    monkeypatch.setattr(_srv, "_pane_runs_agent", lambda n: False)
    assert _srv._pane_is_agent("claude_demo") is ok
