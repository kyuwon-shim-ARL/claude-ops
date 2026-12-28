"""Submit through Codex's queued-question UI without consuming unrelated items."""

from __future__ import annotations

import re

from . import cli_controls as cli, codex_state
from .answer_source import AnswerError
from .state_detector import SessionState

# Observed in the native Codex 0.177 question editor.
_PASTE_LIMIT = 1000
_VISIBLE_LINES = 8

# Codex 0.178 draws inline Markdown in question titles and option labels.
# Protect code, escaped punctuation and complete link targets from emphasis.
_LITERAL = re.compile(
    r"\\(?P<escaped>[\\`*_~])"
    r"|(?<!`)(?P<ticks>`+)(?!`)(?P<code>.+?)(?<!`)(?P=ticks)(?!`)"
    r"|(?<!!)\[(?P<label>[^\[\]\n]+)\]\((?P<url>[^()\s]+)\)",
    re.S,
)
_STYLES = (
    re.compile(r"(?<!\*)(\*{1,3})(?!\s)([^*]+?)(?<!\s)\1(?!\*)"),
    re.compile(r"(?<!\w)(_{1,3})(?!\s)([^_]+?)(?<!\s)\1(?!\w)"),
    re.compile(r"(?<!~)(~{1,2})(?!\s)([^~]+?)(?<!\s)\1(?!~)"),
)


def _inline(text):
    literals = []

    def protect(m):
        literals.append(m["escaped"] or m["code"] or f'{m["label"]} ({m["url"]})')
        return "\0"  # choice_queue.question rejects NUL in both titles and options

    text = _LITERAL.sub(protect, text)
    for style in _STYLES:
        text = style.sub(r"\2", text)
    saved = iter(literals)
    return re.sub("\0", lambda _: next(saved), text)


def _presentations(q):
    """Only transform the recorded prompt. The live pane and typed answer are literal."""
    yield q["title"], q["options"]
    parts = q.get("title_parts") or [{"text": q["title"]}]
    if any(p.get("code") for p in parts):
        yield "".join(p["text"] for p in parts), q["options"]
    title = "".join(p["text"] if p.get("code") else _inline(p["text"]) for p in parts)
    yield title, [_inline(option) for option in q["options"]]


def present(screen):
    lines = screen.splitlines()
    return bool(codex_state.queued_questions(lines) or codex_state.answering_questions(lines))


def _cursor(screen, batch, index, text=""):
    """Match the whole question and every option, including the untouched Other field."""
    lines = screen.splitlines()
    if codex_state.answering_questions(lines) != (index+1, len(batch)):
        return None
    # A line can wrap inside a Korean word or at a space. Match the full
    # sequence of glyphs below the live queue header, never the scrollback.
    rows = [line.strip() for line in lines if line.strip()]
    start = next((i for i in range(len(rows)-1, -1, -1)
                  if codex_state._QUEUED_HEADER_RE.fullmatch(rows[i])), None)
    if start is None:
        return None
    body = rows[start+1:codex_state.answer_footer_start(rows)]
    if body and body[0] == f"{index+1} of {len(batch)}":
        body.pop(0)
    q = batch[index]
    options = q["options"]
    cursor = 0
    if options:
        marks = [m for row in body if (m := re.match(r"^›\s*(\d{1,2})\.\s+", row))]
        if len(marks) != 1:
            return None
        cursor = int(marks[0][1])-1
        if not 0 <= cursor <= len(options):
            return None
    rendered = "".join("".join(body).split())

    def matches(value):
        for title, labels in _presentations(q):
            suffix = value or "Type your answer"
            if labels:
                suffix = "".join(("› " if cursor == i else "") + f"{i+1}. " + label
                                 for i, label in enumerate([*labels, value or "Other"]))
            if rendered == "".join((title + suffix).split()):
                return True
        return False

    if not matches(text):
        # For a single bracketed paste over 1,000 characters Codex shows a
        # count in place of the text. Only our previously empty field, after
        # that paste, is allowed to match its exact character count.
        if len(text) <= _PASTE_LIMIT or not matches(f"[Pasted Content {len(text)} chars]"):
            return None
    return cursor


def _verify_text(pane, batch, index, text, require):
    """Codex 0.177 scrolls an answer after eight wrapped lines. Read it in
    overlapping windows, still matching the original prompt on every move.
    Never accept a suffix alone, retry a paste, or submit across a gap.
    """
    choice = len(batch[index]["options"])
    expected = "".join(text.split())

    def visible(screen):
        if _cursor(screen, batch, index, text) == choice:
            return expected
        if len(text) > _PASTE_LIMIT:
            return ""
        rows = [s.strip() for s in screen.splitlines() if s.strip()]
        rows = rows[:codex_state.answer_footer_start(rows)][-_VISIBLE_LINES:]
        # Blank lines still occupy rows. Only accept a suffix that matches
        # the full title and every option when put back into the editor.
        for i, row in enumerate(rows):
            if choice:
                mark = re.match(rf"^›\s*{choice+1}\.\s+", row)
                if not mark:
                    continue
                row = row[mark.end():]
            part = "".join((row + "".join(rows[i+1:])).split())
            if part and _cursor(screen, batch, index, part) == choice:
                return part
        return ""

    screen = require(lambda s: bool(part := visible(s)) and expected.endswith(part))
    tail = visible(screen)
    if tail == expected:
        return
    # Home/End stop at explicit line breaks. For multiline answers, move
    # through the entire paste, including its line breaks.
    multiline = "\n" in text
    if multiline:
        cli.move_cursor(pane.pane, -len(text))
    else:
        cli.press(pane.pane, "Home")
    screen = require(lambda s: bool(part := visible(s)) and part != tail and expected.startswith(part))
    head = visible(screen)
    covered = len(head)
    moved = 0
    positions = [i+1 for i, c in enumerate(text) if not c.isspace()]
    while covered + len(tail) < len(expected):
        # Move half a window beyond the verified prefix. Whitespace still
        # takes cursor movements even though tmux wrap padding is ignored.
        target = min(len(expected), covered + max(1, min(len(head), len(tail)) // 2))
        step = positions[target-1] - moved
        if step <= 0:
            raise AnswerError(409, cli.STALE)
        cli.move_cursor(pane.pane, step)
        moved += step

        def progress(s):
            part = visible(s)
            if not part or part == head:
                return 0
            start = expected.find(part, max(0, covered - len(part) + 1))
            return start + len(part) if 0 <= start < covered else 0

        screen = require(progress)
        covered = progress(screen)
        head = visible(screen)
    if multiline:
        cli.move_cursor(pane.pane, len(text) - moved)
    else:
        cli.press(pane.pane, "End")
    require(lambda s: visible(s) == tail)


def answer(pane, target, batch, wanted, custom, state):
    """Never type a synthetic prompt while the native queue is live.

    A prompt can dismiss the entire queue. Enter on one verified item instead
    results in a reply with that question's original call id and index.
    """
    def require(test):
        if not pane.wait(test) or not test(screen := cli.plain(pane.check())):
            raise AnswerError(409, "Codex 질문과 선택 상태를 확인하지 못해 멈췄습니다. 전체 보기에서 남은 질문을 확인하세요.")
        return screen

    def snapshot():
        info = pane.snapshot()
        if info["target"] != target:
            raise AnswerError(409, cli.STALE)
        return [q["id"] for q in info.get("choices", [])]

    def position(screen):
        return codex_state.answering_questions(screen.splitlines())

    raw = pane.check()
    screen = cli.plain(raw)
    opened = position(screen)
    if not opened:
        if (state not in (SessionState.IDLE, SessionState.WORKING)
                or codex_state.queued_questions(screen.splitlines()) != len(batch)
                or not cli.empty("codex", raw, allow_work=True)):
            raise AnswerError(409, "Codex 입력창과 남은 질문 수를 확인하세요.")
        cli.press(pane.pane, "S-Left")
        require(lambda s: position(s) == (1, len(batch)))
    elif opened[1] != len(batch) or state not in (SessionState.WAITING_INPUT, SessionState.WORKING):
        raise AnswerError(409, cli.STALE)

    pending = list(batch)
    for q in batch:
        uid = q["id"]
        if uid not in wanted:
            continue
        index = pending.index(q)
        current = position(cli.plain(pane.check()))
        if not current or current[1] != len(pending):
            raise AnswerError(409, cli.STALE)
        pos = current[0]-1
        while pos != index:
            require(lambda s: _cursor(s, pending, pos) is not None)
            cli.press(pane.pane, "S-Left" if pos < index else "S-Right")
            pos += 1 if pos < index else -1
        require(lambda s: _cursor(s, pending, index) is not None)
        cursor = _cursor(cli.plain(pane.check()), pending, index)
        if cursor is None:
            raise AnswerError(409, cli.STALE)
        text = custom.get(uid, "")
        choice = len(q["options"]) if text else wanted[uid][0]
        # Number keys submit immediately in Codex. Move and verify instead.
        while cursor != choice:
            cli.press(pane.pane, "Down" if cursor < choice else "Up")
            cursor += 1 if cursor < choice else -1
            require(lambda s: _cursor(s, pending, index) == cursor)
        if text:
            cli.paste(pane.pane, text)
        if snapshot() != [item["id"] for item in pending]:
            raise AnswerError(409, cli.STALE)
        if text:
            _verify_text(pane, pending, index, text, require)
            # The next queued question can look identical to the one just
            # inspected. Check the call IDs again after waiting or scrolling.
            if snapshot() != [item["id"] for item in pending]:
                raise AnswerError(409, cli.STALE)
        else:
            require(lambda s: _cursor(s, pending, index) == choice)
        cli.press(pane.pane, "Enter")
        pending.pop(index)
        if not pane.wait(lambda s: (position(s) or (0, 0))[1] == len(pending) and uid not in snapshot()):
            return False

    # Leave an already-open picker open. If the sidebar opened it, restore
    # the main composer without skipping or answering any other question.
    if not opened and pending:
        current = position(cli.plain(pane.check()))
        if not current or current[1] != len(pending):
            return False
        for pos in range(current[0]-1, -1, -1):
            require(lambda s: _cursor(s, pending, pos) is not None)
            cli.press(pane.pane, "S-Right")
        return pane.wait(lambda s: codex_state.queued_questions(s.splitlines()) == len(pending))
    return True
