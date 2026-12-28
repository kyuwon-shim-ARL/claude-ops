"""Restart reporting is read-only. Never test against a user's tmux server."""

import time

from ctb_dashboard import cxa_status as cxa


THREAD = "a1234567-1234-1234-1234-123456789abc"
WHEN = 1_790_000_000


def job(pane, epoch=WHEN):
    stamp = time.strftime("%Y-%m-%d_%H:%M:%S", time.localtime(epoch))
    return f"{stamp} [{pane}] codex 재시작 시작 (idle 대기 최대 1800s, 중단 안 함)"


def test_restart_receipt_needs_a_live_matching_thread_and_a_new_process():
    lines = [job("%1"), f"[%1] codex resume --no-alt-screen {THREAD} 재시작됨"]
    jobs = cxa.jobs(lines, WHEN)
    live = cxa.Pane("%1", "codex_alpha", 123, WHEN+15)
    assert cxa.outcome(live, WHEN, jobs, {THREAD}, 1) == "resumed"
    assert cxa.outcome(live, WHEN, jobs, {"different"}, 1) == "other_thread"
    assert cxa.outcome(live, WHEN, jobs, set(), 0) == "unverified"
    assert cxa.outcome(live, WHEN, {}, {THREAD}, 1) == "started"
    old = cxa.Pane("%1", "codex_alpha", 120, WHEN-100)
    assert cxa.outcome(old, WHEN, jobs, {THREAD}, 1) == "stale"
    assert cxa.outcome(old, WHEN, jobs, {THREAD}, 2) == "multiple"
    assert cxa.outcome(old, WHEN, jobs, set(), 0) == "no_thread"
    assert cxa.outcome(old, 0, jobs, {THREAD}, 1) == "unknown"


def test_interleaved_timeouts_and_retries_never_borrow_an_old_result():
    lines = [job("%1", WHEN-3600), f"[%1] codex resume {THREAD} 재시작됨",
             job("%2"), job("%3"),
             "[claude-force-exit] %2: 세션이 1800s 동안 작업 중 — 끊지 않고 포기",
             "[%2] 종료 실패 — 스킵",
             "[claude-force-exit] %3: 입력창에 사람이 친 내용이 있어 재시작 취소",
             "[%3] 종료 실패 — 스킵"]
    jobs = cxa.jobs(lines, WHEN)
    assert "%1" not in jobs
    old = cxa.Pane("%2", "codex_beta", 120, WHEN-50)
    assert cxa.outcome(old, WHEN, jobs, {THREAD}, 1) == "timeout"
    assert cxa.outcome(cxa.Pane("%3", "codex_c", 44, WHEN-1), WHEN, jobs, {THREAD}, 1) == "draft"
    assert cxa.outcome(old, WHEN, cxa.jobs(lines+[job("%2", WHEN+1900)], WHEN), {THREAD}, 1) == "stale"
    old.pending = True
    assert cxa.outcome(old, WHEN, jobs, {THREAD}, 1) == "pending"


def test_excludes_explicit_commands_without_matching_a_word_in_a_prompt():
    assert cxa.is_tui(["codex", "-c", "note=exec", "--no-daemon", "resume", THREAD])
    assert cxa.is_tui(["codex", "read app-server and review the changes"])
    assert not cxa.is_tui(["codex", "--model", "gpt-test", "exec", "task"])
    assert not cxa.is_tui(["codex", "app-server", "daemon", "start"])


def test_timeouts_only_use_the_last_sample_from_the_worker_that_timed_out():
    runs = {"%1": (WHEN, "timeout"), "%2": (WHEN, "timeout"), "%3": (WHEN, "timeout")}

    def sample(seconds, pid, pane, msg):
        stamp = time.strftime("%Y-%m-%d_%H:%M:%S", time.localtime(WHEN + seconds))
        return f"{stamp} pid={pid} [force-exit] %{pane}: {msg}"

    work = "재시작 대기 15s — codex=WORKING/empty 기록=턴진행"
    ask = "재시작 대기 30s — codex=WAITING_INPUT/none"
    end = "idle 미확보 45s — 중단 금지 모드라 키 입력 없이 포기"
    events = [sample(-100, 10, 3, work), sample(-70, 10, 3, end),
              sample(15, 12, 1, work), sample(16, 13, 2, work),
              sample(30, 12, 1, ask), sample(31, 14, 3, ask),
              sample(45, 12, 1, end), sample(46, 13, 2, end), sample(46, 15, 3, end)]
    assert cxa.timeout_reasons(events, runs) == {"%1": "입력 대기", "%2": "작업 중"}


def test_cli_reports_the_current_pane_and_issues_without_reading_credentials(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cxa, "marker", lambda: (tmp_path, WHEN))
    monkeypatch.setenv("TMUX_PANE", "%1")
    monkeypatch.setenv("CXA_RESTART_LOG", str(tmp_path / "restart"))
    (tmp_path / "restart").write_text(job("%1") + f"\n[%1] codex resume {THREAD} 재시작됨\n")
    (tmp_path / "auth.json").mkdir()  # Reading this as a file would fail.
    panes = [cxa.Pane("%1", "codex_here", 1, WHEN+15), cxa.Pane("%2", "codex_old", 2, WHEN-30),
             cxa.Pane("%3", "codex_other", 3, WHEN+80)]
    monkeypatch.setattr(cxa, "scan", lambda *_: {p.pane: p for p in panes})
    monkeypatch.setattr(cxa, "threads", lambda *_: ({THREAD}, 1))
    monkeypatch.setattr(cxa.sys, "argv", ["cxa status"])
    cxa.main()
    output = capsys.readouterr().out
    assert "codex_old" in output and "codex_other" not in output
    assert "codex_here  같은 대화 재개  ← 현재 창" in output
    monkeypatch.setattr(cxa.sys, "argv", ["cxa status", "--all"])
    cxa.main()
    assert "codex_other  전환 후 시작" in capsys.readouterr().out


def test_a_receipt_without_a_running_tui_stays_unconfirmed_in_an_open_pane(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cxa, "marker", lambda: (tmp_path, WHEN))
    monkeypatch.setenv("CXA_RESTART_LOG", str(tmp_path / "restart"))
    (tmp_path / "restart").write_text(
        job("%1") + f"\n[%1] codex resume {THREAD} 재시작됨\n" + job("%9") + "\n")
    monkeypatch.setattr(cxa, "_workers", set)
    monkeypatch.setattr(cxa, "_run", lambda cmd, *_: (
        ["%1\tcodex_back_at_shell\t/dev/pts/1", "%2\tunrelated\t/dev/pts/2"]
        if cmd == "tmux" else []))
    monkeypatch.setattr(cxa.sys, "argv", ["cxa status"])
    cxa.main()
    output = capsys.readouterr().out
    assert "codex_back_at_shell  Codex 실행 미확인" in output
    assert "미확인 1" in output and "같은 대화 재개 0" in output
    assert "%9" not in output and "unrelated" not in output
    assert cxa.dashboard() == {}


def test_no_marker_or_failed_probe_does_not_flag_every_session(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    assert not cxa.dashboard()
    (tmp_path / "accounts").mkdir()
    (tmp_path / "accounts/.switched").touch()

    def failed(_):
        raise OSError("no tmux server")

    monkeypatch.setattr(cxa, "scan", failed)
    assert not cxa.dashboard()


def test_pending_requires_live_worker_and_a_single_stale_pane_keeps_a_warning(monkeypatch):
    monkeypatch.setattr(cxa, "marker", lambda: (None, WHEN))
    rows = [cxa.Pane("%1", "codex_a", 1, WHEN+50), cxa.Pane("%2", "codex_b", 2, WHEN-1, True),
            cxa.Pane("%3", "codex_c", 3, WHEN-30), cxa.Pane("%4", "codex_c", 4, WHEN-10, True)]
    monkeypatch.setattr(cxa, "scan", lambda _: {r.pane:r for r in rows})
    assert cxa.dashboard() == {"codex_b":"pending", "codex_c":"stale"}
    rows[1].pending = False
    assert cxa.dashboard()["codex_b"] == "stale"


def test_poll_and_stream_publish_warning_changes_only_for_codex(monkeypatch):
    from ctb_dashboard import server

    names = ["codex_live", "claude_project", "codex_shell"]
    monkeypatch.setattr(server, "get_all_claude_sessions", lambda: names)
    monkeypatch.setattr(server, "get_sessions_activity", lambda: {})
    monkeypatch.setattr(server, "load_context_by_tmux_session", lambda: {})
    monkeypatch.setattr(server, "shell_sessions", lambda _: {"codex_shell"})
    monkeypatch.setattr(server, "get_session_path", lambda _: "/tmp")
    monkeypatch.setattr(server, "_probe_session", lambda name:
                        (name, "idle", "/tmp", None, None, "", None, None, None, "", "", "screen"))
    warnings = dict.fromkeys(names, "pending")
    monkeypatch.setattr(server, "_cxa_warnings", lambda: warnings)
    first = server._poll_sessions()
    assert {s["name"]:s["cxa"] for s in first["sessions"] if "cxa" in s} == {"codex_live":"pending"}
    warnings["codex_live"] = "stale"
    second = server._poll_sessions()
    warnings.clear()
    final = server._poll_sessions()
    assert len({s["_hash"] for s in (first, second, final)}) == 3
    assert all("cxa" not in s for s in final["sessions"])
