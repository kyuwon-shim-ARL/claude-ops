"""Per-pane model selection must never change a user's default or submit a draft."""

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ctb_dashboard import server, turns

API = "/api/sessions/"
HEAD = {"X-CTB-Secret": "test"}
C = "codex_demo"
A = "claude_demo"
EMPTY = "─"*30 + "\n› \x1b[2mAsk Codex anything\x1b[0m\n" + "─"*30 + "\n  GPT-Test high · ~/demo\n"
CLAUDE = "─"*30 + "\n❯ \n" + "─"*30 + "\n  ? for shortcuts\n"
MENU = """▔▔▔▔▔▔▔▔
   Select model
   Switch between Claude models. Your pick becomes the default for new sessions.
     1. Default (recommended)  Use the default model (currently Opus 5.5)
   ❯ 2. Opus ✔                Opus 5.5 · Fast
     3. Sonnet                Sonnet 5.5
   ◐ Medium effort (default) ←/→ to adjust
   Enter to set as default · s to use this session only · Esc to cancel
"""
CONFIRM = """▔▔▔▔▔▔▔▔
   Switch model?
   Your next response will be slower and use more tokens
   This conversation is cached for the current model. Switching to Sonnet 5.5 means the full history gets
   re-read.
   ❯ 1. Yes, switch to Sonnet 5.5
     2. No, go back
"""


@pytest.fixture
def control(monkeypatch, tmp_path):
    from ctb_dashboard import cli_controls as cli, session_models as models

    monkeypatch.setattr(server, "_CONTROL_SECRET", "test")
    monkeypatch.setattr(server, "_kick_poller", lambda: None)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    entries = [{"slug": slug, "visibility": "list", "display_name": "GPT-Test", "supported_in_api": True,
                "default_reasoning_level": "high",
                "supported_reasoning_levels": [{"effort": "high"}, {"effort": "low"}, {"effort": "unsafe !"}]}
               for slug in ("gpt-test", "gpt-evil\narg", "--unknown")]
    (tmp_path / "models_cache.json").write_text(json.dumps({"models": entries + [
        dict(entries[0], slug="gpt-hidden", visibility="hide"), dict(entries[0], slug="gpt-api", supported_in_api=False)]}))
    fake = SimpleNamespace(log=[], screen=EMPTY, state=server.SessionState.IDLE, pid=202,
                           info={"thread": "thread", "usage": {"total": 130}, "model": "gpt-other"})
    fake.client = TestClient(server.app, headers=HEAD)
    fake.get = lambda name=C: fake.client.get(API + name + "/controls").json()
    fake.change = lambda name=C, **data: fake.client.post(API + name + "/model", json=data)
    fake.audit = []
    monkeypatch.setattr(server, "_audit", lambda *args: fake.audit.append(args))
    monkeypatch.setattr(server._state_analyzer, "get_state", lambda *args, **kw: fake.state)
    monkeypatch.setattr(turns, "snapshot", lambda name: fake.info.copy())
    monkeypatch.setattr(cli, "locate", lambda name: cli.Target(name, "%7", fake.pid, "123"))
    monkeypatch.setattr(cli, "capture", lambda pane: fake.screen)
    monkeypatch.setattr(cli, "WAIT", .04)
    monkeypatch.setattr(models, "_pending", {})

    def key(pane, key):
        assert pane == "%7"
        fake.log.append(key)
        if key == "Enter" and "/model gpt-" in fake.screen:
            fake.screen = EMPTY.replace("high", "low")
        elif key == "Enter" and "/model" in fake.screen and "Switch model?" not in fake.screen:
            fake.screen = MENU
        elif key == "Down":
            fake.screen = MENU.replace("❯ 2", "  2").replace("  3.", "❯ 3.")
        elif key == "s":
            fake.screen = CONFIRM
        elif key == "Enter" and "Switch model?" in fake.screen:
            fake.screen = "  ⎿  Set model to Sonnet 5.5 for this session only\n" + CLAUDE
        elif key == "Escape":
            fake.screen = MENU if "Switch model?" in fake.screen else CLAUDE

    def paste(pane, text):
        assert pane == "%7"
        fake.log.append(text)
        fake.screen = fake.screen.replace("\x1b[2mAsk Codex anything\x1b[0m", text).replace("❯ ", "❯ " + text)

    monkeypatch.setattr(cli, "press", key)
    monkeypatch.setattr(cli, "paste", paste)
    return fake


def test_session_catalog_and_reasoning_are_per_provider(control):
    data = control.get()
    assert data["provider"] == "codex" and data["usage"]["total"] == 130
    assert data["models"] == [dict(id="gpt-test", label="GPT-Test", efforts=["high", "low"], default="high")]
    assert (data["current"], data["effort"]) == ("gpt-test", "high")
    assert control.log == [] and "thread" not in data
    key = dict(target=data["target"], model="gpt-test", effort="low")
    bad = [dict(model="gpt-hidden"), dict(effort="max"), dict(model="sonnet"), dict(text="arbitrary")]
    for other in bad:
        assert control.change(**{**key, **other}).status_code == 422
    assert not control.log
    r = control.change(**key)
    assert r.status_code == 200 and r.json()["status"] == "applied"
    assert control.log == ["/model gpt-test --reasoning=low", "Enter"]
    assert control.audit[-1][:2] == ("model", C)


def test_live_command_approval_keeps_questions_and_blocks_stale_answer_posts(control):
    from pathlib import Path
    screen = (Path(__file__).parent / "fixtures/codex/approval_command.txt").read_text()
    q = {"id":"a"*24, "title":"어느 쪽?", "options":["A", "B"], "multi":False}
    control.info["choices"] = [q]
    before = control.get()
    assert not before.get("command_approval")
    control.screen = "old log\n" + screen
    data = control.get()
    assert data["choices"] == [q] and not data["terminal_questions"]
    assert data["command_approval"]["command"] == "printf 'hi' > newfile.txt"
    assert data["command_approval"]["reason"].startswith("Allow creating")
    assert "old log" not in str(data) and "don't ask again" not in str(data)
    # State can lag the captured screen. A previous choice must never
    # type, confirm, or cancel anything in an approval dialog.
    for state in (server.SessionState.IDLE, server.SessionState.WORKING, server.SessionState.WAITING_INPUT):
        control.state = state
        response = control.client.post(API+C+"/answer-choice", json={
            "target":before["target"], "answers":[{"id":q["id"], "options":[1]}]})
        assert response.status_code == 409 and "실행 승인" in response.json()["detail"]
    control.info["choices"] = []
    assert control.get()["command_approval"] == data["command_approval"]
    assert not control.get(A).get("command_approval")
    for tail in ("$ exit", EMPTY):
        control.screen = screen + "\n" + tail
        assert not control.get().get("command_approval")
    assert not control.log


def test_wrapped_command_approval_only_at_the_live_footer(control):
    control.screen = ("  Would you like to run the following command?\n  Environment: local\n"
                      "  Reason: 인쇄 화면을\n  확인해도 될까요?\n\n  $ node /tmp/a.cjs\n"
                      "  1. Yes, proceed (y)\n› 2. No, and tell Codex what to do differently (esc)\n"
                      "  Press enter to confirm or esc to cancel\n")
    assert control.get()["command_approval"] == dict(command="node /tmp/a.cjs", reason="인쇄 화면을\n확인해도 될까요?")
    control.screen = control.screen.replace("  Press enter", "  press space")
    assert not control.get().get("command_approval")


def test_control_token_and_session_identity(control):
    client = TestClient(server.app)
    key = dict(target=control.get()["target"], model="gpt-test")
    assert client.get(API + C + "/controls").status_code == 403
    assert client.post(API + C + "/model", json=key).status_code == 403
    control.pid += 1
    assert control.change(**key).status_code == 409
    control.pid -= 1
    control.info["thread"] = "different"
    assert control.change(**key).status_code == 409
    assert control.change(A, model="opus", target=key["target"]).status_code == 409
    assert not control.log


@pytest.mark.parametrize("screen", [
    EMPTY.replace("\x1b[2m", "\x1b[38;5;2m"),
    EMPTY.replace("› ", "› draft "), EMPTY.replace("› ", "› !\n  "),
    "› 1. Yes, proceed\n  2. No\n\n  Press enter to confirm or esc to cancel\n",
    "shell$ ", "• Working (16s • esc to interrupt)\n" + EMPTY,
])
def test_drafts_work_and_confirmations_block_changes(control, screen):
    control.screen = screen
    assert control.change(model="gpt-test", target=control.get()["target"]).status_code == 409
    assert not control.log


def test_no_enter_if_input_changed_or_working(control, monkeypatch):
    from ctb_dashboard import cli_controls as cli
    control.state = server.SessionState.WORKING
    key = dict(target=control.get()["target"], model="gpt-test")
    assert control.change(**key).status_code == 409 and not control.log
    control.state = server.SessionState.IDLE
    monkeypatch.setattr(cli, "paste", lambda pane, text: control.log.append(text))
    assert control.change(**key).status_code == 409
    assert control.log == ["/model gpt-test"]


def test_claude_session_only_menu_and_cache_warning_are_explicit(control):
    control.screen = CLAUDE
    key = dict(target=control.get(A)["target"], model="sonnet")
    r = control.change(A, **key)
    assert r.json()["status"] == "confirm"
    assert control.log == ["/model", "Enter", "Down", "s"]  # Enter in the menu changes defaults
    assert control.get(A)["pending"] == "sonnet"
    assert control.change(A, **key, resolve="confirm").json()["status"] == "applied"
    assert control.log[-1] == "Enter"
    assert control.change(A, **key, resolve="confirm").status_code == 409
    assert control.log.count("Enter") == 2


def test_cancel_closes_only_our_own_confirmation(control):
    control.screen = CONFIRM
    key = dict(target=control.get(A)["target"], model="sonnet")
    assert control.change(A, **key, resolve="confirm").status_code == 409
    assert not control.log
    control.screen = CLAUDE
    assert control.change(A, **key).json()["status"] == "confirm"
    control.screen = CONFIRM.replace("Sonnet", "Opus")
    assert control.change(A, **key, resolve="confirm").status_code == 409
    control.screen = CONFIRM
    assert control.change(A, **key, resolve="cancel").json()["status"] == "cancelled"
    assert control.log[-2:] == ["Escape", "Escape"]


@pytest.mark.parametrize("model,start,steps", [
    ("haiku", 2, ["Down"]*3), ("opus", 5, ["Up"]*3), ("sonnet", 3, ["Down"])])
def test_scroll_the_session_only_menu_in_an_80_by_24_pane(control, monkeypatch, model, start, steps):
    from ctb_dashboard import cli_controls as cli
    aliases = ["", "default", "opus", "fable", "sonnet", "haiku"]
    control.screen = CLAUDE
    pos = start
    original = cli.press

    def press(pane, key):
        nonlocal pos
        if key == "Enter":
            original(pane, key)
        else:
            control.log.append(key)
        if key == "s":
            assert aliases[pos] == model
            control.screen = "  ⎿  Set model to " + model.capitalize() + " for this session only\n" + CLAUDE
            return
        if key == "Escape":
            control.screen = CLAUDE
            return
        pos += {"Enter": 0, "Down": 1, "Up": -1}[key]
        top = max(1, pos-2)
        rows = []
        for idx in range(top, top+3):
            sign = "❯" if idx == pos else "↑" if idx == top > 1 else "↓" if idx == top+2 < 5 else " "
            rows.append(f"   {sign} {idx}. {aliases[idx].capitalize()}   details")
        if top < 3:
            rows.append(f"      … +{3-top} model" + ("s" if top == 1 else ""))
        control.screen = "\n".join(MENU.splitlines()[:3] + rows + MENU.splitlines()[-2:])

    monkeypatch.setattr(cli, "press", press)
    r = control.change(A, model=model, target=control.get(A)["target"])
    assert r.json() == {"status": "applied"}
    assert control.log == ["/model", "Enter", *steps, "s"]


def test_missing_session_only_shortcut_never_changes_a_claude_default(control, monkeypatch):
    from ctb_dashboard import cli_controls as cli
    control.screen = CLAUDE
    original = cli.press

    def press(pane, key):
        original(pane, key)
        if key == "Enter":
            control.screen = MENU.replace("s to use this session only · ", "")

    monkeypatch.setattr(cli, "press", press)
    assert control.change(A, model="sonnet", target=control.get(A)["target"]).status_code == 409
    assert control.log == ["/model", "Enter"]


def test_guard_requires_exact_foreground_not_shell_or_synchronized_pane(monkeypatch):
    from ctb_dashboard import cli_controls as cli, answer_source
    with pytest.raises(answer_source.AnswerError):
        cli.locate("codex_demo:other")
    monkeypatch.setattr(answer_source, "descendants", lambda root: [root, 81])
    monkeypatch.setattr(answer_source, "_comm", lambda pid, *_: "codex" if pid == 81 else "bash")

    def fields(pid, _):
        return ["S", "1", str(pid), "11", "34", "81"] + ["0"]*13 + ["1234"]
    monkeypatch.setattr(answer_source, "_stat_fields", fields)
    for row in ("other %3 80 0 0 0", "codex_demo %3 80 0 0 1", "codex_demo %3 80 1 0 0", None):
        monkeypatch.setattr(answer_source, "_tmux", lambda *args: row)
        with pytest.raises(answer_source.AnswerError):
            cli.locate(C)
    monkeypatch.setattr(answer_source, "_tmux", lambda *args: "codex_demo %3 80 0 0 0")
    assert cli.locate(C).pid == 81
    monkeypatch.setattr(answer_source, "_comm", lambda *args: "bash")
    with pytest.raises(answer_source.AnswerError):
        cli.locate(C)
