"""Metering for the exact pane, including transcripts spanning CLI upgrades."""

import json
import os
import time

import pytest

from ctb_dashboard import turns
from test_turns import STAMP, assistant, event, response, user, write


@pytest.fixture()
def source(monkeypatch, tmp_path):
    name = "abc0123f-6789-1234-4321-123456abcdef"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    file = tmp_path / (name + ".jsonl")
    monkeypatch.setattr(turns, "_source", lambda session: (str(file), True))
    return file


def tokens(n):
    return dict(input_tokens=n, cached_input_tokens=n//2, output_tokens=4, reasoning_output_tokens=3,
                total_tokens=n+4)


def count(n, **limits):
    return event("token_count", info=dict(total_token_usage=tokens(n), last_token_usage=tokens(30)),
                 rate_limits=limits)


def test_codex_record_replaces_deltas_and_keeps_historical_limits(source):
    window = dict(window_minutes=300, used_percent=31.25, resets_at=10)
    write(source, event("task_started", turn_id="t"), event("user_message", message="brief"),
          {"type": "turn_context", "payload": {"model": "gpt-test", "effort": "high"}},
          count(700), response("done"),
          {"type": "token_usage_record", "payload": {"turn_id": "t", "model": "gpt-test",
            "turn_token_usage": tokens(100), "thread_token_usage": tokens(800)}},
          count(800, limit_id="codex", primary=window), event("task_complete"))
    name = "codex_test"
    t = turns.listing(name)["turns"][0]
    usage = turns.detail(name, t["id"])["usage"]
    assert usage["total"] == 104 and usage["input"] == 100 and usage["cache_read"] == 50
    assert usage["reasoning"] == 3 and usage["output"] == 4 and usage["model"] == "gpt-test"
    assert usage["limits"] == [{"minutes": 300, "remaining": 68.75, "reset": 10}]
    assert usage["as_of"] == STAMP
    current = turns.snapshot(name)
    assert current["usage"]["total"] == 804 and not current["usage"]["limits"]
    assert current["model"] == "gpt-test" and current["effort"] == "high"
    write(source, event("task_started", turn_id="another"), event("user_message", message="next"),
          count(820), count(820), count(930), response("again"), event("task_complete"))
    second = turns.listing(name)["turns"][-1]
    assert turns.detail(name, second["id"])["usage"]["total"] == 130
    assert turns.detail(name, t["id"])["usage"] == usage


def test_codex_no_mixing_capabilities_or_other_services(source):
    future = int(time.time()) + 7200
    window = dict(window_minutes=10080, used_percent=40, resets_at=future)
    write(source, event("task_started", turn_id="active"), event("user_message", message="start"),
          count(105, primary=window, secondary=dict(window, used_percent=True)),
          count(105, primary=dict(window, used_percent=-100)),
          count(106, limit_id="other", primary=dict(window, used_percent=88)),
          {"type": "token_usage_record", "payload": {"turn_id": "unrelated", "turn_token_usage": tokens(999)}})
    s = turns.snapshot("codex_test")
    assert s["usage"]["limits"] == [dict(minutes=10080, remaining=60, reset=future)]
    assert s["usage"]["total"] == 110


def claude_block(n, mid="m", stop="tool_use"):
    row = assistant("answer", stop, mid)
    row["message"].update(model="claude-sonnet-4-6", usage=dict(input_tokens=5, output_tokens=n,
                           cache_creation_input_tokens=10, cache_read_input_tokens=100))
    return row


def test_claude_blocks_count_once_and_status_matches_exact_session(source):
    write(source, user("compute"), claude_block(1), claude_block(7),
          claude_block(3, "last", "end_turn"))
    cache = source.parent / "hud/cache" / ("stdin." + source.stem + ".json")
    cache.parent.mkdir(parents=True)
    future = int(time.time()) + 500
    hud = dict(session_id="wrong", model={"id": "claude-opus-5-5"}, secret="secret",
               effort={"level": "medium"}, context_window={"remaining_percentage": 57},
               rate_limits={"five_hour": {"used_percentage": 14, "resets_at": future}})
    cache.write_text(json.dumps(hud))
    name = "claude_test"
    assert turns.snapshot(name)["usage"]["limits"] == []
    cache.write_text(json.dumps(dict(hud, session_id=source.stem)))
    data = turns.snapshot(name)
    assert "secret" not in str(data)
    assert data["model"] == "claude-opus-5-5" and data["effort"] == "medium"
    assert data["usage"]["limits"] == [dict(minutes=300, remaining=86, reset=future)]
    assert data["usage"]["context_remaining"] == 57
    t = turns.listing(name)["turns"][0]
    usage = turns.detail(name, t["id"])["usage"]
    assert usage["total"] == 240 and usage["output"] == 10 and usage["input"] == 230
    assert usage["cache_write"] == 20 and usage["cache_read"] == 200
    assert usage["model"] == "claude-sonnet-4-6"
    assert not usage.get("limits")  # a recent sample cannot describe an old response
    write(source, user("again"), claude_block(5, "new", "end_turn"))
    assert turns.snapshot(name)["usage"]["total"] == 360
    os.utime(cache, (100, 100))
    assert not turns.snapshot(name)["usage"]["limits"]


def test_malformed_or_non_regular_snapshot_is_ignored(source):
    write(source, user("test"), assistant("ok"))
    cache = source.parent / "hud/cache" / ("stdin." + source.stem + ".json")
    cache.parent.mkdir(parents=True)
    cache.symlink_to(source)
    assert not turns.snapshot("claude_test")["usage"].get("total")
    assert not turns.detail("claude_test", turns.listing("claude_test")["turns"][0]["id"]).get("usage")


def test_a_claude_limit_sample_cannot_be_assigned_to_the_previous_turn(source):
    from datetime import datetime
    write(source, user("one"), claude_block(1, "one", "end_turn"))
    with source.open("a") as f:
        for row, t in [(user("two"), 4), (claude_block(1, "two", "end_turn"), 8)]:
            print(json.dumps(dict(row, timestamp=f"2026-12-14T03:10:0{t}Z")), file=f)
    cache = source.parent / "hud/cache" / ("stdin." + source.stem + ".json")
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps(dict(session_id=source.stem,
                                    rate_limits=dict(five_hour=dict(used_percentage=12)))))
    stamp = datetime.fromisoformat("2026-12-14T03:10:09+00:00").timestamp()
    os.utime(cache, (stamp, stamp))
    name = "claude_test"
    a, b = turns.listing(name)["turns"]
    assert not turns.detail(name, a["id"])["usage"].get("limits")
    assert turns.detail(name, b["id"])["usage"]["limits"][0]["remaining"] == 88
    os.utime(cache, (stamp-7, stamp-7))
    assert not turns.detail(name, b["id"])["usage"].get("limits")
