"""Guarded actions on one foreground Claude or Codex CLI in an exact tmux pane."""

from __future__ import annotations

import re
import secrets
import time
from dataclasses import dataclass

from . import answer_source, claude_menu, codex_state, session_input, turns
from .answer_source import AnswerError
from .state_detector import SessionState

WAIT = 1.8
_SGR = re.compile(r"\x1b\[([0-9;:]*)m")
# tmux capture-pane -e wraps clickable labels in OSC 8 hyperlinks. Only
# consume complete controls, never user text after a malformed link.
_HYPERLINK = re.compile(r"\x1b\]8;[^;\x00-\x1f\x7f]*;[^\x00-\x1f\x7f]*(?:\x1b\\|\x07)")
STALE = "세션이나 입력 화면이 바뀌었습니다. 현재 탭을 다시 확인하세요."


@dataclass(frozen=True)
class Target:
    name: str
    pane: str
    pid: int
    started: str

    @property
    def agent(self):
        return self.name.split("_", 1)[0]

    def snapshot(self):
        try:
            info = turns.snapshot(self.name)
        except AnswerError:
            # A newly opened CLI need not have a transcript yet.
            info = {}
        info["target"] = turns._hash(self.name, self.pane, self.pid, self.started, info.pop("thread", ""))
        return info

    def check(self):
        if locate(self.name) != self:
            raise AnswerError(409, STALE)
        return capture(self.pane)

    def wait(self, predicate):
        until = time.monotonic() + WAIT
        while True:
            raw = capture(self.pane)
            if predicate(plain(raw)):
                return True
            if time.monotonic() >= until:
                return False
            time.sleep(.06)

    def submit(self, text, *, allow_work=False, allow_collapsed=False):
        """Never press Enter unless our own text landed in the same composer."""
        if not empty(self.agent, self.check(), allow_work=allow_work):
            raise AnswerError(409, "작업 상태와 터미널 입력칸을 확인하세요. 입력 중인 내용은 그대로 두었습니다.")
        session_input._validate(text)
        paste(self.pane, text)

        def landed(screen):
            rows = _composer(self.agent, screen)
            if not rows:
                return False
            # The CLI may visually wrap a pasted answer.
            contents = "".join(rows)[1:]
            if allow_collapsed:
                marker = "".join(contents.split())
                if self.agent == "codex":
                    match = re.fullmatch(r"\[PastedContent(\d{1,7})chars\]", marker)
                    if match:
                        return int(match[1]) in (len(text), len(text.encode()))
                else:
                    match = re.fullmatch(r"\[Pastedtext#\d+\+(\d{1,7})lines?\]", marker)
                    if match:
                        return int(match[1]) in (text.count("\n"), len(text.splitlines()))
            return "".join(contents.split()) == "".join(text.split())

        if not self.wait(landed) or not landed(plain(self.check())):
            raise AnswerError(409, "입력 내용을 확인하지 못해 Enter를 누르지 않았습니다. 터미널을 확인하세요.")
        press(self.pane, "Enter")


def locate(name):
    if not re.fullmatch(r"(?:claude|codex)_[a-zA-Z0-9_.-]{1,100}", name):
        raise AnswerError(422, "프로젝트 세션을 선택하세요.")
    raw = answer_source._tmux("display-message", "-p", "-t", f"={name}:",
                              "#{session_name} #{pane_id} #{pane_pid} #{pane_in_mode} #{pane_dead} #{synchronize-panes}")
    parts = (raw or "").split()
    if not parts:
        raise AnswerError(404, "세션을 찾을 수 없습니다.")
    if (len(parts) != 6 or parts[0] != name or parts[3:] != ["0"]*3
            or not re.fullmatch(r"%\d+", parts[1]) or not parts[2].isdigit()):
        raise AnswerError(409, "세션이 종료됐거나 복사·동시 입력 모드입니다.")
    matches = session_input.is_codex_comm if name.startswith("codex_") else answer_source._is_claude_comm
    for pid in answer_source.descendants(int(parts[2])):
        if not matches(answer_source._comm(pid, "/proc")):
            continue
        fields = answer_source._stat_fields(pid, "/proc")
        # pgrp must own the foreground of the controlling terminal. Background
        # helpers, stopped CLIs and ordinary shells cannot accept these keys.
        if (fields and len(fields) > 19 and fields[0] not in ("T", "t", "Z")
                and fields[4] != "0" and fields[2] == fields[5]):
            return Target(name, parts[1], pid, fields[19])
    raise AnswerError(409, "터미널에서 해당 AI가 실행 중인지 확인하세요.")


def capture(pane):
    raw = answer_source._tmux("capture-pane", "-p", "-e", "-t", pane)
    if not raw:
        raise AnswerError(409, "터미널 화면을 확인할 수 없습니다.")
    return raw


def plain(raw):
    return _SGR.sub("", _HYPERLINK.sub("", raw))


def press(pane, key):
    session_input._tmux(["tmux", "send-keys", "-t", pane, key])


def move_cursor(pane, offset):
    """Move within the checked editor without inserting or deleting text."""
    direction = "Left" if offset < 0 else "Right"
    session_input._tmux(["tmux", "send-keys", "-t", pane, "-N", str(abs(offset)), direction])


def paste(pane, text):
    # Dedicated buffer per operation so unrelated prompts cannot be swapped.
    buf = "ctb-action-" + secrets.token_hex(8)
    session_input._tmux(["tmux", "load-buffer", "-b", buf, "-"], stdin_text=text)
    try:
        session_input._tmux(["tmux", "paste-buffer", "-b", buf, "-t", pane, "-p", "-d"])
    except Exception:
        answer_source._tmux("delete-buffer", "-b", buf)
        raise


def _composer(agent, screen):
    lines = screen.split("\n")
    if agent == "codex":
        start = codex_state.input_index(lines)
        if start is None or not codex_state._layout_is_live(lines, start):
            return []
        end = codex_state.box_end_index(lines, start)
    else:
        if claude_menu.active(screen):
            return []
        rules = [i for i, line in enumerate(lines) if line.startswith("─────")]
        if len(rules) < 2:
            return []
        start, end = rules[-2]+1, rules[-1]
        if start >= end or not lines[start].startswith("❯") or any(
                "Esc to cancel" in row for row in lines[end+1:]):
            return []
    return lines[start:end]


def _dim_only(raw):
    """SGR 2 is a suggested prompt, unless it is part of a colour value."""
    dim = False
    pos = 0
    for m in _SGR.finditer(raw):
        if not dim and raw[pos:m.start()].strip():
            return False
        codes = iter(m[1].split(";"))
        for code in codes:
            if code in ("38", "48", "58"):
                for _ in range(3 if next(codes, "") == "2" else 1):
                    next(codes, None)
            elif code in ("0", "22", ""):
                dim = False
            elif code == "2":
                dim = True
        pos = m.end()
    return dim or not raw[pos:].strip()


def empty(agent, raw, *, allow_work=False):
    screen = plain(raw)
    if agent == "codex":
        state = codex_state.detect_codex_state(screen)
        if state != SessionState.IDLE and not (allow_work and state == SessionState.WORKING):
            return False
    rows = _composer(agent, screen)
    if not rows or any(line.strip() for line in rows[1:]):
        return False
    glyph = rows[0][0]
    if re.match(r"^\s*\d+\.", rows[0][1:]):
        return False
    line = next(line for line in reversed(raw.split("\n")) if plain(line) == rows[0])
    return _dim_only(line.split(glyph, 1)[1])
