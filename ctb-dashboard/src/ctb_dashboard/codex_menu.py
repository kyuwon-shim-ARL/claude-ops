"""Live Codex menus. Only recognized pages have a fixed set of safe actions."""

from __future__ import annotations

import re
import textwrap
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from . import cli_controls as cli, codex_state, turns
from .answer_source import AnswerError


class MenuAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str = Field(pattern=r"^[a-f0-9]{24}$")
    menu: str = Field(pattern=r"^[a-f0-9]{24}$")
    pick: Annotated[int, Field(strict=True, ge=0, le=11)] | Literal["back", "previous", "next", "tab", "refresh"]


_MODEL = r"GPT-[A-Za-z0-9.-]+(?: [A-Za-z0-9.-]+)*"
_LEVELS = {"Low", "Medium", "High", "Extra high", "Persistent", "More reasoning…"}
_WARNING = "⚠ Consumes usage limits faster"
_EFFORT = "Select Reasoning Level for"
_UNSAFE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def _usage_picker(rows):
    """Allow the read-only shortcut even when the cursor is on Redeem reset."""
    if len(rows) < 4:
        return None
    first, second = rows[-2:]
    if (not re.fullmatch(r"[ ›] 1\. View analytics(?:  +Usage history)?", first)
            or not re.fullmatch(r"[ ›] 2\. Redeem reset(?:  +Check availability)?", second)
            or first[0] == second[0]):
        return None
    for size in (4, 5):
        if (len(rows) >= size and rows[-size].strip() == "Usage"
                and " ".join(row.strip() for row in rows[-size+1:-2]) == "Account usage and resets."):
            return dict(kind="usage", cursor=int(second.startswith("›")))
    return None


def _report_body(rows):
    """Keep charts aligned but bring centered overview metrics into a narrow pane."""
    labels = {"Lifetime tokens": "누적 토큰", "Peak tokens": "최대 토큰",
              "Longest chat": "가장 긴 대화", "Current streak": "현재 연속 사용",
              "Longest streak": "최장 연속 사용"}
    head, start = [], 0
    for i, row in enumerate(rows):
        if i <= start or not row.strip() or (not head and "Lifetime tokens" not in row):
            continue
        names = re.split(" {2,}", row.strip())
        values = re.split(" {2,}", rows[i-1].strip())
        if len(names) == len(values) and all(name in labels for name in names):
            head.extend(line.strip() for line in rows[start:i-1])
            for name, value in zip(names, values):
                value = re.sub(r"^(\d+) days?$", r"\1일", value)
                head.append(f"{labels[name]}  {value}")
            start = i+1
    return "\n".join([*head, textwrap.dedent("\n".join(rows[start:]))]).strip()


def _report(lines):
    # A real report has both ends on screen. Never forward arbitrary scrollback
    # above a title or after the key hints, even when an old report is quoted.
    if len(lines) > 250 or sum(map(len, lines)) > 100_000 or any(_UNSAFE.search(s) for s in lines):
        return None
    body = _report_body(lines[3:-2])
    move = lines[-2].strip().split(" · ", 1)[0]
    return dict(kind="usage_report", heading=lines[0].strip(), report=body,
                loading=body.endswith(("Loading…", "Loading...")), retry=lines[-1].strip() == "R retry",
                numbered=lines[-1].strip().startswith("tab/"), move=move if move != "esc back" else "")


def parse(screen):
    """Read only the current window of the list, in the order the CLI shows it."""
    frame = screen.rstrip().split("\n")
    if codex_state.usage_report(frame):
        return _report(frame)
    lines = [line.rstrip() for line in frame[-60:] if line.strip()]
    foot = codex_state.menu_footer(lines)
    if not foot:
        if codex_state.dialog_hint(lines) and any(re.match(r"^\s*(?:›\s+\d+\. |Field \d+/\d+$)", row)
                                                  for row in lines):
            return {"kind": "other"}
        return None
    end, shortcut = foot
    rows = lines[:end]
    if not any(re.match(r"^›\s+(?:[1-9]\. |GPT-)", row) for row in rows):
        return None
    # Unrecognized dialogs (including /permissions) can be visited, never driven.
    other = {"kind": "other"}
    if shortcut == "open":
        return _usage_picker(rows) or other
    if shortcut == "other":
        return other
    model = ""
    for i in reversed(range(len(rows))):
        head = rows[i].strip()
        if head == "Select Model and Effort":
            kind = "model"
        elif head.startswith(_EFFORT):
            kind = "effort"
            if head == _EFFORT and i+1 < len(rows):
                i += 1
                head += " " + rows[i].strip()
            model = head.removeprefix(_EFFORT + " ")
            if not re.fullmatch(_MODEL, model):
                return other
        elif head == "Advanced Reasoning" and i+1 < len(rows) and rows[i+1].strip() == _WARNING:
            kind = "advanced"
            i += 1
        else:
            continue
        rows = rows[i+1:]
        break
    else:
        return other

    previous = bool(rows and rows[0].strip() == "↑")
    more = bool(rows and rows[-1].strip() == "↓")
    cursor = number = None
    options = []
    for row in rows[int(previous):len(rows)-int(more)]:
        if row.startswith(" " * 10) and options:
            options[-1]["description"] += " " + row.strip()
            continue
        # Codex stops printing numeric shortcuts after item 9.
        match = re.fullmatch(r"(›| ) (?:(\d)\. |    )(.+)", row)
        if not match or len(options) >= 12:
            return other
        n = int(match[2]) if match[2] else (number or 9) + 1
        if (number is not None and n != number+1) or (number is None and not previous and n != 1):
            return other
        number = n
        if match[1] == "›":
            if cursor is not None:
                return other
            cursor = len(options)
        label, _, desc = match[3].partition("  ")
        name = label.removesuffix(" (current)").removesuffix(" (default)")
        if (kind == "model" and not re.fullmatch(_MODEL, name)
                or kind == "effort" and name not in _LEVELS
                or kind == "advanced" and name not in {"Max", "Ultra"}):
            return other
        options.append(dict(label=label, description=desc.strip(), more=name == "More reasoning…"))
    if cursor is None or (shortcut == "select") != (kind == "model" or options[cursor]["more"]):
        return other
    return dict(kind=kind, model=model, options=options, cursor=cursor, previous=previous, next=more)


def describe(screen):
    menu = parse(screen)
    if menu and menu["kind"] != "other":
        menu["id"] = turns._hash(menu)
    return menu


def _applied(screen, menu, option):
    # A closed dialog alone does not prove success. Match the last CLI notice,
    # including wrapped lines and the scope, immediately above the composer.
    if not cli._composer("codex", screen):
        return False
    notice = " ".join(screen.split()).rsplit("• ", 1)[-1]
    match = re.match(r"Model changed to (\S+) (\w+) for this session only\b", notice)
    effort = option["label"].split(" (")[0].lower().replace("extra high", "xhigh")
    model = menu["model"].lower().replace(" ", "-")
    return bool(match and (not model or match[1] == model) and match[2] == effort)


def _move(pane, menu, dest):
    # Confirm every intermediate page and cursor. Stop on scroll, resize,
    # another user's input or a change to the session-only shortcut.
    while menu["cursor"] != dest:
        step = 1 if dest > menu["cursor"] else -1
        cli.press(pane.pane, "Down" if step > 0 else "Up")
        menu["cursor"] += step
        if not pane.wait(lambda text: parse(text) == menu) or parse(cli.plain(pane.check())) != menu:
            raise AnswerError(409, cli.STALE)


def _usage_action(pane, menu, pick):
    """Never use Enter, redeem a reset or follow a report into another command."""
    key = None
    if pick == "back":
        key = "Escape"
    elif menu["kind"] == "usage":
        if pick == 0:
            key = "1"
    elif not menu["loading"]:
        if pick == "refresh":
            key = "R"
        elif not menu["retry"]:
            if pick == "tab":
                key = "Tab"
            elif menu["numbered"] and isinstance(pick, int) and pick < 5:
                key = str(pick+1)
            elif pick in ("previous", "next") and menu["move"]:
                keys = ("PageUp", "PageDown") if menu["move"] == "pgup/pgdn scroll" else ("Left", "Right")
                key = keys[pick == "next"]
    if not key:
        raise AnswerError(409, cli.STALE)
    cli.press(pane.pane, key)

    def changed(text):
        current = parse(text)
        if pick == "back":
            return not current and bool(cli._composer("codex", text))
        return bool(current and current["kind"] == "usage_report" and current != menu)

    pane.wait(changed)
    final = cli.plain(pane.check())
    if pick != "back" and menu["kind"] == "usage_report" and parse(final) == menu:
        return {"status": "unchanged"}
    return {"status": "navigated" if changed(final) else "unconfirmed"}


def choose(name, req, state):
    pane = cli.locate(name)
    if pane.agent != "codex" or pane.snapshot()["target"] != req.target:
        raise AnswerError(409, cli.STALE)
    menu = parse(cli.plain(pane.check()))
    if not menu or menu["kind"] == "other" or turns._hash(menu) != req.menu:
        raise AnswerError(409, cli.STALE)
    if menu["kind"] in ("usage", "usage_report"):
        return _usage_action(pane, menu, req.pick)
    if req.pick in ("tab", "refresh"):
        raise AnswerError(409, cli.STALE)

    if req.pick == "back":
        cli.press(pane.pane, "Escape")
    elif req.pick in ("next", "previous"):
        if not menu[req.pick]:
            raise AnswerError(409, cli.STALE)
        # Codex pages relative to the cursor. Start at the edge so one press
        # reveals the next window even when the cursor started on row one.
        down = req.pick == "next"
        _move(pane, menu, len(menu["options"])-1 if down else 0)
        cli.press(pane.pane, "PageDown" if down else "PageUp")
    else:
        if req.pick >= len(menu["options"]):
            raise AnswerError(409, cli.STALE)
        _move(pane, menu, req.pick)
        option = menu["options"][req.pick]
        if menu["kind"] != "model" and not option["more"]:
            cli.press(pane.pane, "s")
            pane.wait(lambda text: _applied(text, menu, option))
            applied = _applied(cli.plain(pane.check()), menu, option)
            return {"status": "applied" if applied else "unconfirmed"}
        cli.press(pane.pane, "Enter")

    def moved(text):
        current = parse(text)
        if req.pick == "back" and menu["kind"] == "model":
            return not current and bool(cli._composer("codex", text))
        if not current:
            return False
        if req.pick in ("next", "previous"):
            return current["kind"] == menu["kind"] and current["options"] != menu["options"]
        if req.pick == "back":
            return current["kind"] == ("model" if menu["kind"] == "effort" else "effort")
        if menu["kind"] == "model":
            return current["kind"] == "effort" and option["label"].split(" (")[0] == current["model"]
        return current["kind"] == "advanced"

    pane.wait(moved)
    return {"status": "navigated" if moved(cli.plain(pane.check())) else "unconfirmed"}
