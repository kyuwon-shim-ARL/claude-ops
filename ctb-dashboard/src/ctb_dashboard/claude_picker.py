"""One reading of Claude's live AskUserQuestion for the board, composer and answers."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .choice_queue import question


_RULE = re.compile(r"─{5,}")
_OPTION = re.compile(r"(❯\s*)?([1-9])\.\s+(?:\[([ ✔])\]\s+)?(.+)")
_CLIPPED = re.compile(r"(?:↑ \d+ more lines? · )?\+\d+ more options?|↑ \d+ more lines?")
_FOOTER = re.compile(
    r"(?:↑/↓ to navigate · )?(?:←/→ to switch · )?"
    r"(enter to select|enter to submit|enter to confirm|space to toggle)"
    r"(?: · ctrl\+g to edit in .+)? · esc to cancel", re.I)


def _same(lines, expected):
    """A physical line break can divide a word or replace a space."""
    rest = " ".join(expected.split())
    for line in lines:
        part = " ".join(line.split())
        if not rest.startswith(part):
            return False
        rest = rest[len(part):].lstrip()
    return not rest


@dataclass
class Frame:
    tabs: str
    body: list[str]
    action: str
    chat: int = 0
    clipped: bool = False

    @property
    def modern(self):
        return not self.chat

    @property
    def single(self):
        return self.tabs.startswith("Ask · ") if self.modern else re.findall("[☐☒]", self.tabs) == ["☐"]

    def matches_tabs(self, batch, marked):
        if not self.modern:
            return re.findall("[☐☒]", self.tabs) == ["☒" if i < marked else "☐" for i in range(len(batch))]
        headers = [q.get("header") for q in batch]
        if not all(headers):
            return False
        if len(headers) == 1:
            return self.tabs == "Ask · " + headers[0]
        names = [name + (" ✔" if i < marked else "") for i, name in enumerate(headers)]
        return self.tabs == "Ask " + " ".join(names) + " Submit"

    def notice(self, recorded):
        if self.clipped:
            return "Claude 질문이 일부만 보입니다. 터미널 크기를 늘린 뒤 새로고침하세요."
        if not self.action:
            return "Claude 질문의 선택 방법을 확인할 수 없습니다. 전체 보기에서 확인하세요."
        if "✔" in self.tabs or "☒" in self.tabs or "❯ 1. Submit answers" in self.body:
            return "Claude에서 답변을 선택 중입니다. 전체 보기에서 선택한 내용을 확인하세요."
        if not recorded:
            return "Claude 질문과 대화 기록을 연결하는 중입니다. 잠시 후 새로고침하거나 전체 보기에서 확인하세요."
        return "Claude 질문과 현재 선택 화면이 일치하지 않습니다. 전체 보기에서 입력 상태를 확인하세요."


def frame(screen: str | None) -> Frame | None:
    """Anchor to the final key hints. A previous question in history is inert."""
    if not screen or not screen.rstrip().endswith("cancel"):
        return None
    rows = [line.strip() for line in screen.splitlines()[-120:] if line.strip()]
    if len(rows) < 4:
        return None
    chat = 0
    if (rows[-1].startswith("Enter to select") and rows[-1].endswith("Esc to cancel")
            and (match := re.fullmatch(r"([1-9]\d?)\. Chat about this", rows[-2])) and _RULE.fullmatch(rows[-3])):
        action, chat = "enter to select", int(match[1])
        del rows[-3:]
    else:
        # In a narrow terminal even "esc to cancel" can span two rows.
        for size in range(1, 4):
            if footer := _FOOTER.fullmatch(" ".join(rows[-size:])):
                action = footer[1].lower()
                del rows[-size:]
                break
        else:
            # A new shortcut layout is still worth surfacing. Never derive
            # keystrokes from an unknown footer or from the transcript alone.
            if not (rows[-1].lower().endswith("esc to cancel")
                    and any(line.endswith(". Type something else") for line in rows[-4:-1])):
                return None
            action = ""
            rows.pop()
    hint = rows.pop() if not chat and _CLIPPED.fullmatch(rows[-1]) else ""
    if hint == "↑ 1 more line" and rows and rows[0].startswith("Ask "):
        # Only the horizontal rule scrolled off. Still check every row.
        head = 0
    elif hint:
        if (any(row.startswith("❯ ") for row in rows)
                and any(row.startswith(("Ask ", "│ ")) or row.endswith("Type something else") for row in rows)):
            return Frame("", [], action, clipped=True)
        return None
    else:
        head = next((i+1 for i in reversed(range(len(rows))) if _RULE.fullmatch(rows[i])), len(rows))
    if head + 1 >= len(rows):
        return None
    tabs = rows[head]
    body = rows[head+1:]
    if chat:
        if not tabs.startswith(("☐ ", "☒ ", "←")) or not re.search("[☐☒]", tabs):
            return None
    elif tabs.startswith("Ask ") and not tabs.startswith("Ask · "):
        # A narrow pane can wrap the tabs, including Submit, onto separate lines.
        while not tabs.endswith(" Submit") and body and len(tabs) < 600:
            tabs += " " + body.pop(0)
        if not tabs.endswith(" Submit"):
            return None
    elif not tabs.startswith("Ask · "):
        return None
    return Frame(" ".join(tabs.split()), body, action, chat)


@dataclass
class Picker:
    frame: Frame
    title: list[str]
    options: list[list[str]]
    checked: list[int]
    multi: bool
    cursor: int | str
    other: list[str]
    other_checked: bool

    @property
    def number(self):
        return len(self.options) + 1

    @property
    def placeholder(self):
        return "Type something else" if self.frame.modern else "Type something" if self.multi else "Type something."

    def matches(self, batch, idx=0, checked=(), *, editing=None, cursor=None):
        q = batch[idx]
        if (self.multi != q["multi"] or self.checked != list(checked)
                or self.other_checked != bool(self.multi and editing)
                or len(self.options) != len(q["options"]) or not _same(self.title, q["title"])):
            return False
        marked = bool(checked or self.multi and editing)
        if not self.frame.matches_tabs(batch, idx + int(marked)):
            return False
        if cursor is not None and self.cursor != cursor:
            return False
        if editing is None and (self.cursor == self.number or isinstance(self.cursor, str)):
            return False
        if not _same(self.other, editing or self.placeholder):
            return False
        for i, (lines, label) in enumerate(zip(self.options, q["options"])):
            if not self.frame.modern:
                if " ".join(lines[0].split()) != label:
                    return False
                continue
            # Wrapped labels and their descriptions share the same indent.
            desc = q["descriptions"][i] if q.get("descriptions") else ""
            if _same(lines, label) or (desc and _same(lines, label + " " + desc)):
                continue
            # Claude 2.1.354 draws a literal newline inside a description
            # as U+FFFD. Only allow that rendering at recorded line breaks.
            if "\n" not in desc or not _same(lines, label + " " + desc.replace("\n", "\ufffd")):
                return False
        return True

    def standalone(self):
        """Only an untouched single-choice screen can stand in for a missing log."""
        if self.multi or not self.frame.single or self.cursor == self.number or self.other != [self.placeholder]:
            return None
        labels = [row[0] for row in self.options]
        descriptions = [" ".join(row[1:]) for row in self.options]
        q = question(self.frame.tabs, "\n".join(self.title), labels, "", descriptions=descriptions)
        if q and self.frame.modern:
            q["header"] = self.frame.tabs.removeprefix("Ask · ")
        return q


def parse(screen: str | None) -> Picker | None:
    view = frame(screen)
    if not view or not view.action or view.clipped:
        return None
    title, options, marks, cursors = [], [], [], []
    body = view.body
    button = re.fullmatch(r"(❯\s*)?(Submit|Next)", body[-1]) if body else None
    if button:
        body.pop()
        if button[1]:
            cursors.append(button[2])
    for line in body:
        if match := _OPTION.fullmatch(line):
            if int(match[2]) != len(options) + 1:
                return None
            options.append([match[4]])
            marks.append(match[3])
            if match[1]:
                cursors.append(int(match[2]))
        elif line.startswith("❯"):
            return None
        elif options:
            options[-1].append(line)
        else:
            title.append(line)
    if not title or len(cursors) != 1 or len(options) < 3 or (view.chat and view.chat != len(options)+1):
        return None
    multi = marks[-1] is not None
    if any((mark is not None) != multi for mark in marks) or (button and not multi):
        return None
    cursor = cursors[0]
    if view.modern:
        if multi and (not button or button[2] != ("Submit" if view.single else "Next")):
            return None
        if cursor == len(options) or isinstance(cursor, str):
            action = "enter to confirm" if multi else "enter to submit"
        else:
            action = "space to toggle" if multi else "enter to select"
        if view.action != action:
            return None
    if all(line.startswith("│ ") for line in title):
        title = [line[2:] for line in title]
    other = options.pop()
    checked = [i for i, mark in enumerate(marks[:-1]) if mark == "✔"]
    return Picker(view, title, options, checked, multi, cursor, other, marks[-1] == "✔")


def free_text_row(screen: str | None) -> tuple[int, bool] | None:
    picker = parse(screen)
    if not picker or picker.multi:
        return None
    focused = picker.cursor == picker.number
    if focused or picker.other == [picker.placeholder]:
        return picker.number, focused
    return None


def field_contains(screen, row, text):
    picker = parse(screen)
    return bool(picker and not picker.multi and picker.cursor == picker.number == row
                and _same(picker.other, text))


def review(screen, batch, picks, custom, *, modern):
    """Only a focused submit button and every answer in order authorize Enter."""
    rows = []
    for q, indices in zip(batch, picks):
        parts = [q["options"][k] for k in indices]
        if q["id"] in custom:
            parts.append(custom[q["id"]])
        name = q["header"] + ":" if modern else "● " + q["title"] + " →"
        rows.append(name + " " + ", ".join(parts))
    if modern:
        view = frame(screen)
        return bool(view and view.modern and view.action == "enter to select"
                    and view.matches_tabs(batch, len(batch))
                    and view.body[-2:] == ["❯ 1. Submit answers", "2. Cancel"]
                    and _same(view.body[:-2], " ".join(rows)))
    tail = screen.rsplit("Review your answers", 1)
    if len(tail) != 2:
        return False
    expected = " ".join(rows + ["Ready to submit your answers?", "❯ 1. Submit answers", "2. Cancel"])
    text = " ".join(tail[1].split())
    expected = " ".join(expected.split())
    return text in (expected, expected + " Enter to confirm · Esc to cancel")
