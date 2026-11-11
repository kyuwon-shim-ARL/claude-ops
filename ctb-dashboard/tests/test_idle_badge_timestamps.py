"""Idle-age timestamps must survive a dashboard restart.

Field report (2026-08-05): every card's idle badge read ~0 right after a
`systemctl --user restart ctb-dashboard`, so the badge was showing time since
restart rather than time since the session went idle. Measured on the live
service: 69 of 71 sessions carried an identical `updated_at`, exactly the
restart moment, and none survived it.

The persistence itself was never broken -- `_load_timestamps()` reads the file
back correctly. The first poll then threw it away: `prev_state` is read from
`_cached_state`, which is in-memory only, so on a fresh process it is None for
every session, `None != "idle"` counted as a state change, and every timestamp
was rewritten to now.
"""

import time
from unittest.mock import patch

import pytest

from ctb_dashboard import server


@pytest.fixture
def clean_state():
    """Isolate the module-level poll state, restoring whatever was there."""
    saved = (server._prev_session_timestamps, server._cached_state,
             server._last_known_prompt)
    server._prev_session_timestamps = {}
    server._cached_state = {"version": 1, "updated_at": 0, "sessions": [], "_hash": ""}
    server._last_known_prompt = {}
    yield
    (server._prev_session_timestamps, server._cached_state,
     server._last_known_prompt) = saved


def _probe(name, state="idle"):
    """A _probe_session return tuple: (name, state, path, ctx, prompt,
    work_context, pending, working_since, progress, last_reply, recap,
    state_source)."""
    return (name, state, "/tmp/x", 10, "", "", None, None, None, "", "", "screen")


def _poll(sessions, activity, probes, tmpdir=None):
    with patch.object(server, "get_all_claude_sessions", return_value=sessions), \
         patch.object(server, "get_sessions_activity", return_value=activity), \
         patch.object(server, "_probe_session", side_effect=lambda n: probes[n]), \
         patch.object(server, "_TS_PERSIST_PATH", str(tmpdir / "ts.json") if tmpdir else "/dev/null"):
        return server._poll_sessions()


def _entry(result, name):
    return next(s for s in result["sessions"] if s["name"] == name)


def test_restart_keeps_the_persisted_idle_age(clean_state, tmp_path):
    """A fresh process with persisted timestamps must not reset them.

    This is the reported bug: the badge restarted from zero on every deploy.
    """
    name = "claude_demo"
    went_idle = time.time() - 3600  # idle for an hour before the restart
    server._prev_session_timestamps = {name: went_idle}
    # _cached_state is empty exactly as it is on a fresh process.

    result = _poll([name], {name: went_idle}, {name: _probe(name, "idle")}, tmp_path)

    assert _entry(result, name)["updated_at"] == pytest.approx(went_idle, abs=1), (
        "the restart wiped the persisted idle age"
    )


def test_a_real_state_change_still_moves_the_timestamp(clean_state, tmp_path):
    """Keeping persisted values must not freeze genuine transitions."""
    name = "claude_demo"
    started = time.time() - 3600
    server._prev_session_timestamps = {name: started}
    server._cached_state = {"sessions": [{"name": name, "state": "working"}]}

    result = _poll([name], {name: time.time()}, {name: _probe(name, "idle")}, tmp_path)

    assert _entry(result, name)["updated_at"] == pytest.approx(time.time(), abs=5), (
        "working -> idle must restamp"
    )


def test_unchanged_state_does_not_restamp(clean_state, tmp_path):
    name = "claude_demo"
    started = time.time() - 3600
    server._prev_session_timestamps = {name: started}
    server._cached_state = {"sessions": [{"name": name, "state": "idle"}]}

    result = _poll([name], {name: started}, {name: _probe(name, "idle")}, tmp_path)

    assert _entry(result, name)["updated_at"] == pytest.approx(started, abs=1)


def test_first_sight_of_a_session_uses_its_pane_activity(clean_state, tmp_path):
    """A session with no persisted entry predates us; tmux knows better than now.

    Sessions that existed before the dashboard ever ran would otherwise all
    claim to have changed state at startup.
    """
    name = "claude_new"
    last_active = time.time() - 1800
    result = _poll([name], {name: last_active}, {name: _probe(name, "idle")}, tmp_path)

    assert _entry(result, name)["updated_at"] == pytest.approx(last_active, abs=1), (
        "should fall back to tmux session_activity, not the poll time"
    )


def test_first_sight_without_activity_data_falls_back_to_now(clean_state, tmp_path):
    """No tmux activity for the session — `now` is all that is left."""
    name = "claude_new"
    result = _poll([name], {}, {name: _probe(name, "idle")}, tmp_path)

    assert _entry(result, name)["updated_at"] == pytest.approx(time.time(), abs=5)


def test_a_transition_during_downtime_is_not_reported_as_the_old_age(clean_state, tmp_path):
    """Disk can disagree with reality: the session moved on while we were down.

    Keeping the persisted timestamp blindly reports "idle for 2h" for a session
    that actually finished ten minutes ago, and sorts it accordingly. The pane's
    activity is the only record of when that happened.
    """
    name = "claude_demo"
    started_working = time.time() - 7200   # what we persisted before going down
    finished = time.time() - 600           # pane last printed when it finished
    server._prev_session_timestamps = {name: started_working}

    result = _poll([name], {name: finished}, {name: _probe(name, "idle")}, tmp_path)

    assert _entry(result, name)["updated_at"] == pytest.approx(finished, abs=1), (
        "reported the pre-outage timestamp for a state that changed during it"
    )


def test_a_working_session_keeps_its_start_time_across_a_restart(clean_state, tmp_path):
    """The counterweight: elapsed working time must not collapse to the last
    line the pane happened to print.

    The case that isolates this from the startup clamp is a session working
    quietly — mid tool call, last output a minute ago, so its activity is
    newer than when it started working but still predates us. Without the
    WORKING guard that output would be read as a transition and "작업중 1h"
    would become "작업중 1m".
    """
    name = "claude_demo"
    started = time.time() - 3600
    last_output = time.time() - 60
    server._prev_session_timestamps = {name: started}

    with patch.object(server, "_PROCESS_START", time.time()):
        result = _poll([name], {name: last_output},
                       {name: _probe(name, "working")}, tmp_path)

    assert _entry(result, name)["updated_at"] == pytest.approx(started, abs=1), (
        "a working session must keep how long it has been working"
    )


def test_pane_noise_after_startup_does_not_reset_a_settled_badge(clean_state, tmp_path):
    """Output is not proof that the session changed state.

    A pane can keep printing with nothing happening logically — a footer that
    repaints, a `tail -f` someone left running. tmux's session_activity records
    any pty write. Adopting it would put the badge back at zero, which is the
    bug this whole mechanism exists to prevent, just narrowed to noisy panes.

    What separates the two: a transition that happened while we were down
    printed before this process existed. Noise keeps printing after it.
    """
    name = "claude_demo"
    went_idle = time.time() - 7200
    server._prev_session_timestamps = {name: went_idle}
    startup = time.time() - 2
    noise_since_startup = time.time()

    with patch.object(server, "_PROCESS_START", startup):
        result = _poll([name], {name: noise_since_startup},
                       {name: _probe(name, "idle")}, tmp_path)

    assert _entry(result, name)["updated_at"] == pytest.approx(went_idle, abs=1), (
        "pane chatter was mistaken for a state change and zeroed the badge"
    )


def test_output_from_during_the_outage_is_still_accepted(clean_state, tmp_path):
    """The counterweight: output predating startup is the transition evidence."""
    name = "claude_demo"
    started_working = time.time() - 7200
    finished_while_down = time.time() - 30
    server._prev_session_timestamps = {name: started_working}

    with patch.object(server, "_PROCESS_START", time.time() - 10):
        result = _poll([name], {name: finished_while_down},
                       {name: _probe(name, "idle")}, tmp_path)

    assert _entry(result, name)["updated_at"] == pytest.approx(finished_while_down, abs=1)


def test_settled_session_untouched_since_the_outage_keeps_its_timestamp(clean_state, tmp_path):
    """Nothing happened while we were down — do not move the clock forward."""
    name = "claude_demo"
    went_idle = time.time() - 7200
    server._prev_session_timestamps = {name: went_idle}

    result = _poll([name], {name: went_idle - 5}, {name: _probe(name, "idle")}, tmp_path)

    assert _entry(result, name)["updated_at"] == pytest.approx(went_idle, abs=1)


def test_a_crash_mid_write_does_not_destroy_the_saved_timestamps(clean_state, tmp_path):
    """A truncated file reloads as {} and wipes every badge — the original bug.

    The write must not be able to leave the real file half-written, so it goes
    to a temporary file and is renamed into place.
    """
    import json
    path = tmp_path / "ts.json"
    good = {"claude_demo": time.time() - 3600}
    path.write_text(json.dumps(good))

    name = "claude_demo"
    server._prev_session_timestamps = dict(good)
    with patch.object(server.json, "dump", side_effect=OSError("disk full")):
        _poll([name], {name: good[name]}, {name: _probe(name, "idle")}, tmp_path)

    assert json.loads(path.read_text()) == good, "the previous file was destroyed"


def test_push_dedup_state_does_not_outlive_its_session(clean_state, tmp_path):
    """Worktree sessions come and go; their dedup entries should not pile up."""
    server._pushed_completions["claude_gone"] = time.time()
    # Another session is still listed: an EMPTY listing is how a failed tmux
    # call looks, and must not forget anything (see the next test).
    _poll(["claude_here"], {}, {"claude_here": _probe("claude_here")}, tmp_path)
    assert "claude_gone" not in server._pushed_completions


def test_an_empty_listing_does_not_forget_pushed_completions(clean_state, tmp_path):
    server._pushed_completions["claude_kept"] = time.time()
    _poll([], {}, {}, tmp_path)
    assert "claude_kept" in server._pushed_completions


def test_timestamps_are_written_for_the_next_process(clean_state, tmp_path):
    name = "claude_demo"
    went_idle = time.time() - 3600
    server._prev_session_timestamps = {name: went_idle}

    _poll([name], {name: went_idle}, {name: _probe(name, "idle")}, tmp_path)

    import json
    saved = json.loads((tmp_path / "ts.json").read_text())
    assert saved[name] == pytest.approx(went_idle, abs=1)
