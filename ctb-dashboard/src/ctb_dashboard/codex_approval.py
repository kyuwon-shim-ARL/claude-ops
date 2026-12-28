"""One explicit, single-use decision for a live Codex command or MCP prompt."""

import secrets
import threading
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import cli_controls as cli, codex_state, turns
from .answer_source import AnswerError


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str = Field(pattern=r"^[a-f0-9]{24}$")
    approval: str = Field(pattern=r"^[a-f0-9]{24}$")
    decision: Literal["approve_once", "deny"]


# Multiple tabs can poll controls concurrently. Keep one opaque, expiring
# offer per session, without retaining the command or its justification.
_offers: dict[str, tuple[str, str, float]] = {}
_lock = threading.Lock()
EXPIRED = "승인 요청이 바뀌었거나 만료되었습니다. 현재 요청을 다시 확인하세요."


def offer(name, stamp):
    """The token for one answer to this exact dialog. Empty once it was used."""
    with _lock:
        now = time.monotonic()
        previous, token, expires = _offers.get(name, ("", "", 0))
        if previous != stamp or (token and now >= expires):
            token = secrets.token_hex(12)
            _offers[name] = stamp, token, now + 300
        return token


def consume(name, wanted, stamp):
    with _lock:
        previous, token, expires = _offers.get(name, ("", "", 0))
        if token != wanted or time.monotonic() >= expires or stamp != previous:
            raise AnswerError(409, EXPIRED)
        # Consume before sending. Even an ambiguous tmux failure must not
        # let a second click or another tab retry this decision.
        used = _offers[name] = stamp, "", expires
        return used


def forget(name):
    """No answerable dialog is up, so an identical later one is a new request."""
    with _lock:
        _offers.pop(name, None)


def release(name, used):
    with _lock:
        if _offers.get(name) is used:
            del _offers[name]


def _fingerprint(info, prompt):
    return turns._hash(info["target"], info.get("_tool_version"), prompt.dialog)


def describe(name, info, lines):
    prompt = codex_state.command_approval(lines)
    preview = dict(command=prompt.command, reason=prompt.reason) if prompt else None
    if prompt and prompt.kind == "mcp":
        preview.update(kind=prompt.kind, shortened=prompt.shortened)
    # The CLI can abbreviate argument values. Two calls may have the
    # same visible prefix, so require a transcript identity in this case.
    if not prompt or not prompt.dialog or (prompt.shortened and not info.get("_tool_version")):
        return preview
    if token := offer(name, _fingerprint(info, prompt)):
        preview["id"] = token
    return preview


def decide(name, req, state):
    pane = cli.locate(name)
    info = pane.snapshot()
    if pane.agent != "codex" or info["target"] != req.target:
        raise AnswerError(409, cli.STALE)
    prompt = codex_state.command_approval(cli.plain(pane.check()).split("\n"))
    if not prompt or not prompt.dialog:
        raise AnswerError(409, EXPIRED)
    used = consume(name, req.approval, _fingerprint(info, prompt))

    approve = req.decision == "approve_once"
    allow_key = "Enter" if prompt.kind == "mcp" else "y"
    cli.press(pane.pane, allow_key if approve else "Escape")

    def gone(screen):
        return codex_state.command_approval(screen.split("\n")) is None

    if not pane.wait(gone) or not gone(cli.plain(pane.check())):
        return {"status": "unconfirmed"}
    release(name, used)
    return {"status": "approved" if approve else "denied"}
