"""Codex's terminal title as a state signal: unit rules, probe, completion push."""

import time
from pathlib import Path

import pytest

import ctb_dashboard.server as _srv
from ctb_dashboard.codex_state import HookState, title_state
from ctb_dashboard.state_detector import SessionState, SessionStateAnalyzer

SCREENS = Path(__file__).parent / "fixtures" / "codex"


# --- title_state ---------------------------------------------------------------

@pytest.mark.parametrize("title", [
    "⠸ 핸드오프 열린 전선을… | abx-summary",
    "⠋ Working | proj",
    "⠏ | proj",
    "⠙",
])
def test_a_spinner_title_is_working(title):
    assert title_state(title) == SessionState.WORKING


def test_action_required_is_waiting_input():
    assert title_state("Action Required | abx-summary") == SessionState.WAITING_INPUT
    assert title_state("⠼ Action Required | abx-summary") == SessionState.WAITING_INPUT


@pytest.mark.parametrize("title", [
    "",
    "gpu-node-03",                       # hostname, before Codex sets a title
    "핸드오프 열린 전선을… | abx-summary",   # plain title once the turn is over
    "ab⠸cd | proj",                      # braille inside a word
    "⠸text | proj",                      # braille glued to the text
    "⣿ done | proj",                     # braille outside the spinner set
])
def test_other_titles_have_no_opinion(title):
    assert title_state(title) is None


def _clear_title_state():
    for d in (_srv._title_working, _srv._completion_sources, _srv._title_since,
              _srv._title_stale, _srv._title_seen):
        d.clear()


def _stop_hook(stop_t):
    return HookState(state="idle", t=stop_t, last_stop_t=stop_t, last_work_t=stop_t - 5)


# --- _probe_session ------------------------------------------------------------

@pytest.fixture
def probe(monkeypatch):
    """Probe codex_t with a given screen and pane title."""
    for d in (_srv._working_hold, _srv._completion_times, _srv._working_since,
              _srv._screen_idle_since):
        d.clear()
    _clear_title_state()
    monkeypatch.setattr(_srv, "get_session_path", lambda n: "/tmp/x")
    state = {"codex": True}
    monkeypatch.setattr(_srv, "pane_has_codex", lambda n: state["codex"])

    def run(screen, title, codex=True, hook=None):
        state["codex"] = codex
        monkeypatch.setattr(_srv, "_codex_hook_state", lambda name: hook)
        analyzer = SessionStateAnalyzer()
        monkeypatch.setattr(analyzer, "get_screen_content",
                            lambda *a, **k: (SCREENS / screen).read_text())
        monkeypatch.setattr(_srv, "_state_analyzer", analyzer)
        monkeypatch.setattr(_srv, "_pane_title", lambda n: title)
        return _srv._probe_session("codex_t")

    yield run
    for d in (_srv._working_hold, _srv._completion_times, _srv._working_since,
              _srv._screen_idle_since):
        d.clear()
    _clear_title_state()


def test_spinner_title_beats_an_idle_screen(probe):
    entry = probe("idle_after_turn.txt", "⠸ text | proj")
    assert (entry[1], entry[11]) == ("working", "title")
    assert entry[7] is not None                         # working_since


def test_spinner_title_without_a_codex_process_is_ignored(probe):
    entry = probe("idle_after_turn.txt", "⠸ text | proj", codex=False)
    assert (entry[1], entry[11]) == ("idle", "screen")


def test_a_plain_title_changes_nothing(probe):
    entry = probe("working_1.txt", "gpu-node-03")
    assert (entry[1], entry[11]) == ("working", "screen")


def test_action_required_title_is_waiting(probe):
    entry = probe("idle_after_turn.txt", "Action Required | proj")
    assert (entry[1], entry[11]) == ("waiting", "title")


def test_a_working_screen_wins_over_action_required(probe):
    # Live 2026-11-17 codex_proposal: "• Working (3m 29s • esc to interrupt)" on
    # screen while a subagent's question sat queued ("? 1 question · shift+← to
    # answer") and the title read "[ ! ] Action Required". The main turn was
    # running; the card said waiting. The question waits for the turn to end.
    entry = probe("working_1.txt", "[ ! ] Action Required | proj")
    assert (entry[1], entry[11]) == ("working", "screen")


def test_a_screen_dialog_wins_over_the_title(probe):
    entry = probe("approval_command.txt", "⠸ text | proj")
    assert (entry[1], entry[11]) == ("waiting", "screen")


def test_title_working_then_plain_title_is_a_title_completion(probe):
    probe("idle_after_turn.txt", "⠸ text | proj")
    probe("idle_after_turn.txt", "text | proj")
    assert "codex_t" in _srv._completion_times
    assert _srv._completion_sources["codex_t"] == "title"


def test_screen_only_completion_is_a_screen_completion(probe):
    probe("working_1.txt", "gpu-node-03")
    probe("idle_after_turn.txt", "gpu-node-03")
    assert _srv._completion_sources["codex_t"] == "screen"


def test_the_title_flag_does_not_leak_into_the_next_turn(probe):
    probe("idle_after_turn.txt", "⠸ text | proj")
    probe("idle_after_turn.txt", "text | proj")
    _srv._working_hold.clear()
    _srv._completion_times.clear()
    _srv._completion_sources.clear()
    probe("working_1.txt", "gpu-node-03")
    probe("idle_after_turn.txt", "gpu-node-03")
    assert _srv._completion_sources["codex_t"] == "screen"


# --- the push gate -------------------------------------------------------------

def _pushed(monkeypatch, entry):
    sent = []
    monkeypatch.setattr(_srv, "pinned_session_names", lambda: {entry["name"]})
    monkeypatch.setattr(_srv, "_save_pushed_completions", lambda: None)
    monkeypatch.setattr(_srv.push, "notify",
                        lambda name, body, title=None: sent.append(name) or 1)
    _srv._pushed_completions.clear()
    _srv._push_completions([entry])
    _srv._pushed_completions.clear()
    return sent


@pytest.mark.parametrize("source,pushed", [
    ("hook", True), ("title", True), ("screen", False), (None, False)])
def test_codex_push_follows_completion_source(monkeypatch, source, pushed):
    entry = {"name": "codex_t", "completed_at": time.time(), "agent": "codex",
             "state_source": "screen", "completion_source": source}
    assert bool(_pushed(monkeypatch, entry)) is pushed


def test_poll_entries_expose_completion_source(monkeypatch):
    monkeypatch.setattr(_srv, "get_all_claude_sessions", lambda: ["codex_b"])
    monkeypatch.setattr(_srv, "get_sessions_activity", lambda: {})
    monkeypatch.setattr(_srv, "load_context_by_tmux_session", lambda: {})
    monkeypatch.setattr(_srv, "shell_sessions", lambda *a, **k: set())
    monkeypatch.setattr(_srv, "get_session_path", lambda name: f"/tmp/{name}")
    monkeypatch.setattr(_srv, "_push_completions", lambda s: None)
    monkeypatch.setattr(_srv, "_probe_session",
                        lambda n: (n, "idle", "/tmp/x", None, None, "", None, None, None, "", "", "title"))
    _srv._completion_times["codex_b"] = time.time()
    _srv._completion_sources["codex_b"] = "title"
    try:
        entry = _srv._poll_sessions()["sessions"][0]
    finally:
        _srv._completion_times.pop("codex_b", None)
        _srv._completion_sources.pop("codex_b", None)
    assert entry["completion_source"] == "title"


# --- review fixes -----------------------------------------------------------------

def test_an_approval_dialog_mid_turn_is_not_a_pushable_completion(probe):
    probe("idle_after_turn.txt", "⠸ text | proj")
    entry = probe("approval_command.txt", "⠹ text | proj")
    assert entry[1] == "waiting"
    assert _srv._completion_sources.get("codex_t") != "title"


def test_an_action_required_title_mid_turn_is_not_a_pushable_completion(probe):
    probe("idle_after_turn.txt", "⠸ text | proj")
    probe("idle_after_turn.txt", "Action Required | proj")
    assert _srv._completion_sources.get("codex_t") != "title"


def test_approval_then_work_then_idle_is_exactly_one_title_completion(probe):
    probe("idle_after_turn.txt", "⠸ text | proj")
    probe("approval_command.txt", "⠹ text | proj")
    probe("idle_after_turn.txt", "⠼ text | proj")        # approved, working again
    assert "codex_t" not in _srv._completion_times
    probe("idle_after_turn.txt", "text | proj")
    assert _srv._completion_sources["codex_t"] == "title"


def test_a_hook_stop_newer_than_the_stretch_overrules_the_title(probe):
    probe("idle_after_turn.txt", "⠸ text | proj")
    stop = time.time() + 1
    entry = probe("idle_after_turn.txt", "⠸ text | proj", hook=_stop_hook(stop))
    assert (entry[1], entry[11]) == ("idle", "hook")
    # the title is frozen: it stays ignored until it changes
    entry = probe("idle_after_turn.txt", "⠸ text | proj", hook=_stop_hook(stop))
    assert (entry[1], entry[11]) == ("idle", "hook")


def test_a_frozen_title_goes_stale_after_three_identical_probes(probe):
    for _ in range(2):
        assert probe("idle_after_turn.txt", "⠸ text | proj")[11] == "title"
    _srv._working_hold.clear()      # the 8s hold would mask the screen's IDLE
    entry = probe("idle_after_turn.txt", "⠸ text | proj")
    assert (entry[1], entry[11]) == ("idle", "screen")
    entry = probe("idle_after_turn.txt", "⠸ text | proj")
    assert entry[1] == "idle"
    entry = probe("idle_after_turn.txt", "⠹ text | proj")     # it moved: alive again
    assert (entry[1], entry[11]) == ("working", "title")


def test_a_stale_title_does_not_mint_a_title_completion(probe):
    for _ in range(4):
        probe("idle_after_turn.txt", "⠸ text | proj")
    _srv._completion_sources.clear()
    _srv._completion_times.clear()
    probe("working_1.txt", "⠸ text | proj")
    probe("idle_after_turn.txt", "⠸ text | proj")
    assert _srv._completion_sources.get("codex_t") != "title"


def test_poll_prunes_title_state_of_vanished_sessions(monkeypatch):
    monkeypatch.setattr(_srv, "get_all_claude_sessions", lambda: ["codex_b"])
    monkeypatch.setattr(_srv, "get_sessions_activity", lambda: {})
    monkeypatch.setattr(_srv, "load_context_by_tmux_session", lambda: {})
    monkeypatch.setattr(_srv, "shell_sessions", lambda *a, **k: set())
    monkeypatch.setattr(_srv, "get_session_path", lambda name: f"/tmp/{name}")
    monkeypatch.setattr(_srv, "_push_completions", lambda s: None)
    monkeypatch.setattr(_srv, "_probe_session",
                        lambda n: (n, "idle", "/tmp/x", None, None, "", None, None, None, "", "", "screen"))
    for d in (_srv._title_working, _srv._title_since, _srv._title_stale,
              _srv._title_seen, _srv._completion_sources):
        d["codex_gone"] = True
        d["codex_b"] = True
    try:
        _srv._poll_sessions()
        for d in (_srv._title_working, _srv._title_since, _srv._title_stale,
                  _srv._title_seen, _srv._completion_sources):
            assert "codex_gone" not in d and "codex_b" in d
    finally:
        _clear_title_state()


def test_a_codex_probe_carries_its_context_percent(probe):
    # Live 2026-11-26: every codex_* entry had context_percent None -- the
    # parser read the footer, but the probe returned before asking it.
    entry = probe("working_statusline_no_cwd.txt", "⠸ text | proj")
    assert entry[3] == 1                                # "Context 99% left"
