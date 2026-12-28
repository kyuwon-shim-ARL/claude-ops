"""The last answer of a Claude or Codex session, read from its transcript."""

import json
import os

import pytest

from ctb_dashboard import answer_source as a


def _jl(*rows):
    return [json.dumps(r) for r in rows]


def _user(text, **kw):
    return {"type": "user", "message": {"role": "user", "content": text}, **kw}


def _asst(*parts):
    content = [{"type": "text", "text": p} if isinstance(p, str) else p for p in parts]
    return {"type": "assistant", "message": {"role": "assistant", "content": content}}


TOOL_USE = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}
TOOL_RESULT = {"type": "user", "message": {"role": "user", "content": [
    {"type": "tool_result", "tool_use_id": "t1", "content": "file"}]}}


# --- Claude extraction ---------------------------------------------------------

def test_claude_joins_text_parts_and_skips_tool_use():
    lines = _jl(_user("q1"), _asst("old answer"),
                _user("q2"), _asst("first", TOOL_USE), TOOL_RESULT, _asst("second\n\n| a | b |"))
    assert a.claude_answer(lines) == "first\n\nsecond\n\n| a | b |"


def test_claude_tool_result_is_not_a_boundary():
    lines = _jl(_user("q"), _asst("before", TOOL_USE), TOOL_RESULT, _asst("after"))
    assert a.claude_answer(lines) == "before\n\nafter"


def test_claude_meta_and_command_wrappers_are_not_boundaries():
    lines = _jl(_user("q"), _asst("keep me"),
                _user("<local-command-caveat>x</local-command-caveat>", isMeta=True),
                _user("<command-name>/clear</command-name>"),
                _user("<local-command-stdout>ok</local-command-stdout>"),
                {"type": "user", "isMeta": True, "message": {"role": "user", "content": [
                    {"type": "text", "text": "Base directory for this skill"}]}})
    assert a.claude_answer(lines) == "keep me"


def test_claude_list_content_text_prompt_is_a_boundary():
    lines = _jl(_asst("old"), {"type": "user", "message": {"role": "user", "content": [
        {"type": "text", "text": "new question"}]}}, _asst("new"))
    assert a.claude_answer(lines) == "new"


def test_claude_shell_input_and_output_preserve_the_answer_for_copy():
    lines = _jl(_user("q"), _asst("original"), _user("<bash-input>pwd</bash-input>"),
                _user("<bash-stdout>example</bash-stdout><bash-stderr></bash-stderr>"),
                _user("<bash-stderr>error</bash-stderr>"))
    assert a.claude_answer(lines) == "original"


def test_claude_sidechain_and_thinking_ignored():
    lines = _jl(_user("q"),
                _asst({"type": "thinking", "thinking": "hmm"}, "real"),
                {**_asst("subagent talk"), "isSidechain": True})
    assert a.claude_answer(lines) == "real"


def test_claude_no_answer_is_empty():
    assert a.claude_answer(_jl(_user("q"))) == ""


# --- Codex ----------------------------------------------------------------------

def _cx_msg(text):
    return {"type": "response_item", "payload": {"type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": text}]}}


def _cx_user():
    return {"type": "event_msg", "payload": {"type": "item_completed",
            "item": {"type": "UserMessage", "content": []}}}


def _ev(t):
    return {"type": "event_msg", "payload": {"type": t}}


def test_codex_answer_after_last_user_message():
    lines = _jl(_ev("task_started"), _cx_user(), _cx_msg("old"), _ev("task_complete"),
                _ev("task_started"), _cx_user(),
                {"type": "response_item", "payload": {"type": "message", "role": "user",
                 "content": [{"type": "input_text", "text": "<environment_context>"}]}},
                _cx_msg("part one"), {"type": "response_item", "payload": {"type": "custom_tool_call"}},
                _cx_msg("part two"), _ev("task_complete"))
    md, streaming = a.codex_answer(lines)
    assert md == "part one\n\npart two"
    assert streaming is False


def test_codex_streaming_when_last_task_has_no_complete():
    lines = _jl(_ev("task_started"), _cx_user(), _cx_msg("a"), _ev("task_complete"),
                _ev("task_started"), _cx_user(), _cx_msg("partial"))
    md, streaming = a.codex_answer(lines)
    assert (md, streaming) == ("partial", True)


def test_codex_user_message_event_also_a_boundary():
    lines = _jl(_cx_msg("old"), _ev("user_message"), _cx_msg("new"))
    assert a.codex_answer(lines)[0] == "new"


# --- tail seek ---------------------------------------------------------------

def test_tail_drops_partial_first_line(tmp_path):
    p = tmp_path / "t.jsonl"
    rows = [json.dumps({"n": i, "pad": "x" * 50}) for i in range(100)]
    p.write_text("\n".join(rows) + "\n")
    got = a.tail_lines(str(p), max_bytes=500)
    assert got and all(json.loads(ln)["n"] >= 80 for ln in got)  # every line whole
    assert json.loads(got[-1])["n"] == 99


def test_tail_whole_file_keeps_first_line(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_text(json.dumps({"n": 0}) + "\n" + json.dumps({"n": 1}) + "\n")
    assert len(a.tail_lines(str(p), max_bytes=10_000)) == 2


# --- sanitizer ----------------------------------------------------------------

def test_html_keeps_table():
    html = a.render_html("| a | b |\n|---|---|\n| 1 | 2 |\n")
    assert "<table>" in html and "<th>a</th>" in html and "<td>2</td>" in html
    assert a.count_tables(html) == 1


def test_html_strips_script_onerror_and_javascript_href():
    md = ("hi <script>alert(1)</script>\n\n<img src=x onerror=alert(2)>\n\n"
          "[click](javascript:alert(3)) and [ok](https://example.com)\n\n"
          '<p onclick="alert(4)">p</p>\n\n<iframe src="x"></iframe>')
    html = a.render_html(md)
    assert "<script" not in html and "onerror" not in html and "<img" not in html
    assert "javascript:" not in html and "onclick" not in html and "<iframe" not in html
    assert 'href="https://example.com"' in html


# --- pane -> session mapping with fakes ------------------------------------------

def _fake_proc(root, procs):
    """procs: {pid: (comm, ppid, starttime)}"""
    for pid, (comm, ppid, st) in procs.items():
        d = root / str(pid)
        (d / "fd").mkdir(parents=True)
        (d / "comm").write_text(comm + "\n")
        fields = ["S", str(ppid)] + ["0"] * 17 + [str(st)]
        (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(fields) + "\n")


def _tmux_for(pane="%7", pid=100):
    def tmux(*args):
        return f"{pane} {pid}\n" if args[0] == "display" else None
    return tmux


def _hook(hook_dir, pane, pid, sid, event="Stop"):
    hook_dir.mkdir(exist_ok=True)
    (hook_dir / f"{pane.lstrip('%')}.{pid}.json").write_text(
        json.dumps({"pid": pid, "event": event, "session_id": sid, "t": 1}))


def _transcript(projects, sid, text):
    d = projects / "-some-cwd"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{sid}.jsonl"
    f.write_text("\n".join(_jl(_user("q"), _asst(text))) + "\n")
    return f


def test_claude_transcript_via_hook_record(tmp_path):
    proc = tmp_path / "proc"
    _fake_proc(proc, {100: ("bash", 1, 1), 101: ("claude", 100, 5), 102: ("node", 101, 6)})
    _hook(tmp_path / "hooks", "%7", 101, "sid-A")
    want = _transcript(tmp_path / "proj", "sid-A", "answer A")
    path, streaming = a.claude_transcript(
        "claude_x", tmux=_tmux_for(), proc_root=str(proc),
        hook_dir=str(tmp_path / "hooks"), projects_dir=str(tmp_path / "proj"))
    assert path == str(want) and streaming is False


def test_two_sessions_same_cwd_pick_by_session_id(tmp_path):
    proc = tmp_path / "proc"
    _fake_proc(proc, {100: ("bash", 1, 1), 101: ("claude", 100, 5),
                      200: ("bash", 1, 1), 201: ("claude", 200, 5)})
    _hook(tmp_path / "hooks", "%7", 101, "sid-A")
    _hook(tmp_path / "hooks", "%8", 201, "sid-B", event="UserPromptSubmit")
    fa = _transcript(tmp_path / "proj", "sid-A", "answer A")
    fb = _transcript(tmp_path / "proj", "sid-B", "answer B")
    kw = dict(proc_root=str(proc), hook_dir=str(tmp_path / "hooks"),
              projects_dir=str(tmp_path / "proj"))
    assert a.claude_transcript("a", tmux=_tmux_for("%7", 100), **kw) == (str(fa), False)
    assert a.claude_transcript("b", tmux=_tmux_for("%8", 200), **kw) == (str(fb), True)


def test_no_hook_record_is_an_error_not_a_fallback(tmp_path):
    proc = tmp_path / "proc"
    _fake_proc(proc, {100: ("bash", 1, 1), 101: ("claude", 100, 5)})
    _transcript(tmp_path / "proj", "newest", "unrelated newest transcript")
    with pytest.raises(a.AnswerError) as e:
        a.claude_transcript("x", tmux=_tmux_for(), proc_root=str(proc),
                            hook_dir=str(tmp_path / "hooks"), projects_dir=str(tmp_path / "proj"))
    assert e.value.status == 404


def test_hook_record_without_transcript_file_is_an_error(tmp_path):
    proc = tmp_path / "proc"
    _fake_proc(proc, {100: ("bash", 1, 1), 101: ("claude", 100, 5)})
    _hook(tmp_path / "hooks", "%7", 101, "ghost")
    (tmp_path / "proj").mkdir()
    with pytest.raises(a.AnswerError):
        a.claude_transcript("x", tmux=_tmux_for(), proc_root=str(proc),
                            hook_dir=str(tmp_path / "hooks"), projects_dir=str(tmp_path / "proj"))


def test_hook_record_of_a_dead_pid_is_ignored(tmp_path):
    proc = tmp_path / "proc"
    _fake_proc(proc, {100: ("bash", 1, 1), 101: ("claude", 100, 5)})
    _hook(tmp_path / "hooks", "%7", 999, "old-session")      # a previous claude
    _transcript(tmp_path / "proj", "old-session", "stale")
    with pytest.raises(a.AnswerError):
        a.claude_transcript("x", tmux=_tmux_for(), proc_root=str(proc),
                            hook_dir=str(tmp_path / "hooks"), projects_dir=str(tmp_path / "proj"))


def test_unknown_tmux_session_is_404():
    with pytest.raises(a.AnswerError) as e:
        a.pane_of("nope", tmux=lambda *x: None)
    assert e.value.status == 404


def test_codex_rollout_from_open_fd(tmp_path):
    proc = tmp_path / "proc"
    _fake_proc(proc, {100: ("bash", 1, 1), 101: ("node", 100, 2), 102: ("codex", 101, 3)})
    day = tmp_path / ".codex/sessions/2026/12/03"
    day.mkdir(parents=True)
    roll = day / "rollout-2026-12-03T10-00-00-abc.jsonl"
    roll.write_text("{}\n")
    os.symlink(str(roll), proc / "102/fd/5")
    os.symlink("/dev/null", proc / "102/fd/0")
    assert a.codex_rollout("codex_x", tmux=_tmux_for(), proc_root=str(proc)) == str(roll)


def test_codex_without_open_rollout_is_an_error(tmp_path):
    proc = tmp_path / "proc"
    _fake_proc(proc, {100: ("bash", 1, 1), 102: ("codex", 100, 3)})
    os.symlink("/dev/null", proc / "102/fd/0")
    with pytest.raises(a.AnswerError):
        a.codex_rollout("codex_x", tmux=_tmux_for(), proc_root=str(proc))


# --- route --------------------------------------------------------------------

def _client():
    from fastapi.testclient import TestClient
    import ctb_dashboard.server as srv
    return TestClient(srv.app), srv


def test_route_returns_markdown_html_and_streaming(monkeypatch):
    c, srv = _client()
    monkeypatch.setattr(a, "get_answer", lambda n, ag, **k: a.Answer(
        ag, "| a |\n|---|\n| 1 |", True, "x.jsonl"))
    r = c.get("/api/sessions/codex_foo/answer")
    j = r.json()
    assert r.status_code == 200 and j["agent"] == "codex" and j["streaming"] is True
    assert j["source"] == "x.jsonl" and "<table>" in j["html"] and j["markdown"].startswith("| a")


def test_route_error_status_and_korean_reason(monkeypatch):
    c, _ = _client()

    def boom(n, ag, **k):
        raise a.AnswerError(404, "기록 없음")
    monkeypatch.setattr(a, "get_answer", boom)
    r = c.get("/api/sessions/claude_foo/answer")
    assert r.status_code == 404 and r.json() == {"error": "기록 없음"}


def test_route_rejects_bad_name_and_shell_sessions():
    c, _ = _client()
    assert c.get("/api/sessions/bad name!/answer").status_code in (404, 422)
    assert c.get("/api/sessions/zsh_1/answer").status_code == 409


def test_descendants_reads_only_the_panes_own_processes(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    _fake_proc(proc, {100: ("bash", 1, 1), 101: ("claude", 100, 9), 102: ("node", 101, 5),
                      103: ("sh", 101, 7), 900: ("other", 1, 2)})
    want = [100, 102, 103, 101]
    assert a.descendants(100, str(proc)) == want      # no children files: full scan
    for pid, tids in {100: {100: "101"}, 101: {101: "102", 201: "103 "}, 102: {102: ""}}.items():
        for tid, kids in tids.items():
            (proc / str(pid) / "task" / str(tid)).mkdir(parents=True)
            (proc / str(pid) / "task" / str(tid) / "children").write_text(kids)
    # 103 exited before it was visited (no task directory). The rest remains.
    monkeypatch.setattr(a, "_process_table", lambda root: pytest.fail("scanned the host"))
    assert a.descendants(100, str(proc)) == want
