"""Codex `visualize{...}` references: find them in the rollout, render them.

Codex's `visualize` plugin has the model write an HTML fragment and name it in
its answer with `visualize{"path":"/abs/x.html"}`. The TUI cannot draw it, so
the console does: the reference survives in the rollout, and the plugin's own
render.py turns the fragment into a standalone page.

The client never supplies a path. Every request re-derives the allowed set
from the session's rollout, so an id that is not named there is a 404.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional

from .answer_source import AnswerError, _rows, codex_rollouts

PLUGIN_ROOT = os.path.expanduser(
    "~/.codex/plugins/cache/openai-curated-remote/visualize")
CACHE_DIR = os.path.expanduser(
    os.environ.get("CTB_VIS_CACHE", "~/.cache/ctb-dashboard/vis"))
RENDER_TIMEOUT_S = 10

# Codex writes \ue200visualize\ue202{...}\ue201 (private-use markers); a hand-typed
# reference may have plain whitespace instead.
_REF = re.compile(r'visualize[\s\ue200-\ue2ff]*(\{[^{}\n]*\})')
_ID = re.compile(r"^[0-9a-f]{12}$")


def ref_id(path: str) -> str:
    return hashlib.sha1(path.encode("utf-8")).hexdigest()[:12]


def find_render_script() -> Optional[str]:
    """render.py of the highest installed plugin version, or None."""
    try:
        versions = os.listdir(PLUGIN_ROOT)
    except OSError:
        return None
    versions.sort(key=lambda v: [int(n) for n in re.findall(r"\d+", v)])
    for v in reversed(versions):
        script = os.path.join(PLUGIN_ROOT, v, "skills", "visualize", "scripts", "render.py")
        if os.path.isfile(script):
            return script
    return None


def references(text: str):
    """Yield reference specs. Callers authorize the path in their own scope."""
    for match in _REF.finditer(text):
        try:
            spec = json.loads(match[1])
        except ValueError:
            continue
        path = spec.get("path") if isinstance(spec, dict) else None
        if isinstance(path, str) and path.endswith(".html") and os.path.isabs(path):
            yield spec


def refs_from_lines(lines) -> List[dict]:
    """Visualization references in assistant messages, oldest first.

    Only `response_item` messages count: the same text is echoed into event
    rows and compaction summaries, which would list each reference twice.
    """
    out: List[dict] = []
    for r in _rows(lines):
        p = r.get("payload") or {}
        if r.get("type") != "response_item" or p.get("type") != "message" \
                or p.get("role") != "assistant":
            continue
        for part in p.get("content") or ():
            text = part.get("text") if isinstance(part, dict) else None
            for spec in references(text or ""):
                path = spec["path"]
                if not os.path.isfile(path):
                    continue
                out.append({"id": ref_id(path), "path": path,
                            "title": str(spec.get("title") or ""),
                            "mode": str(spec.get("mode") or ""),
                            "_ts": str(r.get("timestamp") or "")})
    return out


def _lines_naming_visualize(path: str) -> List[str]:
    """Whole-file scan, parsing only lines that mention `visualize`.

    Not the answer reader's 8MB tail: a busy session writes that in a few
    hours, and a picture still on screen can be older. A byte test per line
    keeps a 30MB rollout to tens of milliseconds.
    """
    out: List[str] = []
    try:
        with open(path, "rb") as f:
            for raw in f:
                if b"visualize" in raw:
                    out.append(raw.decode("utf-8", "replace"))
    except OSError:
        pass
    return out


def list_visualizations(name: str) -> List[dict]:
    """References from every rollout the session's Codex holds, in time order.

    The main thread's rollout is not always the newest-modified one (its
    sub-agents write their own), so all of them are read and merged.
    """
    refs: List[dict] = []
    for path in codex_rollouts(name):
        refs.extend(refs_from_lines(_lines_naming_visualize(path)))
    refs.sort(key=lambda r: r["_ts"])   # stable: same-time refs keep file order
    for r in refs:
        del r["_ts"]
    return refs


def render(name: str, vid: str) -> str:
    """Path of the rendered page for a reference this session's rollout names."""
    ref = next((r for r in list_visualizations(name) if r["id"] == vid), None) \
        if _ID.match(vid) else None
    if ref is None:
        raise AnswerError(404, "이 세션에서 만든 시각화가 아닙니다")
    mtime = os.stat(ref["path"]).st_mtime_ns
    out = os.path.join(CACHE_DIR, f"{vid}-{mtime}.html")
    if os.path.isfile(out):
        return out
    os.makedirs(CACHE_DIR, exist_ok=True)
    tmp = f"{out}.{os.getpid()}.tmp"
    _run_renderer(ref["path"], tmp)
    os.replace(tmp, out)
    for f in os.listdir(CACHE_DIR):
        if f.startswith(vid + "-") and f != os.path.basename(out):
            _unlink(os.path.join(CACHE_DIR, f))
    return out


def render_fragment(content: bytes) -> bytes:
    """Render the bytes the library validated, including a historical version."""
    with tempfile.TemporaryDirectory() as folder:
        src, out = Path(folder) / "fragment.html", Path(folder) / "rendered.html"
        src.write_bytes(content)
        _run_renderer(str(src), str(out))
        return out.read_bytes()


def _run_renderer(source: str, tmp: str) -> None:
    script = find_render_script()
    if script is None:
        raise AnswerError(404, "Codex visualize 플러그인이 설치되어 있지 않습니다")
    try:
        proc = subprocess.run(
            [sys.executable, script, source, tmp],
            capture_output=True, timeout=RENDER_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        _unlink(tmp)
        raise AnswerError(502, "시각화를 그리는 데 시간이 너무 오래 걸렸습니다")
    if proc.returncode != 0 or not os.path.isfile(tmp):
        _unlink(tmp)
        raise AnswerError(502, "시각화를 그리지 못했습니다")


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass
