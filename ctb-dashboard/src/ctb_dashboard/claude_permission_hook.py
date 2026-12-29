"""Claude Code PermissionRequest hook: hands an approval request to the dashboard.

Installed by deploy/install-claude-permission-hook.sh as a copy, and run as
`/usr/bin/python3 -I -S <copy>`. Stdlib only. Claude draws its own dialog while
this waits, and whichever answers first counts. So this never decides on its
own: without an answer from the dashboard it prints nothing and the dialog
stays exactly as it was.

One file per request under ~/.claude-ops/claude-permission, removed on exit.
The dashboard answers with `<id>.answer`: allow, deny, or nothing to give up
(Claude does not stop a hook whose dialog was accepted in the terminal).
"""

import json
import os
import re
import secrets
import signal
import sys
import time

_DEFAULT_DIR = "~/.claude-ops/claude-permission"
_CLAUDE_COMM = re.compile(r"claude(?:\.exe)?|\d+\.\d+\.\d+")
# These have their own forms with more than two answers.
_OTHER_FORMS = ("AskUserQuestion", "ExitPlanMode")
_MAX_WAIT_S = 12 * 3600
_CLIP = 20_000


def _stat(pid):
    with open("/proc/%d/stat" % pid) as f:
        # "pid (comm) S ppid pgrp session tty tpgid ...": comm may hold spaces.
        return f.read().rsplit(")", 1)[1].split()


def _claude():
    """(pid, start tick) of an interactive Claude above this hook, else None.

    A headless `claude -p` has no dialog, so waiting would only stall it.
    """
    pid = os.getppid()
    for _ in range(3):
        fields = _stat(pid)
        with open("/proc/%d/comm" % pid) as f:
            comm = f.read().strip()
        if _CLAUDE_COMM.fullmatch(comm):
            with open("/proc/%d/cmdline" % pid, "rb") as f:
                args = f.read().split(b"\0")
            if fields[2] != fields[5] or b"-p" in args or b"--print" in args:
                return None
            return pid, fields[19]
        pid = int(fields[1])
    return None


def _clip(value):
    if isinstance(value, str):
        return value[:_CLIP]
    if isinstance(value, dict):
        return {str(k)[:200]: _clip(v) for k, v in list(value.items())[:50]}
    if isinstance(value, list):
        return [_clip(v) for v in value[:50]]
    return value


def _sweep(folder):
    """Files of a hook that was killed before it could clean up."""
    for name in os.listdir(folder):
        try:
            path = os.path.join(folder, name)
            if time.time() - os.stat(path).st_mtime < 60:
                continue
            with open(os.path.join(folder, name.split(".")[0] + ".json")) as f:
                os.kill(json.load(f)["hook"], 0)
        except (OSError, ValueError, KeyError, TypeError):
            try:
                os.unlink(path)
            except OSError:
                pass


def main():
    pane = os.environ.get("TMUX_PANE")
    data = json.load(sys.stdin)
    if not pane or data.get("hook_event_name") != "PermissionRequest" or data.get("tool_name") in _OTHER_FORMS:
        return
    claude = _claude()
    if not claude:
        return
    folder = os.path.expanduser(os.environ.get("CTB_CLAUDE_PERMISSION_DIR") or _DEFAULT_DIR)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    _sweep(folder)
    uid = secrets.token_hex(12)
    path, answer = (os.path.join(folder, uid + ext) for ext in (".json", ".answer"))

    def leave(*_):
        for name in (path, answer, path + ".tmp"):
            try:
                os.unlink(name)
            except OSError:
                pass
        if _:
            os._exit(0)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, leave)
    record = {"id": uid, "pane": pane, "pid": claude[0], "started": claude[1], "hook": os.getpid(),
              "created": time.time(), "tool": data.get("tool_name"), "input": _clip(data.get("tool_input")),
              "agent": data.get("agent_id") or "", "agent_type": data.get("agent_type") or ""}
    try:
        with os.fdopen(os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(record, f)
        os.replace(path + ".tmp", path)
        until, parent, behavior = time.time() + _MAX_WAIT_S, os.getppid(), ""
        while time.time() < until and os.getppid() == parent:
            try:
                with open(answer) as f:
                    behavior = f.read().strip()
                break
            except OSError:
                time.sleep(0.2)
    finally:
        leave()
    if behavior in ("allow", "deny"):
        decision = {"behavior": behavior}
        if behavior == "deny":
            # The terminal's "No" also stops and waits for the person.
            decision.update(message="사용자가 대시보드에서 거절했습니다.", interrupt=True)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 -- the dialog in the terminal still works
        pass
    sys.exit(0)
