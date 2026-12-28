"""User-selected answers. Re-read the original labels and the live chooser before sending."""

from __future__ import annotations

import re
import time
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import claude_picker, cli_controls as cli, codex_menu, codex_picker, codex_state
from .answer_source import AnswerError
from .choice_queue import reply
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


def visible(provider, data, screen):
    if provider == "codex":
        return data
    picker = claude_picker.parse(screen)
    if not picker:
        return []
    if data:
        return data if picker.matches(data) else []
    return [q] if (q := picker.standalone()) else []


def _claude(pane, batch, picks, custom, *, modern):
    def matches(screen, idx=0, checked=(), **kwargs):
        picker = claude_picker.parse(screen)
        return bool(picker and picker.frame.modern == modern and picker.matches(batch, idx, checked, **kwargs))

    def review(screen):
        return claude_picker.review(screen, batch, picks, custom, modern=modern)

    def require(test):
        if not pane.wait(test) or not test(cli.plain(pane.check())):
            raise AnswerError(409, "선택 화면이 바뀌어 멈췄습니다. 터미널에서 선택된 답을 확인하세요.")

    for i, (q, selected) in enumerate(zip(batch, picks)):
        require(lambda screen: matches(screen, i))
        text = custom.get(q["id"])
        if q["multi"]:
            for n, option in enumerate(selected):
                cli.press(pane.pane, str(option + 1))
                require(lambda screen: matches(screen, i, selected[:n+1]))
        # The tabbed Ask UI has a review page. With one checkbox question
        # Right only focuses Submit, and Enter there submits immediately.
        direct = modern and len(batch) == 1 and q["multi"]
        if not text:
            cli.press(pane.pane, "Right" if q["multi"] else str(selected[0]+1))
            if direct:
                require(lambda screen: matches(screen, i, selected, editing="", cursor="Submit"))
                cli.press(pane.pane, "Enter")
            continue
        other = len(q["options"]) + 1
        if q["multi"]:
            # Digits toggle checkboxes but do not move the cursor.
            for cursor in range(1, other):
                require(lambda screen: matches(screen, i, selected, cursor=cursor))
                cli.press(pane.pane, "Down")
        else:
            cli.press(pane.pane, str(other))
        require(lambda screen: matches(screen, i, selected, editing="", cursor=other))
        cli.paste(pane.pane, text)
        require(lambda screen: matches(screen, i, selected, editing=text, cursor=other))
        if q["multi"]:
            # Enter on the text row would deselect the custom answer.
            cli.press(pane.pane, "Down")
            destination = "Next" if i+1 < len(batch) or (modern and len(batch) > 1) else "Submit"
            require(lambda screen: matches(screen, i, selected, editing=text, cursor=destination))
        cli.press(pane.pane, "Enter")
    if len(batch) > 1 or (not modern and batch[0]["multi"]):
        require(review)
        cli.press(pane.pane, "Enter")
        return pane.wait(lambda screen: not review(screen))
    return pane.wait(lambda screen: not claude_picker.frame(screen))


def answer(name, req, state):
    pane = cli.locate(name)
    current = state()
    info = pane.snapshot()
    if info["target"] != req.target:
        raise AnswerError(409, cli.STALE)
    screen = cli.plain(pane.check())
    if pane.agent == "codex" and codex_state.command_approval(screen.splitlines()):
        raise AnswerError(409, "명령 실행 승인을 먼저 확인하세요. 작성한 답변은 그대로 두었습니다.")
    if pane.agent == "codex" and codex_menu.parse(screen):
        raise AnswerError(409, "Codex 선택창을 먼저 닫아 주세요. 작성한 답변은 그대로 두었습니다.")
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
        sent = _claude(pane, batch, [wanted[q["id"]] for q in batch], custom,
                       modern=claude_picker.frame(screen).modern)
    for uid in wanted:
        _recent[req.target, uid] = time.monotonic() + 15
    return {"status": "sent" if sent else "unconfirmed"}
