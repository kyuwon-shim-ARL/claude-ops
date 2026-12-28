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
# Claude Code 2.1.354 uses a different footer and scroll indicators.
LIVE_MENU = """▔▔▔▔▔▔▔▔
  Select model
  Your pick is the default for new sessions. For other models, use --model.
    1. Default (recommended)  Use the default model (currently Opus 5.6) ·
                              $4/$20 per Mtok
  ❯ 2. Opus ✔                 Opus 5.6 · For complex work and everyday tasks
    3. Fable                  Fable 5.2 · For your toughest challenges
    4. Sonnet                 Sonnet 5.6 · Most efficient for simpler tasks
    5. Haiku                  Haiku 5.5 · Fastest for quick answers
  ◐ Medium effort (default) ←/→ to adjust
  ↑/↓ to navigate · s to use this session only · enter to save · esc to cancel
"""
CONFIRM = """▔▔▔▔▔▔▔▔
   Switch model?
   Your next response will be slower and use more tokens
   This conversation is cached for the current model. Switching to Sonnet 5.5 means the full history gets
   re-read.
   ❯ 1. Yes, switch to Sonnet 5.5
     2. No, go back
"""
CODEX_MODELS = """  Select Model and Effort

  1. GPT-6.3-Astra            Our most capable and intuitive model.
› 2. GPT-6.2-Astra (current)  Previous generation model for complex coding and professional work.
  3. GPT-6.2-Sol              Fast, go-to model for coding and everyday work.
  4. GPT-6.1 Terra            Efficient model that excels at visual understanding and computer use.
  5. GPT-6.1-Sol              Previous generation model for coding and everyday work.
  6. GPT-6-Astra              Previous generation model for complex coding and professional work.
  7. GPT-6-Sol                Legacy model for coding and everyday work.
  8. GPT-6-Luna               Fast and affordable model for easier tasks.
↓
  enter select · esc back
"""
EFFORTS = """  Select Reasoning Level for GPT-6.3-Astra

› 1. Low (default)    Fast responses with lighter reasoning
  2. Medium           Balances speed and reasoning depth for everyday tasks
  3. High             Greater reasoning depth for complex problems
  4. Extra high       Extra high reasoning depth for complex problems
  5. Persistent       Keep working on long-running tasks
  6. More reasoning…  Max and Ultra consume usage limits faster

  enter default · s session · esc back
"""
ADVANCED = """  Advanced Reasoning
  ⚠ Consumes usage limits faster

› 1. Max    For difficult problems when quality matters more than speed · higher usage
  2. Ultra  For demanding work using multiple agents · highest usage

  enter default · s session · esc back
"""
PERMISSIONS = """  Update Model Permissions
› 1. Ask for approval (current)
  2. Full Access
  enter select · esc back
"""


@pytest.fixture
def control(monkeypatch, tmp_path):
    from ctb_dashboard import cli_controls as cli, cxa_status, session_models as models

    monkeypatch.setattr(server, "_CONTROL_SECRET", "test")
    monkeypatch.setattr(server, "_kick_poller", lambda: None)
    monkeypatch.setattr(server, "_pane_title", lambda name: "")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(cxa_status, "process_home", lambda proc: tmp_path)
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
    fake.pick = lambda data, pick, name=C: fake.client.post(API + name + "/model-menu", json={
        "target": data["target"], "menu": data["menu"]["id"], "pick": pick})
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


def test_codex_model_is_a_live_choice_even_with_no_queued_questions(control):
    control.screen = "older history\n" + CODEX_MODELS
    control.state = server.SessionState.WAITING_INPUT
    data = control.get()
    assert not data["choices"] and not data["terminal_questions"] and not data["command_approval"]
    menu = data["menu"]
    assert menu["kind"] == "model" and menu["cursor"] == 1
    assert menu["next"] and not menu["previous"] and len(menu["options"]) == 8
    assert menu["options"][1]["label"] == "GPT-6.2-Astra (current)"
    assert menu["options"][3]["label"] == "GPT-6.1 Terra"
    assert "older history" not in str(data)
    assert not control.get(A).get("menu")
    for tail in (EMPTY, "shell$ ", "• Working (esc to interrupt)"):
        control.screen = CODEX_MODELS + tail
        assert not control.get().get("menu")
    assert not control.log


def _steps(control, monkeypatch, *steps):
    from ctb_dashboard import cli_controls as cli
    steps = iter(steps)

    def press(pane, key):
        expected, screen = next(steps)
        assert pane == "%7" and key == expected
        control.log.append(key)
        control.screen = screen

    monkeypatch.setattr(cli, "press", press)


@pytest.mark.parametrize("screen", [MENU, LIVE_MENU, LIVE_MENU.replace(
    "↑/↓ to navigate · ", "").replace("esc to cancel", "esc to\n  cancel")],
    ids=["legacy", "current", "wrapped"])
def test_live_claude_model_menu_without_a_transcript(control, screen):
    control.screen = "private earlier output\n" + screen
    control.info = {}
    control.state = server.SessionState.WAITING_INPUT
    data = control.get(A)
    assert not data["choices"] and not data["empty"]
    menu = data["menu"]
    assert menu["kind"] == "model" and menu["cursor"] == 1 and menu["id"]
    assert menu["options"][1]["label"] == "Opus (current)"
    assert menu["options"][0]["label"] == "Default (recommended)"
    if "5.6" in screen:
        assert menu["options"][0]["description"].endswith("Opus 5.6) · $4/$20 per Mtok")
        assert menu["options"][-1]["description"] == "Haiku 5.5 · Fastest for quick answers"
    assert not menu["previous"] and not menu["next"] and "private earlier" not in str(data)
    assert server.SessionStateAnalyzer()._detect_input_waiting(screen)
    assert not control.get().get("menu")
    for tail in (CLAUDE, "shell$ ", "esc to interrupt"):
        control.screen = screen + tail
        assert not control.get(A).get("menu")
    assert not control.log


def test_open_claude_menu_uses_s_without_resubmitting_or_saving(control, monkeypatch):
    control.state = server.SessionState.WAITING_INPUT
    control.screen = LIVE_MENU
    fable = LIVE_MENU.replace("❯ 2.", "  2.").replace("  3.", "❯ 3.")
    sonnet = fable.replace("❯ 3.", "  3.").replace("  4.", "❯ 4.")
    receipt = "  ⎿  Set model to Sonnet 5.6 for this session only\n" + CLAUDE
    _steps(control, monkeypatch, ("Down", fable), ("Down", sonnet), ("s", receipt))
    data = control.get(A)
    assert control.pick(data, 3, A).json() == {"status": "applied"}
    assert control.pick(data, 3, A).status_code == 409
    assert control.get(A)["current"] == "sonnet" and not control.get(A).get("menu")
    assert control.log == ["Down", "Down", "s"]
    assert control.audit[0][:2] == ("model_menu", A)


@pytest.mark.parametrize("record,screen,label", [
    ("claude-opus-5-6", CLAUDE, "Opus 5.6"),
    ("claude-opus-5-5[1m]", CLAUDE, "Opus 5.5"),
    ("claude-opus-5", CLAUDE, "Opus 5"),
    ("claude-haiku-4-5-20251001", CLAUDE, "Haiku 4.5"),
    ("claude-opus-4-20250514", CLAUDE, "Opus 4"),
    ("opus", CLAUDE, "Opus"),
    # A live receipt outranks the last recorded response, even in one family.
    ("claude-opus-5-5", "  ⎿  Set model to Opus 5.6 for this session only\n" + CLAUDE, "Opus 5.6"),
    ("claude-opus-5-5", "  ⎿  Set model to Opus\n" + CLAUDE, "Opus 5.5"),
    # Never attach one model's recorded version to another.
    ("claude-opus-5-5", "  ⎿  Set model to Sonnet\n" + CLAUDE, "Sonnet"),
    ("", " Claude Code v2.1.354\n Opus 5.6 · Claude Max\n" + CLAUDE, "Opus 5.6"),
])
def test_claude_label_includes_the_running_version(control, record, screen, label):
    control.info["model"], control.screen = record, screen
    data = control.get(A)
    assert data["current_label"] == label
    # The picker still switches by family alias.
    assert data["current"] == label.split()[0].lower()


CLAUDE_PERMISSION = "● old transcript\n" * 30 + "─"*60 + """
 Bash command

   git push origin main
   Push the branch

 Do you want to proceed?
 ❯ 1. Yes
   2. Yes, and don't ask again for git push commands
   3. No

 Esc to cancel · Tab to amend
"""
GOAL = EMPTY.rstrip() + " "*60 + "Resume paused goal?\n" + " "*90 + "› 1. Resume goal      Mark it active\n    enter select · esc back\n"


@pytest.mark.parametrize("name,screen,expected", [
    (A, CLAUDE_PERMISSION, ("git push origin main", "❯ 1. Yes", "3. No")),
    (C, "Would you like to grant these permissions?\n  1. Yes\n", ("grant these permissions",)),
    (C, GOAL, ("Resume paused goal?  ", "› 1. Resume goal  Mark it active")),
], ids=["claude-permission", "codex-title-only", "codex-side-panel"])
def test_every_waiting_session_says_what_it_waits_for(control, screen, name, expected):
    control.state, control.screen = server.SessionState.WAITING_INPUT, screen
    data = control.get(name)
    seen = [k for k in ("choices", "command_approval", "menu", "choice_notice", "pending", "waiting") if data.get(k)]
    assert seen, "the strip says waiting but the questions panel would be blank"
    if seen == ["waiting"]:
        assert all(text.strip() in data["waiting"] for text in expected)
        assert " "*9 not in data["waiting"]
        assert "─"*5 not in data["waiting"] and len(data["waiting"].splitlines()) <= 20


def test_claude_permission_is_read_as_waiting_and_described(control):
    from ctb_dashboard.state_detector import SessionStateAnalyzer
    analyzer = SessionStateAnalyzer()
    analyzer.get_screen_content = lambda *args, **kw: CLAUDE_PERMISSION
    assert analyzer.get_state("claude_demo") == server.SessionState.WAITING_INPUT
    control.state, control.screen = server.SessionState.WAITING_INPUT, CLAUDE_PERMISSION
    assert "git push origin main" in control.get(A)["waiting"]


def test_codex_title_alone_can_announce_a_prompt(control, monkeypatch):
    monkeypatch.setattr(server, "_pane_title", lambda name: "[ ! ] Action Required | demo")
    monkeypatch.setattr(server, "title_state", lambda title: server.SessionState.WAITING_INPUT)
    assert "waiting" in control.get(C)
    control.state = server.SessionState.WORKING
    assert "waiting" not in control.get(C)


def test_no_waiting_text_while_idle_or_when_the_prompt_is_already_shown(control):
    assert "waiting" not in control.get(A)
    control.state, control.screen = server.SessionState.WAITING_INPUT, MENU
    data = control.get(A)
    assert data["menu"] and "waiting" not in data


def test_claude_live_menu_prevents_a_second_enter_on_old_prompt_text(monkeypatch):
    from ctb_dashboard import session_input
    # The previous composer can still be visible above the chooser. Retrying
    # Enter there would save the highlighted model as the new default.
    previous = CLAUDE.replace("❯ ", "❯ /model")
    captures = iter([previous, previous + LIVE_MENU, CLAUDE])
    keys = []
    monkeypatch.setattr(session_input, "_capture", lambda name: next(captures))
    monkeypatch.setattr(session_input, "_tmux", lambda args, **kw: keys.append(args[-1]))
    monkeypatch.setattr(session_input.time, "sleep", lambda _: None)
    assert session_input.send_prompt(A, "/model")
    assert keys.count("Enter") == 1


def test_claude_picker_outranks_a_stale_idle_state_and_an_empty_box(control):
    from ctb_dashboard.session_readiness import classify_readiness
    control.screen = CLAUDE + LIVE_MENU
    data = control.get(A)
    assert not data["empty"]
    assert classify_readiness(control.state, control.screen, "claude")[:2] == (False, "awaiting_choice")
    assert control.change(A, target=data["target"], model="sonnet").status_code == 409
    assert not control.log


def test_narrow_claude_picker_wraps_both_columns(control):
    control.screen = """  Select model
  Your pick is the default for new
  sessions. For other models, use
  --model.
  ❯ 1. Default          ✔  Use the
       (recommended)       default model
                           (currently
                           Opus 5.6)
    2. Opus                Opus 5.6
  ◐ Medium effort (default) ←/→ to adjust
  s to use this session only · enter to
  save · esc to cancel
"""
    assert control.get(A)["menu"]["options"][0] == {
        "label": "Default (recommended) (current)", "description": "Use the default model (currently Opus 5.6)"}


def test_claude_switch_needs_a_fresh_session_only_receipt(control, monkeypatch):
    control.screen = LIVE_MENU
    old = "  ⎿  Set model to Opus 5.6 for this session only\n❯ /model\nNo change\n"
    _steps(control, monkeypatch, ("s", old + CLAUDE))
    assert control.pick(control.get(A), 1, A).json() == {"status": "unconfirmed"}
    assert control.log == ["s"]


def test_claude_menu_cache_warning_needs_a_separate_decision(control):
    control.screen = MENU
    data = control.get(A)
    response = control.pick(data, 2, A)
    assert response.json() == {"status": "confirm", "pending": "sonnet"}
    assert control.log == ["Down", "s"]
    assert control.get(A)["pending"] == "sonnet"
    assert server.SessionStateAnalyzer()._detect_input_waiting(CONFIRM)
    assert control.pick(data, 2, A).status_code == 409
    assert control.change(A, target=data["target"], model="sonnet", resolve="confirm").json()["status"] == "applied"
    assert control.log == ["Down", "s", "Enter"]


def test_claude_live_menu_guards_every_key_and_can_be_dismissed(control, monkeypatch):
    control.screen = LIVE_MENU
    data = control.get(A)
    for pick in (5, "tab", "refresh", "previous", "next"):
        assert control.pick(data, pick, A).status_code == 409
    control.pid += 1
    assert control.pick(data, 1, A).status_code == 409
    control.pid -= 1
    moved = LIVE_MENU.replace("❯ 2.", "  2.").replace("  3.", "❯ 3.")
    for screen in (moved, CONFIRM, CLAUDE, LIVE_MENU.replace("5.6", "5.7"),
                   LIVE_MENU.replace("s to use this session only · ", ""),
                   LIVE_MENU.replace("  4.", "❯ 4."), LIVE_MENU.replace("  3.", "  4.")):
        control.screen = screen
        assert control.pick(data, 2, A).status_code == 409
    assert not control.log
    control.screen = LIVE_MENU
    _steps(control, monkeypatch, ("Down", moved.replace("Fable 5.2", "Fable 6.0")), ("Escape", CLAUDE))
    assert control.pick(data, 2, A).status_code == 409
    assert control.pick(control.get(A), "back", A).json()["status"] == "navigated"
    assert control.log == ["Down", "Escape"]


def test_claude_paging_reveals_rows_without_applying_any_model(control, monkeypatch):
    lines = LIVE_MENU.splitlines()
    first = "\n".join(lines[:6] + ["    ↓ 3 more"] + lines[-2:])
    second = "\n".join(lines[:3] + ["    ↑ 1 more", lines[5].replace("❯ 2.", "  2."),
                       lines[6].replace("  3.", "❯ 3."), "    ↓ 2 more"] + lines[-2:])
    top = second.replace("❯ 3.", "  3.").replace("  2.", "❯ 2.")
    start = first.replace("❯ 2.", "  2.").replace("  1.", "❯ 1.")
    control.screen = first
    _steps(control, monkeypatch, ("Down", second), ("Up", top), ("Up", start),
           ("s", "  ⎿  Set model to Opus 5.6 (default) for this session only\n" + CLAUDE))
    data = control.get(A)
    assert data["menu"]["next"] and not data["menu"]["previous"]
    assert control.pick(data, "next", A).json()["status"] == "navigated"
    data = control.get(A)
    assert data["menu"]["previous"] and data["menu"]["next"]
    assert control.pick(data, "previous", A).json()["status"] == "navigated"
    assert control.pick(control.get(A), 0, A).json()["status"] == "applied"
    assert control.log == ["Down", "Up", "Up", "s"]


def test_claude_header_picker_also_recognizes_new_shortcut(control, monkeypatch):
    control.screen = CLAUDE
    fable = LIVE_MENU.replace("❯ 2.", "  2.").replace("  3.", "❯ 3.")
    _steps(control, monkeypatch, ("Enter", LIVE_MENU), ("Down", fable),
           ("s", "  ⎿  Set model to Fable 5.2 for this session only\n" + CLAUDE))
    assert control.change(A, model="fable", target=control.get(A)["target"]).json()["status"] == "applied"
    assert control.log == ["/model", "Enter", "Down", "s"]


def test_codex_menu_moves_from_live_cursor_and_only_uses_s_for_effort(control, monkeypatch):
    control.screen = CODEX_MODELS
    first = CODEX_MODELS.replace("› 2.", "  2.").replace("  1.", "› 1.")
    second = EFFORTS.replace("› 1.", "  1.").replace("  2.", "› 2.")
    third = second.replace("› 2.", "  2.").replace("  3.", "› 3.")
    receipt = "• Model changed to gpt-6.3-astra\nhigh for this session only\n" + EMPTY.replace("GPT-Test", "GPT-6.3-Astra")
    _steps(control, monkeypatch, ("Up", first), ("Enter", EFFORTS), ("Down", second), ("Down", third), ("s", receipt))
    before = control.get()
    assert control.pick(before, 0).json()["status"] == "navigated"
    assert control.pick(before, 0).status_code == 409
    effort = control.get()
    assert effort["menu"]["model"] == "GPT-6.3-Astra"
    assert control.pick(effort, 2).json()["status"] == "applied"
    assert not control.get()["menu"]
    assert control.log == ["Up", "Enter", "Down", "Down", "s"]
    assert control.audit[-1][:2] == ("model_menu", C)


def test_more_reasoning_and_ultra_have_different_live_shortcuts(control, monkeypatch):
    from ctb_dashboard import session_input
    control.screen = EFFORTS.replace("› 1.", "  1.").replace("  5.", "› 5.")
    more = control.screen.replace("› 5.", "  5.").replace("  6.", "› 6.").replace(
        "enter default · s session", "enter select")
    ultra = ADVANCED.replace("› 1.", "  1.").replace("  2.", "› 2.").replace("enter default", "enter apply")
    receipt = "• Model changed to gpt-6.3-astra ultra for this session only\n" + EMPTY.replace("›", "»")
    _steps(control, monkeypatch, ("Down", more), ("Enter", ADVANCED), ("Down", ultra), ("s", receipt))
    assert control.pick(control.get(), 5).json()["status"] == "navigated"
    assert control.get()["menu"]["kind"] == "advanced"
    assert control.pick(control.get(), 1).json()["status"] == "applied"
    assert control.log == ["Down", "Enter", "Down", "s"]
    # The next prompt must be read without its new composer glyph.
    monkeypatch.setattr(session_input, "_capture", lambda name: EMPTY.replace("› \x1b[2mAsk Codex anything\x1b[0m", "» /model"))
    assert session_input._box_text(C) == "/model"


def test_codex_menu_paging_unnumbered_rows_and_escape(control, monkeypatch):
    control.screen = CODEX_MODELS.replace("› 2.", "  2.").replace("  7.", "› 7.")
    bottom = control.screen.replace("› 7.", "  7.").replace("  8.", "› 8.")
    last = """  Select Model and Effort
↑
  9. GPT-5.6-Sol              Legacy model for coding and
                              everyday work.
      GPT-5.6-Terra           Legacy balanced model for agentic coding.
›     GPT-5.5                 Legacy coding model.
  enter select · esc back
"""
    up = last.replace("›     GPT", "      GPT").replace("      GPT-5.6-Terra", "›     GPT-5.6-Terra")
    top = last.replace("›     GPT", "      GPT").replace("  9.", "› 9.")
    _steps(control, monkeypatch, ("Down", bottom), ("PageDown", last), ("Up", up), ("Up", top),
           ("PageUp", CODEX_MODELS), ("Escape", EMPTY))
    assert control.pick(control.get(), "next").json()["status"] == "navigated"
    data = control.get()
    menu = data["menu"]
    assert menu["previous"] and not menu["next"] and menu["cursor"] == 2
    assert menu["options"][0]["description"] == "Legacy model for coding and everyday work."
    assert menu["options"][-1]["label"] == "GPT-5.5"
    assert control.pick(data, "next").status_code == 409
    assert control.pick(data, "previous").json()["status"] == "navigated"
    assert control.pick(control.get(), "back").json()["status"] == "navigated"
    assert control.log == ["Down", "PageDown", "Up", "Up", "PageUp", "Escape"]


def test_wrapped_effort_menu_needs_live_session_hint_and_receipt(control, monkeypatch):
    from ctb_dashboard import codex_state
    control.screen = EFFORTS.replace("for GPT", "for\n  GPT").replace("esc back", "esc\n  back")
    assert codex_state.detect_codex_state(control.screen) == server.SessionState.WAITING_INPUT
    assert control.get()["menu"]["model"] == "GPT-6.3-Astra"
    _steps(control, monkeypatch, ("s", EMPTY))
    assert control.pick(control.get(), 0).json()["status"] == "unconfirmed"
    assert control.log == ["s"]


def test_model_menu_rejects_wrong_targets_stale_pages_other_dialogs_and_keys(control):
    control.screen = CODEX_MODELS
    data = control.get()
    url = API+C+"/model-menu"
    body = dict(target=data["target"], menu=data["menu"]["id"], pick=0)
    assert TestClient(server.app).post(url, json=body).status_code == 403
    for key in ("Enter", "s", True, -1, "0", 1.0):
        assert control.pick(data, key).status_code == 422
    assert control.client.post(url, json={**body, "key":"Enter"}).status_code == 422
    assert control.pick(data, 8).status_code == 409
    control.pid += 1
    assert control.pick(data, 0).status_code == 409
    control.pid -= 1
    control.info["thread"] = "another"
    assert control.pick(data, 0).status_code == 409
    control.info["thread"] = "thread"
    control.screen = CODEX_MODELS.replace("GPT-6.3-Astra", "GPT-6.4-Astra")
    assert control.pick(data, 0).status_code == 409
    control.screen = CODEX_MODELS.replace("› 2.", "  2.").replace("  1.", "› 1.")
    assert control.pick(data, 0).status_code == 409
    for screen in (PERMISSIONS, CODEX_MODELS.replace("  3.", "  4."), CODEX_MODELS.replace("  3.", "› 3."),
                   EFFORTS.replace("enter default · s session", "enter select")):
        control.screen = screen
        assert control.get()["menu"] == {"kind":"other"}
        assert control.pick(data, 0).status_code == 409
    assert not control.log


def test_menu_rechecks_before_each_key_and_protects_other_drafts(control, monkeypatch):
    control.screen = CODEX_MODELS
    q = {"id":"a"*24, "title":"어느 쪽?", "options":["A", "B"], "multi":False}
    control.info["choices"] = [q]
    data = control.get()
    assert data["choices"] == [q]
    response = control.client.post(API+C+"/answer-choice", json={
        "target":data["target"], "answers":[{"id":q["id"], "options":[1]}]})
    assert response.status_code == 409 and "선택창" in response.json()["detail"]
    _steps(control, monkeypatch, ("Up", PERMISSIONS))
    assert control.pick(data, 0).status_code == 409
    assert control.log == ["Up"]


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
    approval = control.get()["command_approval"]
    assert approval["command"] == "node /tmp/a.cjs" and approval["reason"] == "인쇄 화면을\n확인해도 될까요?"
    assert approval["id"]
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
