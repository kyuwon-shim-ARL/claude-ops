"""Read and change the model in the selected CLI, retaining the user's defaults."""

from __future__ import annotations

import json
import os
import re
import textwrap
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import (claude_menu, claude_permission, claude_picker, cli_controls as cli, codex_approval, codex_menu,
               codex_state, session_choices, terminal_prompt, turns, usage)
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


def _version(model_id, family):
    """'claude-opus-5-6[1m]' -> '5.6'. A trailing release date isn't a version."""
    found = re.search(re.escape(family) + r"-(\d{1,2})(?:-(\d{1,2}))?(?!\d)", model_id, re.I)
    return ".".join(filter(None, found.groups())) if found else ""


def _current(screen, provider, models):
    """Model key, effort and, for Claude, the version printed next to its name."""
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
                        return key, effort, ""
        return "", "", ""
    for row in reversed(screen.splitlines()):
        change = re.match(r"^\s*⎿\s*(?:Set model to|Switched to|Kept model as)\s+(?:Claude )?(\w+)(?: (\d+(?:\.\d+)*))?", row, re.I)
        if change and change[1].lower() in models:
            return change[1].lower(), "", change[2] or ""
    if "Claude Code v" in screen[:300]:
        header = re.search(r"\b(Sonnet|Opus|Haiku|Fable) ([\d.]+) ·", screen[:300])
        if header:
            return header[1].lower(), "", header[2]
    return "", "", ""


def _menu_id(menu):
    return turns._hash(menu.rows, menu.cursor, menu.total, menu.effort)


def pending(name, key, screen):
    cached = _pending.get(name)
    if cached and cached[0] == key and cached[2] > time.monotonic() and claude_menu.confirmation(screen) == cached[1]:
        return cached[1]
    return ""


def _waiting_text(screen):
    """The foot of an unrecognized prompt, narrowed for the side panel."""
    rows = [row.rstrip() for row in screen.splitlines()]
    rows = [re.sub(r"(?<=\S) {3,}", "  ", re.sub(r"[─▔]{5,}", "", row)).rstrip() for row in rows]
    text = textwrap.dedent("\n".join([row for row in rows if row.strip()][-20:]))
    # A prompt drawn beside the transcript sits a hundred columns in.
    return re.sub(r"(?m)^ {9,}", " " * 8, text)[-4000:]


def describe(name, waiting=lambda: False):
    pane = cli.locate(name)
    info = pane.snapshot()
    raw = cli.capture(pane.pane)
    screen = cli.plain(raw)
    recorded = info.get("choices", [])
    info["choices"] = session_choices.visible(pane.agent, recorded, screen)
    if pane.agent == "codex":
        lines = screen.splitlines()
        info["command_approval"] = codex_approval.describe(name, info, screen.split("\n"))
        info["menu"] = None if info["command_approval"] else codex_menu.describe(screen)
        prompt = codex_state.answering_questions(lines)
        info["terminal_questions"] = prompt[1] if prompt else codex_state.queued_questions(lines)
    elif menu := claude_menu.parse(screen):
        info["menu"] = dict(menu.describe(), id=_menu_id(menu))
    elif info["choices"]:
        info["terminal_questions"] = len(info["choices"])
    elif view := claude_picker.frame(screen):
        info["choice_notice"] = view.notice(recorded)
    # Pages the person opened (/permissions, "enter select") stay visit-only.
    listed = info.get("menu") == {"kind": "other"} and codex_state.menu_footer(screen.rstrip().splitlines())
    known = info["choices"] or info.get("choice_notice") or (info.get("menu") or {}).get("kind", "other") != "other"
    approval = info.get("command_approval")
    shown = None
    if not known and not (listed and listed[1] == "select") and not (approval and approval["command"]):
        reported = claude_permission.join(info, pane, screen)
        shown = terminal_prompt.describe(name, pane.agent, info, screen)
        if reported and not shown:
            shown = claude_permission.describe(name, reported)
        # Codex's edit and permission requests share the command dialog's
        # options. A command nobody could read, or a menu without a known
        # request heading (redeeming a usage reset), stays visit-only.
        if shown and ((approval or info.get("menu")) and shown["partial"]
                      or approval and shown["title"].startswith("Would you like to run")):
            shown = None
    info["prompt"] = shown
    if shown:
        info["menu"] = info["command_approval"] = approval = None
    elif not (approval or {}).get("id"):
        codex_approval.forget(name)
    info.pop("_tool_version", None)
    info.pop("_commands", None)
    # The strip can say "waiting" for any dialog, known or not (a Claude
    # permission request, a new Codex form). Never leave that one unexplained.
    if not (info["choices"] or info.get("command_approval") or info.get("menu")
            or info.get("choice_notice") or shown or pending(name, info["target"], screen)) and waiting():
        info["waiting"] = _waiting_text(screen)
    # Whatever is left can still be worked by hand, without the full terminal.
    visit = (info.get("menu") == {"kind": "other"} or info.get("choice_notice") or "waiting" in info
             or (shown and not shown.get("id"))
             or (info.get("command_approval") and not info["command_approval"].get("id")))
    if visit and not cli._composer(pane.agent, screen):
        text = _waiting_text(screen)
        info["keys"] = dict(id=terminal_prompt.screen_id(info["target"], text), text=text)
    info["usage"] = usage.current(pane, info, screen)
    models = catalog(pane.agent)
    current, effort, version = _current(screen, pane.agent, models)
    recorded = info.pop("model", "")
    if pane.agent == "claude":
        model_id = recorded
        recorded = next((k for k in CLAUDE if k in model_id.lower().split("-")), model_id)
        if not version and (not current or current == recorded):
            version = _version(model_id, recorded)
    if not effort and (not current or current == recorded):
        effort = info.get("effort", "")
    current_key = current or recorded
    label = models[current_key]["label"] if current_key in models else current_key
    return {**info, "provider": pane.agent, "models": list(models.values()), "current": current_key,
            "current_label": " ".join(filter(None, (label, version))), "effort": effort, "source": "screen" if current else "record",
            "pending": pending(name, info["target"], screen), "empty": cli.empty(pane.agent, raw)}


def _move(pane, menu, *, model=None, dest=None):
    """Follow absolute row numbers across scrolls, verifying each move."""
    seen = {}
    total = menu.total
    while True:
        if menu.total != total or any(i in seen and seen[i] != row for i, row in menu.rows.items()):
            raise AnswerError(409, cli.STALE)
        seen.update(menu.rows)
        if model:
            # Header changes look up a name. A click in the live menu is
            # already bound to one specific, fully displayed row.
            matches = [i for i, row in seen.items() if row["label"].split()[0].lower() == model]
            if len(matches) > 1 or (not matches and len(seen) == total):
                cli.press(pane.pane, "Escape")
                raise AnswerError(409, "현재 메뉴에서 해당 모델을 하나로 확인할 수 없습니다.")
            dest = matches[0] if matches else (total if max(seen) < total else 1)
        if menu.cursor == dest:
            return
        step = 1 if dest > menu.cursor else -1
        expected = menu.cursor + step
        cli.press(pane.pane, "Down" if step == 1 else "Up")
        if not pane.wait(lambda text: (new := claude_menu.parse(text)) and new.cursor == expected):
            raise AnswerError(409, cli.STALE)
        menu = claude_menu.parse(cli.plain(pane.check()))
        if not menu or menu.cursor != expected:
            raise AnswerError(409, cli.STALE)


def choose_menu(name, req, state):
    pane = cli.locate(name)
    if pane.agent != "claude" or pane.snapshot()["target"] != req.target:
        raise AnswerError(409, cli.STALE)
    menu = claude_menu.parse(cli.plain(pane.check()))
    if not menu or _menu_id(menu) != req.menu:
        raise AnswerError(409, cli.STALE)
    if req.pick == "back":
        cli.press(pane.pane, "Escape")
        pane.wait(lambda text: cli._composer("claude", text))
        closed = cli._composer("claude", cli.plain(pane.check()))
        return {"status": "navigated" if closed else "unconfirmed"}
    if req.pick in ("next", "previous"):
        dest = max(menu.rows)+1 if req.pick == "next" else min(menu.rows)-1
        if not 1 <= dest <= menu.total:
            raise AnswerError(409, cli.STALE)
        _move(pane, menu, dest=dest)
        return {"status": "navigated"}
    if not isinstance(req.pick, int) or req.pick >= len(menu.rows):
        raise AnswerError(409, cli.STALE)
    dest = min(menu.rows) + req.pick
    model = menu.model(dest)
    if model == "default":
        current = re.search(r"\(currently (?:Claude )?(\w+)", menu.rows[dest]["description"])
        if current:
            model = current[1].lower()
    _move(pane, menu, dest=dest)
    cli.press(pane.pane, "s")
    return _claude_result(pane, model)


def _claude_result(pane, model):
    def applied(screen):
        if not cli._composer("claude", screen):
            return False
        # A banner or a previous model switch isn't a receipt for this action.
        notice = " ".join(screen.rpartition("⎿")[2].split())
        return re.match(r"Set model to (?:Claude )?" + re.escape(model)
                        + r"\b[^❯─]{0,80} for this session only\.? ─{5,}", notice, re.I)

    pane.wait(lambda screen: applied(screen) or claude_menu.confirmation(screen) == model)
    screen = cli.plain(pane.check())
    if claude_menu.confirmation(screen) == model and model in CLAUDE:
        _pending[pane.name] = (pane.snapshot()["target"], model, time.monotonic()+300)
        return {"status": "confirm", "pending": model}
    return {"status": "applied" if applied(screen) else "unconfirmed"}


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
            if pane.wait(claude_menu.parse) and claude_menu.parse(cli.plain(pane.check())):
                cli.press(pane.pane, "Escape")
            return {"status": "cancelled"}
        cli.press(pane.pane, "Enter")
    else:
        if state() != SessionState.IDLE:
            raise AnswerError(409, "작업과 선택·승인이 끝난 뒤 모델을 변경하세요.")
        if pane.agent == "codex":
            pane.submit("/model " + req.model + (" --reasoning=" + req.effort if req.effort else ""))
        else:
            pane.submit("/model")
            if not pane.wait(claude_menu.parse):
                raise AnswerError(409, "이 Claude 버전에서 세션 전용 변경 메뉴를 찾지 못했습니다. 터미널을 확인하세요.")
            menu = claude_menu.parse(cli.plain(pane.check()))
            if not menu:
                raise AnswerError(409, cli.STALE)
            _move(pane, menu, model=req.model)
            cli.press(pane.pane, "s")

    if pane.agent == "claude":
        return _claude_result(pane, req.model)

    def applied(screen):
        current, effort, _ = _current(screen, pane.agent, models)
        box = cli._composer(pane.agent, screen)
        return (current == req.model and (not req.effort or effort == req.effort)
                and bool(box) and "/model" not in box[0])

    pane.wait(applied)
    return {"status": "applied" if applied(cli.plain(pane.check())) else "unconfirmed"}
