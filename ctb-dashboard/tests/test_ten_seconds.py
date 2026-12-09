"""10초만: a private record of how long I lasted, and how I felt.

Written by the user's own button press only. The audit log gets the length of
the note, never the note.
"""

import json
import os

import pytest
from fastapi.testclient import TestClient

import ctb_dashboard.server as srv
from ctb_dashboard import control_audit

SECRET = "ten-secret"
AUTH = {"X-CTB-Secret": SECRET}
NOTE = "솔직히 너무 하기 싫었다 비밀문장"


@pytest.fixture
def c(tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "_CONTROL_SECRET", SECRET)
    monkeypatch.setenv("CTB_TEN_SECONDS_PATH", str(tmp_path / "ten.jsonl"))
    return TestClient(srv.app)


def rec(run="r1", lasted=10, completed=True, note="", session="claude_a"):
    return {"run": run, "session": session, "lasted_s": lasted,
            "completed": completed, "note": note}


def lines(tmp_path):
    return [json.loads(l) for l in (tmp_path / "ten.jsonl").read_text().splitlines()]


def test_post_appends_a_jsonl_line_with_a_server_timestamp(c, tmp_path):
    r = c.post("/api/ten-seconds", json=rec(), headers=AUTH)
    assert r.status_code == 200
    (row,) = lines(tmp_path)
    assert row["run"] == "r1" and row["session"] == "claude_a"
    assert row["lasted_s"] == 10 and row["completed"] is True and row["note"] == ""
    assert row["ts"].startswith("20") and "T" in row["ts"]


def test_token_is_required_for_both_directions(c):
    assert c.post("/api/ten-seconds", json=rec()).status_code == 403
    assert c.post("/api/ten-seconds", json=rec(), headers={"X-CTB-Secret": "x"}).status_code == 403
    assert c.get("/api/ten-seconds").status_code == 403
    assert c.get("/api/ten-seconds", headers=AUTH).status_code == 200


def test_get_merges_a_run_to_its_last_line_newest_first(c):
    c.post("/api/ten-seconds", json=rec("r1", 4, False), headers=AUTH)
    c.post("/api/ten-seconds", json=rec("r2", 10, True), headers=AUTH)
    c.post("/api/ten-seconds", json=rec("r1", 4, False, note="늦게 쓴 메모"), headers=AUTH)
    got = c.get("/api/ten-seconds", headers=AUTH).json()
    assert [g["run"] for g in got] == ["r2", "r1"]
    assert got[1]["note"] == "늦게 쓴 메모" and got[1]["lasted_s"] == 4


def test_limit(c):
    for i in range(5):
        c.post("/api/ten-seconds", json=rec(f"r{i}"), headers=AUTH)
    got = c.get("/api/ten-seconds?limit=2", headers=AUTH).json()
    assert [g["run"] for g in got] == ["r4", "r3"]


def test_audit_line_has_no_note_text(c, tmp_path):
    c.post("/api/ten-seconds", json=rec(note=NOTE), headers=AUTH)
    audit = open(control_audit.AUDIT_PATH, encoding="utf-8").read()
    assert NOTE not in audit and "비밀문장" not in audit
    entry = json.loads(audit.strip().splitlines()[-1])
    assert entry["endpoint"] == "ten_seconds" and entry["ok"] is True
    assert str(len(NOTE)) in entry["reason"]


@pytest.mark.parametrize("bad", [
    {"lasted_s": 11}, {"lasted_s": -1}, {"run": "../x"}, {"session": "a b/c"},
    {"note": "x" * 5000},
])
def test_bad_records_are_422_and_not_written(c, tmp_path, bad):
    body = {**rec(), **bad}
    assert c.post("/api/ten-seconds", json=body, headers=AUTH).status_code == 422
    assert not (tmp_path / "ten.jsonl").exists()


def test_get_with_no_file_is_empty(c):
    assert c.get("/api/ten-seconds", headers=AUTH).json() == []
