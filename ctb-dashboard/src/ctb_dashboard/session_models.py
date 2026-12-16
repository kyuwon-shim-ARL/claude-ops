"""Read and change the model in the selected CLI, retaining the user's defaults."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import cli_controls as cli, codex_state, session_choices
from .answer_source import AnswerError
from .state_detector import SessionState

CLAUDE = ("sonnet", "opus", "haiku", "fable")
_pending: dict[str, tuple[str, str, float]] = {}


class ModelChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str = Field(pattern=r"^[a-f0-9]{24}$")
    model: str = Field(pattern=r"^[a-z0-9.-]{1,64}$")
    effort: str | None = Field(default=None, pattern=r"^[a-z]{1,16}$")
    resolve: Literal["confirm", "cancel"] | None = None


def catalog(provider):
    if provider == "claude":
        return {k: dict(id=k, label=k.capitalize(), efforts=[]) for k in CLAUDE}
    path = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser() / "models_cache.json"
    result = {}
    try:
        if path.stat().st_size > 8 << 20:
            return result
        for m in json.loads(path.read_bytes()).get("models", []):
            if not isinstance(m, dict) or m.get("visibility") != "list" or m.get("supported_in_api") is not True:
                continue
            slug = m.get("slug")
            if not isinstance(slug, str) or not re.fullmatch(r"gpt-[a-z0-9.-]{1,60}", slug):
                continue
            label = m.get("display_name")
            if not isinstance(label, str) or not re.fullmatch(r"[a-zA-Z0-9. -]{1,72}", label):
                label = slug
            levels = m.get("supported_reasoning_levels")
            efforts = [e["effort"] for e in levels if isinstance(e, dict)
                       and isinstance(e.get("effort"), str) and re.fullmatch("[a-z]{1,16}", e["effort"])] \
                if isinstance(levels, list) else []
            default = m.get("default_reasoning_level")
            result[slug] = dict(id=slug, label=label, efforts=efforts,
                                default=default if default in efforts else None)
    except (OSError, TypeError, ValueError, AttributeError, RecursionError):
        pass
    return result


def _current(screen, provider, models):
    if provider == "codex":
        lines = screen.split("\n")
        idx = codex_state.input_index(lines)
        foot = codex_state.footer_index(lines, idx) if idx is not None else None
        if foot is not None:
            footer = " ".join(lines[foot:foot+2]).lower()
            for key, data in models.items():
                for label in (key, data["label"].lower()):
                    found = re.search(r"(?<![\w./-])" + re.escape(label) + r"(?![\w.-])", footer)
                    if found:
                        effort = next((e for e in data["efforts"]
                                       if re.match(r"\s+" + e + r"\b", footer[found.end():])), "")
                        return key, effort
        return "", ""
    for row in reversed(screen.splitlines()):
        change = re.match(r"^\s*⎿\s*(?:Set model to|Switched to|Kept model as)\s+(?:Claude )?(\w+)", row, re.I)
        if change and change[1].lower() in models:
            return change[1].lower(), ""
    if "Claude Code v" in screen[:300]:
        header = re.search(r"\b(Sonnet|Opus|Haiku|Fable) [\d.]+ ·", screen[:300])
        if header:
            return header[1].lower(), ""
    return "", ""


def _menu(screen):
    """Only the picker explicitly offering a session-only shortcut is safe."""
    lines = [line.strip() for line in screen.splitlines() if line.strip()][-60:]
    if not re.search(r"Enter to set as default · s to use this session only(?: ·(?: Esc to cancel)?)?$",
                     " ".join(lines[-2:])):
        return None
    head = next((i for i in range(len(lines)-1, -1, -1) if lines[i] == "Select model"), None)
    if head is None:
        return None
    rows = {}
    more = 0
    selected = []
    for line in lines[head+1:]:
        m = re.match(r"^([❯↑↓])?\s*([1-9]\d?)\.\s+(\w+)", line)
        if m:
            pos = int(m[2])
            if rows and pos != max(rows)+1:
                return None
            if m[1] == "❯":
                selected.append(pos)
            rows[pos] = m[3].lower()
        elif marker := re.fullmatch(r"… \+(\d+) models?", line):
            more = int(marker[1])
    if len(selected) == 1 and max(rows) + more <= 12:
        return rows, selected[0], max(rows) + more
    return None


def _confirmation(screen):
    rows = [line.strip() for line in screen.splitlines() if line.strip()][-14:]
    if rows and rows[-1].lower() == "enter to confirm · esc to cancel":
        rows.pop()
    if (len(rows) < 5 or "Switch model?" not in rows or rows[-1] != "2. No, go back"
            or "cached for the current model" not in " ".join(rows)):
        return ""
    yes = re.fullmatch(r"❯\s*1\. Yes, switch to (?:Claude )?(\w+)(?: [\d.]+)?", rows[-2], re.I)
    return yes[1].lower() if yes else ""


def pending(name, key, screen):
    cached = _pending.get(name)
    if cached and cached[0] == key and cached[2] > time.monotonic() and _confirmation(screen) == cached[1]:
        return cached[1]
    return ""


def describe(name):
    pane = cli.locate(name)
    info = pane.snapshot()
    raw = cli.capture(pane.pane)
    screen = cli.plain(raw)
    info["choices"] = session_choices.visible(pane.agent, info.get("choices", []), screen)
    if pane.agent == "codex":
        lines = screen.splitlines()
        info["command_approval"] = codex_state.command_approval(lines)
        prompt = codex_state.answering_questions(lines)
        info["terminal_questions"] = prompt[1] if prompt else codex_state.queued_questions(lines)
    models = catalog(pane.agent)
    current, effort = _current(screen, pane.agent, models)
    recorded = info.pop("model", "")
    if pane.agent == "claude":
        recorded = next((k for k in CLAUDE if k in recorded.lower().split("-")), recorded)
    if not effort and (not current or current == recorded):
        effort = info.get("effort", "")
    return {**info, "provider": pane.agent, "models": list(models.values()), "current": current or recorded,
            "effort": effort, "source": "screen" if current else "record",
            "pending": pending(name, info["target"], screen), "empty": cli.empty(pane.agent, raw)}


def _pick(pane, model):
    # '/model <name>' saves the selection as the default. The menu's 's'
    # shortcut leaves settings.json untouched, including concurrent edits.
    pane.submit("/model")
    if not pane.wait(_menu):
        raise AnswerError(409, "이 Claude 버전에서 세션 전용 변경 메뉴를 찾지 못했습니다. 터미널을 확인하세요.")
    # An 80x24 pane shows only three rows. Follow the absolute row number
    # across scrolls, checking the menu, label and shortcut before each key.
    seen = {}
    expected = count = None
    while True:
        menu = _menu(cli.plain(pane.check()))
        if not menu:
            raise AnswerError(409, cli.STALE)
        rows, cursor, total = menu
        if expected is not None and (cursor != expected or total != count):
            raise AnswerError(409, cli.STALE)
        if any(pos in seen and seen[pos] != label for pos, label in rows.items()):
            raise AnswerError(409, cli.STALE)
        seen.update(rows)
        matches = [pos for pos, label in seen.items() if label == model]
        if len(matches) == 1 and cursor == matches[0]:
            cli.press(pane.pane, "s")
            return
        if len(matches) > 1 or (not matches and len(seen) == total):
            cli.press(pane.pane, "Escape")
            raise AnswerError(409, "현재 메뉴에서 해당 모델을 하나로 확인할 수 없습니다.")
        dest = matches[0] if matches else (total if max(seen) < total else 1)
        step = 1 if dest > cursor else -1
        expected, count = cursor+step, total
        cli.press(pane.pane, "Down" if step == 1 else "Up")
        if not pane.wait(lambda text: (new := _menu(text)) and new[1] == expected):
            raise AnswerError(409, cli.STALE)


def change(name, req, state):
    pane = cli.locate(name)
    if pane.snapshot()["target"] != req.target:
        raise AnswerError(409, cli.STALE)
    models = catalog(pane.agent)
    if req.model not in models or (req.effort and req.effort not in models[req.model]["efforts"]):
        raise AnswerError(422, "현재 세션에서 지원하는 모델과 추론 강도를 선택하세요.")
    if req.resolve:
        if pane.agent != "claude" or pending(name, req.target, cli.plain(pane.check())) != req.model:
            raise AnswerError(409, cli.STALE)
        _pending.pop(name, None)
        if req.resolve == "cancel":
            cli.press(pane.pane, "Escape")
            if pane.wait(_menu) and _menu(cli.plain(pane.check())):
                cli.press(pane.pane, "Escape")
            return {"status": "cancelled"}
        cli.press(pane.pane, "Enter")
    else:
        if state() != SessionState.IDLE:
            raise AnswerError(409, "작업과 선택·승인이 끝난 뒤 모델을 변경하세요.")
        if pane.agent == "codex":
            pane.submit("/model " + req.model + (" --reasoning=" + req.effort if req.effort else ""))
        else:
            _pick(pane, req.model)

    def applied(screen):
        current, effort = _current(screen, pane.agent, models)
        box = cli._composer(pane.agent, screen)
        return (current == req.model and (not req.effort or effort == req.effort)
                and bool(box) and "/model" not in box[0])

    pane.wait(lambda screen: applied(screen) or _confirmation(screen) == req.model)
    screen = cli.plain(pane.check())
    if pane.agent == "claude" and _confirmation(screen) == req.model:
        _pending[name] = (pane.snapshot()["target"], req.model, time.monotonic()+300)
        return {"status": "confirm", "pending": req.model}
    return {"status": "applied" if applied(screen) else "unconfirmed"}
