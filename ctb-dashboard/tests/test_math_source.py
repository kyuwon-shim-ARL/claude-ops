"""Claude Code's markdown renderer strips the backslash before ASCII
punctuation, so the pane shows a lossy copy of display math. The TeX comes
from the transcript instead; `shown` is what the pane will display for it,
which is how the client pairs the two. Also the /math endpoint."""

import json

import pytest
from fastapi.testclient import TestClient

import ctb_dashboard.server as _srv
from ctb_dashboard import math_source
from ctb_dashboard.server import app


def test_escape_rule_strips_backslash_before_ascii_punctuation():
    assert (math_source.apply_md_escapes(r"\{x\} \\ a\,b \_c \frac{1}{2}")
            == r"{x} \ a,b _c \frac{1}{2}")


def test_escape_keeps_backslash_before_letters_and_digits():
    assert math_source.apply_md_escapes(r"\alpha \1 \ ") == r"\alpha \1 \ "


def _msg(role, content):
    return json.dumps({"type": role, "message": {"role": role, "content": content}})


def test_extracts_dollar_and_bracket_blocks_multiline():
    text = "intro\n$$\n\\{x\\} + 1\n$$\nmid\n\\[\n\\frac{a}{b}\n\\]\nend"
    out = math_source.extract_blocks(text)
    assert out == [
        {"tex": "\\{x\\} + 1", "shown": "{x} + 1"},
        {"tex": "\\frac{a}{b}", "shown": "\\frac{a}{b}"},
    ]


def test_no_inline_math():
    assert math_source.extract_blocks("cost is $5 and $6, also \\(x\\)") == []


def test_blocks_from_lines_only_assistant_text():
    lines = [
        _msg("user", [{"type": "text", "text": "$$\nUSER\n$$"}]),
        _msg("assistant", [{"type": "tool_use", "name": "x", "input": {"c": "$$\nTOOL\n$$"}}]),
        "not json {",
        "",
        _msg("assistant", [{"type": "text", "text": "$$\nA\n$$"}]),
        _msg("assistant", "$$\nSTR\n$$"),
    ]
    out = math_source.blocks_from_lines(lines)
    assert [b["tex"] for b in out] == ["A"]


def test_read_blocks_uses_newest_transcript(tmp_path):
    cwd = "/home/u/proj"
    d = tmp_path / ".claude" / "projects" / "-home-u-proj"
    d.mkdir(parents=True)
    old = d / "old.jsonl"
    new = d / "new.jsonl"
    old.write_text(_msg("assistant", [{"type": "text", "text": "$$\nOLD\n$$"}]) + "\n")
    new.write_text(_msg("assistant", [{"type": "text", "text": "$$\nNEW\n$$"}]) + "\n")
    import os
    os.utime(old, (1, 1))
    assert math_source.read_blocks(cwd, home=str(tmp_path)) == {
        "blocks": [{"tex": "NEW", "shown": "NEW"}]}


def test_read_blocks_missing_dir_or_empty_cwd(tmp_path):
    assert math_source.read_blocks("/nope", home=str(tmp_path)) == {"blocks": []}
    assert math_source.read_blocks("", home=str(tmp_path)) == {"blocks": []}


def test_read_blocks_only_tail_lines(tmp_path):
    d = tmp_path / ".claude" / "projects" / "-p"
    d.mkdir(parents=True)
    rows = [_msg("assistant", [{"type": "text", "text": "$$\nE%d\n$$" % i}])
            for i in range(500)]
    (d / "s.jsonl").write_text("\n".join(rows) + "\n")
    got = math_source.read_blocks("/p", home=str(tmp_path))["blocks"]
    assert got[-1]["tex"] == "E499"
    assert got[0]["tex"] == "E100"
    assert len(got) == 400


# --- endpoint ----------------------------------------------------------------

@pytest.fixture
def client():
    return TestClient(app)


def test_endpoint_rejects_bad_name(client):
    assert client.get("/api/sessions/bad name!/math").status_code in (404, 422)


def test_endpoint_returns_blocks(client, monkeypatch, tmp_path):
    d = tmp_path / ".claude" / "projects" / "-w-x"
    d.mkdir(parents=True)
    (d / "s.jsonl").write_text(
        _msg("assistant", [{"type": "text", "text": "$$\n\\{a\\}\n$$"}]) + "\n")
    monkeypatch.setattr(_srv, "get_session_path", lambda n: "/w/x")
    monkeypatch.setenv("HOME", str(tmp_path))
    r = client.get("/api/sessions/claude_demo/math")
    assert r.status_code == 200
    assert r.json() == {"blocks": [{"tex": "\\{a\\}", "shown": "{a}"}]}


def test_endpoint_unknown_cwd_is_empty(client, monkeypatch):
    monkeypatch.setattr(_srv, "get_session_path", lambda n: "")
    assert client.get("/api/sessions/claude_demo/math").json() == {"blocks": []}


def test_read_blocks_finds_dir_named_with_dots_and_underscores(tmp_path):
    """Claude Code turns every non-alphanumeric cwd character into '-':
    /x/my_proj/.claude/worktrees/a -> -x-my-proj--claude-worktrees-a."""
    import json as _json
    from ctb_dashboard.math_source import read_blocks
    d = tmp_path / ".claude" / "projects" / "-x-my-proj--claude-worktrees-a"
    d.mkdir(parents=True)
    row = {"type": "assistant", "message": {"content": [
        {"type": "text", "text": "$$\n\\{a\\}\n$$"}]}}
    (d / "s.jsonl").write_text(_json.dumps(row) + "\n")
    out = read_blocks("/x/my_proj/.claude/worktrees/a", home=str(tmp_path))
    assert out["blocks"] == [{"tex": "\\{a\\}", "shown": "{a}"}]
