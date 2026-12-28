"""Unanswered, acknowledged tool questions from a single transcript."""

from __future__ import annotations

import hashlib
import json
import re

_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})[^`\n]*\n(.*?)^ {0,3}\1[ \t]*$\n{0,2}", re.M | re.S)


def _clean(value, limit=600):
    if not isinstance(value, str) or len(value) > limit or _BAD.search(value):
        return ""
    return " ".join(value.split())


def _lines(text):
    """Keep indentation and blank lines in a validated display string."""
    return text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")


def _title_parts(text):
    """Recognize only paired fences. The panel and native picker share this interpretation."""
    start = 0
    for block in _FENCE.finditer(text):
        code = block[2].removesuffix("\n")
        if not code.strip():
            continue
        if before := text[start:block.start()].rstrip("\n"):
            yield {"text": before}
        yield {"text": code, "code": True}
        start = block.end()
    if start < len(text):
        yield {"text": text[start:]}


def question(key, title, opts, at, *, multi=False, descriptions=None):
    original = title
    title = _clean(original, 1500)
    if not title or not isinstance(opts, list) or len(opts) > 12:
        return None
    labels = [_clean(o) for o in opts]
    if not all(labels) or len(set(labels)) != len(labels):
        return None
    uid = hashlib.sha256(json.dumps([key, title, labels, multi]).encode()).hexdigest()[:24]
    data = dict(id=uid, title=title, options=labels, time=at, multi=multi)
    # Keep the ID and the one-line reply format stable across the upgrade.
    if original != title:
        data["title_parts"] = list(_title_parts(_lines(original)))
    if opts != labels:
        data["display_options"] = [_lines(o) for o in opts]
    if descriptions:
        data["descriptions"] = [_lines(d) if _clean(d, 1000) else "" for d in descriptions]
    return data


def _decode(s):
    if isinstance(s, str) and len(s) <= 65536:
        try:
            s = json.loads(s)
        except (ValueError, RecursionError):
            return {}
    return s if isinstance(s, dict) else {}


def reply(q, index=None, *, text=""):
    return f'「{q["title"]}」에 대한 답변은 “{text or q["options"][index]}”입니다.'


_REPLY = re.compile(r"「(.+?)」에 대한 답변은 “(.+)”입니다\.")
_NATIVE = re.compile(r"<send_user_message_question_reply>\s*(\[.*\])\s*</send_user_message_question_reply>", re.S)


def _clipped_title(title):
    # Codex echoes at most 512 UTF-8 bytes, stopping before a split character.
    # Each CR/LF becomes one space, including both bytes of a CRLF pair.
    raw = title.replace("\r", " ").replace("\n", " ").encode("utf-8")
    return raw[:512].decode("utf-8", errors="ignore") if len(raw) > 512 else None


def display_request(request):
    """Keep each original user event in the list, showing only its human content."""
    if not request["text"].startswith("<send_user_message_question_reply>"):
        return request
    envelope = _NATIVE.fullmatch(request["text"])
    try:
        items = json.loads(envelope[1]) if envelope else []
    except (ValueError, RecursionError):
        items = []
    lines = [reply({"title": item["question"]}, text=item["answer"]) for item in items
             if isinstance(item, dict) and isinstance(item.get("question"), str)
             and isinstance(item.get("answer"), str) and item["answer"]]
    return dict(request, text="\n".join(lines) or "질문에 답변했습니다.")


class ChoiceQueue:
    def __init__(self):
        self.offers = {}
        self.delivered = []
        self.native = {}
        self.claude_id = ""

    def finish(self, stopped=False):
        self.offers.clear()
        if stopped or self.claude_id:
            self.delivered.clear()
            self.native.clear()
            self.claude_id = ""

    def acknowledge(self, text):
        """Read the native Codex picker envelope or the dashboard's exact reply.

        A response_item can be the only record of the submission. A repeated
        title, quoted payload or stale call index cannot retire a new question.
        """
        if not isinstance(text, str):
            return False
        text = text.strip()
        envelope = _NATIVE.fullmatch(text)
        answered = set()
        if envelope:
            try:
                for entry in json.loads(envelope[1]):
                    if not isinstance(entry, dict) or not isinstance(entry.get("answer"), str):
                        continue
                    key = entry.get("questionItemId")
                    if isinstance(key, str):
                        key = json.loads(key)
                    if (not isinstance(key, list) or len(key) != 3 or key[0] != "request_user_input_async"
                            or not isinstance(key[1], str) or type(key[2]) is not int):
                        continue
                    title = entry.get("question")
                    if not isinstance(title, str):
                        continue
                    for q in self.delivered:
                        ref = self.native.get(q["id"])
                        if not ref or ref[:2] != (key[1], key[2]):
                            continue
                        echoed = title.replace("\r", " ").replace("\n", " ")
                        if echoed == ref[2] or _clean(title, 1500) == q["title"]:
                            answered.add(q["id"])
            except (ValueError, TypeError, RecursionError):
                return True
        elif text.startswith("「") and text.endswith("”입니다."):
            for line in text.splitlines():
                match = _REPLY.fullmatch(line)
                if not match:
                    return False
                answered.update(q["id"] for q in self.delivered if q["title"] == match[1])
        else:
            return False
        self.delivered = [q for q in self.delivered if q["id"] not in answered]
        return True

    def prompt(self, text, new_topic):
        if not self.delivered:
            return
        if self.acknowledge(text):
            return
        answered = {q["id"] for q in self.delivered if text in q["options"]}
        if len(answered) != 1:
            answered.clear()
        if not answered and new_topic:
            self.delivered.clear()
        else:
            self.delivered = [q for q in self.delivered if q["id"] not in answered]

    def codex(self, call, at, key):
        call_id = call.get("call_id")
        if not isinstance(call_id, str) or not 0 < len(call_id) <= 256:
            return
        if call.get("type") in ("function_call_output", "custom_tool_call_output"):
            offered = self.offers.pop(call_id, [])
            if offered and _decode(call.get("output")).get("accepted") is True:
                for index, q, clipped in offered:
                    self.delivered = [item for item in self.delivered if item["title"] != q["title"]]
                    self.delivered.append(q)
                    self.native[q["id"]] = (call_id, index, clipped)
                self.delivered = self.delivered[-12:]
                self.native = {q["id"]: self.native[q["id"]] for q in self.delivered}
            return
        self.offers.pop(call_id, None)
        if call.get("name") not in ("request_user_input_async", "functions.request_user_input_async"):
            return
        items = _decode(call.get("arguments", call.get("input"))).get("questions")
        if call.get("status") == "failed" or not isinstance(items, list):
            return
        if len(self.offers) >= 12:
            self.offers.pop(next(iter(self.offers)))
        self.offers[call_id] = [
            (i, q, _clipped_title(item["title"])) for i, item in enumerate(items[:12])
            if isinstance(item, dict)
            and (q := question([key, call_id, i], item.get("title"), item.get("options", []), at))
        ]

    def claude(self, block, at, key):
        if block.get("type") == "tool_result" and self.claude_id == block.get("tool_use_id"):
            self.finish()
        if block.get("type") != "tool_use" or block.get("name") != "AskUserQuestion":
            return
        self.finish()
        call_id = block.get("id")
        items = _decode(block.get("input")).get("questions")
        if not isinstance(call_id, str) or not call_id or not isinstance(items, list) or not 1 <= len(items) <= 4:
            return
        batch = []
        for i, item in enumerate(items):
            opts = item.get("options") if isinstance(item, dict) else None
            if not isinstance(opts, list) or not 2 <= len(opts) <= 8 or not all(isinstance(o, dict) for o in opts):
                return
            q = question([key, call_id, i], item.get("question"), [o.get("label") for o in opts], at,
                         multi=item.get("multiSelect") is True, descriptions=[o.get("description") for o in opts])
            if not q:
                return
            # The current CLI identifies tabs and review rows by header alone.
            if header := _clean(item.get("header")):
                q["header"] = header
            batch.append(q)
        self.delivered, self.claude_id = batch, call_id
