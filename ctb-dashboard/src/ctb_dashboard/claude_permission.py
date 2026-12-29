"""Approval requests Claude Code reported itself (claude_permission_hook.py).

Unlike the dialog on screen they do not depend on its wording, and an answer
goes to that one request without a key press. A request only counts while its
own command or file is on screen: a hook outlives a dialog that was accepted
in the terminal, so its file alone proves nothing.
"""

import json
import os
import re
import time

from . import codex_approval, turns
from .answer_source import AnswerError, _stat_fields

_DEFAULT_DIR = "~/.claude-ops/claude-permission"
_ID = re.compile(r"[a-f0-9]{24}")
_FRAME = re.compile(r"[\s│┃|]+")
_NAMES = {"Bash": "명령 실행", "Edit": "파일 수정", "MultiEdit": "파일 수정", "Write": "파일 쓰기",
          "NotebookEdit": "노트북 수정", "Read": "파일 읽기", "WebFetch": "웹 페이지 읽기", "WebSearch": "웹 검색"}
WAIT = 2.5
# id -> [dialog was seen, polls in a row without one]
_seen: dict[str, list] = {}


def _folder():
    return os.path.expanduser(os.environ.get("CTB_CLAUDE_PERMISSION_DIR") or _DEFAULT_DIR)


def alive(record):
    fields = _stat_fields(record["pid"], "/proc")
    return bool(fields and len(fields) > 19 and fields[19] == record.get("started"))


def records():
    """Requests whose hook is still waiting, oldest first."""
    folder, found = _folder(), []
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    for name in names:
        uid, ext = os.path.splitext(name)
        if ext != ".json" or not _ID.fullmatch(uid):
            continue
        try:
            with open(os.path.join(folder, name)) as fh:
                record = json.load(fh)
            os.kill(record["hook"], 0)
            if alive(record) and record["id"] == uid and isinstance(record["created"], (int, float)) and record["tool"]:
                found.append(record)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    for uid in set(_seen) - {r["id"] for r in found}:
        _seen.pop(uid, None)
    return sorted(found, key=lambda r: r["created"])


def _reply(record, behavior):
    path = os.path.join(_folder(), record["id"] + ".answer")
    with os.fdopen(os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
        fh.write(behavior)
    os.replace(path + ".tmp", path)


def _retire(record):
    try:
        _reply(record, "")
    except OSError:
        pass


def _on_screen(record, screen):
    """Is this request's own text there? Long commands may show only one end."""
    rows = screen.split("\n")
    # A dialog starts under the last full rule. The transcript above it can
    # still show the command of a request that was already settled.
    top = next((i for i in reversed(range(len(rows))) if re.fullmatch(r"─{5,}", rows[i].strip())), -1)
    shown = _FRAME.sub("", "\n".join(rows[top+1:]))
    values = record["input"].values() if isinstance(record["input"], dict) else []
    texts = [_FRAME.sub("", os.path.basename(v) if v.startswith("/") and "\n" not in v and " " not in v else v)
             for v in values if isinstance(v, str)]
    texts = [t for t in texts if len(t) >= 3] or [_FRAME.sub("", str(record["tool"]))]
    return any(t[:40] in shown or t[-40:] in shown for t in texts)


def current(pane, pid, screen, dialog, waiting=None):
    """The request this pane's dialog is about. `dialog`: no input box is up."""
    mine = [r for r in (records() if waiting is None else waiting) if r["pane"] == pane and r["pid"] == pid]
    # One agent asks one thing at a time, so its earlier request is settled.
    newest = {r["agent"]: r for r in mine}
    for record in mine:
        if newest[record["agent"]] is not record:
            _retire(record)
    mine = list(newest.values())
    found = next((r for r in mine if _on_screen(r, screen)), None) if dialog else None
    for record in mine:
        state = _seen.setdefault(record["id"], [False, 0])
        if dialog:
            state[:] = [state[0] or record is found, 0]
            continue
        state[1] += 1
        if state[1] >= 2 and (state[0] or time.time() - record["created"] > 60):
            _retire(record)
    return found


def join(info, pane, screen):
    """The pane's reported request. Its full command also completes a cut-off dialog."""
    if pane.agent != "claude":
        return None
    from . import cli_controls as cli
    record = current(pane.pane, pane.pid, screen, not cli._composer("claude", screen))
    if record and isinstance(record["input"], dict) and isinstance(record["input"].get("command"), str):
        info["_commands"] = [*info.get("_commands", ()), record["input"]["command"]]
    return record


def text(record):
    data = record["input"] if isinstance(record["input"], dict) else {}
    main = next((data[k] for k in ("command", "file_path", "url", "query") if isinstance(data.get(k), str)), "")
    rest = {k: v for k, v in data.items() if v != main and k != "description"}
    parts = [data.get("description"), main]
    if rest:
        parts.append("\n".join(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}"
                               for k, v in rest.items()))
    return "\n\n".join(p for p in parts if isinstance(p, str) and p)[:20_000]


def title(record):
    kind = _NAMES.get(record["tool"], str(record["tool"])[:120])
    return kind + " 승인" + (f" · 보조 에이전트({record['agent_type'][:60]})" if record["agent"] else "")


def _stamp(record):
    return turns._hash("claude-permission", record["id"])


def describe(name, record):
    card = dict(title=title(record), text=text(record), partial=False, deadline="",
                options=[dict(number=1, label="이번만 허용"), dict(number=2, label="거절")])
    if token := codex_approval.offer(name, _stamp(record)):
        card["id"] = token
    return card


def answer(name, req, record):
    if req.pick not in (1, 2):
        raise AnswerError(409, codex_approval.EXPIRED)
    used = codex_approval.consume(name, req.prompt, _stamp(record))
    _reply(record, "allow" if req.pick == 1 else "deny")
    until = time.monotonic() + WAIT
    while time.monotonic() < until:
        # The hook removes its file as it hands the answer over.
        if not os.path.exists(os.path.join(_folder(), record["id"] + ".json")):
            codex_approval.release(name, used)
            return {"status": "chosen"}
        time.sleep(.05)
    return {"status": "unconfirmed"}
