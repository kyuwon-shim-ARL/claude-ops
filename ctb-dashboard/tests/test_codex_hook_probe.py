"""_probe_session for a Codex pane with hook state, and what is pushed for it."""

import time
from pathlib import Path

import pytest

import ctb_dashboard.server as _srv
from ctb_dashboard.codex_state import HookState
from ctb_dashboard.state_detector import SessionStateAnalyzer

SCREENS = Path(__file__).parent / "fixtures" / "codex"


def fx(name):
    return (SCREENS / name).read_text()


@pytest.fixture
def probe(monkeypatch):
    """Probe codex_h with a given screen and hook state."""
    _srv._working_hold.clear()
    _srv._completion_times.clear()
    _srv._working_since.clear()
    monkeypatch.setattr(_srv, "get_session_path", lambda n: "/tmp/x")

    def run(screen, hook):
        analyzer = SessionStateAnalyzer()
        monkeypatch.setattr(analyzer, "get_screen_content", lambda *a, **k: fx(screen))
        monkeypatch.setattr(_srv, "_state_analyzer", analyzer)
        monkeypatch.setattr(_srv, "_codex_hook_state", lambda name: hook)
        return _srv._probe_session("codex_h")

    yield run
    _srv._working_hold.clear()
    _srv._completion_times.clear()
    _srv._working_since.clear()
    _srv._screen_idle_since.clear()


def _hook(state, **kw):
    now = time.time()
    return HookState(state=state, t=kw.pop("t", now),
                     last_stop_t=kw.pop("last_stop_t", None),
                     last_work_t=kw.pop("last_work_t", None), **kw)


def test_a_stop_ends_work_at_once_and_stamps_the_completion(probe):
    """Screen-only, a just-finished turn is held WORKING for 8s; the hook knows
    it is over, and when."""
    _srv._working_hold["codex_h"] = time.time()          # was working a moment ago
    stop = time.time() - 2
    entry = probe("idle_after_turn.txt", _hook("idle", last_stop_t=stop, last_work_t=stop - 5))
    assert entry[1] == "idle"
    assert entry[11] == "hook"
    assert _srv._completion_times["codex_h"] == stop
    assert "codex_h" not in _srv._working_hold


def test_the_streaming_answer_is_working_while_the_screen_reads_idle(probe):
    entry = probe("idle_after_turn.txt", _hook("working", last_work_t=time.time()))
    assert (entry[1], entry[11]) == ("working", "hook")
    assert "codex_h" not in _srv._completion_times
    assert entry[7] is not None                          # working_since


def test_an_interrupt_is_idle_but_not_a_completion(probe):
    t = time.time() - 1
    _srv._completion_times["codex_h"] = t - 100          # from an earlier turn
    entry = probe("idle_after_turn.txt", _hook("idle", last_stop_t=t - 100, last_work_t=t))
    assert (entry[1], entry[11]) == ("idle", "hook")
    assert "codex_h" not in _srv._completion_times


def test_a_screen_sourced_reading_keeps_the_hold(probe):
    _srv._working_hold["codex_h"] = time.time()
    entry = probe("idle_after_turn.txt", None)
    assert (entry[1], entry[11]) == ("working", "screen")


def test_a_visible_status_line_beats_an_idle_hook(probe):
    entry = probe("working_1.txt", _hook("idle", last_stop_t=1.0, last_work_t=0.5))
    assert (entry[1], entry[11]) == ("working", "screen")


def test_claude_probes_report_a_screen_source(monkeypatch):
    analyzer = SessionStateAnalyzer()
    monkeypatch.setattr(analyzer, "get_screen_content", lambda *a, **k: "")
    monkeypatch.setattr(_srv, "_state_analyzer", analyzer)
    monkeypatch.setattr(_srv, "get_session_path", lambda n: "/tmp/x")
    assert _srv._probe_session("claude_h")[11] == "screen"


# --- the poll carries it, and pushes follow it ------------------------------

def test_poll_entries_carry_the_state_source(monkeypatch):
    monkeypatch.setattr(_srv, "get_all_claude_sessions", lambda: ["codex_b", "claude_s"])
    monkeypatch.setattr(_srv, "get_sessions_activity", lambda: {})
    monkeypatch.setattr(_srv, "load_context_by_tmux_session", lambda: {})
    monkeypatch.setattr(_srv, "shell_sessions", lambda *a, **k: {"claude_s"})
    monkeypatch.setattr(_srv, "get_session_path", lambda name: f"/tmp/{name}")
    monkeypatch.setattr(_srv, "_probe_session",
                        lambda n: (n, "idle", "/tmp/x", None, None, "", None, None, None, "", "", "hook"))
    by_name = {s["name"]: s for s in _srv._poll_sessions()["sessions"]}
    assert by_name["codex_b"]["state_source"] == "hook"
    assert by_name["claude_s"]["state_source"] == "screen"       # shell placeholder


def test_the_stream_hash_moves_when_only_the_source_changes():
    base = {"name": "codex_b", "state": "idle", "agent": "codex"}
    assert (_srv._content_hash([{**base, "state_source": "hook"}])
            != _srv._content_hash([{**base, "state_source": "screen"}]))


def _pushed(monkeypatch, entry):
    sent = []
    monkeypatch.setattr(_srv, "pinned_session_names", lambda: {entry["name"]})
    monkeypatch.setattr(_srv, "_save_pushed_completions", lambda: None)
    monkeypatch.setattr(_srv.push, "notify",
                        lambda name, body, title=None: sent.append((name, title)) or 1)
    _srv._pushed_completions.clear()
    _srv._push_completions([entry])
    _srv._pushed_completions.clear()
    return sent


def test_a_hook_sourced_codex_completion_is_pushed(monkeypatch):
    entry = {"name": "codex_demo", "completed_at": 1000.0, "agent": "codex", "state_source": "hook"}
    assert _pushed(monkeypatch, entry) == [("codex_demo", "✅ demo")]


def test_a_screen_sourced_codex_completion_is_not_pushed(monkeypatch):
    entry = {"name": "codex_demo", "completed_at": 1000.0, "agent": "codex", "state_source": "screen"}
    assert _pushed(monkeypatch, entry) == []


# --- review fixes ------------------------------------------------------------

def test_a_stale_screen_completion_does_not_survive_into_a_hook_entry(probe, monkeypatch):
    """Screen WORKING, then screen IDLE with no hook stamps a completion; when
    the hook returns saying the Stop was 400s ago, that is no fresh completion
    and nothing may push."""
    now = time.time()
    probe("working_1.txt", None)
    probe("idle_after_turn.txt", None)
    assert _srv._completion_times.get("codex_h") is not None
    old = _hook("idle", last_stop_t=now - 400, last_work_t=now - 500)
    entry = probe("idle_after_turn.txt", old)
    assert entry[11] == "hook"
    assert "codex_h" not in _srv._completion_times
    assert _pushed(monkeypatch, {"name": "codex_h", "completed_at": _srv._completion_times.get("codex_h"),
                                 "agent": "codex", "state_source": "hook"}) == []


def test_the_hook_is_not_even_looked_up_while_the_screen_is_busy(probe, monkeypatch):
    looked = []
    monkeypatch.setattr(_srv, "_codex_hook_state", lambda name: looked.append(name))
    analyzer = SessionStateAnalyzer()
    monkeypatch.setattr(analyzer, "get_screen_content", lambda *a, **k: fx("working_1.txt"))
    monkeypatch.setattr(_srv, "_state_analyzer", analyzer)
    _srv._probe_session("codex_h")
    assert looked == []


def test_a_long_working_screen_then_idle_still_trusts_an_old_hook_event(probe):
    """Backstop time is the screen's idleness, not the hook event's age."""
    entry = probe("working_1.txt", _hook("working", t=time.time() - 900))
    assert entry[1] == "working"
    entry = probe("idle_after_turn.txt", _hook("working", t=time.time() - 900))
    assert (entry[1], entry[11]) == ("working", "hook")


def test_a_screen_idle_for_the_whole_backstop_overrules_a_working_hook(probe):
    probe("idle_after_turn.txt", None)
    _srv._screen_idle_since["codex_h"] = time.time() - 301
    entry = probe("idle_after_turn.txt", _hook("working", t=time.time() - 10))
    assert (entry[1], entry[11]) == ("idle", "screen")


def _poll_with(monkeypatch, names, tmp_path):
    monkeypatch.setattr(_srv, "get_all_claude_sessions", lambda: list(names))
    monkeypatch.setattr(_srv, "get_sessions_activity", lambda: {})
    monkeypatch.setattr(_srv, "load_context_by_tmux_session", lambda: {})
    monkeypatch.setattr(_srv, "shell_sessions", lambda *a, **k: set())
    monkeypatch.setattr(_srv, "_TS_PERSIST_PATH", str(tmp_path / "ts.json"))
    return _srv._poll_sessions()


@pytest.fixture
def pushes(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(_srv, "pinned_session_names", lambda: {"codex_h"})
    monkeypatch.setattr(_srv, "_PUSHED_PATH", str(tmp_path / "pushed.json"))
    monkeypatch.setattr(_srv, "_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(_srv.push, "notify",
                        lambda name, body, title=None: sent.append(name) or 1)
    monkeypatch.setattr(_srv, "_push_unsent_drafts", lambda session_list: None)
    monkeypatch.setattr(_srv, "get_session_path", lambda n: "/tmp/x")
    monkeypatch.setattr(_srv, "_prev_session_timestamps", {})
    _srv._pushed_completions.clear()
    yield sent
    _srv._pushed_completions.clear()


def test_a_failed_session_listing_does_not_forget_what_was_pushed(probe, pushes, monkeypatch, tmp_path):
    stop = time.time() - 2
    stopped = _hook("idle", last_stop_t=stop, last_work_t=stop - 5)
    probe("idle_after_turn.txt", stopped)            # wires analyzer + hook; result unused
    _poll_with(monkeypatch, ["codex_h"], tmp_path)
    _poll_with(monkeypatch, ["codex_h"], tmp_path)
    assert pushes == ["codex_h"]
    _poll_with(monkeypatch, [], tmp_path)             # tmux list-sessions failed
    _poll_with(monkeypatch, ["codex_h"], tmp_path)
    assert pushes == ["codex_h"], "pushed again after one empty listing"


def test_an_interrupt_never_pushes(probe, pushes, monkeypatch, tmp_path):
    t = time.time() - 3
    probe("working_1.txt", None)
    _poll_with(monkeypatch, ["codex_h"], tmp_path)
    probe("idle_after_turn.txt", _hook("idle", last_stop_t=None, last_work_t=t))
    for _ in range(3):
        _poll_with(monkeypatch, ["codex_h"], tmp_path)
    assert pushes == []
