"""The sidebar may only send the server sources that the user saw."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
from test_result_questions import BASE, chat, reply, user  # noqa: F401

from ctb_dashboard import question_store as store
from ctb_dashboard import questions, server

SESSION = "claude_test"


class Thread:
    def __init__(self, chat):  # noqa: F811
        self.client, self.url, self.original, self.recorder = chat
        self.uid = self.url.rsplit("/", 1)[1]
        self.identity = {"version": self.original["version"], "provider": "claude", "model": "sonnet"}
        self.work = Path(server._STATE_DIR)
        self.serial = 0

    def seed(self, n=1, **extra):
        ids = []
        for i in range(1, n + 1):
            args = {**self.identity, "question": f"질문 {i}", "excerpt": f"인용 {i}", **extra}
            entry = store.record(self.work, SESSION, self.uid, questions.Question(**args), f"답 {i}")
            ids.append(entry["id"])
        return ids

    def preview(self, **opts):
        payload = {**self.identity, "selection": opts}
        return self.client.post(self.url + "/context", json=payload)

    def plan(self, **opts):
        r = self.preview(**opts)
        assert r.status_code == 200, r.text[:500]
        return r.json()

    def message(self, view=None, question="근거를 알려 줘", **opts):
        if view is None:
            view = self.plan(**opts)
        self.serial += 1
        return {
            **self.identity,
            "question": question,
            "history": [],
            "context": {
                "selection": opts,
                "fingerprint": view["fingerprint"],
                "send_id": f"{self.serial:032x}",
                "confirmed": view["confirm"],
            },
        }

    def send(self, payload=None, **opts):
        return self.client.post(self.url + "/question", json=payload or self.message(**opts))

    def read(self):
        return self.client.get(self.url + "/questions").json()

    def change(self, action):
        info = self.read()["summary"]
        r = self.client.post(
            self.url + "/questions",
            json={
                "version": self.identity["version"],
                "action": action,
                "last": info["last"],
                "generation": info.get("generation", 0),
            },
        )
        assert r.status_code == 200, r.text[:100]
        return r.json()["summary"]

    def sent(self):
        return json.loads(self.recorder.read_text())["input"]


@pytest.fixture
def thread(chat):  # noqa: F811
    return Thread(chat)


def test_t01_long_history_includes_first_and_last_quotes_in_reviewed_order(thread):
    first, *_, last = thread.seed(25)
    opts = dict(include=True, extend=True, pins=[{"id": first}])
    view = thread.plan(**opts)
    assert view["included"] == 25 and view["omitted"] == 0
    assert not thread.recorder.exists()
    thread.client.get(thread.url + "/questions?before=" + str(last - 19))
    assert view == thread.plan(**opts)
    response = thread.send(thread.message(view, **opts))
    assert response.status_code == 200, response.text
    data = thread.sent()
    assert [p["excerpt"] for p in data["history"]] == [f"인용 {i}" for i in range(1, 26)]
    assert [p["answer"] for p in data["history"]] == [f"답 {i}" for i in range(1, 26)]
    assert "hidden" not in str(data) and "unrelated" not in str(data)
    assert len(view["sources"]) == 2 + 25 * 3
    for src in view["sources"]:
        field = src["field"].split(".")
        text = data[field[0]] if len(field) == 1 else data["history"][int(field[1])][field[2]]
        assert src["text"] == text


def test_t02_t06_never_send_a_dangling_question_or_silently_restore_a_pin(thread):
    thread.seed(4)
    assert thread.plan()["included"] == 0
    assert thread.plan(extend=True)["included"] == 4
    thread.seed(excerpt="")
    assert thread.plan()["included"] == 1
    assert thread.plan(include=False)["included"] == 0
    assert thread.preview(include=False, pins=[{"id": 1}]).status_code == 422
    assert thread.preview(include=False, extend=True).status_code == 422
    thread.send(include=False)
    assert thread.sent()["history"] == []


def test_t03_t04_priority_range_union_and_budget(thread):
    raw = "앞" + "가" * 31993 + "정정 18쪽"
    req = questions.Question(**thread.identity, question="Q", excerpt="W")
    key = store.record(thread.work, SESSION, thread.uid, req, raw)["id"]
    for size in (11999, 12000, 12001):
        offset = len(raw) - (size - 2)
        pins = [
            {"id": key, "start": offset, "end": len(raw) - 1},
            {"id": key, "start": len(raw) - 10, "end": len(raw)},
        ]
        response = thread.preview(extend=True, pins=pins)
        if size > 12000:
            assert response.status_code == 422 and "12,000" in response.json()["detail"]
            continue
        v = response.json()
        assert v["extra_chars"] == size and v["included"] == 1
        assert v["sources"][-1]["text"] == raw[offset:]
    assert thread.preview(pins=[{"id": key}]).status_code == 422
    assert thread.preview(pins=[{"id": key, "start": 4, "end": 3}]).status_code == 422
    assert not thread.recorder.exists()
    assert thread.read()["items"][0]["answer"] == raw


def test_t05_clips_whole_graphemes_and_keeps_end_correction(thread):
    before = "머" * 2999 + "👩🏽‍🔬" + "중" * 5000
    q = questions.Question(**thread.identity, question="앞의 정정은?")
    store.record(thread.work, SESSION, thread.uid, q, before + "정정은 18쪽")
    plan = thread.plan()
    assert "👩" not in plan["sources"][-1]["text"]
    assert plan["sources"][-1]["text"].endswith("정정은 18쪽")
    assert plan["shortened"] and len(plan["sources"][-1]["ranges"]) == 2
    assert thread.preview(pins=[{"id": 1, "start": 3000, "end": 3003}]).status_code == 422
    clipped = thread.plan(pins=[{"id": 1, "start": 3000, "end": 3004}])["sources"][-1]
    assert clipped["ranges"] == [[3003, 3004]] and clipped["text"] == "중"


def test_t07_private_endpoints_and_no_arbitrary_source(thread, monkeypatch):
    payload = {**thread.identity, "selection": {}}
    for suffix in ("/context", "/context/search"):
        r = thread.client.post(thread.url + suffix, json=payload, headers={"X-CTB-Secret": ""})
        assert r.status_code == 403
    store.record(
        thread.work, SESSION, "a" * 24, questions.Question(**thread.identity, question="xx"), "PRIVATE"
    )
    r = thread.preview(pins=[{"id": 1}])
    assert r.status_code in (404, 409) and "PRIVATE" not in r.text
    body = thread.message()
    assert thread.send({**body, "history": [{"question": "injected", "answer": "reply"}]}).status_code == 422
    assert thread.preview(pins=[{"id": 1, "text": "injected"}]).status_code == 422
    assert thread.send({**body, "provider": "codex", "model": "gpt-test"}).status_code == 409
    monkeypatch.setattr(server, "_CONTROL_SECRET", "")
    assert thread.preview().status_code == 503
    assert not thread.recorder.exists()


def test_t13_explicit_import_and_provider_consent_is_inherited(thread):
    args = (thread.work, SESSION, thread.uid, thread.identity["version"])
    store.recover(*args, [dict(provider="codex", model="", question="비공개", answer="다른 공급자")])
    thread.seed(20)
    assert not any("비공개" in s["text"] for s in thread.plan(extend=True)["sources"])
    opts = {"pins": [{"id": 1}]}
    msg = thread.message(**opts)
    assert msg["context"]["confirmed"]
    msg["context"]["confirmed"] = False
    assert thread.send(msg).status_code == 409 and not thread.recorder.exists()
    msg["context"]["confirmed"] = True
    saved = thread.send(msg).json()
    assert saved["restricted"]
    assert thread.plan(extend=True)["included"] == 0
    child = thread.send(pins=[{"id": saved["id"]}]).json()
    assert child["restricted"] and thread.read()["items"][-1]["restricted"]
    assert thread.plan()["included"] == 0


def test_t14_generation_blocks_old_previews_and_late_answers(thread, monkeypatch):
    thread.seed(2, excerpt="")
    waiting, finish = Event(), Event()

    def slow(req, data, origin=None):
        waiting.set()
        assert finish.wait(8)
        return "늦은 답"

    monkeypatch.setattr(questions, "_run", slow)
    a, b = thread.message(), thread.message()
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(thread.send, a)
        try:
            assert waiting.wait(3)
            thread.change("archive")
            assert thread.change("restore")["generation"] == 2
            assert thread.send(b).status_code == 409
        finally:
            finish.set()
    assert pending.result().json()["archived"]
    page = thread.read()
    assert page["summary"]["archived"] == 1
    assert "늦은 답" not in str(page)
    assert thread.plan()["included"] == 0
    assert thread.plan(allow_generation=2)["included"] == 2
    assert thread.preview(allow_generation=1).status_code == 409


def test_t15_double_send_claims_once_and_status_by_id(thread, monkeypatch):
    calls = []
    entered, finish = Event(), Event()

    def slow(req, data, origin=None):
        calls.append(data)
        entered.set()
        assert finish.wait(6)
        return "완료"

    monkeypatch.setattr(questions, "_run", slow)
    body = thread.message()
    url = thread.url + "/context/status/" + body["context"]["send_id"]
    with ThreadPoolExecutor() as pool:
        first = pool.submit(thread.send, body)
        try:
            assert entered.wait(3)
            assert thread.client.get(url).json()["state"] == "pending"
            assert thread.send(body).status_code == 409
            assert thread.send({**body, "question": "새 질문"}).status_code == 409
        finally:
            finish.set()
    saved = first.result().json()
    again = thread.send(body)
    assert again.status_code == 200 and again.json()["id"] == saved["id"]
    assert thread.client.get(url).json()["state"] == "complete"
    assert thread.client.get(url, headers={"X-CTB-Secret": ""}).status_code == 403
    assert len(calls) == 1 and len(thread.read()["items"]) == 1


def test_t16_unrelated_turn_does_not_invalidate_selected_material(thread):
    thread.seed(1, excerpt="")
    old = thread.message()
    thread.seed(1, excerpt="")
    assert thread.send(old).status_code == 409
    body = thread.message()
    with thread.recorder.with_name("current.jsonl").open("a") as f:
        for row in [user("새 요청"), reply("무관한 정보")]:
            f.write(json.dumps(row) + "\n")
    assert thread.send(body).status_code == 200
    assert "무관한 정보" not in str(thread.sent())


def test_t08_t09_t10_only_current_result_appears_even_if_pane_is_reused(thread):
    ids = thread.seed(2)
    prev = thread.client.get(BASE).json()["turns"][0]
    for session, uid in [
        (SESSION, prev["id"]),
        ("claude_other", thread.uid),
        ("claude_test_wt_topic", thread.uid),
        ("codex_test", thread.uid),
    ]:
        store.record(
            thread.work, session, uid, questions.Question(**thread.identity, question="질문 1"), "LEAK"
        )
    payload = dict(version=thread.identity["version"], query="질문 1")
    find = thread.url + "/context/search"
    r = thread.client.post(find, json=payload)
    assert r.status_code == 200 and "LEAK" not in r.text
    assert r.json()["items"][0]["id"] == ids[0]
    assert all(item["id"] in ids for item in r.json()["items"])
    assert "같은 결과" in r.json()["scope"]
    for extra in ({"session": "claude_other"}, {"turn": prev["id"]}, {"after": True}):
        assert thread.client.post(find, json={**payload, **extra}).status_code == 422
    assert thread.client.post(find, json={**payload, "version": "1" * 24}).status_code == 409
    assert thread.preview(pins=[{"id": ids[-1] + 1}]).status_code == 409
    assert not thread.recorder.exists()
    before = thread.recorder.with_name("current.jsonl")
    before.rename(before.with_suffix(".old"))
    before.write_text(before.with_suffix(".old").read_text())
    assert thread.client.post(find, json=payload).status_code == 404


def test_t11_t12_sent_spans_resolve_after_reindex_but_never_retarget(thread, monkeypatch):
    first = thread.seed()[0]
    monkeypatch.setattr(questions, "_run", lambda req, data, origin=None: "출처 확인 [S1] [S5] [S999]")
    opts = {"pins": [{"id": first, "start": 0, "end": 1}]}
    out = thread.send(**opts).json()
    assert out["sources"][-1]["id"] == "S5"
    ref = thread.url + "/context/source/" + str(out["id"]) + "/"
    assert thread.client.get(ref + "S1", headers={"X-CTB-Secret": ""}).status_code == 403
    assert thread.client.get(ref + "S999").status_code == 404
    assert thread.client.get(ref + "S5").json() == dict(
        id="S5",
        label=out["sources"][-1]["label"],
        original="답 1",
        ranges=[[0, 1]],
        text="답",
        shortened=True,
    )
    assert thread.client.get(ref + "S1").json()["original"] == "통계 결과"
    assert thread.read()["items"][-1]["sources"] == out["sources"]
    with sqlite3.connect(thread.work / "questions" / "history.sqlite3") as db:
        db.execute("UPDATE exchanges SET answer='승인 없음' WHERE id=?", (first,))
        assert "통계 결과" not in db.execute("SELECT sources FROM question_dispatch").fetchone()[0]
    assert thread.client.get(ref + "S5").status_code == 409
    thread.change("archive")
    assert thread.client.get(ref + "S1").status_code == 409


def test_t17_failed_attempt_seals_number_and_unknown_is_not_retried(thread, monkeypatch):
    from ctb_dashboard.answer_source import AnswerError

    attempts = []

    def error(*args):
        attempts.append(1)
        raise AnswerError(504, "timeout")

    monkeypatch.setattr(questions, "_run", error)
    body = thread.message()
    assert thread.send(body).status_code == 504
    assert thread.send(body).status_code == 409 and len(attempts) == 1
    assert (
        thread.client.get(thread.url + "/context/status/" + body["context"]["send_id"]).json()["state"]
        == "uncertain"
    )
    assert thread.read()["items"] == []


def test_t18_legacy_browser_cannot_silently_send_and_plain_explanation_still_works(thread):
    r = thread.client.post(thread.url + "/question", json=thread.original, headers={"sec-fetch-mode": "cors"})
    assert r.status_code == 409 and not thread.recorder.exists()
    assert (
        thread.client.post(
            thread.url + "/question",
            json={**thread.original, "purpose": "explanation", "history": []},
            headers={"sec-fetch-mode": "cors"},
        ).status_code
        == 200
    )
    assert not thread.read()["items"]


def test_t23_roll_forward_old_schema_and_disable_without_losing_a_single_pair(thread, monkeypatch):
    folder = thread.work / "questions"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / "history.sqlite3"
    path.touch(mode=0o600)
    original = ("오래된 질문", "그때의 인용", "긴 원문 " * 4000)
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE exchanges (
          id INTEGER PRIMARY KEY, session TEXT NOT NULL, turn TEXT NOT NULL,
          version TEXT NOT NULL, created TEXT, provider TEXT NOT NULL, model TEXT NOT NULL,
          question TEXT NOT NULL, excerpt TEXT NOT NULL, answer TEXT NOT NULL,
          archived INTEGER NOT NULL DEFAULT 0, import_key TEXT UNIQUE)""")
        db.execute(
            """INSERT INTO exchanges(session,turn,version,provider,model,question,excerpt,answer)
                   VALUES (?,?,?,'claude','',?,?,?)""",
            (SESSION, thread.uid, thread.identity["version"], *original),
        )
    old = thread.read()["items"][0]
    assert old["restricted"] and old["effort"] == "" and thread.plan()["included"] == 0
    thread.change("archive")
    monkeypatch.setenv("CTB_QUESTION_CONTEXT_DISABLED", "all")
    thread.change("restore")
    pair = thread.read()["items"][0]
    assert tuple(pair[k] for k in ("question", "excerpt", "answer")) == original
    assert thread.preview(pins=[{"id": 1, "start": 0, "end": 5}]).status_code == 409
    assert thread.plan(include=False)["included"] == 0
    monkeypatch.delenv("CTB_QUESTION_CONTEXT_DISABLED")
    assert thread.plan(allow_generation=2)["included"] == 0
    assert thread.plan(pins=[{"id": 1, "start": 0, "end": 5}])["confirm"]
    assert not thread.recorder.exists()


def test_t24_stopping_one_provider_blocks_even_a_prepared_send_but_preserves_sources(thread, monkeypatch):
    thread.seed(5)
    answer = thread.send(extend=True).json()
    prepared = thread.message(extend=True)
    monkeypatch.setenv("CTB_QUESTION_CONTEXT_DISABLED", "claude")
    attempts = []
    monkeypatch.setattr(questions, "_run", lambda req, data, origin=None: attempts.append(data) or "ok")
    assert thread.client.get(BASE).json()["context_stopped"] == ["claude"]
    assert thread.send(prepared).status_code == 409 and not attempts
    uri = thread.url + "/context/source/" + str(answer["id"]) + "/S1"
    assert thread.client.get(uri).status_code == 200
    assert thread.send(include=False).status_code == 200 and not attempts[-1]["history"]
    thread.identity.update(provider="codex", model="gpt-test")
    assert thread.send(pins=[{"id": 1}]).status_code == 200
    assert attempts[-1]["history"][0]["excerpt"] == "인용 1"
    monkeypatch.setenv("CTB_QUESTION_CONTEXT_DISABLED", "codex,claude")
    assert thread.preview(pins=[{"id": 1}]).status_code == 409
    assert len(attempts) == 2


def test_t05_multiple_selected_spans_snap_inward_at_grapheme_edges(thread):
    text = "한👨‍👦중간 e\u0301끝"
    req = questions.Question(**thread.identity, question="두 곳은?")
    pid = store.record(thread.work, SESSION, thread.uid, req, text)["id"]
    opts = {
        "pins": [
            {"id": pid, "start": 2, "end": text.index("\u0301")},
            {"id": pid, "start": text.index("끝"), "end": len(text)},
        ]
    }
    view = thread.plan(**opts)
    assert view["sources"][-1]["text"] == "중간 \n[… 중간 생략 …]\n끝"
    assert view["extra_chars"] == len("두 곳은?중간 끝")
    assert thread.send(**opts).status_code == 200
    assert thread.sent()["history"][0]["answer"] == view["sources"][-1]["text"]


def test_t04_largest_possible_material_exactly_68000_raw_characters(thread):
    log = thread.recorder.with_name("current.jsonl")
    records = [
        dict(user("요" * 6001), timestamp="2026-12-15T13:32:00Z"),
        dict(reply("답" * 18001), timestamp="2026-12-15T13:37:00Z"),
    ]
    log.write_text("".join(json.dumps(x) + "\n" for x in records))
    turn = thread.client.get(BASE).json()["turns"][-1]
    thread.uid = turn["id"]
    thread.url = BASE + "/" + thread.uid
    thread.identity.update(version=turn["version"], excerpt="구" * 2000)
    for i in range(4):
        req = questions.Question(**{**thread.identity, "question": "질" * 3000, "excerpt": ""})
        store.record(thread.work, SESSION, thread.uid, req, "문" * (9000 if not i else 6001))
    opts = {"pins": [{"id": 1}]}
    view = thread.plan(**opts)
    assert view["characters"] + 3000 == 68000 and view["extra_chars"] == 12000
    assert "13:32" in view["sources"][0]["label"] and "13:37" in view["sources"][1]["label"]
    assert thread.send(thread.message(view, question="오" * 3000, **opts)).status_code == 200
    assert len(thread.sent()["history"]) == 4


def test_verified_source_cannot_silently_change_speaker_or_context(thread):
    pid = thread.seed()[0]
    out = thread.send(pins=[{"id": pid}]).json()
    uri = f"{thread.url}/context/source/{out['id']}/S5"
    assert thread.client.get(uri).status_code == 200
    with sqlite3.connect(thread.work / "questions" / "history.sqlite3") as db:
        db.execute("UPDATE exchanges SET provider='codex' WHERE id=?", (pid,))
    assert thread.client.get(uri).status_code == 409


def test_context_rejects_browser_compatibility_payload_even_on_plain_http(thread):
    no_fetch_metadata = {"origin": "http://ctb.test"}
    for purpose in ("question", "explanation"):
        r = thread.client.post(
            thread.url + "/question", json={**thread.original, "purpose": purpose}, headers=no_fetch_metadata
        )
        assert r.status_code == 409
    assert not thread.recorder.exists()


def test_scoped_profile_skips_prior_quotes_when_space_runs_out(thread):
    req = questions.Question(**thread.identity, question="A")
    first = store.record(thread.work, SESSION, thread.uid, req, "ㅋ" * 11997)["id"]
    thread.seed(3)
    view = thread.plan(extend=True, pins=[{"id": first}])
    assert view["included"] == 1 and view["omitted"] == 3 and view["extra_chars"] == 11998
    assert "인용" in view["reason"]
    assert not thread.recorder.exists()
