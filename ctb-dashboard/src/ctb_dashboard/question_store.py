"""Durable, per-result sidebar replies. No prompts in the audit log or checkout."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import unicodedata
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import turns as live_turns
from .answer_source import AnswerError

PAGE_SIZE = 20


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(default="", max_length=160)
    session: str | None = Field(default=None, pattern=r"^(codex|claude)_[A-Za-z0-9_.-]{1,100}$")
    before: int = Field(default=0, ge=0, le=2**63 - 1)
    archived: bool = False


class HistoryChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(pattern=r"^[a-f0-9]{24}$")
    action: Literal["archive", "restore"]
    last: int = Field(ge=1, le=2**63 - 1)
    generation: int | None = Field(default=None, ge=0, le=2**63 - 1)


@contextmanager
def _database(state_dir, *, create=False):
    """Opening an unrelated result must not create a history file."""
    folder = Path(state_dir) / "questions"
    path = folder / "history.sqlite3"
    try:
        if not create and not path.exists() and not path.is_symlink():
            yield None
            return
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = folder.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise OSError("unsafe history directory")
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(path, flags | (os.O_CREAT if create else 0), 0o600)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1 or st.st_mode & 0o077:
                raise OSError("unsafe history file")
        finally:
            os.close(fd)
        with closing(sqlite3.connect(path, timeout=4)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("""CREATE TABLE IF NOT EXISTS exchanges (
                id INTEGER PRIMARY KEY, session TEXT NOT NULL, turn TEXT NOT NULL,
                version TEXT NOT NULL, created TEXT, provider TEXT NOT NULL, model TEXT NOT NULL,
                effort TEXT NOT NULL DEFAULT '',
                question TEXT NOT NULL, excerpt TEXT NOT NULL, answer TEXT NOT NULL,
                restricted INTEGER NOT NULL DEFAULT 1,
                archived INTEGER NOT NULL DEFAULT 0, import_key TEXT UNIQUE)""")
            # Old replies have no record of the sources used to generate them.
            # Retain every row, but ask before sharing those replies again.
            def columns():
                return {r[1] for r in db.execute('PRAGMA table_info(exchanges)')}
            if not {"effort", "restricted"} <= columns():
                db.execute("BEGIN IMMEDIATE")
                existing = columns()
                if "effort" not in existing:
                    db.execute("ALTER TABLE exchanges ADD COLUMN effort TEXT NOT NULL DEFAULT ''")
                if "restricted" not in existing:
                    db.execute("ALTER TABLE exchanges ADD COLUMN restricted INTEGER NOT NULL DEFAULT 1")
                db.commit()
            db.execute("""CREATE TABLE IF NOT EXISTS conversation_state (
                session TEXT NOT NULL, turn TEXT NOT NULL, generation INTEGER NOT NULL,
                locked INTEGER NOT NULL, PRIMARY KEY(session,turn))""")
            db.execute("""CREATE TABLE IF NOT EXISTS question_dispatch (
                send_id TEXT PRIMARY KEY, session TEXT NOT NULL, turn TEXT NOT NULL,
                fingerprint TEXT NOT NULL, generation INTEGER NOT NULL,
                state TEXT NOT NULL, entry INTEGER UNIQUE, sources TEXT)""")
            db.execute("CREATE INDEX IF NOT EXISTS conversation ON exchanges(session, turn, id)")
            yield db
    except (OSError, sqlite3.Error, UnicodeError) as exc:
        raise AnswerError(503, "문답 저장소에 연결할 수 없습니다. 잠시 후 다시 시도하세요.") from exc


def _insert(db, name, uid, version, provider, model, question, excerpt, answer, import_key=None, *,
            effort="", restricted=False, archived=False):
    created = None if import_key else datetime.now(timezone.utc).isoformat()
    row = db.execute("""INSERT INTO exchanges
        (session, turn, version, created, provider, model, effort, question, excerpt, answer, import_key,
         restricted, archived) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(import_key) DO NOTHING""",
                     (name, uid, version, created, provider, model, effort, question, excerpt, answer, import_key,
                      int(restricted or bool(import_key)), int(archived)))
    return {"id": row.lastrowid, "created": created} if row.rowcount else None


def record(state_dir, name, uid, req, answer):
    # Only the actual exchange. req.history is a shortened, client-supplied
    # preview which can be empty, duplicated or from another provider.
    with _database(state_dir, create=True) as db:
        return _insert(db, name, uid, req.version, req.provider, req.model,
                       req.question.strip(), req.excerpt, answer, effort=req.effort, restricted=bool(req.history))


def recover(state_dir, name, uid, version, items):
    """Local, explicit recovery of a verified transcript. Never invokes an AI."""
    inserted = 0
    with _database(state_dir, create=True) as db:
        for i, item in enumerate(items):
            provider, model = item["provider"], item["model"]
            question, answer = item["question"], item["answer"]
            excerpt = item.get("excerpt", "")
            if (provider not in ("claude", "codex") or len(model) > 64 or not question.strip()
                    or not answer.strip() or len(question) > 3000 or len(answer) > 32100 or len(excerpt) > 2000):
                raise ValueError("invalid exchange")
            key = json.dumps([name, uid, version, i, provider, model, question, excerpt, answer])
            digest = hashlib.sha256(key.encode()).hexdigest()
            if _insert(db, name, uid, version, provider, model, question, excerpt, answer, digest):
                inserted += 1
    return inserted


def _summaries(db, name, uid=None):
    if db is None:
        return {}
    sql = """SELECT turn, max(id) AS last, count(*)-sum(archived) AS count, sum(archived) AS archived
             FROM exchanges WHERE session=?"""
    args = [name]
    if uid is not None:
        sql += " AND turn=?"
        args.append(uid)
    summaries = {row["turn"]: {k: row[k] for k in ("last", "count", "archived")}
                 for row in db.execute(sql + " GROUP BY turn", args)}
    for row in db.execute("SELECT turn,generation,locked FROM conversation_state WHERE session=?", (name,)):
        if row["turn"] in summaries:
            summaries[row["turn"]].update(generation=row["generation"], locked=bool(row["locked"]))
    return summaries


def annotate(state_dir, name, turns):
    """Include only counts in the request list so other tabs see changes on poll."""
    try:
        with _database(state_dir) as db:
            summaries = _summaries(db, name)
    except AnswerError:
        for turn in turns:
            turn["conversation"] = {"unavailable": True}
        return
    for turn in turns:
        if turn["id"] in summaries:
            turn["conversation"] = summaries[turn["id"]]


def _sources(name):
    # Match the request numbers in reading.js, including follow-up prompts.
    sources = {}
    start = 1
    followups = 0
    for turn in live_turns.listing(name)["turns"]:
        if turn["requests"][0].get("kind") == "followup":
            followups += 1
            sources[turn["id"]] = (f"후속 {followups}", "Claude 후속 답변")
            continue
        end = start + len(turn["requests"]) - 1
        number = f"#{start}" if end == start else f"#{start}–{end}"
        sources[turn["id"]] = (number, " ".join(r["text"] for r in turn["requests"]))
        start = end + 1
    return sources


def _snippet(text, words, limit):
    text = " ".join(text.split())
    folded = text.casefold()
    pos = min((i for word in words if (i := folded.find(word)) >= 0), default=0)
    # The list shows two lines, sometimes only 18 Korean characters per line.
    start = max(0, pos - 14)
    return ("…" if start else "") + text[start:start + limit] + ("…" if start + limit < len(text) else "")


def search(state_dir, body):
    words = unicodedata.normalize("NFC", body.query).casefold().split()
    where = "archived=? AND (?=0 OR id<?)"
    params = [body.archived, body.before, body.before]
    if body.session:
        where += " AND session=?"
        params.append(body.session)
    items = []
    with _database(state_dir) as db:
        if db is None:
            return {"items": [], "more": False}
        # Finish this read before resolving panes so writers are never blocked
        # on tmux or transcript I/O. A reused name alone grants no access.
        names = db.execute("SELECT DISTINCT session FROM exchanges WHERE " + where, params).fetchall()
        live = {}
        for name, in names:
            try:
                live[name] = _sources(name)
            except AnswerError:
                continue
        for row in db.execute("SELECT * FROM exchanges WHERE " + where + " ORDER BY id DESC", params):
            source = live.get(row["session"], {}).get(row["turn"])
            if not source:
                continue
            number, request = source
            question, answer, excerpt = (unicodedata.normalize("NFC", row[k]) for k in ("question", "answer", "excerpt"))
            if words:
                hay = " ".join((question, answer, excerpt, request, number, row["session"], row["provider"],
                                row["model"], row["effort"])).casefold()
                if not all(w in hay for w in words):
                    continue
            if len(items) == PAGE_SIZE:
                return {"items": items, "more": True}
            match, preview = "answer", answer
            if words and not any(w in answer.casefold() for w in words):
                if any(w in excerpt.casefold() for w in words):
                    match, preview = "excerpt", excerpt
                elif any(w in request.casefold() for w in words):
                    match, preview = "request", request
            items.append({"id": row["id"], "session": row["session"], "turn": row["turn"],
                          "number": number, "created": row["created"], "provider": row["provider"],
                          "request": _snippet(request, words, 100), "question": _snippet(question, words, 140),
                          "preview": _snippet(preview, words, 160), "match": match})
    return {"items": items, "more": False}


def exchange(state_dir, name, uid, entry, archived):
    live_turns.require_turn(name, uid)
    with _database(state_dir) as db:
        row = db and db.execute("""SELECT id, version, created, provider, model, effort, question, excerpt, answer,
                                  restricted, import_key IS NOT NULL AS imported FROM exchanges
                                  WHERE session=? AND turn=? AND id=? AND archived=?""",
                               (name, uid, entry, archived)).fetchone()
        if not row:
            raise AnswerError(404, "문답이 변경됐습니다. 다시 검색하세요.")
        return {**row, "html": live_turns.render(row["answer"])}


def page(state_dir, name, uid, *, before=0, change=None):
    with _database(state_dir) as db:
        empty = {"last": 0, "count": 0, "archived": 0}
        if db is None:
            if change:
                raise AnswerError(409, "저장된 문답을 찾지 못했습니다.")
            return {"summary": empty, "older": False, "items": []}
        db.execute("BEGIN IMMEDIATE" if change else "BEGIN")
        summary = _summaries(db, name, uid).get(uid, empty)
        if change:
            if change.generation is not None and change.generation != summary.get("generation", 0):
                raise AnswerError(409, "보관 상태가 바뀌었습니다. 다시 확인하세요.")
            if change.last != summary["last"]:
                raise AnswerError(409, "다른 화면에서 문답이 추가됐습니다. 새 문답을 확인하세요.")
            db.execute("UPDATE exchanges SET archived=? WHERE session=? AND turn=?",
                       (int(change.action == "archive"), name, uid))
            # Archive → restore can yield identical counts and last id. The
            # monotonically increasing generation also invalidates other tabs.
            db.execute("""INSERT INTO conversation_state VALUES (?,?,1,?)
                       ON CONFLICT(session,turn) DO UPDATE SET
                       generation=generation+1, locked=excluded.locked""",
                       (name, uid, int(change.action == "restore")))
            summary = _summaries(db, name, uid)[uid]
        rows = db.execute("""SELECT e.id, version, created, provider, model, effort, question, excerpt, answer,
                             restricted, import_key IS NOT NULL AS imported, d.send_id, d.sources
                             FROM exchanges e LEFT JOIN question_dispatch d ON d.entry=e.id
                             WHERE e.session=? AND e.turn=? AND archived=0 AND (?=0 OR e.id<?)
                             ORDER BY e.id DESC LIMIT ?""", (name, uid, before, before, PAGE_SIZE + 1)).fetchall()
        items = []
        for row in reversed(rows[:PAGE_SIZE]):
            item = dict(row)
            sources = item.pop("sources")
            if sources:
                item["sources"] = public_sources(json.loads(sources))
            items.append(item)
        return {"summary": summary, "older": len(rows) > PAGE_SIZE, "items": items}


def public_sources(sources):
    # Never expose storage keys, hashes or transcript locations.
    return [{k: s[k] for k in ("id", "label", "shortened")} for s in sources]
