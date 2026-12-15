"""CLI-reported token counts and quota windows. No account/API calls."""

from __future__ import annotations

import json
import os
import re
import stat
import time
from datetime import datetime, timezone
from pathlib import Path


def _obj(value):
    return value if isinstance(value, dict) else {}


def _number(n):
    return n if type(n) is int and 0 <= n < 2**53 else 0


def _percent(n):
    return type(n) in (int, float) and 0 <= n <= 100


def _identifier(s):
    return s if isinstance(s, str) and re.fullmatch(r"[a-zA-Z0-9_.\[\]-]{1,85}", s) else ""


def _tokens(raw, *, claude=False):
    data = _obj(raw)
    if not any(type(data.get(key)) is int and data[key] >= 0
               for key in ("input_tokens", "output_tokens", "total_tokens")):
        return {}
    read = _number(data.get("cache_read_input_tokens" if claude else "cached_input_tokens"))
    write = _number(data.get("cache_creation_input_tokens" if claude else "cache_write_input_tokens"))
    # Only Anthropic reports cache hits and writes separately from input.
    incoming = _number(data.get("input_tokens")) + (read + write if claude else 0)
    outgoing = _number(data.get("output_tokens"))
    reasoning = (_obj(data.get("output_tokens_details")).get("thinking_tokens") if claude
                 else data.get("reasoning_output_tokens"))
    return dict(input=incoming, output=outgoing, cache_read=read, cache_write=write,
                reasoning=_number(reasoning), total=_number(data.get("total_tokens")) or incoming + outgoing)


def _limits(raw, *, claude=False):
    info = _obj(raw)
    if not claude and info.get("limit_id") not in (None, "codex"):
        return []
    windows = (("five_hour", 300), ("seven_day", 10080)) if claude else (("primary", 0), ("secondary", 0))
    result = []
    for key, minutes in windows:
        values = _obj(info.get(key))
        used = values.get("used_percentage" if claude else "used_percent")
        minutes = minutes or _number(values.get("window_minutes"))
        if _percent(used) and 0 < minutes <= 527040:
            result.append(dict(minutes=minutes, remaining=round(100-used, 2),
                               reset=_number(values.get("resets_at"))))
    return result


def _status(path):
    """Read only the local status-line sample for this exact Claude transcript."""
    sid = Path(path).stem
    if not re.fullmatch(r"[0-9a-f-]{8,64}", sid):
        return {}, 0
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser()
    try:
        fd = os.open(home / "hud/cache" / f"stdin.{sid}.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as fh:
            meta = os.fstat(fd)
            if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_size > 1 << 20:
                return {}, 0
            data = _obj(json.loads(fh.read(1 << 20)))
            if data.get("session_id") == sid:
                return data, meta.st_mtime
    except (OSError, ValueError, RecursionError):
        pass
    return {}, 0


def _iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def _seconds(iso):
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except (ValueError, OSError, OverflowError):
        return 0


class Meter:
    """Lives alongside one incremental index, never shared across panes."""

    def __init__(self):
        self.model = self.effort = self.stamp = ""
        self.total = {}
        self.limits = []
        self.previous = {}
        self.by_message = {}
        self.authoritative = False

    def settings(self, data):
        self.model = _identifier(data.get("model")) or self.model
        self.effort = _identifier(data.get("effort") or data.get("reasoning_effort")) or self.effort

    def claude(self, row, turn, at, offset):
        msg = row["message"]
        self.settings(msg)
        usage = _tokens(msg.get("usage"), claude=True)
        if not usage:
            return
        # One Claude message can occupy numerous assistant rows. Later
        # content blocks can revise the usage for that same message.
        key = msg.get("id") or row.get("requestId") or offset
        if not isinstance(key, (str, int)):
            return
        prior = self.by_message.get(key, {})
        if len(self.by_message) >= 1024 and key not in self.by_message:
            self.by_message.pop(next(iter(self.by_message)))
        self.by_message[key] = usage
        for field, amount in usage.items():
            change = amount - prior.get(field, 0)
            self.total[field] = self.total.get(field, 0) + change
            if turn:
                turn.usage[field] = turn.usage.get(field, 0) + change
        self.stamp = at
        if turn:
            turn.usage.update(model=self.model, as_of=at)

    def codex(self, payload, turn, at, *, record=False):
        if record:
            self.settings(payload)
            current = _tokens(payload.get("turn_token_usage"))
            thread = _tokens(payload.get("thread_token_usage"))
            if turn and current:
                turn.usage.update(current, model=self.model)
                self.authoritative = True
            if thread:
                self.total = self.previous = thread
            return

        info = _obj(payload.get("info"))
        thread = _tokens(info.get("total_token_usage"))
        last = _tokens(info.get("last_token_usage"))
        if turn and not self.authoritative:
            # Legacy CLI emits cumulative counts, sometimes repeating a
            # sample for a quota update. A reset starts a new baseline.
            delta = last or thread
            if thread and self.previous and thread["total"] >= self.previous["total"]:
                delta = {k: max(0, n - self.previous[k]) for k, n in thread.items()}
            for k, n in delta.items():
                turn.usage[k] = turn.usage.get(k, 0) + n
        if thread:
            self.total = self.previous = thread
        windows = _limits(payload.get("rate_limits"))
        if windows:
            self.limits, self.stamp = windows, at
            if turn:
                turn.usage.update(limits=windows, as_of=at)
        if turn and turn.usage:
            turn.usage["model"] = self.model

    def snapshot(self, claude_path=None):
        model, effort, stamp, limits = self.model, self.effort, self.stamp, self.limits
        usage = self.total.copy()
        if claude_path:
            data, at = _status(claude_path)
            if at and at >= _seconds(stamp) - 5:
                model = _identifier(_obj(data.get("model")).get("id")) or model
                effort = _identifier(_obj(data.get("effort")).get("level")) or effort
                stamp, limits = _iso(at), _limits(data.get("rate_limits"), claude=True)
                context = _obj(data.get("context_window")).get("remaining_percentage")
                if _percent(context):
                    usage["context_remaining"] = context
        now = time.time()
        usage["as_of"] = stamp
        usage["limits"] = [w for w in limits if (w["reset"] or _seconds(stamp) + 60*w["minutes"]) > now]
        return dict(model=model, effort=effort, usage=usage)

    @staticmethod
    def historical(turn, claude_path=None, next_request=None):
        usage = turn.usage.copy()
        if claude_path and turn.finished:
            data, at = _status(claude_path)
            start = _seconds(turn.requests[-1]["time"])
            # The HUD is a single overwritable sample. Never assign it to
            # adjacent replies just because both finished within seconds.
            if (start and start <= at and -15 <= at - _seconds(turn.finished) <= 30
                    and (next_request is None or at < _seconds(next_request))):
                limits = _limits(data.get("rate_limits"), claude=True)
                if limits:
                    usage.update(limits=limits, as_of=_iso(at))
        return usage
