"""Every Claude notification the notifier sends must be valid legacy Markdown.

Telegram rejects the whole message when an entity never closes, and the
notifier then falls back to nothing useful. Names with `_` plus a dashboard
link (which also contains the name) are the usual way to trip that.
"""
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from markdown_check import legacy_markdown_ok

from claude_ctb.telegram.notifier import SmartNotifier
from claude_ctb.utils.dashboard_link import build_session_deeplink, deeplink_line

NAMES = ["claude_my_proj", "claude_a_b_c", "claude-x_y"]
NASTY = "renamed snake_case_var, 2*3 and *bold, a_b [x](y)"


def _notifier(name, monkeypatch):
    monkeypatch.setenv("CTB_DASHBOARD_URL", "https://dash.example:8421")
    cfg = MagicMock(session_name=name, working_directory="/tmp",
                    telegram_bot_token="t", telegram_chat_id="1",
                    telegram_rate_limit_enabled=False)
    n = SmartNotifier(cfg)
    n.sent = []
    n._send_telegram_notification = lambda text: n.sent.append(text) or True
    n._check_notification_conditions = lambda: (True, "")
    return n


@pytest.mark.parametrize("name", NAMES)
def test_deeplink_has_no_markdown_special_chars_and_decodes(name, monkeypatch):
    monkeypatch.setenv("CTB_DASHBOARD_URL", "https://dash.example:8421")
    url = build_session_deeplink(name)
    assert "_" not in url and "*" not in url
    assert parse_qs(urlparse(url).query)["session"] == [name]
    assert legacy_markdown_ok(deeplink_line(name))


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("context", ["", "plain output", NASTY])
def test_work_completion_messages_are_valid(name, context, monkeypatch):
    n = _notifier(name, monkeypatch)
    n.extract_work_context = lambda: context
    with patch("claude_ctb.telegram.notifier.get_context_for_notification",
               return_value=f"📤 마지막 요청: {NASTY}\n\n"), \
         patch("claude_ctb.telegram.notifier.subprocess.run", side_effect=OSError):
        n.send_work_completion_notification()
    assert n.sent
    for text in n.sent:
        assert legacy_markdown_ok(text), text
        assert f"`{name}`" in text            # reply targeting parses this


@pytest.mark.parametrize("name", NAMES)
def test_waiting_input_message_is_valid(name, monkeypatch):
    n = _notifier(name, monkeypatch)
    res = MagicMock(returncode=0, stdout=f"line1\n{NASTY}\nfoo_bar_baz\n")
    with patch("subprocess.run", return_value=res):
        n.send_waiting_input_notification()
    for text in n.sent:
        assert legacy_markdown_ok(text), text
        assert f"`{name}`" in text


@pytest.mark.parametrize("name", NAMES)
def test_status_and_error_messages_are_valid(name, monkeypatch):
    n = _notifier(name, monkeypatch)
    n.send_response_completion_notification()
    n.send_error_notification(f"boom in {NASTY}")
    assert len(n.sent) == 2
    for text in n.sent:
        assert legacy_markdown_ok(text), text
        assert f"`{name}`" in text
