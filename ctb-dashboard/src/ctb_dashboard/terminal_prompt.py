"""Numbered terminal prompts (permissions, folder trust) answered in place.

The options are the terminal's own. Each click is bound to the exact dialog the
person saw, and the cursor is checked on that row before Enter is pressed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

# Only hints where Enter picks the highlighted row once. A picker whose Enter
# saves a default, toggles or submits a form has a different vocabulary.
# Claude adds Ctrl shortcuts of its own beside them, in any wording ("ctrl+x
# ctrl+k twice to stop background agents"). They say nothing about Enter.
_HINTS = {
    "claude": re.compile(r"(?:(?:tab to amend|enter to confirm|ctrl\+[^·]+) · )+esc to cancel", re.I),
    "codex": re.compile(r"Press enter to confirm or esc to cancel|enter (?:select|continue|confirm) · esc back(?: · \^c quit)?"),
}
_OPTION = re.compile(r"(\s*)([❯›]\s*)?([1-9])\.\s+(\S.*)")
_RULE = re.compile(r"[─╌▔━]{5,}")
_HEADING = re.compile(r"\s{0,2}(?:Would you like to|Do you want to|Folder access)\b")
# These rows open a text field, so Enter on them does not answer anything.
_TYPED = re.compile(r"(?:Type |Tell Claude\b)")
# A Claude dialog taller than the pane says how many of its first rows are cut.
_CUT = re.compile(r"\s{0,4}↑ \d+ more lines?")
# Counts down every second and leaves at the first key, so it is never part of
# what the dialog asks. Narrow panes wrap it.
_TIMER = re.compile(r"(?m)^ *⚠ " + r"\s+".join(
    "Claude Code will automatically block this request in".split())
    + r"\s+(\d[\d:hms ]*),\s+to\s+avoid\s+holding\s+up\s+an\s+unattended\s+session\n?")
_UNSAFE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


@dataclass(frozen=True)
class Prompt:
    title: str
    text: str
    options: tuple[tuple[int, str], ...]
    cursor: int
    # The top of a dialog taller than the pane is not on screen.
    partial: bool
    # Time left before Claude refuses on its own, as printed.
    deadline: str = ""
    # The visible end of a cut-off Bash command, without its gutter.
    tail: str = ""

    @property
    def identity(self):
        return self.title, self.text, self.options, self.tail


class Pick(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str = Field(pattern=r"^[a-f0-9]{24}$")
    prompt: str = Field(pattern=r"^[a-f0-9]{24}$")
    pick: Annotated[int, Field(strict=True, ge=1, le=9)]


class Key(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str = Field(pattern=r"^[a-f0-9]{24}$")
    screen: str = Field(pattern=r"^[a-f0-9]{24}$")
    key: Literal["Up", "Down", "Enter", "Escape"]


# Clocks and spinners run while the dialog itself stands still.
_MOVING = re.compile(r"\b\d+(?::\d\d)+\b|\b\d+(?:\.\d+)?\s?(?:ms|s|m|h)\b|[✻✽✶✳✢⠀-⣿]")


def screen_id(target, text):
    from . import turns
    return turns._hash(target, " ".join(_MOVING.sub("", text).split()))


def press_key(name, req, state):
    """One key for a dialog nothing here can read, on the screen the person saw."""
    from . import cli_controls as cli, session_models
    from .answer_source import AnswerError

    pane = cli.locate(name)
    if pane.snapshot()["target"] != req.target:
        raise AnswerError(409, cli.STALE)
    screen = cli.plain(pane.check())
    # With the input box back, Enter would submit whatever is typed there.
    if cli._composer(pane.agent, screen) or screen_id(req.target, session_models._waiting_text(screen)) != req.screen:
        raise AnswerError(409, "터미널 화면이 바뀌었습니다. 새 화면을 확인하고 다시 누르세요.")
    cli.press(pane.pane, req.key)
    changed = pane.wait(lambda now: now != screen)
    return {"status": "pressed" if changed else "unchanged"}


def _options(rows):
    """Numbers 1..n with exactly one cursor and nothing but wrapped labels between."""
    found, cursor, column = [], None, 0
    for row in rows:
        match = _OPTION.fullmatch(row)
        if match and int(match[3]) == len(found) + 1:
            if match[2]:
                if cursor:
                    return None
                cursor = int(match[3])
            found.append(match[4])
            column = match.start(3)
        elif found and len(row) - len(row.lstrip()) > column:
            found[-1] += " " + row.strip()
        else:
            return None
    if not cursor or len(found) < 2:
        return None
    return tuple(enumerate((" ".join(label.split()) for label in found), 1)), cursor


def parse(agent: str, screen: str | None) -> Prompt | None:
    """Read only a dialog that owns the foot of the screen."""
    rows = [row.rstrip() for row in (screen or "").splitlines()[-200:] if row.strip()]
    hint = _HINTS.get(agent)
    if not hint or len(rows) < 4:
        return None
    end = next((i for i in range(len(rows)-1, max(0, len(rows)-4), -1)
                if hint.fullmatch(" ".join(row.strip() for row in rows[i:]))), None)
    last = end
    cut = agent == "claude" and end and _CUT.fullmatch(rows[end-1])
    if cut:
        last -= 1
    first = next((i for i in reversed(range(last or 0))
                  if (m := _OPTION.fullmatch(rows[i])) and m[3] == "1"), None)
    if first is None or not (parsed := _options(rows[first:last])):
        return None
    options, cursor = parsed
    above = rows[:first]
    if cut:
        start = None  # Everything above belongs to the dialog.
    elif agent == "claude":
        start = next((i+1 for i in reversed(range(first)) if re.fullmatch(r"─{5,}", above[i])), None)
    else:
        start = next((i for i in reversed(range(first)) if _HEADING.match(above[i])), None)
    region = above[start if start is not None else 0 if cut else max(0, first-12):]
    body = [row for row in region if not _RULE.fullmatch(row.strip())]
    if not body or _UNSAFE.search("\n".join(rows[first:end] + body)):
        return None
    title = body[-1].strip() if agent == "claude" else body[0].strip() if start is not None else ""
    text = "\n".join(re.sub(r"(?<=\S) {3,}", "  ", re.sub(r"[─▔]{5,}", "", row)).rstrip() for row in body)
    timer, tail = _TIMER.search(text), ""
    if timer:
        text = text[:timer.start()] + text[timer.end():]
    if cut:
        rule = next((i for i, row in enumerate(region) if re.fullmatch(r"╌{5,}", row.strip())), 0)
        if rule and all(re.match(r" │( |$)", row) for row in region[:rule]):
            tail = "\n".join(row[3:] for row in region[:rule])
            text = "\n".join(text.split("\n")[rule:])
    return Prompt(title, re.sub(r"(?m)^ {9,}", " " * 8, text), options, cursor, start is None,
                  timer[1].strip() if timer else "", tail)


def _whole(prompt, commands):
    """The recorded command this cut-off dialog shows the end of, or ''.

    Wrapping changes only whitespace. Two different candidates prove nothing.
    """
    seen = "".join(prompt.tail.split())
    found = {c for c in commands if len(seen) >= 20 and "".join(c.split()).endswith(seen)}
    whole = found.pop() if len(found) == 1 else ""
    return "" if len(whole) > 18_000 or _UNSAFE.search(whole.replace("\t", "")) else whole


def describe(name, agent, info, screen):
    """The card for a live prompt, or None. The id is good for one answer."""
    from . import codex_approval

    prompt = parse(agent, screen)
    if not prompt:
        return None
    whole = _whole(prompt, info.get("_commands", ()))
    # Why it asks comes first: the command under it can run for pages.
    text = "\n\n".join(filter(None, (prompt.text, whole or prompt.tail)))
    card = dict(title=prompt.title, text=text[:20_000], partial=prompt.partial and not whole,
                deadline=prompt.deadline,
                options=[dict(number=n, label=label) for n, label in prompt.options if not _TYPED.match(label)])
    if token := codex_approval.offer(name, _stamp(info, prompt)):
        card["id"] = token
    return card


def _stamp(info, prompt):
    from . import turns
    # Two long commands can end alike. The click is for the one that was read.
    return turns._hash(info["target"], info.get("_tool_version"), prompt.identity,
                       _whole(prompt, info.get("_commands", ())))


def choose(name, req, state):
    from . import claude_permission, cli_controls as cli, codex_approval
    from .answer_source import AnswerError

    pane = cli.locate(name)
    info = pane.snapshot()
    if info["target"] != req.target:
        raise AnswerError(409, cli.STALE)
    screen = cli.plain(pane.check())
    prompt = parse(pane.agent, screen)
    reported = claude_permission.join(info, pane, screen)
    if reported and not prompt:
        return claude_permission.answer(name, req, reported)
    if not prompt or not any(n == req.pick and not _TYPED.match(label) for n, label in prompt.options):
        raise AnswerError(409, codex_approval.EXPIRED)
    used = codex_approval.consume(name, req.prompt, _stamp(info, prompt))

    def same(screen):
        live = parse(pane.agent, screen)
        return live if live and live.identity == prompt.identity else None

    try:
        cursor = prompt.cursor
        while cursor != req.pick:
            step = 1 if req.pick > cursor else -1
            cli.press(pane.pane, "Down" if step == 1 else "Up")
            cursor += step
            if not pane.wait(lambda screen: (live := same(screen)) and live.cursor == cursor):
                raise AnswerError(409, cli.STALE)
        live = same(cli.plain(pane.check()))
        if not live or live.cursor != req.pick:
            raise AnswerError(409, cli.STALE)
    except AnswerError:
        # Nothing was chosen yet, so the person can look again and retry.
        codex_approval.release(name, used)
        raise
    cli.press(pane.pane, "Enter")
    if not pane.wait(lambda screen: not same(screen)):
        return {"status": "unconfirmed"}
    codex_approval.release(name, used)
    return {"status": "chosen"}
