"""Checkout-scoped figure and table previews for both agents' console.

Paths in the API are display labels only. Reads accept an opaque item ID, look
it up in that checkout's catalogue and open each component without symlinks.
"""

from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import stat
import threading
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path

from . import artifact_history as history
from . import document_preview, turns, visualize
from .answer_source import AnswerError
from .session_create import projects_root
from .artifact_sources import (
    FILE_TYPES,
    IMAGE_TYPES,
    LINK_TYPES,
    WORKBOOKS,
    local_target,
    markdown_tables,
    table_preview,
    update_logs,
)

_SKIP = {"node_modules", "__pycache__", "venv", "env", "build", "dist", "target", "vendor",
         "cache", "site-packages", "wandb", "checkpoints", "logs"}
_OUTPUTS = {"fig", "figs", "figure", "figures", "table", "tables", "plot", "plots", "charts",
            "results", "result", "reports", "report", "output", "outputs", "artifacts", "manuscript",
            "visualizations", "visuals", "deliverables", "graphics", "그림", "표"}
_NAMED = re.compile(r"^(?:fig(?:ure)?s?|table|plot|chart|report|result|그림|표)(?:[\d_. -]|$)", re.I)
MAX_ITEMS = 2000
MAX_ENTRIES = 100_000
MAX_MD = 2 * 1024 * 1024
MAX_DOWNLOAD = 64 * 1024 * 1024
_DOWNLOAD_ONLY = {"hwpx", "hwp", "docx", "doc", "pptx", "ppt", "odt", "ods", "odp", "zip"}
_ATTACHMENTS = _DOWNLOAD_ONLY | FILE_TYPES | {"markdown"}
# Shared deliverables can be linked by title in a different checkout's
# recorded answer. Only consider a project's designated output directories.
_SHARED_OUTPUTS = {"work", "outputs", "results", "reports", "artifacts", "deliverables"}
RECENT_SECONDS = 300
RECENT_FILES = 8
RECENT_BYTES = 8 * 1024 * 1024
_NOT_FOUND = "자료를 찾을 수 없습니다"
_DOCUMENT_POLICY = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                    "img-src data: blob:; font-src data:; connect-src 'none'; frame-src 'none'; "
                    "form-action 'none'; base-uri 'none'")
_HTML_PREFIX = ('<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
                f'<meta http-equiv="Content-Security-Policy" content="{_DOCUMENT_POLICY}">')


class _AnswerLinks(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = {}
        self.current = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "a" and len(self.links) < 128:
            href = dict(attrs).get("href")
            if href and not href.lower().startswith(("https:", "http:")):
                self.current = href
                self.links.setdefault(href, False)

    def handle_data(self, data):
        if self.current and re.search(r"다운로드|(?:파일\s*)?받기|\bdownload\b", data, re.I):
            self.links[self.current] = True

    def handle_endtag(self, tag):
        if tag == "a":
            self.current = None


def _key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:24]


def _allowed(part: str) -> bool:
    return (not part.startswith(".") and part.lower() not in _SKIP
            and not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in part))


@contextmanager
def _file(root: Path, rel: Path):
    """Check every parent at open time too: the file may have moved since listing."""
    if rel.is_absolute() or not rel.parts or not all(_allowed(part) for part in rel.parts):
        raise AnswerError(404, _NOT_FOUND)
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for folder in rel.parts[:-1]:
                child = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            with os.fdopen(os.open(rel.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                   dir_fd=fd), "rb") as fh:
                info = os.fstat(fh.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise AnswerError(404, _NOT_FOUND)
                yield fh, info
        finally:
            os.close(fd)
    except (OSError, ValueError) as exc:
        raise AnswerError(404, _NOT_FOUND) from exc


def _read(root: Path, rel: Path, version: str, limit=history.MAX_FILE) -> bytes:
    with _file(root, rel) as (fh, info):
        if _version(info) != version:
            raise AnswerError(409, "파일이 바뀌었습니다. 목록을 갱신해 주세요.")
        if info.st_size <= limit:
            data = fh.read(limit + 1)
            if _version(os.fstat(fh.fileno())) != version:
                raise AnswerError(409, "파일을 저장하는 중입니다. 잠시 후 다시 확인하세요.")
            if len(data) <= limit:
                return data
    action = "다운로드" if limit == MAX_DOWNLOAD else "미리보기"
    raise AnswerError(413, f"파일이 {action} 한도인 {limit // (1024 * 1024)} MiB를 초과합니다.")


def _version(info):
    return _key(f"{info.st_ino}:{info.st_mtime_ns}:{info.st_ctime_ns}:{info.st_size}")


def _report_tables(file_id, text):
    """Preserve identity when another section moves or a table is inserted."""
    seen = Counter()
    for title, data in markdown_tables(text):
        signature = (file_id, title, tuple(data["rows"][0]))
        seen[signature] += 1
        yield _key(repr((signature, seen[signature]))), title, data


@dataclass
class Item:
    id: str
    title: str
    format: str
    modified: float
    version: str
    source: str = "file"
    path: str = ""
    table: dict | None = None
    size: int = 0

    def public(self):
        kind = "figure" if self.format in IMAGE_TYPES or self.format == "visualize" else "table"
        if self.format in ("pdf", "html", "markdown"):
            kind = "document"
        return {"id": self.id, "kind": kind, "title": self.title, "source": self.source,
                "format": self.format, "path": self.path, "modified": self.modified,
                "version": self.version}


def _document(root, rel, info):
    ext = rel.suffix[1:].lower()
    fmt = {"md": "markdown", "htm": "html"}.get(ext, ext)
    return Item(_key(str(root / rel)), rel.name, fmt, info.st_mtime, _version(info),
                path=str(rel), size=info.st_size)


def _unavailable(exc):
    if isinstance(exc.__cause__, FileNotFoundError):
        return "파일을 찾을 수 없습니다. 이동하거나 삭제했는지 확인하세요."
    if isinstance(exc.__cause__, PermissionError):
        return "서버에 파일 읽기 권한이 없습니다."
    return "숨김 경로, 심볼릭 링크 또는 일반 파일이 아닌 경로입니다."


class Library:
    def __init__(self, root: Path, state_dir: str):
        self.root = root
        self.state_dir = state_dir
        self.lock = threading.Lock()
        self.link_lock = threading.Lock()
        self.linked = {}
        self.logs = {}
        self.documents = {}
        self.items = {}
        self.limited = False
        self.directories = {}
        self.candidates = []
        self.tree_limited = False

    def _attachments(self, links, turn, issues=None):
        """Only attachments in this exact answer qualify. Never index or snapshot them."""
        for href, download in links.items():
            if local_target(self.root, href):
                continue
            base = self.root
            target = local_target(base, href, _DOWNLOAD_ONLY)
            if not target and href.startswith("/"):
                for base in (projects_root(), Path.home() / "Downloads"):
                    target = local_target(base, href, _ATTACHMENTS)
                    if target:
                        parts = target[0].parts
                        if not download and (base != projects_root() or len(parts) < 3
                                             or parts[1] not in _SHARED_OUTPUTS):
                            target = None
                        break
            if not target:
                continue
            rel, fragment = target
            try:
                with _file(base, rel) as (_, info):
                    item = _document(base, rel, info)
            except AnswerError as exc:
                if issues is not None:
                    issues[href] = _unavailable(exc)
                continue
            item.id = _key(f"{self.root}:{turn}:{base / rel}:{item.version}")
            save = download or item.format in _DOWNLOAD_ONLY or item.size > history.MAX_FILE
            yield href, base, item, fragment, save

    def answer_links(self, html: str, turn="", issues=None):
        """Register only verified answer targets, even while old logs are still indexing."""
        links = _AnswerLinks(html).links
        files, linked = {}, {}
        if turn:
            for href, _, item, fragment, save in self._attachments(links, turn, issues):
                if save:
                    files[href] = {"id": item.id, "turn": turn, "title": item.title, "download": True}
                else:
                    files[href] = {**item.public(), "turn": turn, "fragment": fragment}
        for href in links:
            target = local_target(self.root, href)
            if not target:
                if issues is not None and href not in files:
                    issues.setdefault(href, "허용된 자료 폴더 밖의 경로입니다." if href.startswith("/")
                                      else "이 파일 형식이나 경로는 지원하지 않습니다.")
                continue
            rel, fragment = target
            try:
                with _file(self.root, rel) as (_, info):
                    item = _document(self.root, rel, info)
            except AnswerError as exc:
                if issues is not None:
                    issues[href] = _unavailable(exc)
                continue
            linked[item.id] = item
            files[href] = item.public()
            if fragment:
                files[href]["fragment"] = fragment
        with self.link_lock:
            for uid, item in linked.items():
                self.linked.pop(uid, None)
                self.linked[uid] = item
            while len(self.linked) > MAX_ITEMS:
                self.linked.pop(next(iter(self.linked)))
        return files

    def _resolve(self, uid, revision, turn, html, *, preview=False):
        """Recheck the source answer and version on every page, sheet and download."""
        if not turn:
            return self.root, self._item(uid)
        if not revision:
            for _, base, item, _, save in self._attachments(_AnswerLinks(html).links, turn):
                if item.id == uid and not (preview and save):
                    return base, item
        raise AnswerError(404, _NOT_FOUND)

    def download(self, uid: str, revision: str, turn="", html=""):
        base, item = self._resolve(uid, revision, turn, html)
        if not item.path:
            raise AnswerError(404, _NOT_FOUND)
        rel = Path(item.path)
        if revision:
            data = history.read_revision(self.root, self.state_dir, _key(str(self.root / rel)),
                                         item.path, revision)
        else:
            data = _read(base, rel, item.version, MAX_DOWNLOAD)
        return rel.name, data

    def _tree_unchanged(self):
        try:
            return self.directories and all(
                os.lstat(folder).st_ctime_ns == changed
                for folder, changed in self.directories.items())
        except OSError:
            return False

    def _discover(self):
        # Directory changes invalidate the names. The files themselves may
        # have been edited in place, so _files still stats them every poll.
        self.directories.clear()
        self.candidates.clear()
        count = 0
        for folder, dirs, files in os.walk(self.root):
            try:
                self.directories[folder] = os.lstat(folder).st_ctime_ns
            except OSError:
                continue
            parent = Path(folder).relative_to(self.root)
            dirs[:] = sorted((d for d in dirs if _allowed(d)),
                             key=lambda d: (d.lower() not in _OUTPUTS, d))
            output = any(d.lower() in _OUTPUTS for d in parent.parts)
            for name in files:
                count += 1
                if count > MAX_ENTRIES:
                    return True
                ext = name.rpartition(".")[2].lower()
                if ext not in LINK_TYPES or not _allowed(name):
                    continue
                output_file = ext in FILE_TYPES and (
                    output or bool(_NAMED.match(name)) or (not parent.parts and ext != "md"))
                self.candidates.append((parent / name, ext, output_file))
        return False

    def _files(self, links):
        # A figure link may name a file outside the usual output folders.
        # Never walk a path from a message or accept an unreferenced HTML page.
        if not self._tree_unchanged():
            self.tree_limited = self._discover()
        self.limited = self.tree_limited
        for rel, ext, output in self.candidates:
            path = self.root / rel
            ref = links.get(path)
            if not (output or ref):
                continue
            if ext == "html" and ref[0] is not None:
                ext = "visualize"
            try:
                info = path.lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_size:
                yield rel, info, ext, ref

    def _observe_recent(self, candidates):
        """A run can write a plot and a table together. Capture both even
        when only the newest is on screen. Never backfill the whole project."""
        cutoff = time.time() - RECENT_SECONDS
        left, budget = RECENT_FILES, RECENT_BYTES
        for item in candidates:
            if item.modified < cutoff or not left:
                break
            if not item.path or item.size > budget or item.format in ("md", "visualize", "html", "markdown"):
                continue
            old = self.items.get(item.id)
            if old and old.version == item.version:
                continue
            left -= 1
            budget -= item.size
            try:
                data = _read(self.root, Path(item.path), item.version)
            except AnswerError:
                continue
            if not history.remember(self.state_dir, item.id, item.modified, data):
                break

    def _collect(self):
        items = []
        with self.link_lock:
            registered = self.linked.copy()
        links = {self.root / item.path: (None, 0, "file") for item in registered.values()}
        self.limited = False
        more = update_logs(self.root, self.logs)
        for log_path, log in self.logs.items():
            for key, ts, title, data in log.tables:
                uid = _key(f"{self.root}:{log_path}:{key}")
                items.append(Item(uid, title, "md", ts, uid, log.agent, table=data))
            for path, (title, ts) in log.links.items():
                if path not in links or ts > links[path][1]:
                    links[path] = title, ts, log.agent

        docs = {}
        for rel, info, ext, ref in self._files(links):
            item = _document(self.root, rel, info)
            if ext == "visualize":
                item.title, item.format, item.source = ref[0] or rel.name, ext, ref[2]
            if ext != "md" or ref:
                items.append(item)
            if ext == "md":
                version, file_id = item.version, item.id
                if info.st_size > MAX_MD:
                    self.limited = True
                    continue
                if (rel, version) in self.documents:
                    tables = self.documents[rel, version]
                else:
                    try:
                        text = _read(self.root, rel, version, MAX_MD).decode("utf-8-sig")
                    except (AnswerError, UnicodeError):
                        continue
                    # Only the index stays in memory. Parse cells on preview.
                    tables = [(uid, title) for uid, title, _ in _report_tables(file_id, text)]
                docs[rel, version] = tables
                for uid, title in tables:
                    items.append(Item(uid, title, ext, info.st_mtime, version, path=str(rel)))
        self.documents = docs
        items.sort(key=lambda x: x.modified, reverse=True)
        self.limited |= len(items) > MAX_ITEMS
        self._observe_recent(items[:MAX_ITEMS])
        self.items = {item.id: item for item in items[:MAX_ITEMS]}
        with self.link_lock:
            for uid, old in registered.items():
                if self.linked.get(uid) is old and uid in self.items:
                    self.linked[uid] = self.items[uid]
        return more

    def listing(self, since: str):
        with self.lock:
            more = self._collect()
            fingerprint = _key(str((self.limited, more, [(x.id, x.version, x.title) for x in self.items.values()])))
            if fingerprint == since:
                return {"unchanged": True}
            workspace = self.root.name
            if self.root.parent.name == "worktrees" and self.root.parent.parent.name == ".claude":
                workspace = self.root.parents[2].name + " ⎇ " + workspace
            return {"workspace": workspace, "items": [x.public() for x in self.items.values()],
                    "fingerprint": fingerprint, "limited": self.limited, "indexing": more}

    def _item(self, uid):
        with self.link_lock:
            if uid in self.linked:
                return self.linked[uid]
        with self.lock:
            if not self.items:
                self._collect()
            item = self.items.get(uid)
            if item is None:
                raise AnswerError(404, _NOT_FOUND)
            return item

    def versions(self, uid):
        item = self._item(uid)
        if not item.path:
            return {"versions": []}
        data = _read(self.root, Path(item.path), item.version)
        file_id = _key(str(self.root / item.path))
        return {"versions": history.versions(self.root, self.state_dir, file_id, item.path, data)}

    def preview(self, uid: str, revision: str, page=1, sheet="", turn="", html=""):
        """Return media type, content, snapshot status and PDF page count."""
        base, item = self._resolve(uid, revision, turn, html, preview=True)
        if not item.path:
            if revision:
                raise AnswerError(404, _NOT_FOUND)
            return "application/json", item.table, True, 0
        file_id = _key(str(self.root / item.path))
        if revision:
            data = history.read_revision(self.root, self.state_dir, file_id, item.path, revision)
        else:
            data = _read(base, Path(item.path), item.version)

        fmt = item.format
        pages = 0
        if fmt in IMAGE_TYPES:
            media, content = IMAGE_TYPES[fmt], data
        elif fmt == "pdf" or fmt in WORKBOOKS:
            media, content, pages = document_preview.render(data, fmt, page, sheet)
        elif fmt == "visualize":
            media, content = "text/html", visualize.render_fragment(data)
        elif fmt in ("html", "markdown"):
            try:
                text = data.decode("utf-8-sig")
            except UnicodeError as exc:
                raise AnswerError(422, "문서의 UTF-8 형식을 확인하세요.") from exc
            if fmt == "html":
                # The sandbox receives a string through postMessage, not the HTTP headers.
                media, content = "text/html", _HTML_PREFIX + text
            else:
                media, content = "application/json", {"html": turns.render(text)}
        else:
            media = "application/json"
            try:
                text = data.decode("utf-8-sig")
                if fmt == "md":
                    content = next((rows for key, _, rows in _report_tables(file_id, text)
                                    if key == uid), None)
                    if content is None:
                        raise AnswerError(404, "이 버전에 해당 표가 없습니다")
                else:
                    stream = io.StringIO(text, newline="")
                    content = table_preview(csv.reader(stream, delimiter="\t" if fmt == "tsv" else ","))
            except (UnicodeError, csv.Error) as exc:
                raise AnswerError(422, "표를 읽을 수 없습니다. UTF-8 형식을 확인하세요.") from exc
        saved = bool(turn or revision) or history.remember(self.state_dir, file_id, item.modified, data)
        return media, content, saved, pages


@lru_cache(maxsize=8)
def library(root: Path, state_dir: str) -> Library:
    return Library(root, state_dir)
