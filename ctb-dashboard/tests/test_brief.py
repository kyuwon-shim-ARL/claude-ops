"""The listen button: a screen goes to headless Claude, a few spoken
sentences come back. The subprocess is mocked -- these tests are about the
command that is built and the failures that are named, not about the model."""

import subprocess

import pytest

from ctb_dashboard import brief


class _Done:
    def __init__(self, rc=0, out="작업을 마쳤습니다.", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


@pytest.fixture
def run(monkeypatch):
    calls = {}

    def fake(cmd, **kw):
        calls.update(cmd=cmd, kw=kw)
        return calls.get("result") or _Done()

    monkeypatch.setattr(brief.subprocess, "run", fake)
    return calls


def test_summarize_passes_the_flags_that_keep_it_cheap_and_quiet(run):
    assert brief.summarize("screen text") == "작업을 마쳤습니다."
    cmd = run["cmd"]
    assert cmd[1] == "-p"
    # --setting-sources "" is what keeps the user's hooks and plugins from firing.
    assert cmd[cmd.index("--setting-sources") + 1] == ""
    assert cmd[cmd.index("--model") + 1] == "haiku"
    assert cmd[cmd.index("--tools") + 1] == ""
    assert "--no-session-persistence" in cmd


def test_screen_goes_in_on_stdin_not_argv(run):
    brief.summarize("UNIQUE-SCREEN-MARKER")
    assert "UNIQUE-SCREEN-MARKER" in run["kw"]["input"]
    assert not any("UNIQUE-SCREEN-MARKER" in a for a in run["cmd"])


def test_runs_in_a_neutral_directory_with_a_timeout(run):
    brief.summarize("x")
    assert run["kw"]["timeout"] > 0
    assert run["kw"]["cwd"] != "."


def test_timeout_is_a_brief_error(monkeypatch):
    def boom(*a, **k):
        raise subprocess.TimeoutExpired("claude", 60)
    monkeypatch.setattr(brief.subprocess, "run", boom)
    with pytest.raises(brief.BriefError):
        brief.summarize("x")


def test_missing_binary_is_a_brief_error(monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("claude")
    monkeypatch.setattr(brief.subprocess, "run", boom)
    with pytest.raises(brief.BriefError):
        brief.summarize("x")


def test_nonzero_exit_is_a_brief_error(run):
    run["result"] = _Done(rc=1, err="boom")
    with pytest.raises(brief.BriefError):
        brief.summarize("x")


def test_empty_output_is_a_brief_error(run):
    run["result"] = _Done(out="  \n")
    with pytest.raises(brief.BriefError):
        brief.summarize("x")


def test_replaces_the_coding_agent_system_prompt(run):
    # Under Claude Code's default system prompt, a screen full of tool calls
    # reads as work to continue, and the model writes tool calls back.
    brief.summarize("x")
    cmd = run["cmd"]
    assert "브리핑" in cmd[cmd.index("--system-prompt") + 1]


def test_screen_is_fenced_off_from_the_instruction(run):
    brief.summarize("SCREEN-BODY")
    sent = run["kw"]["input"]
    assert sent.index("<screen>") < sent.index("SCREEN-BODY") < sent.index("</screen>")


@pytest.mark.parametrize("out", [
    '<invoke:Bash>\n<parameter name="command">ls</parameter>\n</invoke>',
    '<parameter name="command">pwd</parameter>',
])
def test_tool_call_markup_is_not_a_briefing(run, out):
    run["result"] = _Done(out=out)
    with pytest.raises(brief.BriefError):
        brief.summarize("x")
