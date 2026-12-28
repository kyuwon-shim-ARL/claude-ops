"""CLI-reported token counts, local login changes and quota windows."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from . import answer_source, codex_state, cxa_status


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


def _slot(folder):
    """Read the switcher's label only. Never open credentials or saved accounts."""
    try:
        fd = os.open(folder / ".current", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            meta = os.fstat(fd)
            if stat.S_ISREG(meta.st_mode) and meta.st_uid == os.getuid() and meta.st_nlink == 1:
                label = f.read(66)
                if re.fullmatch(rb"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}\n?", label):
                    return label.decode().strip()
    except OSError:
        pass
    return ""


@lru_cache(maxsize=8)
def _login_slot(home, changed_ns):
    """After a direct login .current may be stale. Only keep cxa's verified label."""
    helper = Path.home() / "bin/cxa"
    try:
        mode = helper.lstat()
        if not stat.S_ISREG(mode.st_mode) or mode.st_uid != os.getuid() or mode.st_mode & 0o022:
            return ""
        output = subprocess.check_output(
            [str(helper), "whoami"], timeout=2, cwd="/", stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "CODEX_HOME": str(home), "LANG": "C.UTF-8"})
        match = re.match(rb"slot: +([a-zA-Z0-9][a-zA-Z0-9_.-]{0,63})\n", output)
        return match[1].decode() if match else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _login(pane, folder):
    """Return the explicit switch time, credential change time and local label."""
    codex = pane.agent == "codex"
    if codex and cxa_status.process_home(Path("/proc") / str(pane.pid)) != folder.parent.resolve():
        return None
    try:
        marker = (folder / ".switched").stat()
    except FileNotFoundError:
        marker = None
    switched = marker.st_mtime if marker else 0
    label = _slot(folder) if switched else ""
    if codex:
        # cxa copies files with cp -p. Only ctime detects a replacement that
        # retained a previous login's mtime. Never read credentials here.
        try:
            auth = (folder.parent / "auth.json").lstat()
        except FileNotFoundError:
            return switched, 0, label
        if not stat.S_ISREG(auth.st_mode) or auth.st_uid != os.getuid():
            raise OSError("Unverified Codex login")
        if not marker or auth.st_ctime_ns > marker.st_ctime_ns:
            verified = _login_slot(folder.parent, auth.st_ctime_ns)
            if verified and label and verified != label:
                switched = max(switched, auth.st_ctime)
            return switched, auth.st_ctime, verified
    return switched, 0, label


def _footer_limits(screen):
    """Context left and cumulative tokens used are unrelated to account quotas."""
    lines = screen.split("\n")
    box = codex_state.input_index(lines)
    if box is None or not codex_state._layout_is_live(lines, box):
        return {}
    footer = lines[codex_state.footer_index(lines, box)]
    result = {}
    for field in footer.strip().split(" · "):
        if field.startswith(("/", "~/")):
            break
        match = re.fullmatch(r"(5h|weekly) (\d{1,3})% left", field, re.I)
        if match:
            minutes = 300 if match[1].lower() == "5h" else 10080
            if minutes in result or int(match[2]) > 100:
                return {}
            result[minutes] = int(match[2])
    return result


# A menu temporarily replaces the footer. Carry percentages only from
# this exact process, thread and switch.
_footers = OrderedDict()
_footer_lock = threading.Lock()


def _peer_samples(path, since):
    """Read a bounded tail of an open CLI rollout, ignoring prompts and subagents."""
    size = 256 * 1024
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mtime < since:
                return
            meta = _obj(json.loads(f.readline(size)))
            origin = _obj(meta.get("payload"))
            if (meta.get("type") != "session_meta" or origin.get("source") != "cli"
                    or origin.get("parent_thread_id")):
                return
            start = max(0, st.st_size - size)
            f.seek(start)
            lines = f.read(size).split(b"\n")
    except (OSError, ValueError, RecursionError):
        return
    # The first line can be partial. A later event may describe only one
    # of the two windows, so keep the newest sample of each independently.
    for line in lines[1:]:
        if b'"rate_limits"' not in line:
            continue
        try:
            event = _obj(json.loads(line))
        except (ValueError, RecursionError):
            continue
        payload = _obj(event.get("payload"))
        if event.get("type") != "event_msg" or payload.get("type") != "token_count":
            continue
        at = _seconds(str(event.get("timestamp")))
        if at >= since and (windows := _limits(payload.get("rate_limits"))):
            yield at, windows


class _AccountResets:
    """Only reset times are account-wide. Keep percentages and tokens pane-local."""

    def __init__(self, home, login):
        switched, changed, _ = login
        self.home = home
        self.since = max(switched, changed)
        self.samples = {}
        self.check_after = 0

    def record(self, at, windows, now):
        if not self.since <= at <= now:
            return
        for w in windows:
            minutes, reset = w["minutes"], w.get("reset", 0)
            if minutes not in (300, 10080) or not reset:
                continue
            previous, value = self.samples.get(minutes, (0, 0))
            if at > previous:
                self.samples[minutes] = at, reset
            elif at == previous and value != reset:
                self.samples[minutes] = at, 0

    def fill(self, windows, now):
        if not any(w["minutes"] in (300, 10080) and not w.get("reset") for w in windows):
            return windows
        # Cold dashboard or an idle pane: don't require visiting a busy
        # sibling first. Amortize the file reads over all polling clients.
        if time.monotonic() >= self.check_after:
            peers = cxa_status.recent_pids(self.home, self.since)
            if peers:
                self.check_after = time.monotonic() + 30
                for pid in peers:
                    for path in answer_source.open_rollouts(pid):
                        if not Path(path).is_relative_to(self.home / "sessions"):
                            continue
                        for at, samples in _peer_samples(path, self.since):
                            self.record(at, samples, now)
        result = []
        for w in windows:
            _, reset = self.samples.get(w["minutes"], (0, 0))
            result.append(dict(w, reset=reset) if not w.get("reset") and reset > now else w)
        return result


# A new home, switch time, credential generation or slot gets an empty
# cache, even if a previously used account name comes back.
_reset_lock = threading.Lock()
_account_resets = lru_cache(maxsize=1)(_AccountResets)


def current(pane, info, screen):
    """Reconcile the live meter without rewriting an answer's historical usage."""
    usage = info.get("usage", {}).copy()
    codex = pane.agent == "codex"
    folder = (Path(os.environ.get("CODEX_HOME") or "~/.codex") / "accounts" if codex else
              Path(os.environ.get("CCA_HOME") or "~/.claude-accounts/slots")).expanduser()
    try:
        login = _login(pane, folder)
    except OSError:
        return dict(usage, limits=[], as_of="", quota_source="waiting")
    if login is None:
        # A custom CODEX_HOME belongs to a different login. Only the
        # visible meter can describe that pane without crossing homes.
        usage.update(limits=[], as_of="")
    switched, changed, label = login or (0, 0, "")
    if label:
        usage["account_slot"] = label
    stamp = _seconds(usage.get("as_of", ""))
    if switched or changed:
        # Target.started is field 22 of /proc/<pid>/stat, in ticks since boot.
        boot = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
        started = boot + int(pane.started) / os.sysconf("SC_CLK_TCK")
        if started < switched:
            return dict(usage, limits=[], as_of="", quota_source="restart")
        if stamp < max(switched, changed):
            # A token refresh also touches auth.json. Until a new sample is
            # available don't claim a different account or reuse its footer.
            if started < changed:
                return dict(usage, limits=[], as_of="", quota_source="login")
            usage.update(limits=[], as_of="", quota_source="waiting")
    if not codex:
        return usage

    now = time.time()
    key = (info["target"], str(folder), switched, changed, label)
    live = _footer_limits(screen)
    at = now
    with _footer_lock:
        if live:
            _footers[key] = (at, live)
            _footers.move_to_end(key)
            if len(_footers) > 128:
                _footers.popitem(last=False)
        elif info.get("menu") and key in _footers:
            at, cached = _footers[key]
            if 0 <= now - at < 300 and at >= stamp:
                live = cached
    reported = usage.get("limits", [])
    limits = {w["minutes"]: w for w in reported}
    for minutes, remaining in live.items():
        recorded = limits.get(minutes)
        if recorded and (recorded["remaining"] == remaining or 0 <= now - stamp < 60):
            continue
        # The footer supplies just a percentage. The login and window above
        # still identify the same quota until its recorded reset.
        reset = recorded.get("reset", 0) if recorded else 0
        limits[minutes] = dict(minutes=minutes, remaining=remaining, reset=reset if reset > now else 0)
        usage.update(quota_source="terminal", as_of=_iso(at))
    if live:
        usage["limits"] = [limits[m] for m in sorted(limits)]
    if label and limits:
        with _reset_lock:
            account = _account_resets(folder.parent.resolve(), login)
            account.record(stamp, reported, now)
            usage["limits"] = account.fill(usage["limits"], now)
    return usage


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
