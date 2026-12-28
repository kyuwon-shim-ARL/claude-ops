"""Usage opened in a CLI is a live interaction, not an assistant turn."""

import json
import os
import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from ctb_dashboard import answer_source, cli_controls, codex_menu, codex_state, cxa_status, server
import test_session_models
from test_session_models import A, API, C, EMPTY, PERMISSIONS, _steps

control = test_session_models.control

PICKER = """  Usage
  Account usage and resets.

› 1. View analytics  Usage history
  2. Redeem reset    Check availability

  enter open · esc back
"""
LOADING = """ Usage

 ────────────────────────────────────────────────────────
 Loading…

 esc back
 R retry
"""
REPORT = """ Usage · Business · demo@example.test
  1 Overview   2 Credits   3 Tokens   4 Plugins   5 Skills
 ────────────────────────────────────────────────────────
 g Daily

              7.4B               6h 8m
          Lifetime tokens       Longest chat
 Statistics as of Dec 21, 2026

 pgup/pgdn scroll · esc back
 tab/1–5 report · z dashboard · ? help · R refresh
"""
TOKENS = REPORT.replace("g Daily", "g Model · m All models").replace("pgup/pgdn scroll", "←/→ day")


def test_usage_menu_opens_only_analytics_and_can_close_or_navigate(control, monkeypatch):
    control.screen = "private history\n" + PICKER
    before = control.get()
    assert before["menu"]["kind"] == "usage" and "private history" not in str(before)
    assert not before["empty"] and not before["choices"]
    assert not control.get(A).get("menu")
    assert not control.log
    assert TestClient(server.app).get(API + C + "/controls").status_code == 403
    for key in (1, 2, "next", "previous", "refresh"):
        assert control.pick(before, key).status_code == 409
    assert not control.log
    _steps(control, monkeypatch, ("1", LOADING), ("3", TOKENS), ("Right", TOKENS.replace("7.4B", "7.7B")),
           ("R", REPORT), ("PageDown", REPORT.replace("7.4B", "7.5B")), ("Escape", EMPTY))
    assert control.pick(before, 0).json()["status"] == "navigated"
    assert control.pick(before, 0).status_code == 409
    assert control.get()["menu"]["loading"] is True
    control.screen = REPORT
    current = control.get()
    assert current["menu"]["kind"] == "usage_report"
    assert "7.4B" in current["menu"]["report"]
    assert codex_state.detect_codex_state(REPORT) == server.SessionState.WAITING_INPUT
    assert control.pick(current, 5).status_code == 409
    for key in (2, "next", "refresh", "next", "back"):
        assert control.pick(control.get(), key).json()["status"] == "navigated"
    assert control.log == ["1", "3", "Right", "R", "PageDown", "Escape"]
    assert not control.get()["menu"]


def test_usage_menu_wrapping_and_identity_changes_do_not_select_reset(control, monkeypatch):
    control.screen = (PICKER.replace("Usage history", "").replace("Check availability", "")
                      .replace("and resets", "and\n  resets").replace("esc back", "esc\n  back"))
    data = control.get()
    assert data["menu"]["kind"] == "usage"
    control.screen = control.screen.replace("› 1.", "  1.").replace("  2.", "› 2.")
    assert control.pick(data, 0).status_code == 409
    control.pid += 1
    assert control.pick(data, "back").status_code == 409
    _steps(control, monkeypatch, ("1", REPORT), ("Escape", EMPTY))
    assert control.pick(control.get(), 0).status_code == 200
    old = control.get()
    control.screen = REPORT.replace("demo@", "second@")
    assert control.pick(old, "back").status_code == 409
    assert control.pick(control.get(), "back").json()["status"] == "navigated"
    assert control.log == ["1", "Escape"]


def test_ambiguous_usage_and_unrecognized_menu_only_offer_terminal(control):
    control.screen = PICKER
    old = control.get()
    for screen in (PICKER.replace("analytics", "settings"), PICKER.replace("  2.", "› 2."),
                   PICKER.replace("Usage history", "Apply now"), PICKER.replace("Usage\n", "Other\n"),
                   PICKER.replace("enter open", "enter continue"), PERMISSIONS):
        control.screen = screen
        assert control.get()["menu"] == {"kind": "other"}
        assert control.pick(old, 0).status_code == 409
    for screen in (PICKER + EMPTY, REPORT + EMPTY, REPORT + "shell$ ", "output\n" + REPORT,
                   REPORT.replace("R refresh", "R redeem"), REPORT.replace("Usage ·", "Login ·"),
                   REPORT.replace("7.4B", "\u202e7.4B"), "  enter open · esc back"):
        control.screen = screen
        assert not control.get()["menu"]
    assert not control.log


def test_report_narrow_layout_and_loading_do_not_accept_unadvertised_actions(control, monkeypatch):
    control.screen = REPORT.replace("1 Overview   2 Credits   3 Tokens   4 Plugins   5 Skills",
                                    "Overview   Credits   Tokens   ›").replace(
        "tab/1–5 report · z dashboard · ? help", "tab report · z all · ?")
    data = control.get()
    assert data["menu"]["kind"] == "usage_report" and not data["menu"]["numbered"]
    assert control.pick(data, 1).status_code == 409
    assert control.pick(data, "Enter").status_code == 422
    _steps(control, monkeypatch, ("Tab", REPORT), ("Escape", EMPTY))
    assert control.pick(data, "tab").json()["status"] == "navigated"
    control.screen = LOADING
    assert control.pick(control.get(), 0).status_code == 409
    assert control.pick(control.get(), "back").json()["status"] == "navigated"
    assert control.log == ["Tab", "Escape"]


def test_tab_can_be_loading_after_account_name_and_dates_appear(control):
    control.screen = REPORT.replace(REPORT[REPORT.index(" g Daily"):REPORT.index(" pgup/pgdn")],
                                    " r 7d/30d · Dec 16–Dec 22, 2026\n\n Loading…\n\n")
    data = control.get()
    assert data["menu"]["loading"]
    assert control.pick(data, 2).status_code == 409 and not control.log


def test_wide_usage_overview_removes_empty_margin_and_pairs_numbers_with_captions(control):
    control.screen = REPORT.replace("              7.4B", " "*163+"7.4B").replace(
        "          Lifetime", " "*158+"Lifetime").replace(" Statistics", " "*143+"Statistics")
    report = control.get()["menu"]["report"]
    assert " "*50 not in report
    assert "누적 토큰  7.4B" in report and "가장 긴 대화  6h 8m" in report


def test_narrow_usage_overview_keeps_wrapped_metrics_together(control):
    control.screen = REPORT.replace(" Statistics", "     1 days       12 days\n"
                                    "  Current streak   Longest streak\n\n Statistics")
    report = control.get()["menu"]["report"]
    assert "현재 연속 사용  1일" in report and "최장 연속 사용  12일" in report
    assert "Statistics as of" in report


def test_mcp_field_with_unrecognized_text_input_still_gets_a_manual_badge(control):
    control.screen = "  Field 1/2\n  Enter your response\n  enter to submit | esc to cancel\n"
    assert control.get()["menu"] == {"kind": "other"}
    assert not control.log


def test_staying_at_report_edge_is_not_a_failed_send(control, monkeypatch):
    control.screen = REPORT
    _steps(control, monkeypatch, ("PageUp", REPORT))
    assert control.pick(control.get(), "previous").json()["status"] == "unchanged"
    assert control.log == ["PageUp"]


def test_other_picker_with_live_hint_has_no_action_and_is_not_a_question_event(control):
    control.screen = "  New dialog\n  › 1. Test\n    2. More\n  Enter to proceed, Esc to go back\n"
    data = control.get()
    assert data["menu"] == {"kind": "other"}
    assert not data["choices"] and not data["command_approval"] and not control.log
    control.screen += EMPTY
    assert not control.get()["menu"]


def _switch(control, tmp_path, monkeypatch, *, before=False, claude=False):
    folder = tmp_path / "accounts"
    folder.mkdir()
    if claude:
        monkeypatch.setenv("CCA_HOME", str(folder))
    marker = folder / ".switched"
    marker.touch()
    switched = time.time() - 100
    os.utime(marker, (switched, switched))
    (folder / ".current").write_text("team-02\n")
    boot = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
    started = int((switched + (-40 if before else 40) - boot) * os.sysconf("SC_CLK_TCK"))
    monkeypatch.setattr(cli_controls, "locate", lambda name: cli_controls.Target(name, "%7", control.pid, str(started)))
    control.info["usage"].update(as_of=datetime.fromtimestamp(switched-500, timezone.utc).isoformat(),
        limits=[{"minutes": 10080, "remaining": 6, "reset": int(switched+6000)}])
    return marker


def _footer(line):
    return EMPTY.replace("GPT-Test high", line + " · GPT-Test high")


def _quota_sample(when, minutes, reset):
    return {"timestamp": datetime.fromtimestamp(when, timezone.utc).isoformat(), "type": "event_msg",
            "payload": {"type": "token_count", "rate_limits": {"limit_id": "codex", "primary": {
                "used_percent": 23, "window_minutes": minutes, "resets_at": reset}}}}


def _rollout(home, *events, source="cli"):
    path = home / "sessions/2026/12/24/rollout-peer.jsonl"
    path.parent.mkdir(parents=True)
    rows = [{"type": "session_meta", "payload": {"source": source}}, *events]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return path


@pytest.mark.parametrize("minutes", [300, 10080])
def test_first_footer_after_dashboard_start_finds_same_login_reset_without_opening_peer(
        control, tmp_path, monkeypatch, minutes):
    marker = _switch(control, tmp_path, monkeypatch)
    now = int(time.time())
    path = _rollout(tmp_path, _quota_sample(now-15, minutes, now+1200))
    started = marker.stat().st_mtime + 20
    peer = cxa_status.Pane("%9", "codex_peer", os.getpid(), started)
    monkeypatch.setattr(cxa_status, "scan", lambda home: {"%9": peer})
    control.screen = _footer("5h 25% left · weekly 98% left")
    with path.open("rb"):
        assert not cxa_status.dashboard()
        usage = control.get()["usage"]
    assert usage["limits"] == [
        dict(minutes=300, remaining=25, reset=now+1200 if minutes == 300 else 0),
        dict(minutes=10080, remaining=98, reset=now+1200 if minutes == 10080 else 0)]
    assert usage["total"] == 130 and usage["quota_source"] == "terminal"
    assert not control.log


@pytest.mark.parametrize("bad", ["old_process", "old_sample", "pending", "other_home", "subagent",
                                 "expired", "future", "other_service", "quoted", "unknown_login"])
def test_footer_does_not_borrow_an_unverified_reset(control, tmp_path, monkeypatch, bad):
    marker = _switch(control, tmp_path, monkeypatch)
    now = int(time.time())
    peer = cxa_status.Pane("%9", "codex_peer", os.getpid(), now-50)
    monkeypatch.setattr(cxa_status, "scan", lambda home: {"%9": peer})
    at = {"old_sample": now-150, "future": now+600}.get(bad, now-20)
    sample = _quota_sample(at, 10080, now-1 if bad == "expired" else now+1200)
    if bad == "old_process":
        peer.started = now-200
    if bad == "pending":
        peer.pending = True
    if bad == "other_service":
        sample["payload"]["rate_limits"]["limit_id"] = "other"
    if bad == "quoted":
        sample["type"] = "response_item"
    if bad == "unknown_login":
        (marker.parent / ".current").unlink()
    home = tmp_path / "other" if bad == "other_home" else tmp_path
    path = _rollout(home, sample, source={"subagent": "review"} if bad == "subagent" else "cli")
    control.screen = _footer("weekly 98% left")
    with path.open("rb"):
        cxa_status.dashboard()
        assert control.get()["usage"]["limits"] == [dict(minutes=10080, remaining=98, reset=0)]


def test_cold_read_uses_the_latest_timestamp_per_window_and_skips_partial_lines(
        control, tmp_path, monkeypatch):
    _switch(control, tmp_path, monkeypatch)
    now = int(time.time())
    peer = cxa_status.Pane("%9", "codex_peer", os.getpid(), now-80)
    monkeypatch.setattr(cxa_status, "scan", lambda home: {"%9": peer})
    path = _rollout(tmp_path, _quota_sample(now-60, 300, now+12),
                    _quota_sample(now-40, 300, now+3600), _quota_sample(now-20, 10080, now+7200))
    with path.open("a") as writer:
        writer.write('{"type":"event_msg","payload":{"type":"token_count","rate_limits":')
    control.screen = _footer("5h 81% left · weekly 55% left")
    with path.open("rb"):
        cxa_status.dashboard()
        assert control.get()["usage"]["limits"] == [dict(minutes=300, remaining=81, reset=now+3600),
                                                   dict(minutes=10080, remaining=55, reset=now+7200)]
        # A new pane polling the same login must not reread all open files.
        monkeypatch.setattr(answer_source, "open_rollouts", lambda pid: pytest.fail("repeated file scan"))
        control.pid += 1
        control.screen = _footer("5h 80% left")
        assert control.get()["usage"]["limits"] == [dict(minutes=300, remaining=80, reset=now+3600)]


def test_same_login_shares_only_reset_and_never_overwrites_a_sessions_own_record(
        control, tmp_path, monkeypatch):
    _switch(control, tmp_path, monkeypatch)
    now = int(time.time())
    stamp = datetime.fromtimestamp(now-15, timezone.utc).isoformat()
    control.info["usage"].update(as_of=stamp, limits=[dict(minutes=300, remaining=47, reset=now+1800),
                                                     dict(minutes=10080, remaining=77, reset=now+7200)])
    assert control.get("codex_peer")["usage"]["limits"][1]["reset"] == now+7200
    control.pid += 1
    own = [dict(minutes=300, remaining=42, reset=now+1000), dict(minutes=10080, remaining=62, reset=0)]
    control.info["usage"].update(as_of=stamp, limits=own)
    view = control.get()["usage"]
    assert view["limits"] == [own[0], dict(minutes=10080, remaining=62, reset=now+7200)]
    assert own[1]["reset"] == 0
    assert view["as_of"] == stamp and "quota_source" not in view


def test_shared_reset_stops_at_account_switch_even_when_the_label_is_reused(
        control, tmp_path, monkeypatch):
    marker = _switch(control, tmp_path, monkeypatch)
    now = int(time.time())
    control.info["usage"].update(as_of=datetime.fromtimestamp(now-90, timezone.utc).isoformat(),
                                 limits=[dict(minutes=10080, remaining=65, reset=now+3200)])
    control.get("codex_peer")
    control.pid += 1
    control.info["usage"] = {}
    control.screen = _footer("weekly 64% left")
    assert control.get()["usage"]["limits"][0]["reset"] == now+3200
    (marker.parent / ".current").write_text("different\n")
    assert control.get()["usage"]["limits"][0]["reset"] == 0
    (marker.parent / ".current").write_text("team-02\n")
    os.utime(marker, (now-70, now-70))
    assert control.get()["usage"]["limits"][0]["reset"] == 0


def test_shared_reset_expires_even_if_the_live_percentage_does_not_change(control, tmp_path, monkeypatch):
    _switch(control, tmp_path, monkeypatch)
    now = int(time.time())
    control.info["usage"].update(as_of=datetime.fromtimestamp(now-15, timezone.utc).isoformat(),
                                 limits=[dict(minutes=300, remaining=24, reset=now+60)])
    control.get("codex_peer")
    control.info["usage"] = {}
    control.screen = _footer("5h 20% left")
    assert control.get()["usage"]["limits"][0]["reset"] == now+60
    monkeypatch.setattr(time, "time", lambda: now+61)
    assert control.get()["usage"]["limits"] == [dict(minutes=300, remaining=20, reset=0)]


def test_menu_can_complete_a_newer_record_without_reusing_the_older_footer(control, tmp_path, monkeypatch):
    _switch(control, tmp_path, monkeypatch)
    now = int(time.time())
    control.info["usage"].update(as_of=datetime.fromtimestamp(now-15, timezone.utc).isoformat(),
                                 limits=[dict(minutes=10080, remaining=43, reset=now+3600)])
    control.get("codex_peer")
    control.info["usage"] = {}
    control.screen = _footer("weekly 42% left")
    control.get()
    control.screen = PICKER
    control.info["usage"].update(as_of=datetime.now(timezone.utc).isoformat(),
                                 limits=[dict(minutes=10080, remaining=41.5, reset=0)])
    assert control.get()["usage"]["limits"] == [dict(minutes=10080, remaining=41.5, reset=now+3600)]


def test_switched_account_hides_old_limits_before_first_new_turn(control, tmp_path, monkeypatch):
    marker = _switch(control, tmp_path, monkeypatch)
    control.screen = _footer("Context 42% left · weekly 98% left · 3.19M used")
    result = control.get()
    quota = result["usage"]
    assert quota["limits"] == [dict(minutes=10080, remaining=98, reset=0)]
    assert quota["quota_source"] == "terminal" and quota["account_slot"] == "team-02"
    assert quota["total"] == 130 and quota["as_of"] != control.info["usage"]["as_of"]
    assert control.info["usage"]["limits"][0]["remaining"] == 6
    assert result["current"] == "gpt-test"
    control.screen = PICKER
    assert control.get()["usage"]["limits"] == quota["limits"]
    marker.touch()
    (marker.parent / ".current").write_text("team-03\n")
    assert control.get()["usage"]["limits"] == []
    assert control.get()["usage"]["quota_source"] == "restart"
    assert not control.log


@pytest.mark.parametrize("claude", [False, True])
def test_pre_switch_process_does_not_claim_the_new_account(control, tmp_path, monkeypatch, claude):
    _switch(control, tmp_path, monkeypatch, before=True, claude=claude)
    control.screen = _footer("Context 42% left · weekly 6% left")
    control.info["usage"]["as_of"] = datetime.now(timezone.utc).isoformat()
    usage = control.get(A if claude else C)["usage"]
    assert usage["limits"] == [] and usage["quota_source"] == "restart"
    assert usage["total"] == 130


def test_unavailable_limits_never_borrow_other_panes_or_quoted_footer(control, tmp_path, monkeypatch):
    marker = _switch(control, tmp_path, monkeypatch)
    (marker.parent / ".current").unlink()
    (marker.parent / ".current").symlink_to(tmp_path / "models_cache.json")
    for screen in ("  Context 40% left · weekly 84% left\n" + EMPTY,
                   _footer("Context 6% left"), _footer("weekly 101% left"),
                   _footer("weekly 98% left") + "shell$ ", _footer("weekly 98% left · weekly 6% left")):
        control.screen = screen
        data = control.get()["usage"]
        assert data["limits"] == [] and data["quota_source"] == "waiting"
        assert not data.get("account_slot")
    control.screen = _footer("5h 25% left · weekly 98% left")
    usage = control.get()["usage"]
    assert [(w["minutes"], w["remaining"]) for w in usage["limits"]] == [(300, 25), (10080, 98)]
    control.screen = REPORT
    control.pid += 1
    assert not control.get()["usage"]["limits"]


def test_fresh_transcript_keeps_the_reset_and_other_windows(control, tmp_path, monkeypatch):
    _switch(control, tmp_path, monkeypatch)
    now = int(time.time())
    fresh = [dict(minutes=300, remaining=30, reset=now+100),
             dict(minutes=10080, remaining=98, reset=now+400)]
    control.info["usage"].update(as_of=datetime.now(timezone.utc).isoformat(), limits=fresh)
    control.screen = _footer("weekly 98% left")
    assert control.get()["usage"]["limits"] == fresh
    assert not control.log


@pytest.mark.parametrize("minutes,field", [(300, "5h"), (10080, "weekly")])
def test_footer_update_keeps_the_current_accounts_known_reset(control, tmp_path, monkeypatch, minutes, field):
    _switch(control, tmp_path, monkeypatch)
    now = int(time.time())
    recorded = dict(minutes=minutes, remaining=57.25, reset=now+3600)
    control.info["usage"].update(as_of=datetime.fromtimestamp(now-75, timezone.utc).isoformat(),
                                 limits=[recorded])
    control.screen = _footer(field + " 56% left")
    quota = control.get()["usage"]
    assert quota["quota_source"] == "terminal"
    assert quota["limits"] == [dict(minutes=minutes, remaining=56, reset=now+3600)]
    assert recorded["remaining"] == 57.25
    recorded["reset"] = now-1
    assert control.get()["usage"]["limits"][0]["reset"] == 0


def test_direct_login_replaces_cached_account_and_old_footer_even_when_mtime_preserved(
        control, tmp_path, monkeypatch):
    _switch(control, tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path))
    control.screen = _footer("weekly 6% left")
    assert control.get()["usage"]["limits"][0]["remaining"] == 6
    helper = tmp_path / "bin/cxa"
    helper.parent.mkdir()
    helper.write_text("#!/bin/sh\n"
                      'test "$1" = whoami && test -z "$CTB_CONTROL_SECRET" || exit 1\n'
                      'echo check >> "$HOME/checks"\n'
                      "echo 'slot:      team-03'\necho 'email:     user@example.invalid'\n")
    helper.chmod(0o700)
    monkeypatch.setenv("CTB_CONTROL_SECRET", "do-not-pass")
    auth = tmp_path / "auth.json"
    auth.write_text("untouched-private-text")
    os.utime(auth, (100, 100))
    for screen in (control.screen, PICKER):
        control.screen = screen
        view = control.get()["usage"]
        assert view["account_slot"] == "team-03" and view["quota_source"] == "restart"
        assert not view["limits"] and "team-02" not in str(view)
        assert "user@example" not in str(view) and "private" not in str(view)
    assert (tmp_path / "checks").read_text().splitlines() == ["check"]
    boot = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
    ticks = int((time.time()+1-boot)*os.sysconf("SC_CLK_TCK"))
    monkeypatch.setattr(cli_controls, "locate", lambda n: cli_controls.Target(n, "%7", 303, str(ticks)))
    assert not control.get()["usage"]["limits"]
    control.screen = _footer("weekly 99% left")
    assert control.get()["usage"]["limits"] == [dict(minutes=10080, remaining=99, reset=0)]
    assert not control.log


def test_direct_login_without_switcher_uses_fresh_reading_and_no_false_account(control, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    control.info["usage"].update(as_of="2024-03-01T00:09:01Z",
                                 limits=[dict(minutes=10080, remaining=6, reset=0)])
    control.screen = _footer("weekly 6% left")
    (tmp_path / "auth.json").touch()
    view = control.get()["usage"]
    assert not view.get("account_slot") and not view["limits"] and view["quota_source"] == "login"
    control.info["usage"].update(as_of=datetime.now(timezone.utc).isoformat(),
                                 limits=[dict(minutes=10080, remaining=97, reset=int(time.time())+300)])
    assert control.get()["usage"]["limits"] == control.info["usage"]["limits"]


def test_new_quota_record_beats_a_delayed_footer(control, tmp_path, monkeypatch):
    _switch(control, tmp_path, monkeypatch)
    control.info["usage"].update(as_of=datetime.now(timezone.utc).isoformat(),
                                 limits=[dict(minutes=10080, remaining=97.5, reset=int(time.time())+300)])
    control.screen = _footer("weekly 98% left")
    assert control.get()["usage"]['limits'] == control.info["usage"]["limits"]
    control.screen = PICKER
    assert control.get()["usage"]['limits'] == control.info["usage"]["limits"]


def test_different_codex_home_does_not_inherit_switcher_or_quota(control, tmp_path, monkeypatch):
    _switch(control, tmp_path, monkeypatch)
    monkeypatch.setattr(cxa_status, "process_home", lambda proc: tmp_path / "another")
    control.screen = EMPTY
    assert not control.get()["usage"]["limits"]
    control.screen = _footer("weekly 82% left")
    view = control.get()["usage"]
    assert not view.get("account_slot")
    assert view["limits"] == [dict(minutes=10080, remaining=82, reset=0)]
