"""User-selected answers. Re-read the original labels and the live chooser before sending."""

from __future__ import annotations

import re
import time
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import cli_controls as cli, codex_picker, codex_state
from .answer_source import AnswerError
from .choice_queue import question, reply
from .state_detector import SessionState

_recent: dict[tuple[str, str], float] = {}


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-f0-9]{24}$")
    options: list[Annotated[int, Field(strict=True, ge=0, le=11)]] = Field(default_factory=list, max_length=12)
    text: str = Field(default="", max_length=3000)

    @field_validator("text")
    @classmethod
    def clean_text(cls, value):
        if not value.strip() or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", value):
            raise ValueError("직접 입력할 답변을 확인하세요.")
        return value.strip().replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")


class Answers(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str = Field(pattern=r"^[a-f0-9]{24}$")
    answers: list[Selection] = Field(min_length=1, max_length=12)


_RULE = re.compile(r"─{5,}")
_OPTION = re.compile(r"^(❯\s*)?([1-9])\.\s+(?:\[([ ✔])\]\s+)?(.+)$")


def _picker(screen, *, editing=None, cursor=None):
    """Only accept a filled-in Other field while verifying our own edits."""
    rows = [r.strip() for r in screen.splitlines() if r.strip()][-100:]
    if (len(rows) < 9 or not rows[-1].startswith("Enter to select") or "Esc to cancel" not in rows[-1]
            or not _RULE.fullmatch(rows[-3])):
        return None
    top = next((i for i in range(len(rows)-4, -1, -1) if _RULE.fullmatch(rows[i])), None)
    if top is None:
        return None
    tabs = rows[top+1]
    if not tabs.startswith(("☐ ", "☒ ", "←")) or not re.search("[☐☒]", tabs):
        return None
    numbered = []
    title = []
    for pos, line in enumerate(rows[top+2:-3], top+2):
        m = _OPTION.fullmatch(line)
        if m:
            if int(m[2]) != len(numbered)+1:
                return None
            numbered.append(m)
            last_option = pos
        elif not numbered:
            title.append(line)
    if len(numbered) < 3 or rows[-2] != f"{len(numbered)+1}. Chat about this":
        return None
    free = numbered.pop()
    multi = free[3] is not None
    tail = rows[last_option+1:-3]
    if multi and tail and re.fullmatch(r"(?:❯\s*)?(?:Submit|Next)", tail[-1]):
        tail.pop()
    if cursor is not None:
        focused = [re.sub(r"^❯\s*", "", line).split(". ", 1)[0]
                   for line in rows[top+2:-3] if line.startswith("❯")]
        if focused != [str(cursor)]:
            return None
    if editing is None and free[1]:
        return None
    if (free[3] == "✔") != bool(multi and editing):
        return None
    if editing:
        if "".join((free[4] + "".join(tail)).split()) != "".join(editing.split()):
            return None
    elif tail or free[4] != ("Type something" if multi else "Type something."):
        return None
    if any((option[3] is not None) != multi for option in numbered):
        return None
    checked = [i for i, option in enumerate(numbered) if option[3] == "✔"]
    # Some Claude versions draw a gutter on each line of the question.
    # Strip it only inside the validated title block, never from options.
    if title and all(line.startswith("│ ") for line in title):
        title = [line[2:] for line in title]
    parsed = question(tabs, "\n".join(title), [opt[4] for opt in numbered], "", multi=multi)
    if not parsed:
        return None
    return parsed, checked, re.findall("[☐☒]", tabs)


def _matches(screen, batch, idx=0, checked=(), *, editing=None, cursor=None):
    state = _picker(screen, editing=editing, cursor=cursor)
    if not state:
        return False
    q, selected, tabs = state
    expected = batch[idx]
    marked = checked or (expected["multi"] and editing)
    expected_tabs = ["☒" if i < idx or i == idx and marked else "☐" for i in range(len(batch))]
    return (selected == list(checked) and tabs == expected_tabs
            and all(q[k] == expected[k] for k in ("title", "options", "multi")))


def visible(provider, data, screen):
    if provider == "codex":
        return data
    if data:
        return data if _matches(screen, data) else []
    # Older Claude installations may not expose a transcript. A single,
    # fully visible question can still be bound to the exact live screen.
    parsed = _picker(screen)
    if not parsed or parsed[1] or parsed[2] != ["☐"] or parsed[0]["multi"]:
        return []
    return [parsed[0]]


def _review(screen, batch, picks, custom):
    # Enter is valid only on the explicit review page, with every displayed
    # answer matching what the user just chose, in the same order.
    tail = screen.rsplit("Review your answers", 1)
    if len(tail) != 2:
        return False
    rows = []
    for q, indices in zip(batch, picks):
        parts = [q["options"][k] for k in indices]
        if q["id"] in custom:
            parts.append(custom[q["id"]])
        rows.append("● " + q["title"] + " → " + ", ".join(parts))
    expected = " ".join(rows + ["Ready to submit your answers?", "❯ 1. Submit answers", "2. Cancel"])
    text = " ".join(tail[1].split())
    expected = " ".join(expected.split())
    return text in (expected, expected + " Enter to confirm · Esc to cancel")


def _claude(pane, batch, picks, custom):
    def require(test):
        if not pane.wait(test) or not test(cli.plain(pane.check())):
            raise AnswerError(409, "선택 화면이 바뀌어 멈췄습니다. 터미널에서 선택된 답을 확인하세요.")

    for i, (q, selected) in enumerate(zip(batch, picks)):
        require(lambda screen: _matches(screen, batch, i))
        text = custom.get(q["id"])
        if q["multi"]:
            for n, option in enumerate(selected):
                cli.press(pane.pane, str(option + 1))
                require(lambda screen: _matches(screen, batch, i, selected[:n+1]))
        if not text:
            cli.press(pane.pane, "Right" if q["multi"] else str(selected[0]+1))
            continue
        other = len(q["options"]) + 1
        if q["multi"]:
            # Digits toggle checkboxes but do not move the cursor.
            for cursor in range(1, other):
                require(lambda screen: _matches(screen, batch, i, selected, cursor=cursor))
                cli.press(pane.pane, "Down")
        else:
            cli.press(pane.pane, str(other))
        require(lambda screen: _matches(screen, batch, i, selected, editing="", cursor=other))
        cli.paste(pane.pane, text)
        require(lambda screen: _matches(screen, batch, i, selected, editing=text, cursor=other))
        if q["multi"]:
            # Enter on the text row would deselect the custom answer.
            cli.press(pane.pane, "Down")
            destination = "Next" if i+1 < len(batch) else "Submit"
            require(lambda screen: _matches(screen, batch, i, selected, editing=text, cursor=destination))
        cli.press(pane.pane, "Enter")
    if len(batch) > 1 or batch[0]["multi"]:
        require(lambda screen: _review(screen, batch, picks, custom))
        cli.press(pane.pane, "Enter")
        return pane.wait(lambda screen: not _review(screen, batch, picks, custom))
    return pane.wait(lambda screen: not _matches(screen, batch, editing=custom.get(batch[0]["id"])))


def answer(name, req, state):
    pane = cli.locate(name)
    current = state()
    info = pane.snapshot()
    if info["target"] != req.target:
        raise AnswerError(409, cli.STALE)
    screen = cli.plain(pane.check())
    if pane.agent == "codex" and codex_state.command_approval(screen.splitlines()):
        raise AnswerError(409, "명령 실행 승인을 먼저 확인하세요. 작성한 답변은 그대로 두었습니다.")
    batch = visible(pane.agent, info.get("choices", []), screen)
    by_id = {q["id"]: q for q in batch}
    wanted = {a.id: sorted(a.options) for a in req.answers}
    custom = {a.id: a.text for a in req.answers if a.text}
    if len(wanted) != len(req.answers) or not wanted.keys() <= by_id.keys():
        raise AnswerError(409, cli.STALE)
    now = time.monotonic()
    for key in list(_recent):
        if _recent.get(key, now+1) <= now:
            _recent.pop(key, None)
    for uid, indices in wanted.items():
        q = by_id[uid]
        count = len(indices) + int(uid in custom)
        if (not count or len(indices) != len(set(indices)) or (not q.get("multi") and count != 1)
                or (indices and indices[-1] >= len(q["options"]))):
            raise AnswerError(422, "질문에 맞는 항목을 선택하세요.")
        if (req.target, uid) in _recent:
            raise AnswerError(409, "방금 보낸 답변이 반영되는 중입니다.")
    native = pane.agent == "codex" and codex_picker.present(screen)
    if not native:
        # The compatibility prompt uses one record per line. Claude's picker
        # also expects a single line. Native Codex accepts bracketed newlines.
        custom = {uid: re.sub(r"\s*\n\s*", " ", value) for uid, value in custom.items()}
    if native:
        sent = codex_picker.answer(pane, req.target, batch, wanted, custom, current)
    elif pane.agent == "codex":
        if current not in (SessionState.IDLE, SessionState.WORKING):
            raise AnswerError(409, "터미널의 기본 입력 화면으로 돌아간 뒤 다시 보내세요.")
        text = "\n".join(reply(by_id[uid], indices[0] if indices else None, text=custom.get(uid))
                         for uid, indices in wanted.items())
        pane.submit(text, allow_work=True, allow_collapsed=True)

        def submitted(screen):
            contents = "".join("".join(cli._composer("codex", screen)).split())
            return "[PastedContent" not in contents and "".join(text.split()) not in contents
        sent = pane.wait(submitted)
    else:
        if current != SessionState.WAITING_INPUT or len(wanted) != len(batch):
            raise AnswerError(409, "현재 Claude 질문을 모두 선택한 뒤 보내세요.")
        sent = _claude(pane, batch, [wanted[q["id"]] for q in batch], custom)
    for uid in wanted:
        _recent[req.target, uid] = time.monotonic() + 15
    return {"status": "sent" if sent else "unconfirmed"}
