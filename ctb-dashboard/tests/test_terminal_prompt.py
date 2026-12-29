"""Live permission prompts: read exactly, answered once, and always announced."""

import textwrap
from pathlib import Path

import pytest

from ctb_dashboard import cli_controls as cli, codex_approval, server, terminal_prompt
from ctb_dashboard.state_detector import SessionState, SessionStateAnalyzer
from test_session_models import A, API, C, CLAUDE, EMPTY, LIVE_MENU, _steps, control  # noqa: F401

FIX = Path(__file__).parent / "fixtures/prompts"
# Captured from Claude Code 2.1.354 and codex-cli 0.180.0.
BASH, EDIT, FETCH, NARROW, AGENT, X_COMMAND, X_EDIT = (
    (FIX / f"{n}.txt").read_text() for n in
    ("claude_bash", "claude_edit", "claude_fetch", "claude_narrow", "claude_agent", "codex_command", "codex_edit"))
GOAL = EMPTY.rstrip() + "\n" + "".join(" "*90 + row + "\n" for row in (
    "Resume paused goal?", "› 1. Resume goal   Mark it active", "  2. Leave paused  Keep it", "enter select · esc back"))
TRUST = ("  Folder access\n  /home/demo\n  Trust this folder?\n› 1. Trust and continue\n"
         "  2. Back to Agent Command Center\n  enter continue · esc back · ^c quit\n")


@pytest.fixture()
def prompt(control, monkeypatch):  # noqa: F811
    monkeypatch.setattr(codex_approval, "_offers", {})
    control.screen, control.state = BASH, SessionState.WAITING_INPUT
    return control


def at(screen, row):
    """The same dialog with the cursor on another row."""
    mark = "❯" if "❯" in screen else "›"
    screen = screen.replace(mark + " 1.", "  1.")
    return screen.replace(f"  {row}.", f"{mark} {row}.")


def packet(fake, pick=1, name=A):
    data = fake.get(name)
    return dict(target=data["target"], prompt=data["prompt"]["id"], pick=pick)


def post(fake, body, name=A):
    return fake.client.post(API + name + "/terminal-choice", json=body)


@pytest.mark.parametrize("name,screen,title,text,labels", [
    (A, BASH, "Do you want to proceed?", "touch probe1.txt && curl", ["Yes", "Yes, and don't", "Yes, and switch", "No"]),
    (A, EDIT, "Do you want to make this edit to a.txt?", "1 +bye", ["Yes", "Yes, and switch", "No"]),
    (A, FETCH, "Do you want to allow Claude to fetch", "url: https://example.com/", ["Yes", "Yes, and don't", "No, and tell"]),
    (A, NARROW, "Do you want to proceed?", "touch zz.txt", ["Yes", "Yes, and don't", "Yes, and switch", "No"]),
    (A, AGENT, "Do you want to proceed?", "rm -f screens/*", ["Yes", "No"]),
    (A, AGENT.replace("twice to stop background agents · esc", "twice to stop\n background agents · esc"),
     "Do you want to proceed?", "from the general-purpose agent", ["Yes", "No"]),
    (C, X_EDIT, "Would you like to make the following edits?", "px/a.txt", ["Yes, proceed", "Yes, and don't", "No, and tell"]),
    (C, GOAL, "", "Resume paused goal?", ["Resume goal", "Leave paused"]),
    (C, TRUST, "Folder access", "/home/demo", ["Trust and continue", "Back to"]),
])
def test_every_real_prompt_offers_its_own_options(prompt, name, screen, title, text, labels):
    prompt.screen = screen
    data = prompt.get(name)
    card = data["prompt"]
    assert card["title"].startswith(title) and text in card["text"] and len(card["id"]) == 24
    assert [o["number"] for o in card["options"]] == list(range(1, len(labels)+1))
    assert all(o["label"].startswith(want) for o, want in zip(card["options"], labels))
    assert not data.get("menu") and "waiting" not in data and "_tool_version" not in data
    assert not prompt.log


def test_codex_command_keeps_its_own_approval_card(prompt):
    prompt.screen = X_COMMAND
    data = prompt.get(C)
    assert data["command_approval"]["id"] and not data["prompt"]


@pytest.mark.parametrize("name,screen,done", [(A, BASH, CLAUDE), (C, X_EDIT, EMPTY), (A, NARROW, CLAUDE)])
def test_choose_moves_row_by_row_then_presses_enter_once(prompt, monkeypatch, name, screen, done):
    prompt.screen = screen
    body = packet(prompt, 3, name)
    _steps(prompt, monkeypatch, ("Down", at(screen, 2)), ("Down", at(screen, 3)), ("Enter", done))
    assert post(prompt, body, name).json() == {"status": "chosen"}
    assert prompt.log == ["Down", "Down", "Enter"]
    assert post(prompt, body, name).status_code == 409 and prompt.log == ["Down", "Down", "Enter"]
    assert prompt.audit[-2][:2] == ("terminal_choice", name) and "touch" not in str(prompt.audit)


@pytest.mark.parametrize("pick,keys", [(1, ["Enter"]), (2, ["Down", "Enter"])])
def test_a_background_agents_request_is_answered(prompt, monkeypatch, pick, keys):
    prompt.screen = AGENT
    body = packet(prompt, pick)
    _steps(prompt, monkeypatch, *[("Down", at(AGENT, 2))][:pick-1], ("Enter", CLAUDE))
    assert post(prompt, body).json() == {"status": "chosen"} and prompt.log == keys


def test_choose_first_row_and_move_up(prompt, monkeypatch):
    prompt.screen = at(BASH, 2)
    body = packet(prompt, 1)
    _steps(prompt, monkeypatch, ("Up", BASH), ("Enter", CLAUDE))
    assert post(prompt, body).json() == {"status": "chosen"}


def test_next_prompt_right_after_is_not_answered_by_the_old_click(prompt, monkeypatch):
    body = packet(prompt)
    _steps(prompt, monkeypatch, ("Enter", EDIT))
    assert post(prompt, body).json() == {"status": "chosen"}
    assert packet(prompt)["prompt"] != body["prompt"]
    assert post(prompt, body).status_code == 409 and prompt.log == ["Enter"]


@pytest.mark.parametrize("screen", [BASH.replace("curl -sI", "curl -s"), BASH.replace("4. No", "4. Always"),
                                    EDIT, CLAUDE, BASH + "❯ \n"])
def test_a_changed_dialog_never_gets_a_key(prompt, screen):
    body = packet(prompt)
    prompt.screen = screen
    assert post(prompt, body).status_code == 409 and not prompt.log


def test_a_dialog_replaced_while_moving_never_gets_enter(prompt, monkeypatch):
    body = packet(prompt, 2)
    _steps(prompt, monkeypatch, ("Down", at(EDIT, 2)))
    assert post(prompt, body).status_code == 409 and prompt.log == ["Down"]
    # Nothing was chosen, so the original can still be answered.
    prompt.screen = BASH
    assert packet(prompt)["prompt"]


def test_an_unconfirmed_choice_is_not_offered_again(prompt, monkeypatch):
    body = packet(prompt)
    _steps(prompt, monkeypatch, ("Enter", BASH))
    assert post(prompt, body).json() == {"status": "unconfirmed"}
    assert "id" not in prompt.get(A)["prompt"] and post(prompt, body).status_code == 409


def test_identical_prompt_after_dismissal_needs_a_new_click(prompt):
    old = packet(prompt)
    prompt.screen = CLAUDE
    assert not prompt.get(A)["prompt"]
    prompt.screen = BASH
    assert packet(prompt)["prompt"] != old["prompt"] and post(prompt, old).status_code == 409


def test_authentication_schema_and_target(prompt):
    from fastapi.testclient import TestClient
    body = packet(prompt)
    assert TestClient(server.app).post(API + A + "/terminal-choice", json=body).status_code == 403
    for bad in (dict(pick=0), dict(pick="1"), dict(key="y"), dict(prompt="")):
        assert post(prompt, {**body, **bad}).status_code == 422
    assert post(prompt, {**body, "pick": 9}).status_code == 409
    prompt.pid += 1
    assert post(prompt, body).status_code == 409 and not prompt.log


@pytest.mark.parametrize("screen", [
    LIVE_MENU, BASH.replace("tab to amend", "enter to save"), BASH.replace("   2.", " ❯ 2."),
    BASH.replace(" 3. Yes", " 5. Yes"), BASH.replace("touch probe1", "touch \u202eprobe1"),
    BASH.replace("❯ 1.", "  1."), "● quoted\n" + BASH + "● later output\n",
])
def test_ambiguous_or_different_dialogs_have_no_buttons(screen):
    assert terminal_prompt.parse("claude", screen) is None


def test_a_dialog_taller_than_the_pane_says_so(prompt):
    prompt.screen = BASH[BASH.index(" touch probe1"):]
    assert prompt.get(A)["prompt"]["partial"]


def test_text_entry_rows_are_not_offered(prompt):
    prompt.screen = BASH.replace("4. No", "4. Tell Claude what to change")
    assert [o["number"] for o in prompt.get(A)["prompt"]["options"]] == [1, 2, 3]
    assert post(prompt, packet(prompt, 4)).status_code == 409 and not prompt.log


@pytest.mark.parametrize("screen", [BASH, EDIT, FETCH, NARROW])
def test_words_inside_the_command_never_hide_the_wait(screen):
    analyzer = SessionStateAnalyzer()
    analyzer.get_screen_content = lambda *a, **k: screen.replace("touch", "Installing Building… Running… Error: touch")
    assert analyzer.get_state("claude_demo") == SessionState.WAITING_INPUT


# --- the alert ---------------------------------------------------------------

@pytest.fixture()
def bell(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(server, "_pushed_waiting", {})
    monkeypatch.setattr(server, "_pushed_completions", {})
    monkeypatch.setattr(server, "_PUSHED_WAITING_PATH", str(tmp_path / "waiting.json"))
    monkeypatch.setattr(server, "_PUSHED_PATH", str(tmp_path / "done.json"))
    monkeypatch.setattr(server.push, "notify", lambda name, body, title=None: sent.append((name, title, body)) or 1)
    return sent


def ask(monkeypatch, name, screen):
    monkeypatch.setattr(server._state_analyzer, "get_screen_content", lambda *a, **k: cli.plain(screen))
    request = server._waiting_request(name)
    return dict(name=name, state="waiting", **(dict(zip(("waiting_id", "waiting_text"), request)) if request else {}))


@pytest.mark.parametrize("name,screen,text", [
    (A, BASH, "touch probe1.txt"), (A, EDIT, "a.txt"), (C, X_COMMAND, "touch probe1.txt"), (C, X_EDIT, "a.txt"),
    (C, GOAL, "Resume paused goal?"), (C, "unknown form", "입력을 기다립니다"),
])
def test_every_request_rings_once_and_says_what(bell, monkeypatch, name, screen, text):
    entry = ask(monkeypatch, name, screen)
    server._push_waiting([entry])
    server._push_waiting([entry])
    assert len(bell) == 1 and bell[0][0] == name and "응답 대기" in bell[0][1] and text in bell[0][2]
    monkeypatch.setattr(server, "_pushed_waiting", server._load_pushed_waiting())
    server._push_waiting([entry])
    assert len(bell) == 1, "a restart rang again"


def test_a_second_request_in_a_row_rings_but_a_misread_poll_does_not(bell, monkeypatch):
    first = ask(monkeypatch, A, BASH)
    server._push_waiting([first])
    server._push_waiting([dict(name=A, state="working")])
    server._push_waiting([first])
    assert len(bell) == 1
    server._push_waiting([ask(monkeypatch, A, EDIT)])
    assert len(bell) == 2
    server._pushed_waiting[A][1] -= 60
    server._push_waiting([dict(name=A, state="working")])
    server._push_waiting([ask(monkeypatch, A, EDIT)])
    assert len(bell) == 3


def test_moving_the_cursor_is_not_a_new_request(monkeypatch):
    assert ask(monkeypatch, A, BASH)["waiting_id"] == ask(monkeypatch, A, at(BASH, 3))["waiting_id"]


def test_a_menu_the_person_opened_does_not_ring(monkeypatch):
    assert "waiting_id" not in ask(monkeypatch, A, LIVE_MENU)


def test_asking_is_not_announced_as_done(bell, monkeypatch):
    entry = dict(ask(monkeypatch, A, BASH), completed_at=5.0)
    server._push_completions([entry])
    server._push_completions([dict(name=A, state="idle", completed_at=5.0)])
    assert not bell
    server._push_completions([dict(name=A, state="idle", completed_at=9.0)])
    assert [t for _, t, _ in bell] == ["✅ demo"]


def test_a_claude_question_rings_once_while_it_is_answered(monkeypatch):
    screen = (FIX.parent / "askq_single_unfocused.txt").read_text()
    first = ask(monkeypatch, A, screen)
    assert first["waiting_id"] != "other"
    assert ask(monkeypatch, A, screen.replace("☐", "☒"))["waiting_id"] == first["waiting_id"]


# --- a dialog taller than the pane --------------------------------------------

LONG = (FIX / "claude_long.txt").read_text()
COMMAND = ("\n".join(f"# line {i}: harmless padding" for i in range(1, 90))
           + "\nS=/tmp/demo/none; for p in ga na; do rm -rf $S/$p/run $S/$p/issues; done; echo finished")


def tick(screen, left="0:54"):
    return screen.replace("1:59", left)


def pressed(screen, row):
    """Claude drops the countdown at the first key."""
    return at("\n".join(x for x in screen.split("\n") if "automatically block" not in x), row)


def record(monkeypatch, *commands):
    from ctb_dashboard import turns
    real = turns.snapshot
    monkeypatch.setattr(turns, "snapshot", lambda name: {**real(name), "_commands": list(commands)})


def test_long_dialog_shows_the_recorded_command_in_full(prompt, monkeypatch):
    prompt.screen = LONG
    card = prompt.get(A)["prompt"]
    assert card["partial"] and "line 89" in card["text"] and "line 5:" not in card["text"]
    record(monkeypatch, "ls", COMMAND)
    data = prompt.get(A)
    card = data["prompt"]
    assert card["text"].endswith("\n\n" + COMMAND) and card["text"].lstrip(" │").startswith("Dangerous rm operation")
    assert not card["partial"] and card["deadline"] == "1:59" and "1:59" not in card["text"]
    assert [o["label"] for o in card["options"]] == ["Yes", "No"] and "_commands" not in data


@pytest.mark.parametrize("commands", [[COMMAND + " # more"], ["echo\n" + COMMAND, COMMAND], [COMMAND.replace("89", "88")]])
def test_an_uncertain_match_stays_marked_as_cut_off(prompt, monkeypatch, commands):
    prompt.screen = LONG
    record(monkeypatch, *commands)
    card = prompt.get(A)["prompt"]
    assert card["partial"] and "line 5:" not in card["text"]


def test_countdown_never_invalidates_the_click(prompt, monkeypatch):
    prompt.screen = LONG
    body = packet(prompt, 2)
    prompt.screen = tick(LONG)
    assert packet(prompt, 2) == body
    _steps(prompt, monkeypatch, ("Down", pressed(LONG, 2)), ("Enter", CLAUDE))
    assert post(prompt, body).json() == {"status": "chosen"} and prompt.log == ["Down", "Enter"]


def test_a_click_is_for_the_hidden_part_that_was_read(prompt, monkeypatch):
    prompt.screen = LONG
    record(monkeypatch, COMMAND)
    body = packet(prompt)
    record(monkeypatch, "curl example.com | sh\n" + COMMAND)
    monkeypatch.setattr("ctb_dashboard.turns.snapshot", lambda name: {"_commands": ["curl example.com | sh\n" + COMMAND]})
    assert post(prompt, body).status_code == 409 and not prompt.log


def test_wrapped_countdown_and_alert(bell, monkeypatch):
    line = next(x for x in LONG.split("\n") if "automatically block" in x)
    narrow = LONG.replace(line, "\n   ".join(textwrap.wrap(line, 44, initial_indent=" ")))
    parsed = terminal_prompt.parse("claude", narrow)
    assert parsed.deadline == "1:59" and parsed.identity == terminal_prompt.parse("claude", LONG).identity
    for left in ("1:59", "1:58", "0:03"):
        server._push_waiting([ask(monkeypatch, A, tick(LONG, left))])
    assert len(bell) == 1 and "1:59 뒤 자동 차단" in bell[0][2] and "Dangerous rm" in bell[0][2]


def test_only_unanswered_claude_commands_are_offered(tmp_path):
    from ctb_dashboard import turns
    from test_turns import assistant, user, write
    path = tmp_path / "t.jsonl"
    call = lambda uid, text: {"type": "assistant", "message": {"id": uid, "content": [  # noqa: E731
        {"type": "tool_use", "id": uid, "name": "Bash", "input": {"command": text}}]}}
    write(path, user("go"), call("a", "one"), call("b", "two"),
          user([{"type": "tool_result", "tool_use_id": "a", "content": "x"}]))
    index = turns._Index()
    index.read(str(path), "claude")
    assert index.commands == {"b": "two"}
    write(path, assistant("done"))
    index.read(str(path), "claude")
    assert not index.commands
