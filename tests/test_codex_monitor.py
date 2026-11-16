"""The Telegram monitor's Codex poller: dashboard snapshot in, messages out."""

import re
import time
from unittest.mock import MagicMock, patch

import pytest

from claude_ctb.monitoring import multi_monitor as mm
from claude_ctb.monitoring.multi_monitor import MultiSessionMonitor
from claude_ctb.telegram.bot import TelegramBridge


def _entry(name="codex_demo", **kw):
    base = {"name": name, "agent": "codex", "state": "idle", "completed_at": None,
            "completion_source": None, "last_reply": "", "recap": ""}
    base.update(kw)
    return base


class Rig:
    """A monitor with a fake dashboard and a recording Telegram."""

    def __init__(self, tmp_path):
        self.snapshot = []
        self.sent = []
        self.viewed = False
        self.m = self.new_monitor(tmp_path)

    def new_monitor(self, tmp_path):
        m = MultiSessionMonitor()
        m.state_dir = str(tmp_path)
        m._load_codex_alerts()
        m._fetch_dashboard_sessions = lambda: self.snapshot
        m.notifier._send_telegram_notification = lambda text: self.sent.append(text) or True
        return m

    def poll(self):
        with patch.object(mm, "is_pane_being_viewed", lambda n: self.viewed):
            self.m.poll_codex_sessions()


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_a_new_hook_completion_sends_one_message(rig):
    rig.snapshot = [_entry(completed_at=100.0, completion_source="hook", last_reply="all done")]
    rig.poll()
    rig.poll()
    assert len(rig.sent) == 1
    assert "all done" in rig.sent[0]


def test_a_title_completion_sends(rig):
    rig.snapshot = [_entry(completed_at=100.0, completion_source="title")]
    rig.poll()
    assert len(rig.sent) == 1


def test_a_later_completed_at_sends_again(rig):
    rig.snapshot = [_entry(completed_at=100.0, completion_source="hook")]
    rig.poll()
    rig.snapshot = [_entry(completed_at=200.0, completion_source="hook")]
    rig.poll()
    assert len(rig.sent) == 2


def test_a_screen_completion_is_silent(rig):
    rig.snapshot = [_entry(completed_at=100.0, completion_source="screen")]
    rig.poll()
    assert rig.sent == []


def test_claude_entries_are_left_to_the_screen_monitor(rig):
    rig.snapshot = [_entry("claude_x", agent="claude", completed_at=1.0, completion_source="hook")]
    rig.poll()
    assert rig.sent == []


def test_a_bridge_restart_does_not_resend(rig, tmp_path):
    rig.snapshot = [_entry(completed_at=100.0, completion_source="hook")]
    rig.poll()
    rig.m = rig.new_monitor(tmp_path)
    rig.poll()
    assert len(rig.sent) == 1


def test_a_failed_send_is_retried(rig):
    rig.snapshot = [_entry(completed_at=100.0, completion_source="hook")]
    rig.m.notifier._send_telegram_notification = lambda text: False
    rig.poll()
    rig.m.notifier._send_telegram_notification = lambda text: rig.sent.append(text) or True
    rig.poll()
    assert len(rig.sent) == 1


def test_a_viewed_pane_gets_no_completion_message_and_no_retry(rig):
    rig.snapshot = [_entry(completed_at=100.0, completion_source="hook")]
    rig.viewed = True
    rig.poll()
    rig.viewed = False
    rig.poll()
    assert rig.sent == []


def test_waiting_alerts_once_per_stretch_even_when_viewed(rig):
    rig.viewed = True
    rig.snapshot = [_entry(state="waiting")]
    rig.poll()
    rig.poll()
    assert len(rig.sent) == 1
    rig.snapshot = [_entry(state="working")]
    rig.poll()
    rig.snapshot = [_entry(state="waiting")]
    rig.poll()
    assert len(rig.sent) == 2


def test_dashboard_unreachable_does_not_raise_and_warns_rarely(rig, caplog):
    def down():
        raise OSError("refused")
    rig.m._fetch_dashboard_sessions = down
    with caplog.at_level("WARNING"):
        for _ in range(5):
            rig.poll()
    assert rig.sent == []
    assert len([r for r in caplog.records if "dashboard" in r.getMessage().lower()]) == 1


def test_a_malformed_snapshot_does_not_raise(rig):
    rig.snapshot = [None, "x", {"agent": "codex"}]
    rig.poll()
    assert rig.sent == []


# --- the message is reply-targetable -------------------------------------------

def test_the_bot_parses_the_codex_session_back_out(rig, monkeypatch):
    monkeypatch.setenv("CTB_DASHBOARD_URL", "http://dash:8420")
    rig.snapshot = [_entry("codex_my-proj", completed_at=1.0, completion_source="hook",
                           recap="wrote `x` [`y`] _z_")]
    rig.poll()
    # Telegram hands a reply's text back with the Markdown stripped.
    text = rig.sent[0].replace("`", "").replace("*", "")
    bot = TelegramBridge.__new__(TelegramBridge)
    assert bot.extract_session_from_message(text) == "codex_my-proj"
    assert "http://dash:8420/?session=codex%5Fmy-proj" in text


@pytest.mark.parametrize("name", ["codex_a", "codex-b", "codex_x.y"])
def test_the_bot_parses_codex_names_from_stripped_text(name):
    bot = TelegramBridge.__new__(TelegramBridge)
    assert bot.extract_session_from_message("✅ %s 작업 완료 (Codex)\n\n🎯 세션: %s\n● hi" % (name, name)) == name
    assert bot.extract_session_from_message("blah %s blah" % name) == name


@pytest.mark.parametrize("text", [
    "🎯 세션: claude_proj\n● hi", "🎯 **세션**: `claude_proj`", "📍 현재 활성: `claude_proj`",
    "세션: claude_proj"])
def test_the_claude_formats_still_parse(text):
    bot = TelegramBridge.__new__(TelegramBridge)
    assert bot.extract_session_from_message(text) == "claude_proj"


def test_a_queued_retry_counts_as_sent(rig):
    def queued(text):
        rig.m.notifier.last_send_queued = True      # 429: queued by the notifier
        return False
    rig.snapshot = [_entry(completed_at=100.0, completion_source="hook")]
    rig.m.notifier._send_telegram_notification = queued
    rig.poll()
    rig.poll()
    rig.m.notifier._send_telegram_notification = lambda text: rig.sent.append(text) or True
    rig.poll()
    assert rig.sent == []                           # one queued, none re-sent


def test_the_notifier_flags_a_429_it_queued(monkeypatch):
    import requests
    from claude_ctb.telegram.notifier import SmartNotifier
    cfg = MagicMock(telegram_bot_token="t", telegram_chat_id="1", telegram_rate_limit_enabled=True)
    n = SmartNotifier(cfg)
    queued = []
    monkeypatch.setattr(n._message_queue, "enqueue", lambda **kw: queued.append(kw))

    class R:
        status_code = 429
        text = ""
        def json(self):
            return {"parameters": {"retry_after": 1}}
    monkeypatch.setattr(requests, "post", lambda *a, **k: R())
    assert n._send_telegram_notification("x") is False
    assert n.last_send_queued is True and len(queued) == 1
    R.status_code = 200
    assert n._send_telegram_notification("x") is True
    assert n.last_send_queued is False


@pytest.mark.parametrize("name", ["codex_a", "codex-b"])
def test_the_bot_keeps_codex_names_in_the_old_formats_too(name):
    bot = TelegramBridge.__new__(TelegramBridge)
    assert bot.extract_session_from_message("📍 현재 활성: `%s`" % name) == name
    assert bot.extract_session_from_message("세션: `%s`" % name) == name


def test_the_bot_still_prefixes_bare_claude_names():
    bot = TelegramBridge.__new__(TelegramBridge)
    assert bot.extract_session_from_message("세션: `proj`") == "claude_proj"


def _legacy_markdown_ok(text: str) -> bool:
    """Would Telegram's legacy Markdown (parse_mode="Markdown") accept this?

    The rules that bite: `*` and `_` open an entity that must close and cannot
    nest inside another; a backtick span is literal; outside one, a backslash
    escapes the next character. A URL is parsed like any other text: live
    2026-11-17 a lone `_` in `?session=codex_alerttest` got the message
    rejected even with the name itself in a code span. Live 2026-11-17: `✅ *codex_alerttest* 작업 완료`
    was rejected three times out of three (the `_` opens italics inside bold)
    and went out as plain text with raw asterisks.
    """
    open_ent = None
    i = 0
    while i < len(text):
        c = text[i]
        if open_ent == "`":
            if c == "`":
                open_ent = None
        elif c == "\\":
            i += 1
        elif c == "`":
            if open_ent:
                return False
            open_ent = "`"
        elif c in "*_":
            if open_ent == c:
                open_ent = None
            elif open_ent:
                return False
            else:
                open_ent = c
        i += 1
    return open_ent is None


@pytest.mark.parametrize("name", ["codex_alerttest", "codex-a_b_c"])
def test_codex_messages_are_valid_telegram_markdown(rig, name, monkeypatch):
    monkeypatch.setenv("CTB_DASHBOARD_URL", "https://dash.example:8421")
    tail = "renamed snake_case to *bold* and 2*3 in a_b"
    rig.snapshot = [_entry(name, state="waiting", recap=tail)]
    rig.poll()
    rig.snapshot = [_entry(name, completed_at=1.0, completion_source="hook", recap=tail)]
    rig.poll()
    assert len(rig.sent) == 2
    for text in rig.sent:
        assert _legacy_markdown_ok(text), text


def test_the_markdown_checker_rejects_what_telegram_rejected():
    assert not _legacy_markdown_ok("✅ *codex_alerttest* 작업 완료")
    assert _legacy_markdown_ok("✅ `codex_alerttest` 작업 완료\n\n🎯 **세션**: `codex_alerttest`")


def test_the_codex_deeplink_still_names_the_session(rig, monkeypatch):
    from urllib.parse import parse_qs, urlparse
    monkeypatch.setenv("CTB_DASHBOARD_URL", "https://dash.example:8421")
    rig.snapshot = [_entry("codex_a_b", state="waiting")]
    rig.poll()
    url = re.search(r"https?://\S+", rig.sent[0]).group(0)
    assert parse_qs(urlparse(url).query)["session"] == ["codex_a_b"]
