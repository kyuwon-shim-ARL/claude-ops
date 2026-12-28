"""Read tables and figure references from a checkout's assistant messages.

Read only complete JSONL records. A long-running Codex session appends many
megabytes of tool output; keep the byte cursor and the extracted results, never
the conversations. The working directory in each log is authoritative.
"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import visualize

MAX_ROWS = 500
MAX_COLS = 60
MAX_CELL = 4000
MAX_TEXT = 512 * 1024
MAX_RECORD = 2 * 1024 * 1024
READ_BUDGET = 64 * 1024 * 1024
IMAGE_TYPES = {"png": "image/png", "jpeg": "image/jpeg", "jpg": "image/jpeg",
               "gif": "image/gif", "webp": "image/webp", "svg": "image/svg+xml"}
WORKBOOKS = {"xlsx", "xls", "xlsm", "xlsb"}
FILE_TYPES = {*IMAGE_TYPES, *WORKBOOKS, "pdf", "csv", "tsv", "md"}
LINK_TYPES = FILE_TYPES | {"html", "htm", "markdown"}
_LINK = re.compile(r"\]\(\s*<?([^()<>\n]+?)>?\s*\)")
_FENCE = re.compile(r"^ {0,3}([\x60]{3,}|~{3,})")
_SEPARATOR = re.compile(r"\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?")
_CELL = re.compile(r"\\\||\x60[^\x60]*\x60|[^|\x60\\]+|[\\\x60]|\|")
_MARKS = re.compile(r"(\*\*|__|\x60)(.+?)\1")


def local_path(href: str) -> tuple[Path, str] | None:
    """Decode a local reference exactly once. Never resolve symlinks or ~other."""
    if (not href or len(href) > 4096 or href.startswith("//")
            or any(ord(c) < 32 or ord(c) == 127 for c in href)):
        return None
    try:
        url = urlsplit(href)
        if url.netloc or (url.scheme and not href.startswith(("file:///", "sandbox:/"))):
            return None
        path = unquote(url.path, errors="strict")
        if (not path or path.startswith("//") or path.endswith("/") or "\\" in path
                or re.search(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]|%[a-fA-F0-9]{2}", path)
                or re.search(r"%(?![a-fA-F0-9]{2})", url.path)):
            return None
        if path.startswith("~"):
            if not path.startswith("~/") or path.startswith("~//"):
                return None
            path = Path.home() / path[2:]
        path = Path(path)
        if ".." in path.parts:
            return None
        return path, unquote(url.fragment, errors="strict")
    except ValueError:
        return None


def local_target(root: Path, href: str, types=LINK_TYPES) -> tuple[Path, str] | None:
    """Keep ordinary links and transcript indexing inside the current checkout."""
    ref = local_path(href)
    if not ref:
        return None
    path, fragment = ref
    path = root / path
    if path.is_relative_to(root) and path.suffix[1:].lower() in types:
        return path.relative_to(root), fragment
    return None


def table_preview(rows):
    """Bound the DOM and response size. Strings retain precision and leading zeros."""
    out = []
    clipped = False
    left = MAX_TEXT
    for row in rows:
        if not row:
            continue
        if len(out) == MAX_ROWS or left <= 0:
            clipped = True
            break
        if len(row) > MAX_COLS:
            clipped = True
        cells = []
        for cell in row[:MAX_COLS]:
            if len(cell) > MAX_CELL:
                cell = cell[:MAX_CELL] + "…"
                clipped = True
            left -= len(cell)
            cells.append(cell)
        out.append(cells)
    return {"rows": out, "truncated": clipped}


def _cells(line):
    # A literal pipe in a code span or escaped with a backslash is data.
    raw = line.strip().removeprefix("|")
    if raw.endswith("|") and not raw.endswith("\\|"):
        raw = raw[:-1]
    cells = [""]
    for piece in _CELL.findall(raw):
        if piece == "|":
            cells.append("")
        else:
            cells[-1] += piece.replace("\\|", "|")
    return [_MARKS.sub(r"\2", c.strip()) for c in cells]


def markdown_tables(text: str):
    """Yield (caption, preview) for Markdown pipe tables outside code fences."""
    lines = text.splitlines()
    i, fence, caption = 0, "", ""
    while i + 1 < len(lines):
        line = lines[i].strip()
        mark = _FENCE.match(lines[i])
        if mark:
            if not fence:
                fence = mark[1]
            elif mark[1].startswith(fence):
                fence = ""
            i += 1
            continue
        if fence or lines[i].startswith("    "):
            i += 1
            continue
        if "|" not in line or not _SEPARATOR.fullmatch(lines[i + 1].strip()):
            if line and "|" not in line and len(line) <= 100:
                caption = line.strip("# *:\x60")
            i += 1
            continue
        header = _cells(line)
        if len(header) != len(_cells(lines[i + 1])):
            i += 1
            continue
        start = i
        i += 2
        while i < len(lines) and "|" in lines[i] and not _FENCE.match(lines[i]):
            i += 1
        if i == start + 2:
            continue
        rows = (_cells(lines[j]) for j in range(start, i) if j != start + 1)
        yield caption or " · ".join(header)[:90] or "표", table_preview(rows)
        caption = ""


@lru_cache(maxsize=10000)
def _codex_session(path: Path, inode: int) -> tuple[str, str]:
    """The first record is immutable for the life of a rollout."""
    with path.open("rb") as stream:
        row = json.loads(stream.readline(MAX_RECORD))
    meta = row.get("payload") or {}
    source = meta.get("source")
    if row.get("type") == "session_meta" and source in ("cli", "vscode", "exec"):
        return meta.get("cwd", ""), "codex-exec" if source == "exec" else "codex"
    return "", ""


def _logs(root: Path):
    cwd = str(root)
    home = Path(os.getenv("CODEX_HOME") or "~/.codex").expanduser()
    for folder, pattern in (("sessions", "*/*/*/rollout-*.jsonl"),
                            ("archived_sessions", "rollout-*.jsonl")):
        for path in (home / folder).glob(pattern):
            try:
                st = path.lstat()
                if not stat.S_ISREG(st.st_mode):
                    continue
                directory, agent = _codex_session(path, st.st_ino)
                if directory == cwd:
                    yield path, agent, st
            except (OSError, ValueError, AttributeError):
                continue
    base = Path.home() / ".claude/projects"
    # Claude versions differ in how they encode punctuation. Check each
    # message's cwd as well: two paths can share the same encoded name.
    for name in {re.sub("[^A-Za-z0-9]", "-", cwd), cwd.replace("/", "-")}:
        for path in (base / name).glob("*.jsonl"):
            try:
                st = path.lstat()
                if stat.S_ISREG(st.st_mode):
                    yield path, "claude", st
            except OSError:
                continue


def _texts(row, agent, cwd):
    if agent in ("codex", "codex-exec"):
        part = row.get("payload") or {}
        if (row.get("type") != "response_item" or part.get("type") != "message"
                or part.get("role") != "assistant"):
            return
        if agent == "codex-exec" and part.get("phase") != "final_answer":
            return
        kind = "output_text"
    else:
        if row.get("type") != "assistant" or row.get("isSidechain") or row.get("cwd") != cwd:
            return
        part = row.get("message") or {}
        kind = "text"
    content = part.get("content")
    if isinstance(content, str):
        yield content
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == kind and isinstance(block.get("text"), str):
                yield block["text"]


@dataclass
class Transcript:
    agent: str
    inode: int
    offset: int = 0
    tables: list = field(default_factory=list)
    links: dict = field(default_factory=dict)

    def add(self, raw: bytes, root: Path, offset: int):
        if b'"assistant"' not in raw or not any(k in raw for k in (b"|", b"](", b"visualize")):
            return
        row = json.loads(raw)
        for part, text in enumerate(_texts(row, self.agent, str(root))):
            stamp = row.get("timestamp") or ""
            try:
                ts = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
            except (ValueError, TypeError, OverflowError):
                ts = 0
            for index, (title, data) in enumerate(markdown_tables(text)):
                self.tables.append((f"{offset}-{part}-{index}", ts, title, data))
            for match in _LINK.finditer(text):
                target = local_target(root, match[1])
                if target:
                    self.links[root / target[0]] = (None, ts)
            if self.agent.startswith("codex") and "visualize" in text:
                for spec in visualize.references(text):
                    self.links[Path(spec["path"])] = (str(spec.get("title") or "")[:120], ts)


def update_logs(root: Path, cache: dict) -> bool:
    """Catch up in bounded batches, newest first. Return whether more remains."""
    logs = sorted(_logs(root), key=lambda x: x[2].st_mtime_ns, reverse=True)
    for gone in cache.keys() - {x[0] for x in logs}:
        del cache[gone]
    left = READ_BUDGET
    for path, agent, st in logs:
        log = cache.get(path)
        if log is None or log.inode != st.st_ino or log.offset > st.st_size:
            log = cache[path] = Transcript(agent, st.st_ino)
        if log.offset == st.st_size:
            continue
        try:
            with path.open("rb") as stream:
                stream.seek(log.offset)
                while stream.tell() < st.st_size:
                    if left <= 0:
                        return True
                    raw = stream.readline(MAX_RECORD)
                    oversized = len(raw) == MAX_RECORD
                    while raw and not raw.endswith(b"\n"):
                        if len(raw) < MAX_RECORD:
                            break
                        raw = stream.readline(MAX_RECORD)
                    if not raw.endswith(b"\n"):
                        break  # Incomplete write. Resume at its start on the next poll.
                    start = log.offset
                    log.offset = stream.tell()
                    left -= log.offset - start
                    if not oversized:
                        try:
                            log.add(raw, root, start)
                        except (ValueError, TypeError, AttributeError, RecursionError):
                            continue
        except OSError:
            continue
    return False
