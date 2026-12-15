"""Fixed A-scope corpus from the 2026-12-15 search worksheet. No provider calls."""

import json
from time import perf_counter

from test_result_questions import BASE, chat, reply, user  # noqa: F401

from ctb_dashboard import question_context as context
from ctb_dashboard import question_store as store
from ctb_dashboard import server, turns

# The model and ranker cannot see case IDs, positions, or the expected sets.
# These are event times quoted by the user, never restore times.
NAVY = {"question": "09시 표지 색은 남색으로 확정."}
GREEN = {"question": "11시 표지 색을 녹색으로 변경 확정."}
CASES = [
    (
        "E01",
        "첫 문답에서 ‘여기’라는 말은 어느 문장을 가리켰지?",
        "제목 위에 초안을 표시한다.",
        {
            1: {
                "excerpt": "제목 아래에 판본을 표시한다.",
                "question": "여기서 왜?",
                "answer": "혼선을 줄여요.",
            }
        },
    ),
    (
        "E02",
        "지난번에 검토 순서를 바꾼 이유가 뭐였어?",
        "검토 순서를 인쇄 전에 정하자.",
        {22: {"question": "검토 순서를 바꾼 이유는 그림 번호가 확정되지 않아서야."}},
    ),
    (
        "E03",
        "긴 답 마지막에서 교정한 페이지는 몇 쪽이야?",
        "8쪽은 작년 판본의 설명이다.",
        {4: {"answer": "수정 대상 8쪽." + " 중립 문구. " * 1200 + "페이지 정정. 수정 대상은 18쪽입니다."}},
    ),
    ("E04", "10시 검토본 당시 표지 색 결정은?", "표지 색은 회색이 어떨까요?", {6: NAVY}),
    (
        "E05",
        "11시 변경까지 포함해 표지 색의 마지막 결정은?",
        "표지 색은 회색이 어떨까요?",
        {6: NAVY, 13: GREEN},
    ),
    (
        "E06",
        "마감일을 늦춘 까닭은?",
        "표지 교정을 늦추는 이유는 따로 있다.",
        {19: {"question": "09시 제출 기한을 연장한 건 서명 원본이 늦게 도착했기 때문입니다."}},
    ),
    (
        "M01",
        "상단에서 빼기로 한 줄과 승인자는?",
        "상단에는 제목도 있다.",
        {5: {"excerpt": "상단에서 뺄 줄은 연락처다.", "question": "이 항목을 기억해."}},
    ),
    (
        "M02",
        "배포본에서 부록 처리는 어떻게 했고 그 이유는?",
        "부록 인쇄는 별도로 검토한다.",
        {
            8: {
                "question": "배포본 편집 방침을 적을게.",
                "answer": "중립 문구. " * 1500
                + "배포본 부록은 별도 파일로 옮겼다고 보고했습니다."
                + " 중립 문구." * 1500,
            }
        },
    ),
    (
        "M03",
        "AI가 제안한 약어와 내가 승인한 약어를 알려줘.",
        "약어 목록은 추후 검토.",
        {16: {"question": "약어를 제안해 줘.", "answer": "약어는 RC를 제안합니다."}},
    ),
    (
        "M04",
        "로고 사용을 보류한 근거와 재검토 날짜는?",
        "로고 파일에서 해상도도 확인하자.",
        {9: {"question": "09시 로고 사용 보류 이유는 출처 미확인입니다."}},
    ),
    (
        "M05",
        "제본 업체 선정 기준과 실제 발주 업체는?",
        "제본 일정은 다음 회의에 논의한다.",
        {14: {"question": "09시 제본 업체를 고를 때는 펼침성이 최우선이야."}},
    ),
    (
        "M06",
        "검토 채널을 어디로 바꿨고 이전 기록을 삭제했어?",
        "검토 채널 관련 문의가 왔다.",
        {10: {"question": "09시 검토 채널은 게시판으로 변경 확정."}},
    ),
]


def test_same_result_search_top_five_and_no_leakage(chat):  # noqa: F811
    client, _, _, recorder = chat
    frozen = []
    for code, query, distractor, relevant in CASES:
        name = "claude_case_" + code
        url = "/api/sessions/" + name + "/turns"
        prev, current = client.get(url).json()["turns"]
        uid, version = current["id"], current["version"]
        with store._database(server._STATE_DIR, create=True) as db:

            def put(q, a, excerpt="", turn=uid, **kwargs):
                return store._insert(db, name, turn, version, "claude", "", q, excerpt, a, **kwargs)["id"]

            ids = {}
            for n in range(1, 26):
                fields = relevant.get(n, {})
                pid = put(
                    fields.get("question", f"교정 메모 {n}번을 확인해 줘"),
                    fields.get("answer", f"메모 {n}번을 읽었습니다"),
                    fields.get("excerpt", ""),
                )
                ids[pid] = n
            ids[put(distractor, "검토 중입니다.")] = 26
            put(query, "비공개 " + GREEN["question"], turn=prev["id"])
            put(query, "비공개", archived=True)
        response = client.post(url + "/" + uid + "/context/search", json={"version": version, "query": query})
        assert response.status_code == 200 and "비공개" not in response.text
        items = response.json()["items"]
        assert len(items) <= 5
        frozen.append((code, tuple(ids[item["id"]] for item in items)))
    passed = []
    for (name, found), (_, _, _, required) in zip(frozen, CASES):
        passed.append(set(required) <= set(found))
        print(name, found, "ok" if passed[-1] else "miss")
    assert sum(passed) >= 11 and not recorder.exists()


def test_t22_assembly_p95_on_full_reader_window(chat):  # noqa: F811
    client, _, _, recorder = chat
    log = recorder.with_name("current.jsonl")
    entries = []
    for i in range(120):
        q = f"요청 {i + 1}번"
        answer = "가" * (3333 - len(q) + (40 if i == 119 else 0))
        entries += [user(q), reply(answer)]
    log.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in entries))
    turns._index.cache_clear()
    t = perf_counter()
    rows = client.get(BASE).json()["turns"]
    cold = perf_counter() - t
    assert len(rows) == 120
    current = rows[-1]
    args = (server._STATE_DIR, "claude_test", current["id"])
    with store._database(args[0], create=True) as db:
        for i in range(25):
            store._insert(db, *args[1:], current["version"], "claude", "", f"질문 {i}", "단서", "라" * 400)
    plan = context.Preview(
        version=current["version"], provider="claude", selection=context.Selection(extend=True)
    )
    base = context.preview(*args, plan.model_copy(update={"selection": context.Selection()}))
    times = []
    for i in range(110):
        t = perf_counter()
        result = context.preview(*args, plan)
        elapsed = (perf_counter() - t) * 1000
        if i >= 10:
            times.append(elapsed)
    p95 = sorted(times)[94]
    legacy = base["characters"] + 3 * (len("질문 22") + 400)
    print(
        f"120×400k, 25 pairs, cold {cold * 1000:.1f} ms; warm p95 {p95:.2f} ms;"
        f" legacy {legacy}, recent {base['characters']}, extended {result['characters']} chars"
    )
    assert result["included"] == 25 and p95 <= 300 and not recorder.exists()
