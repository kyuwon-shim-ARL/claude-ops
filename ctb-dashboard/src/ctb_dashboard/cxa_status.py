"""Read-only view of local Codex TUIs, shared by cxa status and the dashboard.

The switch marker is evidence about process age, never about the effective
account. Only the CLI reads the restart log and checks the conversation locks.
"""

from __future__ import annotations

import argparse
import os
import re
import stat
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Pane:
    pane: str
    name: str
    pid: int | None
    started: float
    pending: bool = False


def is_tui(argv):
    # Same operand rule as cxa's subcmd_of. A prompt can contain command names.
    args = iter(argv[1:])
    for arg in args:
        if arg == "--":
            break
        if arg in ("-c", "--config", "--enable", "--disable", "--remote", "--remote-auth-token-env",
                   "-i", "--image", "-m", "--model", "--local-provider", "-p", "--profile",
                   "-s", "--sandbox", "-C", "--cd", "--add-dir", "-a", "--ask-for-approval"):
            next(args, None)
        elif not arg.startswith("-"):
            return arg not in ("exec", "e", "review", "app-server", "login", "logout", "mcp",
                               "apply", "cloud", "exec-server", "update", "doctor", "sandbox")
    return bool(argv)


def _run(*args):
    return subprocess.check_output(args, text=True, errors="replace", stderr=subprocess.DEVNULL,
                                   timeout=2).splitlines()


def _workers():
    # Match both arguments of the live helper. Neither a lock file left on
    # disk nor an old "start" line means somebody is still waiting.
    binary = str(Path.home() / "bin/cr")
    try:
        pids = _run("pgrep", "-u", str(os.getuid()), "-f", r"[/]cr --pane %[0-9]+ --pid [0-9]+")
    except subprocess.CalledProcessError:
        return set()
    workers = set()
    for pid in pids:
        try:
            args = (Path("/proc") / pid / "cmdline").read_bytes().decode(errors="replace").split("\0")
        except OSError:
            continue
        if len(args) >= 6 and args[1:3] == [binary, "--pane"] and args[4] == "--pid":
            workers.add((args[3], args[5]))
    return workers


def process_home(proc: Path) -> Path:
    env = (proc / "environ").read_bytes().split(b"\0")
    custom = next((os.fsdecode(s[11:]) for s in env if s.startswith(b"CODEX_HOME=")), "")
    return (Path(custom) if custom else Path.home() / ".codex").resolve()


def scan(home, recorded=()):
    """One tmux listing and one process table, independent of pane count."""
    ttys = {}
    for line in _run("tmux", "list-panes", "-a", "-F", "#{pane_id}\t#{session_name}\t#{pane_tty}"):
        pane, name, tty = line.split("\t")
        ttys[tty] = (pane, name)
    workers = _workers()
    boot = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
    hz = os.sysconf("SC_CLK_TCK")
    panes = {}
    for line in _run("ps", "-u", str(os.getuid()), "-o", "pid=,tty=,stat=,comm="):
        fields = line.split(None, 3)
        if len(fields) != 4:
            continue
        pid, tty, flags, cmd = fields
        if cmd not in ("codex", "codex-x86_64-un") or "+" not in flags or flags[0] in "ZTt":
            continue
        location = ttys.get("/dev/" + tty)
        if not location:
            continue
        pane, name = location
        proc = Path("/proc") / pid
        try:
            argv = (proc / "cmdline").read_bytes().decode(errors="replace").rstrip("\0").split("\0")
            if not is_tui(argv):
                continue
            if process_home(proc) != home:
                continue
            data = (proc / "stat").read_text().rsplit(") ", 1)[1].split()
            if data[2] != data[5]:
                continue
            started = boot + int(data[19]) / hz
        except (OSError, IndexError, ValueError):
            continue
        panes.setdefault(pane, Pane(pane, name, int(pid), started, (pane, pid) in workers))
    # The CLI can catch a failed launch (or an intentional exit) that left
    # the shell open. A closed pane and an unrelated shell are out of scope.
    for pane, name in ttys.values():
        if pane in recorded and pane not in panes:
            panes[pane] = Pane(pane, name, None, 0, any(p == pane for p, _ in workers))
    return panes


def marker():
    home = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser().resolve()
    try:
        return home, (home / "accounts/.switched").stat().st_mtime
    except FileNotFoundError:
        return home, 0


# Reuse the board's process check for authenticated quota reads. Never put
# these PIDs in the board response or probe tmux once per open console.
_foreground = None


def recent_pids(home, since):
    snapshot = _foreground
    if not snapshot:
        return ()
    scanned_home, at, processes = snapshot
    if scanned_home != home or time.monotonic() - at > 30:
        return ()
    return tuple(pid for pid, started in processes if started >= since)


def dashboard():
    """Publish only a fixed warning code, never process details or account data."""
    global _foreground
    snapshot = None
    warnings = {}
    try:
        home, switched = marker()
        if switched:
            rows = scan(home).values()
            snapshot = (home, time.monotonic(), tuple(
                (row.pid, row.started) for row in rows
                if row.pid and not row.pending and row.name.startswith("codex_")))
            for row in rows:
                if row.started < switched:
                    if not row.pending:
                        warnings[row.name] = "stale"
                    else:
                        warnings.setdefault(row.name, "pending")
    except (OSError, subprocess.SubprocessError, ValueError):
        pass  # Optional local tool. Never block the board on a failed probe.
    _foreground = snapshot
    return warnings


def jobs(lines, switched):
    """Join interleaved cr messages to the last timestamped start per pane."""
    runs = {}
    for line in lines:
        start = re.match(r"^(\d{4}-\d\d-\d\d_\d\d:\d\d:\d\d) \[(%\d+)\] codex 재시작 시작", line)
        if start:
            try:
                stamp = time.mktime(time.strptime(start[1], "%Y-%m-%d_%H:%M:%S"))
            except (ValueError, OverflowError):
                continue
            if stamp >= int(switched):
                runs[start[2]] = (stamp, "")
            continue
        match = re.match(r"^(?:\[(%\d+)\] |\[claude-force-exit\] (%\d+): )(.*)", line)
        if not match:
            continue
        pane, message = match[1] or match[2], match[3]
        if pane not in runs:
            continue
        stamp, result = runs[pane]
        if done := re.fullmatch(r"codex resume .*?([0-9a-f-]{36}) 재시작됨", message):
            result = done[1]
        elif "동안 작업 중" in message:
            result = "timeout"
        elif "사람이 친 내용" in message:
            result = "draft"
        elif not result and ("스킵" in message or "미전송" in message or "재시작 안 함" in message):
            result = "failed"
        runs[pane] = stamp, result
    return runs


def _tail(path):
    # The legacy shared log is optional and may be large. Never print its
    # command lines, or follow another user's file through a /tmp symlink.
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            meta = os.fstat(f.fileno())
            if stat.S_ISREG(meta.st_mode) and meta.st_uid == os.getuid():
                f.seek(max(0, meta.st_size - 512 * 1024))
                return f.read(512 * 1024).decode(errors="replace").splitlines()
    except OSError:
        pass
    return []


def timeout_reasons(lines, runs):
    """Only describe a past wait if the same helper subsequently timed out."""
    since = {pane: time.strftime("%Y-%m-%d_%H:%M:%S", time.localtime(stamp))
             for pane, (stamp, result) in runs.items() if result == "timeout"}
    samples, reasons = {}, {}
    for line in lines:
        event = re.match(r"^(\S+) pid=(\d+) \[force-exit\] (%\d+): (.*)", line)
        if not event:
            continue
        stamp, pid, pane, msg = event.groups()
        if pane not in since or stamp < since[pane] or pane in reasons:
            continue
        if msg.startswith("재시작 대기 "):
            if "codex=WAITING_INPUT/" in msg:
                samples[pane, pid] = "입력 대기"
            elif "codex=WORKING/" in msg or "기록=턴진행" in msg:
                samples[pane, pid] = "작업 중"
            else:
                samples.pop((pane, pid), None)
        elif msg.startswith("idle 미확보 ") and "중단 금지 모드" in msg:
            reasons[pane] = samples.get((pane, pid))
    return {pane: reason for pane, reason in reasons.items() if reason}


def threads(home, pid):
    held = set()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            path = fd.readlink()
        except OSError:
            continue
        if path.parent == home / "thread-writer-locks" and re.fullmatch(r"[0-9a-f-]{36}\.lock", path.name):
            held.add(path.stem)
    roots = len(held)
    if roots > 1:
        for thread in held:
            rollout = next((home / "sessions").glob(f"*/*/*/rollout-*-{thread}.jsonl"), None)
            if rollout:
                with rollout.open("rb") as f:
                    if b'"subagent":' in f.readline():
                        roots -= 1
    return held, roots


def outcome(row, switched, runs, held, roots):
    if row.pending:
        return "pending"
    if row.pid is None:
        return "absent"
    if not switched:
        return "unknown"
    stamp, result = runs.get(row.pane, (0, ""))
    if row.started < switched:
        if roots != 1:
            return "multiple" if roots else "no_thread"
        return result if result in ("timeout", "draft", "failed") else "stale"
    if not held:
        return "unverified"
    if row.started >= stamp and re.fullmatch(r"[0-9a-f-]{36}", result):
        return "resumed" if result in held else "other_thread"
    return "started"


_LABEL = {
    "pending": "재시작 대기 중", "timeout": "미반영 · 대기 시간 초과", "draft": "미반영 · 입력 중 취소",
    "multiple": "미반영 · 대화 여러 개", "no_thread": "미반영 · 대화 확인 필요",
    "failed": "미반영 · 재시작 중단", "stale": "미반영 · 전환 전 프로세스",
    "started": "전환 후 시작", "resumed": "같은 대화 재개",
    "other_thread": "재개 미확인 · 현재 대화가 재시작 기록과 다름",
    "absent": "Codex 실행 미확인 · 재시작 기록 있음",
    "unverified": "대화 재개 미확인", "unknown": "확인 불가",
}


def main():
    parser = argparse.ArgumentParser(prog="cxa status", description="마지막 계정 전환 후 tmux Codex 재시작 현황")
    parser.add_argument("--all", "-a", action="store_true", help="전환 후 시작한 세션도 표시")
    args = parser.parse_args()
    try:
        home, switched = marker()
        runs = jobs(_tail(os.environ.get("CXA_RESTART_LOG") or "/tmp/cxa-restart.log"), switched) if switched else {}
        panes = scan(home, runs)
    except (OSError, ValueError, subprocess.SubprocessError):
        sys.exit("cxa: tmux와 Codex 프로세스를 확인할 수 없습니다.")
    if not panes:
        print("실행 중인 tmux Codex 세션이 없습니다.")
        return
    rows = []
    for row in panes.values():
        try:
            locks = threads(home, row.pid) if row.pid is not None else (set(), 0)
            status = outcome(row, switched, runs, *locks)
        except OSError:
            status = "unknown"
        rows.append((row, status))
    counts = Counter(status for _, status in rows)
    ok = {"resumed", "started"}
    reasons = {}
    if counts["timeout"]:
        reasons = timeout_reasons(_tail(os.environ.get("CF_EXIT_LOG") or "/tmp/cf-exit.log"), runs)
    uncertain = sum(counts[k] for k in ("unknown", "unverified", "other_thread", "absent"))
    stale = len(rows) - counts["pending"] - uncertain - sum(counts[k] for k in ok)
    date = time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(switched)) if switched else "기록 없음"
    print(f"마지막 전환 {date} · tmux 창 {len(rows)}개")
    print(f"미반영 {stale} · 재시작 대기 {counts['pending']} · 같은 대화 재개 {counts['resumed']} · "
          f"그 외 전환 후 시작 {counts['started']} · 미확인 {uncertain}")
    current = os.environ.get("TMUX_PANE")
    for row, status in sorted(rows, key=lambda r: (r[1] in ok, r[0].name)):
        here = row.pane == current
        if args.all or here or status not in ok:
            label = _LABEL[status]
            if status == "timeout" and row.pane in reasons:
                label += f" (마지막 확인 시 {reasons[row.pane]})"
            print(f"{row.pane:<6} {row.name}  {label}" + ("  ← 현재 창" if here else ""))
    print("프로세스 시작 시각과 대화 잠금 기준 · 로그인 계정은 검증하지 않음")
    if not args.all:
        print("전체 목록  cxa status --all")


if __name__ == "__main__":
    main()
