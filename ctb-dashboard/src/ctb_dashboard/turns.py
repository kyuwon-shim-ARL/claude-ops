"""Request history for one exact, live tmux pane.

Index human prompts, completed replies and the last public progress note.
Offsets stay private and stable as the transcript grows.
A cache hit still resolves the active pane
again, since a session name can survive a CLI restart or a thread switch.
"""

from __future__ import annotations

import hashlib
import json
import mmap
import os
import re
import threading
from collections import deque
from dataclasses import dataclass, field
from functools import lru_cache
from html import escape

import regex

from . import answer_source
from .answer_source import AnswerError
from .choice_queue import ChoiceQueue, display_request
from .codex_state import hook_state_path
from .usage import Meter

MAX_REQUESTS = 120
MAX_CHARS = 400_000
MAX_BYTES = 96 * 1024 * 1024
MAX_LINE = 2 * 1024 * 1024
_SYSTEM = (
    "<system-reminder", "<task-notification", "<teammate-message", "<user_instructions",
    "<environment_context", "<developer_instructions", "<permissions instructions",
    "<skills_instructions", "<turn_aborted", "<command-", "<local-command-",
    "<current_time_reminder", "# AGENTS.md instructions for ",
) + answer_source.SHELL_RECORDS


def _hash(*parts) -> str:
    data = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")
    return hashlib.sha256(data).hexdigest()[:24]


def _text(blocks, kind="text") -> str:
    if isinstance(blocks, str):
        return blocks.strip()
    if not isinstance(blocks, list):
        return ""
    return "\n".join(b["text"] for b in blocks if isinstance(b, dict)
                     and b.get("type") == kind and isinstance(b.get("text"), str)).strip()


def _claude_origin(record):
    origin = record.get("origin")
    return origin.get("kind") if isinstance(origin, dict) else origin


def render(text: str) -> str:
    if len(text) <= 60_000:
        try:
            return answer_source.render_html(text, result_links=True)
        except (RecursionError, ValueError, TypeError, IndexError):
            pass
    return "<pre>" + escape(text) + "</pre>"


def _plan(steps):
    if not isinstance(steps, list) or not steps or not all(
        isinstance(p, dict) and p.get("status") in ("pending", "in_progress", "completed")
        for p in steps
    ):
        return None
    return {"done": sum(p["status"] == "completed" for p in steps), "total": len(steps)}


def _preview(text, limit=360):
    text = " ".join(text.split()) if isinstance(text, str) else ""
    return text if len(text) <= limit else text[:limit-1] + "…"


@dataclass
class _Turn:
    id: str
    requests: list[dict] = field(default_factory=list)
    status: str = "pending"
    answer: str = ""
    finished: str = ""
    message_id: str = ""
    plan: dict | None = None
    progress: dict = field(default_factory=dict)
    usage: dict = field(default_factory=dict)
    decided: bool = False  # the user answered a question or approved a plan inside it

    @property
    def is_followup(self):
        return self.requests[0].get("kind") == "followup"

    def update_progress(self, text, at):
        if note := _preview(text):
            self.progress.update(text=note, time=at)

    def update_plan(self, steps):
        self.plan = _plan(steps)
        self.progress.pop("step", None)
        if self.plan:
            step = next((p for p in steps if p["status"] == "in_progress"), {})
            if title := _preview(step.get("step") or step.get("activeForm") or step.get("content"), 140):
                self.progress["step"] = title

    def summary(self, running, *, live=False):
        status = self.status if running or self.status != "pending" else "incomplete"
        # Preserve the original request order and version across upgrades.
        data = {"id": self.id, "requests": [display_request(r) for r in self.requests], "status": status,
                "finished": self.finished, "plan": self.plan if status == "pending" else None,
                "version": _hash(self.requests, self.answer, status)}
        # A new progress note must not invalidate the side chat, enter its
        # model context or become the text copied as a final answer.
        if live and status == "pending" and self.progress:
            data["progress"] = self.progress.copy()
        return data


class _Index:
    def __init__(self):
        self.lock = threading.Lock()
        self.identity = None

    def _reset(self, identity, size):
        self.identity = identity
        self.boundary = b""
        self.offset = max(0, size - MAX_BYTES)
        self.truncated = self.skip_line = self.offset > 0
        self.turns = deque()
        self.chars = self.count = self.followup_count = 0
        self.task = self.candidate = ""
        self.last_call = None
        self.commands = {}  # Claude Bash calls without a result: one may be asking
        self.asks = set()  # Claude's own questions and plan approvals, likewise
        self.phased = False
        self.meter = Meter()
        self.queue = ChoiceQueue()
        self.accounting = None
        self.followup = None

    @property
    def active(self):
        return self.turns[-1] if self.turns and self.turns[-1].status == "pending" else None

    def _trim(self):
        # Frequent background completions must not spend the human request
        # allowance. Both histories still share the same character budget.
        while (self.count > MAX_REQUESTS or self.followup_count > MAX_REQUESTS
               or (self.count + self.followup_count > 1 and self.chars > MAX_CHARS)):
            slot = 0
            if self.count > MAX_REQUESTS or self.followup_count > MAX_REQUESTS:
                followup = self.followup_count > MAX_REQUESTS
                slot = next(i for i, t in enumerate(self.turns) if t.is_followup == followup)
            oldest = self.turns[slot]
            request = oldest.requests.pop(0)
            self.chars -= len(request["text"])
            if request.get("kind") == "followup":
                self.followup_count -= 1
            else:
                self.count -= 1
            if not oldest.requests:
                self.chars -= len(oldest.answer)
                del self.turns[slot]
            self.truncated = True

    def _bounded(self, text):
        if len(text) > MAX_CHARS:
            self.truncated = True
            return text[:MAX_CHARS] + "\n…"
        return text

    def _prompt(self, text, at):
        if not isinstance(text, str) or not (text := text.strip()) or text.startswith(_SYSTEM):
            return
        if text.startswith("[Request interrupted"):
            self._finish("stopped")
            return
        text = self._bounded(text)
        uid = _hash(self.identity, self.offset, at, text)
        self.followup = None
        self.queue.prompt(text, not self.active)
        if not self.active:
            self.turns.append(_Turn(uid))
            self.accounting = self.turns[-1]
            self.phased = False
            self.meter.authoritative = False
        self.active.requests.append({"id": uid, "text": text, "time": at})
        self.active.progress.clear()
        self.active.plan = None
        self.candidate = ""
        self.chars += len(text)
        self.count += 1
        self._trim()

    def _finish(self, status="incomplete"):
        self.queue.finish(status == "stopped")
        self.commands.clear()
        self.asks.clear()
        self.followup = None
        if self.active:
            self.active.status = status
        self.candidate = ""
        self.phased = False

    def _reply(self, text, at, mid=""):
        if not self.turns or not isinstance(text, str) or not text.strip():
            return
        turn = self.turns[-1]
        if not self.active:
            if not mid or mid != turn.message_id or turn.status != "answered":
                return
            text = turn.answer + "\n\n" + text
        self.chars -= len(turn.answer)
        turn.answer = self._bounded(text.strip())
        turn.status, turn.finished, turn.message_id = "answered", at, mid
        self.chars += len(turn.answer)
        self.candidate = ""
        self.commands.clear()
        self._trim()

    def _claude_followup(self, at):
        # A background task can wake the main agent long after the human
        # request it belongs to. Don't guess which request or expose the
        # notification. Keep one dated slot for navigation, with no prompt
        # text for receipt matching, copies or the side conversation.
        if not self.active and self.followup is None:
            uid = _hash(self.identity, self.offset, at, "claude-followup")
            self.followup = _Turn(uid, requests=[{"id": uid, "time": at, "text": "", "kind": "followup"}])

    def _claude(self, row, at):
        if row.get("type") == "attachment":
            # Input delivered while Claude is busy can exist *only* here.
            # The same envelope also carries agent and task messages.
            item = row.get("attachment")
            if (isinstance(item, dict) and item.get("type") == "queued_command"
                    and item.get("commandMode") == "prompt" and not item.get("isMeta")
                    and item.get("humanTurn", True) is True
                    and _claude_origin(item) == "human"):
                self._prompt(item.get("prompt"), at)
            return
        msg = row.get("message")
        if not isinstance(msg, dict) or row.get("isCompactSummary") or msg.get("model") == "<synthetic>":
            return
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and (block.get("type") == "tool_result" or block.get("name") == "AskUserQuestion"):
                    self.queue.claude(block, at, self.offset)
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_result":
                    self.commands.pop(block.get("tool_use_id"), None)
                    if block.get("tool_use_id") in self.asks:
                        self.asks.discard(block["tool_use_id"])
                        if self.active:
                            self.active.decided = not block.get("is_error")
                elif block.get("type") == "tool_use" and block.get("name") in ("AskUserQuestion", "ExitPlanMode"):
                    self.asks.add(block.get("id"))
                elif block.get("type") == "tool_use" and block.get("name") == "Bash":
                    command = (block.get("input") or {}).get("command")
                    if isinstance(command, str) and len(command) <= 20_000:
                        self.commands[block.get("id")] = command
        if row.get("type") == "user":
            text = _text(content)
            if (row.get("turnOrigin") == "task_notification"
                    or _claude_origin(row) == "task-notification"
                    or text.startswith("<task-notification")):
                self._claude_followup(at)
            elif text.startswith("[Request interrupted"):
                self._finish("stopped")
            else:
                self._prompt(answer_source._claude_prompt_text(row), at)
        elif row.get("type") == "assistant" and not row.get("isApiErrorMessage"):
            last = self.turns[-1] if self.turns else None
            mid = msg.get("id")
            if last and last.status == "answered" and mid and mid != last.message_id:
                self._claude_followup(at)
            self.meter.claude(row, self.followup or last, at, self.offset)
            if msg.get("stop_reason") in ("end_turn", "stop_sequence"):
                text = _text(content)
                if self.followup and text == "No response requested.":
                    self.followup = None
                    return
                # Only a public final text creates an entry. Thinking, tool
                # calls and the notification itself never displace a result.
                if text and self.followup:
                    self.turns.append(self.followup)
                    self.followup_count += 1
                    self.followup = None
                self._reply(text, at, mid)
            elif self.active and isinstance(content, list):
                self.active.update_progress(_text(content), at)
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "TodoWrite":
                        self.active.update_plan((block.get("input") or {}).get("todos"))

    def _codex(self, row, at):
        p = row.get("payload")
        if not isinstance(p, dict):
            return
        kind = p.get("type")
        if row.get("type") == "response_item" and kind in ("function_call", "custom_tool_call"):
            # Two consecutive tool calls may display identical permission dialogs.
            self.last_call = (self.offset, p.get("call_id"))
        # Accounting can arrive immediately after the final response.
        latest = self.accounting
        if row.get("type") == "turn_context":
            self.meter.settings(p)
        elif row.get("type") == "token_usage_record":
            if not self.task or not p.get("turn_id") or p["turn_id"] == self.task:
                self.meter.codex(p, latest, at, record=True)
        if row.get("type") == "event_msg":
            task = p.get("turn_id")
            if kind == "task_started":
                if not task or task != self.task:
                    self._finish()
                    self.accounting = None
                self.task = task
            elif task and self.task and task != self.task:
                return
            elif kind == "thread_settings_applied":
                self.meter.settings(p.get("thread_settings") or {})
            elif kind == "token_count":
                self.meter.codex(p, latest, at)
            elif kind == "user_message":
                self._prompt(p.get("message"), at)
            elif kind == "item_completed":
                item = p.get("item")
                if isinstance(item, dict) and item.get("type") == "UserMessage":
                    self._prompt(_text(item.get("content")), at)
            elif kind == "turn_aborted":
                self._finish("stopped")
            elif kind == "task_complete":
                # Pre-phase Codex builds also emitted intermediate agent
                # messages. Wait for completion before accepting the last one.
                if not self.phased:
                    self._reply(p.get("last_agent_message") or self.candidate, at)
                self._finish()
        elif row.get("type") == "response_item" and kind == "message" and p.get("role") == "user":
            # Picker replies also arrive during a running turn, sometimes
            # with no user_message event. Don't add a second request.
            self.queue.acknowledge(_text(p.get("content"), "input_text"))
        elif row.get("type") == "response_item" and self.active:
            if kind == "message" and p.get("role") == "assistant":
                phase = p.get("phase")
                if phase:
                    self.phased = True
                if phase == "final_answer":
                    self._reply(_text(p.get("content"), "output_text"), at)
                elif phase == "commentary":
                    self.active.update_progress(_text(p.get("content"), "output_text"), at)
                elif not phase:
                    self.candidate = _text(p.get("content"), "output_text")[:MAX_CHARS]
            elif kind == "function_call" and p.get("name") in ("update_plan", "functions.update_plan"):
                self.active.update_plan(json.loads(p["arguments"]).get("plan"))
            elif kind in ("function_call", "function_call_output", "custom_tool_call", "custom_tool_call_output"):
                self.queue.codex(p, at, self.offset)

    def read(self, path, agent):
        with open(path, "rb") as src:
            stat = os.fstat(src.fileno())
            size = stat.st_size
            identity = (path, stat.st_dev, stat.st_ino)
            if (self.identity != identity or size < self.offset or size - self.offset > MAX_BYTES
                    or (size == self.offset and self.mtime != stat.st_mtime_ns)):
                self._reset(identity, size)
            elif size > self.offset and self.boundary:
                # A CLI may truncate and rewrite a longer transcript in place.
                # Verify the previous read boundary before treating it as append.
                src.seek(self.offset - len(self.boundary))
                if src.read(len(self.boundary)) != self.boundary:
                    self._reset(identity, size)
            self.mtime = stat.st_mtime_ns
            start = self.offset
            src.seek(self.offset)
            record = self._claude if agent == "claude" else self._codex
            while self.offset < size:
                line = src.readline(min(MAX_LINE, size - self.offset))
                if not line:
                    break
                if not line.endswith(b"\n"):
                    if len(line) < MAX_LINE:  # still being written
                        break
                    self.truncated = self.skip_line = True
                self.offset += len(line)
                if self.skip_line:
                    self.skip_line = not line.endswith(b"\n")
                    continue
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict) or row.get("isSidechain") or row.get("isMeta"):
                        continue
                    at = row.get("timestamp")
                    record(row, at if isinstance(at, str) else "")
                except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
                    continue  # malformed or unknown JSONL record
            if self.offset > start:
                sample = min(self.offset, 4096)
                src.seek(self.offset - sample)
                self.boundary = src.read(sample)


# One per open session: with fewer, switching round the board re-reads whole
# transcripts. MAX_CHARS bounds each one.
@lru_cache(maxsize=128)
def _index(path):
    return _Index()


def _primary(path):
    with open(path, "rb") as src:
        try:
            meta = json.loads(src.readline(MAX_LINE))
        except (ValueError, RecursionError):
            return None
    if not isinstance(meta, dict) or meta.get("type") != "session_meta":
        return None
    p = meta.get("payload")
    if isinstance(p, dict) and p.get("source") in ("cli", "vscode") and not p.get("parent_thread_id"):
        return p
    return None


def _source(name):
    if not re.fullmatch(r"(?:codex|claude)_[A-Za-z0-9_.-]{1,100}", name):
        raise AnswerError(422, "Claude 또는 Codex 프로젝트 세션을 선택하세요.")
    target = f"={name}:"
    if name.startswith("claude_"):
        home = os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
        return answer_source.claude_transcript(target, registry_dir=os.path.join(home, "sessions"),
                                               projects_dir=os.path.join(home, "projects"))
    pane, pid, paths = answer_source.owned_codex_rollouts(target)
    main = {path: meta for path in paths if (meta := _primary(path))}
    if len(main) > 1:
        record = answer_source._read_hook_record(hook_state_path(pane, pid)) or {}
        sid = record.get("session_id")
        if record.get("pid") == pid and isinstance(sid, str) and sid:
            main = {path: meta for path, meta in main.items() if (meta.get("id") or meta.get("session_id")) == sid}
    if len(main) != 1:
        raise AnswerError(409, "이 탭의 Codex 대화 기록을 하나로 확인할 수 없습니다.")
    return next(iter(main)), True


def _detail(index, i, running, name, claude_path):
    turn = index.turns[i]
    data = {**turn.summary(running), "answer": turn.answer, "question_session": _hash(name, index.identity)}
    # Keep the last public update on the opened request only.
    # It is neither a final answer nor live progress.
    if data["status"] in ("stopped", "incomplete") and turn.progress:
        data["last_progress"] = turn.progress.copy()
    following = index.turns[i+1].requests[0]["time"] if i+1 < len(index.turns) else None
    data["usage"] = index.meter.historical(turn, claude_path, following)
    return data


def _load(name, uid=None, *, snapshot_only=False, live=False, selection=None, source=False, latest=False):
    try:
        path, running = _source(name)
        index = _index(path)
        with index.lock:
            index.read(path, name.split("_", 1)[0])
            claude_path = path if name.startswith("claude_") else None
            if snapshot_only:
                info = index.meter.snapshot(claude_path)
                info["partial"] = index.truncated and bool(claude_path)
                info["thread"] = _hash(index.identity)
                if index.last_call:
                    info["_tool_version"] = _hash(index.last_call)
                info["choices"] = index.queue.delivered.copy()
                if index.commands:
                    info["_commands"] = list(index.commands.values())
                return info
            if selection is not None:
                # Resolve the pane once and read all selected pairs from the
                # same transcript snapshot. No HTML, file lookup or chat history.
                answers = {t.id: {"answer": t.answer if t.status == "answered" else "",
                                  "version": t.summary(running)["version"]}
                           for t in index.turns if t.id in selection}
                if len(answers) != len(selection):
                    raise AnswerError(409, "요청 목록이 변경되었습니다. 새로고침 후 다시 선택하세요.")
                return {"answers": answers}
            if uid is not None:
                for i, turn in enumerate(index.turns):
                    if turn.id == uid:
                        if source:
                            return {**turn.summary(running), "answer": turn.answer,
                                    "thread": _hash(index.identity), "truncated": index.truncated}
                        return _detail(index, i, running, name, claude_path)
                raise AnswerError(404, "이 요청은 현재 대화 기록에 없습니다. 요청 목록을 새로고침하세요.")
            listing = {"turns": [t.summary(running, live=live) for t in index.turns], "truncated": index.truncated}
            if live:
                # Stable across CLI restarts, distinct when a session name is
                # reused for another transcript. Do not expose the log path.
                listing["question_session"] = _hash(name, index.identity)
            if latest and index.turns:
                # The reader opens on the last answer. Same lock, so it always
                # belongs to the list beside it.
                answered = [i for i, t in enumerate(index.turns) if t.status == "answered"]
                listing["latest"] = _detail(index, (answered or [len(index.turns)-1])[-1],
                                            running, name, claude_path)
            return listing
    except OSError as exc:
        raise AnswerError(404, "세션 기록을 읽을 수 없습니다.") from exc


def _row(data, kind, end=None):
    """(start, row) of the last record of this kind. Quotes inside text are escaped,
    so only a record's own type can match. Conversations reach hundreds of MB."""
    end = len(data) if end is None else end
    while (at := data.rfind(b'"type":"' + kind + b'"', 0, end)) >= 0:
        start = data.rfind(b"\n", 0, at) + 1
        stop = data.find(b"\n", at)
        try:
            row = json.loads(data[start:stop]) if stop > 0 else {}
        except ValueError:
            row = {}
        if row.get("type") == kind.decode():
            return start, row
        end = at
    return -1, {}


def _codex_origin(path):
    with open(path, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as data:
        first = data.find(b"\n") + 1
        meta = json.loads(data[:first])["payload"]
        now = _row(data, b"turn_context")[1].get("payload") or {}
        # A compaction holds everything Codex still knows from before it.
        start = max(_row(data, b"compacted")[0], first)
        # A record still being written ends without a newline.
        record = data[:first] + data[start:data.rfind(b"\n") + 1]
    model = now.get("model") or ""
    return {"session": meta["id"], "cwd": now.get("cwd") or meta.get("cwd") or "",
            "model": model if re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,80}", model) else "",
            "file": os.path.basename(path), "record": record}


def origin(name, provider="claude"):
    """What a copy of this conversation needs: its id, folder and exact model."""
    if not name.startswith(provider + "_"):
        raise AnswerError(422, "대화 이어받기는 세션과 같은 AI로 물을 때만 사용할 수 있습니다.")
    path, _ = _source(name)
    if provider == "codex":
        try:
            found = _codex_origin(path)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise AnswerError(409, "이 세션의 대화 기록을 읽지 못했습니다. ‘대화 이어서’를 끄고 물어보세요.") from exc
        if not os.path.isdir(found["cwd"]):
            raise AnswerError(409, "이 세션의 작업 폴더를 찾지 못했습니다. ‘대화 이어서’를 끄고 물어보세요.")
        return found
    found = {"session": os.path.splitext(os.path.basename(path))[0], "cwd": "", "model": ""}
    with open(path, "rb") as fh:
        fh.seek(max(0, os.path.getsize(path) - 4 * 1024 * 1024))
        for line in reversed(fh.read().splitlines()):
            if found["cwd"] and found["model"]:
                break
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("isSidechain"):
                continue
            message = row.get("message") if isinstance(row.get("message"), dict) else {}
            model = message.get("model")
            if not found["model"] and isinstance(model, str) and re.fullmatch(r"claude-[a-z0-9.-]+(?:\[1m\])?", model):
                found["model"] = model
                used = message.get("usage") or {}
                size = sum(used.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                # The record drops this suffix. Without it a long conversation would not fit.
                if size > 180_000 and not model.endswith("]"):
                    found["model"] += "[1m]"
            if not found["cwd"] and isinstance(row.get("cwd"), str):
                found["cwd"] = row["cwd"]
    if not os.path.isdir(found["cwd"]):
        raise AnswerError(409, "이 세션의 작업 폴더를 찾지 못했습니다. ‘대화 이어서’를 끄고 물어보세요.")
    return found


def snapshot(name):
    return _load(name, snapshot_only=True)


def selected_answers(name, copy):
    ids = copy.split(",")
    limit = MAX_REQUESTS * (2 if name.startswith("claude_") else 1)
    if (len(ids) > limit or len(set(ids)) != len(ids)
            or not all(re.fullmatch("[a-f0-9]{24}", uid) for uid in ids)):
        raise AnswerError(422, "복사할 요청을 확인하세요.")
    return _load(name, selection=set(ids))


def listing(name, since="", *, annotate=None, live=False, latest=False):
    data = _load(name, live=live, latest=latest)
    # Outside the revision: usage can be filled in after the answer.
    extra = {"latest": _rendered(data.pop("latest"))} if "latest" in data else {}
    if annotate:
        annotate(data["turns"])
    revision = _hash(data)
    if since == revision:
        return {"unchanged": True, **extra}
    return {"revision": revision, **data, **extra}


def require_turn(name, uid):
    """Recheck the live transcript before reading a saved side conversation."""
    _load(name, uid)


def detail(name, uid):
    return _rendered(_load(name, uid))


def _rendered(turn):
    return {**turn, "html": render(turn["answer"]) if turn["answer"] else "",
            "context": _context(turn)}


def question_source(name, uid, version):
    turn = _load(name, uid, source=True)
    if turn["version"] != version:
        raise AnswerError(409, "요청이나 답변이 바뀌었습니다. 내용을 확인하고 다시 보내세요.")
    return {"request": "\n\n".join(r["text"] for r in turn["requests"]),
            "request_time": turn["requests"][0]["time"], "answer_time": turn["finished"],
            "answer": turn["answer"], "thread": turn["thread"], "truncated": turn["truncated"]}


def excerpt_ranges(text, limit):
    if len(text) <= limit:
        return [[0, len(text)]]
    left, right = limit // 2, len(text) - limit // 2
    if not text.isascii() or "\r" in text:
        for cluster in regex.finditer(r"\X", text):
            if cluster.start() < left < cluster.end():
                left = cluster.start()
            if cluster.end() >= right:
                if cluster.start() < right < cluster.end():
                    right = cluster.end()
                break
    return [[0, left], [right, len(text)]]


def join_ranges(text, ranges):
    return "\n[… 중간 생략 …]\n".join(text[a:b] for a, b in ranges)


def _context(turn):
    def clip(text, limit):
        return join_ranges(text, excerpt_ranges(text, limit))

    request = "\n\n".join(r["text"] for r in turn["requests"])
    answer = turn["answer"]
    return {"request": clip(request, 6000), "answer": clip(answer, 18000),
            "shortened": len(request) > 6000 or len(answer) > 18000}


def context(name, uid, version):
    turn = _load(name, uid)
    if turn["version"] != version:
        raise AnswerError(409, "요청이나 답변이 바뀌었습니다. 내용을 확인하고 다시 보내세요.")
    return _context(turn)
