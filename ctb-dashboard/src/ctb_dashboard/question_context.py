"""Plan a private, per-result question and bind its references to the exact input.

The browser may name saved exchanges and character ranges, never supply their
contents. The same assembly runs for preview and inside the send reservation.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import os
import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime, timezone
from typing import Literal

import regex
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import question_store as store
from . import turns
from .answer_source import AnswerError

EXTRA = 12_000
RECENT = 3
CHANGED = "보낼 자료가 바뀌었습니다. 새 미리보기를 확인한 뒤 다시 보내세요."
UNAVAILABLE = "이 결과에서 원문을 확인할 수 없습니다. 자료를 다시 선택하세요."
# The reader has no continuous worktree history. A match on a pane, folder
# name or two path samples is not proof of continuity between two turns.
SCOPE_NOTE = (
    "같은 결과의 문답만 검색합니다. 다른 요청은 당시 작업 위치의 연속성을 확인할 수 없어 제외했습니다."
)


def stopped_providers():
    names = {x.strip().lower() for x in os.environ.get("CTB_QUESTION_CONTEXT_DISABLED", "").split(",")}
    return [p for p in ("claude", "codex") if p in names or "all" in names]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Pin(Strict):
    id: int = Field(ge=1, le=2**63 - 1)
    start: int = Field(default=0, ge=0, le=32100)
    end: int | None = Field(default=None, gt=0, le=32100)

    @model_validator(mode="after")
    def order(self):
        if self.end is not None and self.end <= self.start:
            raise ValueError("빈 범위는 선택할 수 없습니다.")
        return self


class Selection(Strict):
    include: bool = True
    extend: bool = False
    only_pins: bool = False
    pins: list[Pin] = Field(default_factory=list, max_length=32)
    allow_generation: int | None = Field(default=None, ge=0, le=2**63 - 1)

    @model_validator(mode="after")
    def consistent(self):
        if self.only_pins and (not self.pins or self.extend):
            raise ValueError("직접 고른 문답만 보낼 수 있습니다.")
        if not self.include and (self.extend or self.pins):
            raise ValueError("문답 포함을 먼저 켜세요.")
        return self


class Preview(Strict):
    version: str = Field(pattern=r"^[a-f0-9]{24}$")
    provider: Literal["codex", "claude"]
    model: str = Field(default="", max_length=64)
    effort: str = Field(default="", pattern=r"^[a-z]{0,16}$")
    excerpt: str = Field(default="", max_length=2000)
    selection: Selection = Field(default_factory=Selection)


class Dispatch(Strict):
    selection: Selection
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    send_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    confirmed: bool = False


def _digest(data):
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _ranges(answer, pins):
    """Code point offsets, left-inclusive. Merge overlap before budgeting."""
    spans = []
    for p in sorted(pins, key=lambda x: x.start):
        end = p.end if p.end is not None else len(answer)
        if not 0 <= p.start < end <= len(answer):
            raise AnswerError(422, "선택한 구간이 원문 범위를 벗어났습니다.")
        if spans and p.start <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([p.start, end])
    if spans != [[0, len(answer)]] and (not answer.isascii() or "\r" in answer):
        bounds = [0, *(m.end() for m in regex.finditer(r"\X", answer))]
        for span in spans:
            span[0] = bounds[bisect_left(bounds, span[0])]
            span[1] = bounds[bisect_right(bounds, span[1]) - 1]
            if span[0] >= span[1]:
                raise AnswerError(422, "글자 단위로 선택하세요.")
    return spans


def _entry(db, name, uid, key):
    row = (
        db
        and db.execute(
            """SELECT * FROM exchanges WHERE id=? AND session=?
                               AND turn=? AND archived=0""",
            (key, name, uid),
        ).fetchone()
    )
    if not row:
        raise AnswerError(409, UNAVAILABLE)
    return row


def _restricted(row, plan):
    return bool(
        row["restricted"]
        or row["import_key"]
        or row["provider"] != plan.provider
        or row["version"] != plan.version
    )


def _choose(db, name, uid, plan, summary):
    """Reserve explicit selections first. Never split a question from its quote."""
    sel = plan.selection
    if sel.include and plan.provider in stopped_providers():
        raise AnswerError(409, "이 공급자의 문답 연결이 중지됐습니다. 새로고침 후 현재 결과만 질문하세요.")
    generation = summary.get("generation", 0)
    if sel.allow_generation is not None and sel.allow_generation != generation:
        raise AnswerError(409, CHANGED)
    needs_opt_in = bool(summary.get("locked") and sel.allow_generation != generation)
    pins = defaultdict(list)
    for pin in sel.pins:
        pins[pin.id].append(pin)
    picked = {}
    used = 0
    confirm = False
    for key, parts in pins.items():
        row = _entry(db, name, uid, key)
        if row["version"] != plan.version:
            raise AnswerError(409, "이전 판본의 문답은 열람만 할 수 있습니다.")
        cuts = _ranges(row["answer"], parts)
        used += len(row["question"]) + len(row["excerpt"]) + sum(b - a for a, b in cuts)
        if used > EXTRA:
            raise AnswerError(422, "직접 선택한 자료가 12,000자를 넘습니다. 답변에서 필요한 구간만 고르세요.")
        picked[key] = (row, cuts, True)
        confirm |= _restricted(row, plan) or needs_opt_in

    reason = ""
    if sel.only_pins:
        return picked, used, confirm, "직접 고른 문답만 포함했습니다.", needs_opt_in
    if not sel.include or not summary.get("count"):
        return picked, used, confirm, reason, needs_opt_in
    recent = db.execute(
        """SELECT * FROM exchanges WHERE session=? AND turn=? AND archived=0
                           ORDER BY id DESC LIMIT ?""",
        (name, uid, RECENT),
    ).fetchall()
    if needs_opt_in or any(_restricted(row, plan) for row in recent):
        reason = (
            "복원된 문답은 다시 허용해야 합니다."
            if needs_opt_in
            else "최근에 직접 선택이 필요한 문답이 있어 자동 포함을 멈췄습니다."
        )
        return picked, used, confirm, reason, True
    for row in recent:
        if row["id"] in picked:
            continue
        quote = len(row["excerpt"])
        if quote and not sel.extend:
            reason = "이전 인용이 필요한 문답은 ‘더 잇기’를 켜면 함께 보냅니다."
            continue
        if used + quote > EXTRA:
            reason = "인용을 온전히 보낼 수 없어 해당 문답을 제외했습니다."
            break
        used += quote
        picked[row["id"]] = (row, turns.excerpt_ranges(row["answer"], 6000), False)
    if sel.extend and not reason:
        # The loaded browser page does not determine which exchanges are eligible.
        older = db.execute(
            """SELECT * FROM exchanges WHERE session=? AND turn=? AND archived=0
                              AND id<? ORDER BY id DESC""",
            (name, uid, recent[-1]["id"]),
        )
        for row in older:
            if row["id"] in picked:
                continue
            if _restricted(row, plan):
                reason = "직접 선택이 필요한 이전 문답에서 멈췄습니다."
                break
            size = sum(len(row[k]) for k in ("question", "excerpt", "answer"))
            if used + size > EXTRA:
                reason = "추가 원문 한도에 닿았습니다. 필요한 문답은 직접 고르세요."
                break
            used += size
            picked[row["id"]] = (row, [[0, len(row["answer"])]], False)
    return picked, used, confirm, reason, False


def _when(iso):
    try:
        value = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (ValueError, AttributeError, OverflowError):
        pass
    return "시각 미상"


def _source_hash(current, version, field, raw, row):
    author = (
        None
        if row is None
        else [row["id"], row["provider"], row["created"], bool(row["import_key"]), row["version"]]
    )
    return _digest([current["thread"], version, field, author, raw])


def _assemble(db, name, uid, plan, current):
    summary = store._summaries(db, name, uid).get(uid, {})
    generation = summary.get("generation", 0)
    picked, used, confirm, reason, paused = _choose(db, name, uid, plan, summary)
    target = name.split("_", 1)[0]
    confirm |= bool(picked) and plan.provider != target
    sources = []
    history = []

    def add(field, label, raw, ranges=None, row=None):
        if not raw:
            return ""
        spans = ranges if ranges is not None else [[0, len(raw)]]
        text = turns.join_ranges(raw, spans)
        sources.append(
            {
                "id": f"S{len(sources) + 1}",
                "label": label,
                "field": field,
                "entry": row["id"] if row else None,
                "ranges": spans,
                "shortened": spans != [[0, len(raw)]],
                "text": text,
                "hash": _source_hash(current, plan.version, field, raw, row),
            }
        )
        return text

    request, answer = current["request"], current["answer"]
    request_label = "현재 요청 · 사용자 · 시작 " + _when(current["request_time"])
    answer_label = f"현재 결과 · {target.title()} 답변 · " + _when(current["answer_time"])
    data = {
        "request": add("request", request_label, request, turns.excerpt_ranges(request, 6000)),
        "answer": add("answer", answer_label, answer, turns.excerpt_ranges(answer, 18000)),
        "excerpt": add("excerpt", "현재 인용 · 사용자 제공", plan.excerpt),
        "history": history,
    }
    for key, (row, cuts, direct) in sorted(picked.items()):
        path = f"history.{len(history)}."
        tag = f"문답 {key}" + (" · 직접 선택" if direct else "")
        if row["import_key"]:
            tag += " · 복구, 시각 미상"
        elif row["created"]:
            tag += " · 저장 " + _when(row["created"])
        pair = {"question": add(path + "question", tag + " · 사용자 질문", row["question"], row=row)}
        if row["excerpt"]:
            pair["excerpt"] = add(path + "excerpt", tag + " · 사용자 인용", row["excerpt"], row=row)
        pair["answer"] = add(
            path + "answer", tag + " · " + row["provider"].title() + " 답변", row["answer"], cuts, row
        )
        history.append(pair)

    manifest = [{k: v for k, v in s.items() if k != "text"} for s in sources]
    data["sources"] = [{k: source[k] for k in ("id", "label", "field", "shortened")} for source in sources]
    fingerprint = _digest(
        [name, uid, current["thread"], plan.model_dump(), generation, manifest, confirm, paused]
    )
    omitted = summary.get("count", 0) - len(history)
    if omitted and not reason:
        reason = "최근 문답만 포함했습니다." if plan.selection.include else "문답 포함이 꺼져 있습니다."
    view = dict(
        fingerprint=fingerprint,
        generation=generation,
        locked=bool(summary.get("locked")),
        paused=paused,
        confirm=confirm,
        included=len(history),
        omitted=omitted,
        reason=reason,
        characters=sum(b - a for s in sources for a, b in s["ranges"]),
        extra_chars=used,
        shortened=any(s["shortened"] for s in sources),
        sources=[{k: v for k, v in s.items() if k != "hash"} for s in sources],
        truncated=current["truncated"],
        scope=SCOPE_NOTE,
    )
    return view, data, manifest


def preview(state_dir, name, uid, plan):
    current = turns.question_source(name, uid, plan.version)
    with store._database(state_dir) as db:
        if db:
            db.execute("BEGIN")
        return _assemble(db, name, uid, plan, current)[0]


def _scope(req):
    return Preview(
        **req.model_dump(include={"version", "provider", "model", "effort", "excerpt"}),
        selection=req.context.selection,
    )


def _reservation(db, name, uid, token):
    if db is None:
        return None
    row = db.execute("SELECT * FROM question_dispatch WHERE send_id=?", (token,)).fetchone()
    if row and (row["session"] != name or row["turn"] != uid):
        raise AnswerError(409, "전송 번호가 일치하지 않습니다.")
    return row


def status(state_dir, name, uid, token):
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise AnswerError(422, "전송 번호를 확인하세요.")
    turns.require_turn(name, uid)
    with store._database(state_dir) as db:
        row = _reservation(db, name, uid, token)
        if not row:
            return {"state": "unknown"}
        result = {"state": row["state"], "id": row["entry"]}
        if row["entry"]:
            result["archived"] = bool(
                db.execute("SELECT archived FROM exchanges WHERE id=?", (row["entry"],)).fetchone()[0]
            )
        return result


def _claim(state_dir, name, uid, req):
    dispatch = req.context
    plan = _scope(req)
    current = turns.question_source(name, uid, plan.version)
    signature = _digest([name, uid, req.model_dump()])
    with store._database(state_dir, create=True) as db:
        db.execute("BEGIN IMMEDIATE")
        previous = _reservation(db, name, uid, dispatch.send_id)
        if previous:
            if signature != previous["fingerprint"]:
                raise AnswerError(409, "다른 내용으로 사용한 전송 번호입니다.")
            if previous["state"] != "complete":
                raise AnswerError(409, "이미 접수한 질문입니다. 전송 상태를 확인하세요.")
            item = _entry(db, name, uid, previous["entry"])
            return {"prior": {**dict(item), "sources": store.public_sources(json.loads(previous["sources"]))}}
        view, data, manifest = _assemble(db, name, uid, plan, current)
        if view["fingerprint"] != dispatch.fingerprint:
            raise AnswerError(409, CHANGED)
        if view["confirm"] and not dispatch.confirmed:
            raise AnswerError(409, "이번 전송의 수신처와 자료를 확인하세요.")
        db.execute(
            """INSERT INTO question_dispatch(send_id, session, turn, fingerprint, generation, state)
                      VALUES (?,?,?,?,?,'pending')""",
            (dispatch.send_id, name, uid, signature, view["generation"]),
        )
        data["question"] = req.question.strip()
        return {
            "input": data,
            "sources": manifest,
            "generation": view["generation"],
            "restricted": bool(plan.selection.pins or view["confirm"]),
        }


def _complete(state_dir, name, uid, req, claim, text):
    with store._database(state_dir) as db:
        if db is None:
            raise AnswerError(503, "저장된 전송 기록을 확인할 수 없습니다.")
        db.execute("BEGIN IMMEDIATE")
        previous = _reservation(db, name, uid, req.context.send_id)
        if not previous or previous["state"] != "pending":
            raise AnswerError(409, "전송 상태가 변경되었습니다.")
        now = store._summaries(db, name, uid).get(uid, {})
        late = claim["generation"] != now.get("generation", 0)
        item = store._insert(
            db,
            name,
            uid,
            req.version,
            req.provider,
            req.model,
            req.question.strip(),
            req.excerpt,
            text,
            effort=req.effort,
            restricted=claim["restricted"] or late,
            archived=late,
        )
        db.execute(
            """UPDATE question_dispatch SET state='complete',entry=?,sources=? WHERE send_id=?""",
            (item["id"], json.dumps(claim["sources"], ensure_ascii=False), req.context.send_id),
        )
        return {**item, "archived": late, "saved": True}


def run(state_dir, name, uid, req, generate):
    """Only the worker holding a committed reservation may invoke the CLI."""
    claim = _claim(state_dir, name, uid, req)
    if "prior" in claim:
        item = claim["prior"]
        return {
            **{
                k: item[k]
                for k in ("id", "answer", "provider", "effort", "model", "sources", "created", "restricted")
            },
            "saved": True,
            "send_id": req.context.send_id,
            "html": turns.render(item["answer"]),
        }
    try:
        result = generate(req, claim["input"])
    except AnswerError as exc:
        # A timeout, disconnect or process crash must never be retried automatically.
        state = "uncertain" if exc.status == 504 else "failed"
        try:
            with store._database(state_dir) as db:
                if db:
                    db.execute(
                        "UPDATE question_dispatch SET state=? WHERE send_id=? AND state='pending'",
                        (state, req.context.send_id),
                    )
        except AnswerError:
            pass  # The original claim stays pending.
        raise
    result.update(
        send_id=req.context.send_id,
        sources=store.public_sources(claim["sources"]),
        restricted=claim["restricted"],
    )
    try:
        result.update(_complete(state_dir, name, uid, req, claim, result["answer"]))
    except AnswerError:
        result["saved"] = False
    return result


def source(state_dir, name, uid, entry, code):
    """Reopen a source only while both the reply and the original still resolve."""
    with store._database(state_dir) as db:
        if not db:
            raise AnswerError(404, UNAVAILABLE)
        db.execute("BEGIN")
        reply = _entry(db, name, uid, entry)
        meta = db.execute("SELECT sources FROM question_dispatch WHERE entry=?", (entry,)).fetchone()
        ref = next((s for s in json.loads(meta[0]) if s["id"] == code), None) if meta else None
        if not ref:
            raise AnswerError(404, UNAVAILABLE)
        row = None
        if ref["entry"] is not None:
            row = _entry(db, name, uid, ref["entry"])
            if row["version"] != reply["version"]:
                raise AnswerError(409, UNAVAILABLE)
            raw = row[ref["field"].rsplit(".", 1)[-1]]
        else:
            raw = reply["excerpt"] if ref["field"] == "excerpt" else None
    current = turns.question_source(name, uid, reply["version"])
    if raw is None:
        raw = current[ref["field"]]
    if _source_hash(current, reply["version"], ref["field"], raw, row) != ref["hash"]:
        raise AnswerError(409, UNAVAILABLE)
    return {
        "id": code,
        "label": ref["label"],
        "original": raw,
        "ranges": ref["ranges"],
        "text": turns.join_ranges(raw, ref["ranges"]),
        "shortened": ref["shortened"],
    }


class Search(Strict):
    version: str = Field(pattern=r"^[a-f0-9]{24}$")
    query: str = Field(default="", max_length=3000)


def _terms(text):
    words = re.findall(r"[\w]+", unicodedata.normalize("NFC", text).casefold())[:80]
    for word in words:
        if len(word) > 2:
            word = re.sub(
                r"(?<=..)(?:에서|으로|에는|까지|부터|하고|하고자|[은는이가을를와과의에])$", "", word
            )
        if len(word) > 1 or word.isnumeric():
            yield word


def search(state_dir, name, uid, body):
    """Rank local passages only. No other sessions, archived rows or AI calls."""
    current = turns.question_source(name, uid, body.version)
    query = unicodedata.normalize("NFC", body.query.strip()).casefold()
    terms = set(_terms(query))
    if query and not terms:
        terms.add(query)

    def matches(rows):
        for row in rows:
            best = None
            for part in ("question", "excerpt", "answer"):
                original = row[part]
                if not original:
                    continue
                text = unicodedata.normalize("NFC", original).casefold()
                found = [w for w in terms if w in text]
                if terms and not found:
                    continue
                score = (1000 if query and query in text else 0) + sum(min(len(w), 12) for w in found)
                if best is None or score > best[0]:
                    point = (
                        query
                        if query and query in text
                        else max(found, key=lambda t: (len(t), t), default="")
                    )
                    best = (score, part, store._snippet(original, [point] if point else [], 145))
            if best:
                score, part, snippet = best
                yield (
                    score,
                    row["id"],
                    dict(
                        id=row["id"],
                        provider=row["provider"],
                        created=row["created"],
                        imported=bool(row["import_key"]),
                        restricted=bool(row["restricted"]),
                        question=store._snippet(row["question"], [], 100),
                        match=part,
                        preview=snippet,
                    ),
                )

    items = []
    if body.query.strip():
        limit = 5
    else:
        limit = 20
    with store._database(state_dir) as db:
        if db:
            rows = db.execute(
                """SELECT * FROM exchanges WHERE session=? AND turn=? AND version=?
                                 AND archived=0 ORDER BY id DESC""",
                (name, uid, body.version),
            )
            items = [entry for _, _, entry in heapq.nlargest(limit + 1, matches(rows))]
    return {
        "items": items[:limit],
        "more": len(items) > limit,
        "scope": SCOPE_NOTE,
        "truncated": current["truncated"],
    }
