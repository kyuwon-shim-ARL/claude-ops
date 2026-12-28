"""The last answer of a Claude Code or Codex session, read from its transcript.

The console button "마지막 답변 복사" wants the agent's own markdown, not what
the pane painted. Which transcript belongs to a session is looked up exactly,
never guessed: a wrong file would hand over another session's answer.

* Claude: the state hook (claude_ctb/hooks/claude_state_hook.py) writes
  `<pane id>.<claude pid>.json` with the `session_id`; the transcript is
  `~/.claude/projects/*/<session_id>.jsonl`.
* Codex: the codex process holds its rollout file open, so
  `/proc/<pid>/fd/*` names it.

Everything that touches tmux or /proc takes the lookup as an argument so the
tests can hand in fakes.
"""

from __future__ import annotations

import glob
import json
import os
import re
import subprocess
from dataclasses import dataclass
from typing import Callable, Iterable, List, Optional, Tuple

import bleach
import markdown as _markdown

TAIL_BYTES = 8 * 1024 * 1024
HOOK_DIR_DEFAULT = "~/.claude-ops/claude-hook-state"   # claude_state_hook._DEFAULT_DIR

_CLAUDE_COMM = ("claude", "claude.exe")
_VERSION_COMM = re.compile(r"^\d+\.\d+\.\d+$")   # Claude Code sets its title to its version
_ROLLOUT = re.compile(r"/sessions/\d{4}/\d{2}/\d{2}/rollout-[^/]*\.jsonl$")
_SESSION_ID = re.compile(r"^[A-Za-z0-9_\-]{1,100}$")


class AnswerError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# --- transcript reading ----------------------------------------------------

def tail_lines(path: str, max_bytes: int = TAIL_BYTES) -> List[str]:
    """Lines of the last `max_bytes` of a file; a partial first line is dropped."""
    with open(path, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        start = max(0, size - max_bytes)
        f.seek(start)
        data = f.read()
    text = data.decode("utf-8", "replace")
    lines = text.split("\n")
    if start > 0:
        lines = lines[1:]
    return [ln for ln in lines if ln.strip()]


def _rows(lines: Iterable[str]) -> List[dict]:
    out = []
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


# Local shell input and output are recorded as user messages by the CLIs.
# Filter the wrappers, not arbitrary user prose beginning with punctuation.
SHELL_RECORDS = ("<bash-input>", "<bash-stdout>", "<bash-stderr>", "<user_shell_command>")
_CLAUDE_WRAPPERS = ("<command-name>", "<command-message>", "<command-args>",
                    "<local-command-", "<system-reminder>") + SHELL_RECORDS


def _claude_prompt_text(row: dict) -> Optional[str]:
    """The text of a user row if it is a real human prompt, else None."""
    if row.get("type") != "user" or row.get("isMeta") or row.get("isSidechain") \
            or row.get("isCompactSummary"):
        return None
    content = (row.get("message") or {}).get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        if any(isinstance(p, dict) and p.get("type") == "tool_result" for p in content):
            return None
        text = "\n".join(p.get("text", "") for p in content
                         if isinstance(p, dict) and p.get("type") == "text")
    else:
        return None
    stripped = text.lstrip()
    if not stripped or stripped.startswith(_CLAUDE_WRAPPERS) \
            or stripped.startswith("[Request interrupted"):
        return None
    return text


def claude_answer(lines: Iterable[str]) -> str:
    """Assistant prose after the last human prompt, tool calls left out."""
    parts: List[str] = []
    for r in _rows(lines):
        if _claude_prompt_text(r) is not None:
            parts = []
            continue
        if r.get("type") != "assistant" or r.get("isSidechain"):
            continue
        content = (r.get("message") or {}).get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        for p in content or ():
            if isinstance(p, dict) and p.get("type") == "text":
                t = (p.get("text") or "").strip()
                if t:
                    parts.append(t)
    return "\n\n".join(parts)


def _codex_is_user_turn(r: dict) -> bool:
    p = r.get("payload") or {}
    if r.get("type") != "event_msg":
        return False
    if p.get("type") == "user_message":
        text = p.get("message", "")
    elif p.get("type") == "item_completed" and (p.get("item") or {}).get("type") == "UserMessage":
        text = p["item"].get("content", "")
        if isinstance(text, list):
            text = next((b["text"] for b in text if isinstance(b, dict) and b.get("text")), "")
    else:
        return False
    return not (isinstance(text, str) and text.lstrip().startswith(SHELL_RECORDS))


def codex_answer(lines: Iterable[str]) -> Tuple[str, bool]:
    """(assistant prose after the last user message, is the turn still running)."""
    rows = _rows(lines)
    start = 0
    for i, r in enumerate(rows):
        if _codex_is_user_turn(r):
            start = i + 1
    parts: List[str] = []
    for r in rows[start:]:
        p = r.get("payload") or {}
        if r.get("type") == "response_item" and p.get("type") == "message" \
                and p.get("role") == "assistant":
            for c in p.get("content") or ():
                if isinstance(c, dict) and c.get("type") == "output_text":
                    t = (c.get("text") or "").strip()
                    if t:
                        parts.append(t)
    streaming = False
    for r in rows:
        if r.get("type") != "event_msg":
            continue
        t = (r.get("payload") or {}).get("type")
        if t == "task_started":
            streaming = True
        elif t in ("task_complete", "turn_aborted"):
            streaming = False
    return "\n\n".join(parts), streaming


# --- markdown -> sanitized html -------------------------------------------------

_TAGS = frozenset("p br hr h1 h2 h3 h4 h5 h6 strong em code pre blockquote ul ol li "
                  "table thead tbody tr th td a del".split())
_ATTRS = {"a": ["href"], "th": ["align"], "td": ["align"]}


class _ResultLinks(_markdown.treeprocessors.Treeprocessor):
    """Keep the clickable label of a Markdown image without loading it inline."""

    def run(self, root):
        for node in root.iter("img"):
            src, label = node.get("src", ""), node.get("alt")
            node.tag = "a"
            node.attrib = {"href": src}
            node.text = label or "그림 열기"
        for node in root.iter("a"):
            href = node.get("href", "")
            # Preserve absolute paths only. Never allow file: URLs through bleach.
            if href.startswith(("file:///", "sandbox:/")):
                node.set("href", href.removeprefix("file://").removeprefix("sandbox:"))


def render_html(md: str, *, result_links=False) -> str:
    renderer = _markdown.Markdown(extensions=["fenced_code", "tables"])
    if result_links:
        renderer.treeprocessors.register(_ResultLinks(renderer), "result-links", 15)
    raw = renderer.convert(md)
    return bleach.clean(raw, tags=_TAGS, attributes=_ATTRS,
                        protocols=["http", "https"], strip=True, strip_comments=True)


def count_tables(html: str) -> int:
    return html.count("<table")


# --- which transcript ---------------------------------------------------------------

def _tmux(*args: str) -> Optional[str]:
    try:
        r = subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def pane_of(name: str, tmux: Callable[..., Optional[str]] = _tmux) -> Tuple[str, int]:
    out = tmux("display", "-p", "-t", name, "#{pane_id} #{pane_pid}")
    parts = (out or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        raise AnswerError(404, "세션을 찾을 수 없습니다")
    return parts[0], int(parts[1])


def _stat_fields(pid: int, proc_root: str) -> Optional[list]:
    try:
        with open(f"{proc_root}/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None


def _comm(pid: int, proc_root: str) -> str:
    try:
        with open(f"{proc_root}/{pid}/comm") as f:
            return f.read().strip()
    except OSError:
        return ""


def _children(pid: int, proc_root: str) -> Optional[List[int]]:
    """Child pids as the kernel lists them, or None where it does not."""
    out: List[int] = []
    try:
        for tid in os.listdir(f"{proc_root}/{pid}/task"):
            with open(f"{proc_root}/{pid}/task/{tid}/children") as f:
                out.extend(map(int, f.read().split()))
    except (OSError, ValueError):
        return None
    return out


def _process_table(proc_root: str) -> dict:
    """{ppid: [pid]} from every process on the host: thousands of reads."""
    children: dict = {}
    try:
        names = os.listdir(proc_root)
    except OSError:
        return children
    for n in names:
        if not n.isdigit():
            continue
        f = _stat_fields(int(n), proc_root)
        if not f:
            continue
        try:
            children.setdefault(int(f[1]), []).append(int(n))
        except (ValueError, IndexError):
            continue
    return children


def descendants(root_pid: int, proc_root: str = "/proc") -> List[int]:
    """root_pid and everything below it, oldest first.

    Every console read starts here, so walk only this pane's processes. A
    kernel without the children files falls back to scanning the whole host.
    """
    table = None if _children(root_pid, proc_root) is not None else _process_table(proc_root)
    out, todo = [], [root_pid]
    while todo:
        pid = todo.pop()
        out.append(pid)
        # A process (or one of its threads) can exit mid-walk: it has no
        # children left to report, and the rest of the tree still counts.
        todo.extend((_children(pid, proc_root) or ()) if table is None else table.get(pid, ()))

    def started(pid: int) -> int:
        f = _stat_fields(pid, proc_root)
        try:
            return int(f[19])
        except (TypeError, ValueError, IndexError):
            return 0
    return sorted(out, key=started)


def _is_claude_comm(comm: str) -> bool:
    return comm in _CLAUDE_COMM or bool(_VERSION_COMM.match(comm))


def _read_hook_record(path: str) -> Optional[dict]:
    try:
        with open(path) as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def claude_transcript(name: str, *, tmux: Callable[..., Optional[str]] = _tmux,
                      proc_root: str = "/proc", hook_dir: Optional[str] = None,
                      projects_dir: Optional[str] = None,
                      registry_dir: Optional[str] = None) -> Tuple[str, bool]:
    """(transcript path, is the turn still running) for a Claude session."""
    pane_id, pane_pid = pane_of(name, tmux)
    hook_dir = os.path.expanduser(
        hook_dir or os.environ.get("CTB_CLAUDE_HOOK_DIR") or HOOK_DIR_DEFAULT)
    projects_dir = os.path.expanduser(projects_dir or "~/.claude/projects")
    pane_key = re.sub(r"\W", "", pane_id)
    for pid in descendants(pane_pid, proc_root):
        if not _is_claude_comm(_comm(pid, proc_root)):
            continue
        rec = _read_hook_record(os.path.join(hook_dir, f"{pane_key}.{pid}.json"))
        if registry_dir:
            # Older tabs can predate hook installation. Claude's own registry
            # includes the pane *and* process start tick, so it also survives
            # PID reuse. Only the authenticated reader opts into this lookup.
            registration = _read_hook_record(os.path.join(registry_dir, f"{pid}.json"))
            fields = _stat_fields(pid, proc_root)
            target = name.removeprefix("=").removesuffix(":")
            if (registration and registration.get("pid") == pid and fields and len(fields) > 19
                    and str(registration.get("procStart")) == fields[19]
                    and re.fullmatch(re.escape(target) + r":@\d+\." + re.escape(pane_id),
                                     str(registration.get("tmux")))):
                sid = registration.get("sessionId")
                if rec and rec.get("session_id") and sid != rec["session_id"]:
                    raise AnswerError(409, "현재 Claude 대화의 ID를 확인하는 중입니다.")
                if not rec or not rec.get("session_id"):
                    active = registration.get("status") in ("busy", "running", "working", "waiting")
                    rec = {"session_id": sid, "event": "UserPromptSubmit" if active else ""}
        if rec is None:
            continue
        sid = rec.get("session_id")
        if not isinstance(sid, str) or not _SESSION_ID.match(sid):
            continue
        found = glob.glob(os.path.join(glob.escape(projects_dir), "*", sid + ".jsonl"))
        if not found:
            raise AnswerError(404, "이 세션의 대화 기록 파일을 찾지 못했습니다")
        if registry_dir and len(found) > 1:
            raise AnswerError(409, "여러 폴더에서 같은 대화 ID가 발견되어 기록을 확인할 수 없습니다.")
        return max(found, key=os.path.getmtime), rec.get("event") == "UserPromptSubmit"
    if registry_dir:
        raise AnswerError(404, "이 탭에서 실행 중인 Claude 대화 기록을 찾지 못했습니다.")
    raise AnswerError(404, "이 세션의 Claude 기록(훅)을 찾지 못했습니다 — 답변 위치를 알 수 없어 복사하지 않습니다")


def codex_rollouts(name: str, *, tmux: Callable[..., Optional[str]] = _tmux,
                   proc_root: str = "/proc") -> List[str]:
    """Every rollout the session's Codex process holds open, oldest-modified first.

    One process keeps several open -- its main thread and its sub-agents' --
    so the newest one is not always the conversation on screen.
    """
    return owned_codex_rollouts(name, tmux=tmux, proc_root=proc_root)[2]


def open_rollouts(pid: int, proc_root: str = "/proc") -> List[str]:
    """Only the rollout files held open by this process."""
    found = []
    fd_dir = f"{proc_root}/{pid}/fd"
    try:
        fds = os.listdir(fd_dir)
    except OSError:
        return found
    for fd in fds:
        try:
            target = os.readlink(f"{fd_dir}/{fd}")
        except OSError:
            continue
        if _ROLLOUT.search(target) and os.path.exists(target) and target not in found:
            found.append(target)
    return found


def owned_codex_rollouts(name: str, *, tmux: Callable[..., Optional[str]] = _tmux,
                         proc_root: str = "/proc") -> Tuple[str, int, List[str]]:
    """Return the pane and owning Codex PID alongside the open files."""
    pane_id, pane_pid = pane_of(name, tmux)
    for pid in descendants(pane_pid, proc_root):
        if _comm(pid, proc_root) != "codex":
            continue
        found = open_rollouts(pid, proc_root)
        if found:
            return pane_id, pid, sorted(found, key=os.path.getmtime)
    raise AnswerError(404, "이 세션의 Codex 기록 파일을 찾지 못했습니다")


def codex_rollout(name: str, *, tmux: Callable[..., Optional[str]] = _tmux,
                  proc_root: str = "/proc") -> str:
    return codex_rollouts(name, tmux=tmux, proc_root=proc_root)[-1]


def agent_of(name: str) -> Optional[str]:
    """'codex' / 'claude' by tmux name (same convention as the sessions list), else None."""
    if re.match(r"^codex(?:[_-]|$)", name):
        return "codex"
    if name.startswith("claude"):
        return "claude"
    return None


@dataclass
class Answer:
    agent: str
    markdown: str
    streaming: bool
    source: str


def get_answer(name: str, agent: str, **kw) -> Answer:
    if agent == "codex":
        path = codex_rollout(name, **{k: v for k, v in kw.items() if k in ("tmux", "proc_root")})
        md, streaming = codex_answer(tail_lines(path))
    else:
        path, streaming = claude_transcript(name, **kw)
        md = claude_answer(tail_lines(path))
    if not md:
        raise AnswerError(409, "복사할 답변이 아직 없습니다")
    return Answer(agent, md, streaming, os.path.basename(path))
