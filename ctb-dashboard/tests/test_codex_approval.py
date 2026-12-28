"""An explicit command decision is tied to the dialog the person reviewed."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ctb_dashboard import codex_approval, server, turns
from test_session_models import A, API, C, EMPTY, _steps, control  # noqa: F401
from test_turns import event, item, write

URL = API + C + "/command-approval"
MCP = """old transcript not part of the preview

  Field 1/1
  Allow the codex_tui MCP server to run tool "send_message_to_thread"?

  prompt: 장비 배정을 확인해 주세요 <img>...
  threadId: 12345678-1234-1234-1234-123456789012

  › 1. Allow   Run the tool and continue
    2. Cancel  Cancel this tool call
  enter to submit | esc to cancel
"""
SCREEN = (Path(__file__).parent / "fixtures/codex/approval_command.txt").read_text()
WRAPPED = """  Would you like to run the following command?

  Environment: local

  Reason: 관리자 시작 주소의 리디렉션 원인을 찾기 위해
  공개 페이지의 HTTP 헤더를 확인할까요?

  $ curl --silent --show-error --head --max-time 20 https://example.invalid/admin/
  https://example.invalid/field/ https://example.invalid/admin.html | grep -iE
  '^(HTTP|location:|content-type:|content-length:)'

  1. Yes, proceed (y)
› 2. Yes, and don't ask again for commands that start with `curl --silent --show-error
     --head --max-time 20 https://example.invalid/admin/` (p)
  3. No, and tell Codex what to do differently (esc)

  Press enter to confirm or esc to cancel
"""


@pytest.fixture()
def prompt(control, monkeypatch):  # noqa: F811
    monkeypatch.setattr(codex_approval, "_offers", {})
    control.screen = WRAPPED
    control.state = server.SessionState.WAITING_INPUT
    return control


def packet(fake, decision="approve_once"):
    data = fake.get()
    return dict(target=data["target"], approval=data["command_approval"]["id"], decision=decision)


@pytest.mark.parametrize(("decision", "key", "status"), [
    ("approve_once", "Enter", "approved"), ("deny", "Escape", "denied"),
])
def test_mcp_field_approval_without_question_events(prompt, monkeypatch, decision, key, status):
    prompt.screen = MCP
    prompt.info["_tool_version"] = "first"
    data = prompt.get()
    assert not data.get("menu") and not data.get("choices") and "_tool_version" not in data
    preview = data["command_approval"]
    assert preview["kind"] == "mcp" and preview["shortened"]
    assert preview["reason"] == "codex_tui · send_message_to_thread"
    assert preview["command"] == "prompt: 장비 배정을 확인해 주세요 <img>...\nthreadId: 12345678-1234-1234-1234-123456789012"
    assert "old transcript" not in str(preview)
    body = packet(prompt, decision)
    assert not prompt.log
    _steps(prompt, monkeypatch, (key, EMPTY))
    assert prompt.client.post(URL, json=body).json() == {"status": status}
    assert prompt.client.post(URL, json=body).status_code == 409
    assert prompt.log == [key]
    assert "12345678" not in str(prompt.audit) and "장비" not in str(prompt.audit)


def test_mcp_abbreviation_needs_a_bound_tool_call(prompt):
    prompt.screen = MCP
    assert "id" not in prompt.get()["command_approval"]
    prompt.info["_tool_version"] = "one"
    body = packet(prompt)
    prompt.info["_tool_version"] = "two"
    assert prompt.client.post(URL, json=body).status_code == 409
    assert packet(prompt) != body and not prompt.log


def test_mcp_wrapped_header_and_footer(prompt):
    prompt.screen = MCP.replace("to run tool", "to run\n  tool").replace(" | esc", " |\n  esc").replace("...", "")
    preview = prompt.get()["command_approval"]
    assert preview["id"] and not preview["shortened"] and not prompt.log


@pytest.mark.parametrize("change", [
    ("Field 1/1", "Field 1/2"), ("Field 1/1", ""), ("Allow   Run", "Always allow   Run"),
    ("threadId:", "threadId:\u202e"), ("› 1.", "  1."), ("  2.", "› 2."),
    ("2. Cancel", "2. Always"), ("enter to submit", "3. Save\n  enter to submit"),
    ("esc to cancel", "esc to cancel\n$ "), ("prompt:", "↓\n  prompt:"),
])
def test_mcp_unsupported_or_ambiguous_form_never_gets_buttons(prompt, change):
    prompt.info["_tool_version"] = "one"
    prompt.screen = MCP
    body = packet(prompt)
    prompt.screen = MCP.replace(*change)
    data = prompt.get()
    assert not (data.get("command_approval") or {}).get("id")
    assert prompt.client.post(URL, json=body).status_code == 409
    assert not prompt.log


@pytest.mark.parametrize("text", ["장비", "12345678", "send_message_to_thread", "codex_tui"])
def test_mcp_updated_argument_or_destination_requires_another_click(prompt, text):
    prompt.info["_tool_version"] = "one"
    prompt.screen = MCP
    body = packet(prompt)
    prompt.screen = MCP.replace(text, "changed")
    assert prompt.client.post(URL, json=body).status_code == 409
    assert body != packet(prompt) and not prompt.log


def test_unsupported_field_still_has_a_manual_notice(prompt):
    prompt.screen = MCP.replace('Allow the codex_tui MCP server to run tool "send_message_to_thread"?', "Confirm action?")
    data = prompt.get()
    assert data["menu"] == {"kind": "other"} and not data["command_approval"] and not prompt.log


@pytest.mark.parametrize(("decision", "key", "status"), [
    ("approve_once", "y", "approved"), ("deny", "Escape", "denied"),
])
def test_only_explicit_once_or_deny_even_on_save_rule_row(prompt, monkeypatch, decision, key, status):
    data = prompt.get()
    preview = data["command_approval"]
    assert preview["command"].endswith("'^(HTTP|location:|content-type:|content-length:)'")
    assert len(preview["id"]) == 24 and "don't ask again" not in str(data)
    assert not prompt.log
    body = packet(prompt, decision)
    assert body["approval"] == preview["id"]
    _steps(prompt, monkeypatch, (key, EMPTY))
    assert prompt.client.post(URL, json=body).json() == {"status": status}
    assert prompt.audit[-1][:2] == ("command_approval", C)
    assert "curl" not in str(prompt.audit) and "리디렉션" not in str(prompt.audit)
    assert prompt.client.post(URL, json=body).status_code == 409
    assert prompt.log == [key]


def test_accept_native_two_options_and_wrapped_rule_without_reason(prompt):
    prompt.screen = SCREEN
    assert packet(prompt)
    prompt.screen = WRAPPED.replace(WRAPPED[WRAPPED.index("  Reason:"):WRAPPED.index("  $")], "")
    prompt.screen = prompt.screen.replace("  1.", "› 1.").replace("› 2.", "  2.")
    prompt.screen = prompt.screen[:prompt.screen.index("  2.")] + (
        "  2. No, and tell Codex what to do differently (esc)\n  Press enter to confirm or esc to cancel\n")
    assert packet(prompt)
    assert not prompt.log


def test_narrow_pane_scrolls_the_save_rule_but_shows_the_entire_command(prompt, monkeypatch):
    prompt.screen = WRAPPED[:WRAPPED.index("     --head")].replace("  1.", "› 1.").replace("› 2.", "  2.")
    prompt.screen += "↓\n  Press enter to confirm or esc to cancel\n"
    body = packet(prompt)
    _steps(prompt, monkeypatch, ("y", EMPTY))
    assert prompt.client.post(URL, json=body).json()["status"] == "approved"
    assert prompt.log == ["y"]


def test_approval_expires_and_is_never_reused_for_a_new_identical_command(prompt, monkeypatch):
    from types import SimpleNamespace
    clock = SimpleNamespace(monotonic=lambda: 100)
    monkeypatch.setattr(codex_approval, "time", clock)
    old = packet(prompt)
    clock.monotonic = lambda: 601
    assert prompt.client.post(URL, json=old).status_code == 409
    current = packet(prompt)
    assert current != old
    _steps(prompt, monkeypatch, ("y", EMPTY))
    assert prompt.client.post(URL, json=current).json()["status"] == "approved"
    # A fresh prompt can arrive after the server observed dismissal and
    # before the browser's next poll, even with no transcript available.
    prompt.screen = WRAPPED
    assert packet(prompt) != current
    assert prompt.client.post(URL, json=current).status_code == 409
    assert prompt.log == ["y"]


def test_busy_session_does_not_use_the_decision(prompt, monkeypatch):
    body = packet(prompt)
    monkeypatch.setattr(server, "_manual_writers", {C})
    assert prompt.client.post(URL, json=body).status_code == 409
    assert packet(prompt) == body and not prompt.log


@pytest.mark.parametrize("screen", [
    WRAPPED[WRAPPED.index("  1."):],
    WRAPPED.replace("  $ curl", "  curl"),
    WRAPPED.replace("  $ curl", "  $ curl\n  [… 48 lines] ^a view all"),
    WRAPPED.replace("  $ curl", "  $ curl\u202e"),
    WRAPPED.replace("Environment: local", "Environment: other"),
    WRAPPED.replace("3. No, and tell Codex what to do differently", "3. Always allow"),
    WRAPPED.replace("  1.", "› 1."),
])
def test_incomplete_or_ambiguous_dialog_is_preview_only(prompt, screen):
    body = packet(prompt)
    prompt.screen = screen
    assert "id" not in prompt.get()["command_approval"]
    assert prompt.client.post(URL, json=body).status_code == 409
    assert not prompt.log


def test_only_authenticated_schema_and_exact_live_target(prompt):
    body = packet(prompt)
    assert TestClient(server.app).post(URL, json=body).status_code == 403
    for change in (dict(decision="always"), dict(key="p"), dict(command="ignored"), dict(approval="")):
        assert prompt.client.post(URL, json={**body, **change}).status_code == 422
    assert prompt.client.post(API+A+"/command-approval", json=body).status_code == 409
    prompt.pid += 1
    assert prompt.client.post(URL, json=body).status_code == 409
    prompt.pid -= 1
    prompt.info["thread"] = "other"
    assert prompt.client.post(URL, json=body).status_code == 409
    assert not prompt.log


@pytest.mark.parametrize("screen", [
    WRAPPED.replace("curl", "other", 1), WRAPPED.replace("관리자", "다른"),
    WRAPPED.replace("› 2.", "  2.").replace("  1.", "› 1."), EMPTY, WRAPPED+"shell$ ",
])
def test_changed_after_display_never_sends_a_key(prompt, screen):
    body = packet(prompt)
    prompt.screen = screen
    assert prompt.client.post(URL, json=body).status_code == 409
    assert not prompt.log


def test_same_command_reissued_after_dismissal_needs_a_new_click(prompt):
    old = packet(prompt)
    prompt.screen = EMPTY
    assert not prompt.get()["command_approval"]
    prompt.screen = WRAPPED
    assert packet(prompt)["approval"] != old["approval"]
    assert prompt.client.post(URL, json=old).status_code == 409
    assert not prompt.log


def test_identical_new_tool_call_between_polls_invalidates_old_decision(prompt, monkeypatch, tmp_path):
    path = tmp_path / "rollout.jsonl"
    monkeypatch.setattr(turns, "_source", lambda name: (str(path), True))
    monkeypatch.setattr(turns, "snapshot", lambda name: turns._load(name, snapshot_only=True))
    def call(uid):
        return dict(type="response_item", payload=dict(type="function_call", name="exec_command", call_id=uid,
                                                      arguments='{"cmd":"private command"}'))
    write(path, event("task_started"), item("UserMessage", "request"), call("first"))
    body = packet(prompt)
    assert "private command" not in str(prompt.get())
    write(path, call("second"))
    assert prompt.client.post(URL, json=body).status_code == 409
    assert packet(prompt)["approval"] != body["approval"]
    assert not prompt.log


def test_unconfirmed_decision_is_not_retried_or_enabled_again(prompt, monkeypatch):
    body = packet(prompt)
    _steps(prompt, monkeypatch, ("y", WRAPPED))
    assert prompt.client.post(URL, json=body).json()["status"] == "unconfirmed"
    assert "id" not in prompt.get()["command_approval"]
    assert prompt.client.post(URL, json=body).status_code == 409
    assert prompt.log == ["y"]
