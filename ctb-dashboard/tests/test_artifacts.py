"""The project figure/table library is private, checkout scoped and versioned."""

import base64
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
from ctb_dashboard import server, session_create, visualize
from fastapi.testclient import TestClient

AUTH = {"X-CTB-Secret": "library"}
URL = "/api/sessions/codex_lab/artifacts"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
                       "+A8AAQUBAScY42YAAAAASUVORK5CYII=")
client = TestClient(server.app)


@pytest.fixture
def lab(tmp_path, monkeypatch):
    root = tmp_path / "projects" / "lab"
    (root / "outputs").mkdir(parents=True)
    (root / "figures").mkdir()
    worktree = root / ".claude/worktrees/run"
    worktree.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CTB_PROJECTS_ROOT", str(root.parent))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(server, "_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(server, "_CONTROL_SECRET", "library")
    monkeypatch.setattr(visualize, "CACHE_DIR", str(tmp_path / "vis-cache"))

    def pane(argv, **_):
        assert argv[:4] == ["tmux", "display-message", "-p", "-t"]
        name = argv[4][1:-1]
        if name in {"codex_worklog", "claude_worklog", "codex_worklog_wt_run"}:
            project = root.parent / "worklog"
        elif name in {"codex_lab", "claude_lab", "claude_lab_sh", "codex_lab_wt_run"}:
            project = root
        else:
            return subprocess.CompletedProcess(argv, 0, "\t\t\n")
        target = project / ".claude/worktrees/run" if name.endswith("_run") else project
        shell = "1" if name.endswith("_sh") else ""
        return subprocess.CompletedProcess(argv, 0, f"{name}\t{shell}\t{target}\n")

    monkeypatch.setattr(session_create, "_run", pane)
    return root


def get(suffix="", url=URL):
    res = client.get(url + suffix, headers=AUTH)
    assert res.status_code == 200, res.text[:250]
    assert res.headers["cache-control"] == "no-store"
    return res


def listing(url=URL):
    return get(url=url).json()["items"]


def preview(item, revision=""):
    query = f"?revision={revision}" if revision else ""
    return get("/" + item["id"] + query)


def test_private_exact_and_scoped_even_when_agent_changes(lab):
    (lab / "figures/plot.png").write_bytes(PNG)
    (lab / ".claude/worktrees/run/table.tsv").write_text("a\tb\n1\t2\n")
    assert client.get(URL).status_code == 403
    for name, status in (("claude_lab_sh", 409), ("codex_la", 404), ("codex_lab:1", 422)):
        assert client.get(URL.replace("codex_lab", name), headers=AUTH).status_code == status
    data = get().json()
    assert data["workspace"] == "lab"
    assert get("?since=" + data["fingerprint"]).json() == {"unchanged": True}
    assert str(lab) not in json.dumps(data)
    item, = data["items"]
    assert item["kind"] == "figure" and item["path"] == "figures/plot.png"
    assert preview(item).content == PNG
    assert preview(item).headers["content-type"] == "image/png"
    assert listing(URL.replace("codex_", "claude_")) == data["items"]
    assert client.get(URL + "/" + item["id"]).status_code == 403
    assert client.get(URL + "/" + item["id"] + "/history").status_code == 403
    wt = URL.replace("codex_lab", "codex_lab_wt_run")
    table, = listing(wt)
    assert table["path"] == "table.tsv"
    assert client.get(wt + "/" + item["id"], headers=AUTH).status_code == 404
    assert client.get(URL + "/not-a-path", headers=AUTH).status_code == 404


def test_tables_keep_values_as_text_and_clip_large_previews(lab):
    (lab / "outputs/result.csv").write_text(
        '\ufeffrun,score,note\n001,0.1000,"line, one\nline two"\n002,NaN,=2+2\n')
    (lab / "outputs/scores.tsv").write_text("실험\t값\n" + "행\t1.2\n" * 2000)
    (lab / "outputs/report.md").write_text(
        "## 검토\n\n분류 | 값\n:--|--:\nA\\|B | **0.321**\n\n"
        "## 이전\n\n|run|loss|\n|---|---|\n|B|0.88|\n")
    items = listing()
    assert len(items) == 4
    assert all(x["kind"] == "table" for x in items)
    rows = {x["title"]: preview(x).json() for x in items}
    assert rows["result.csv"]["rows"] == [
        ["run", "score", "note"], ["001", "0.1000", "line, one\nline two"], ["002", "NaN", "=2+2"]]
    assert not rows["result.csv"]["truncated"]
    assert rows["scores.tsv"]["truncated"]
    assert 1 < len(rows["scores.tsv"]["rows"]) < 2000
    assert rows["검토"]["rows"][-1] == ["A|B", "0.321"]
    assert rows["이전"]["rows"][-1] == ["B", "0.88"]


def test_hidden_dependencies_symlinks_special_files_and_tampering(lab, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.csv").write_text("private\n")
    for d in (".git", ".ctb-uploads", "data/raw", "outputs/.private", "node_modules/figures", "src/static"):
        (lab / d).mkdir(parents=True, exist_ok=True)
        (lab / d / "foo.csv").write_text("no\n")
    (lab / "outputs/external.csv").symlink_to(outside / "private.csv")
    (lab / "outputs/nested").symlink_to(outside, target_is_directory=True)
    (lab / "outputs/active.html").write_text("<script>alert('x')</script>")
    os.mkfifo(lab / "outputs/pipe.csv")
    (lab / "outputs/private.csv").write_text("a\n1\n")
    item, = listing()
    assert item["path"] == "outputs/private.csv"
    (lab / "outputs").rename(lab / "old")
    (lab / "outputs").symlink_to(outside, target_is_directory=True)
    res = client.get(URL + "/" + item["id"], headers=AUTH)
    assert res.status_code == 404 and "private" not in res.text


def test_svg_restrictive_response_policy(lab):
    (lab / "figures/chart.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><script>bad()</script></svg>')
    item, = listing()
    r = preview(item)
    assert r.headers["content-type"].startswith("image/svg+xml")
    assert "sandbox" in r.headers["content-security-policy"]
    assert "allow-scripts" not in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"


def codex_row(text, ts="2026-12-04T08:00:00Z", role="assistant"):
    return {"type": "response_item", "timestamp": ts, "payload": {
        "type": "message", "role": role, "content": [{"type": "output_text", "text": text}]}}


def rollout(lab, basename, *rows, cwd=None, source="cli"):
    path = Path.home() / ".codex/sessions/2026/12/04" / ("rollout-" + basename + ".jsonl")
    path.parent.mkdir(exist_ok=True, parents=True)
    meta = {"type": "session_meta", "payload": {"cwd": str(cwd or lab), "source": source}}
    path.write_text("".join(json.dumps(r) + "\n" for r in (meta, *rows)))
    return path


def test_earlier_and_new_tables_from_both_agents_no_tools_or_fences(lab):
    table = "|Run|Result|\n|---|---|\n|A|0.0320|"
    other = table.replace("0.0320", "wrong")
    encoded = re.sub("[^a-zA-Z0-9]", "-", str(lab))
    claude = Path.home() / ".claude/projects" / encoded / "old.jsonl"
    claude.parent.mkdir(parents=True)
    row = {"type": "assistant", "timestamp": "2026-12-02T08:00:00Z", "cwd": str(lab),
           "message": {"content": [{"type": "text", "text": "# Claude 결과\n\n" + table},
                                   {"type": "thinking", "text": other}]}}
    claude.write_text("".join(json.dumps(r) + "\n" for r in [
        row, {**row, "isSidechain": True}, {**row, "cwd": str(lab / "other")}]))
    path = rollout(lab, "active", codex_row("## 중간 확인\n\n" + table),
                   codex_row(other, role="user"), codex_row("~~~\n" + other + "\n~~~"),
                   {"type": "event_msg", "payload": {"type": "agent_message", "message": other}})
    rollout(lab, "other", codex_row(other), cwd=lab.parent)
    rollout(lab, "batch", codex_row(other), source="exec")
    rollout(lab, "early", codex_row("초기값\n\n" + table, ts="2026-12-01T08:00:00Z"))
    data = get().json()
    items = data["items"]
    assert [(x["source"], x["title"]) for x in items] == [
        ("codex", "중간 확인"), ("claude", "Claude 결과"), ("codex", "초기값")]
    assert all(preview(x).json()["rows"][-1][-1] == "0.0320" for x in items)
    appended = json.dumps(codex_row("## 갱신\n\n" + table.replace("0.0320", "0.0140"),
                                    ts="2026-12-09T08:00:00Z"))
    with path.open("a") as f:
        f.write(appended[:60])
    assert len(listing()) == 3
    with path.open("a") as f:
        f.write(appended[60:] + "\n")
    again = get("?since=" + data["fingerprint"]).json()["items"]
    assert len(again) == 4
    assert again[1:] == items
    assert preview(again[0]).json()["rows"][-1][-1] == "0.0140"


def test_completed_codex_exec_tables_are_available_without_internal_or_auxiliary_logs(lab):
    table = "|id|metric|\n|--|--|\n|B|0.4060|"
    answer = codex_row("## 계산 결과\n\n" + table)
    answer["payload"]["phase"] = "final_answer"
    note = codex_row("내부 메시지\n\n" + table)
    note["payload"]["phase"] = "commentary"
    rollout(lab, "exec", note, answer, source="exec")
    rollout(lab, "worker", answer, source={"subagent": {"thread_spawn": {}}})
    rollout(lab, "other", answer, source="exec", cwd=lab.parent)
    item, = listing()
    assert (item["source"], item["title"]) == ("codex-exec", "계산 결과")
    assert preview(item).json()["rows"][-1] == ["B", "0.4060"]


def test_observed_storage_rolls_over_per_file_and_globally(tmp_path, monkeypatch):
    from ctb_dashboard import artifact_history as history

    monkeypatch.setattr(history, "MAX_STORED", 9)
    monkeypatch.setattr(history, "KEEP", 2)
    state = str(tmp_path / "cache")
    for i, data in enumerate((b"one", b"two", b"tri", b"tri")):
        assert history.remember(state, "a", i, data)
    assert (tmp_path / "cache/artifacts").stat().st_mode & 0o077 == 0
    prior = history.versions(tmp_path, state, "a", "a.csv", b"current")
    assert len(prior) == 2
    assert [history.read_revision(tmp_path, state, "a", "a.csv", v["id"]) for v in prior] == [b"tri", b"two"]
    assert history.remember(state, "b", 6, b"four")
    remaining, = history.versions(tmp_path, state, "a", "a.csv", b"current")
    assert remaining == prior[0]
    assert history.versions(tmp_path, state, "a", "a.csv", b"tri") == []


def test_referenced_images_and_visualizations_are_workspace_bound(lab, tmp_path, monkeypatch):
    (lab / "work").mkdir()
    (lab / "work/img.png").write_bytes(PNG)
    frag = lab / "work/mine.html"
    frag.write_text("<section>mine</section>")
    other = tmp_path / "outside.html"
    other.write_text("<p>outside</p>")
    script = tmp_path / "render.py"
    script.write_text("import sys\nfrom pathlib import Path\n"
                      "Path(sys.argv[2]).write_text('<html>' + Path(sys.argv[1]).read_text() + '</html>')")
    monkeypatch.setattr(visualize, "find_render_script", lambda: str(script))
    rollout(lab, "a", codex_row("![run](work/img.png)\n\n"
        + '\ue200visualize\ue202' + json.dumps({"path": str(frag), "title": "추세"}) + '\ue201'
        + "\nvisualize" + json.dumps({"path": str(other)})))
    items = listing()
    assert {x["title"] for x in items} == {"img.png", "추세"}
    vis = next(x for x in items if x["title"] == "추세")
    assert vis["format"] == "visualize"
    res = preview(vis)
    assert "<html><section>mine" in res.text
    assert "sandbox allow-scripts" in res.headers["content-security-policy"]


def test_old_values_survive_overwrite_and_are_not_mixed_across_files(lab):
    a = lab / "outputs/a.csv"
    b = lab / "outputs/b.csv"
    a.write_text("run,score\nA,0.5\n")
    b.write_text("run,score\nB,1.1\n")
    items = {x["title"]: x for x in listing()}
    before = items["a.csv"]
    assert preview(before).json()["rows"][1] == ["A", "0.5"]
    a.write_text("run,score\nA,0.7\n")
    after = next(x for x in listing() if x["title"] == "a.csv")
    assert after["id"] == before["id"] and after["version"] != before["version"]
    assert preview(after).json()["rows"][1] == ["A", "0.7"]
    history = get("/" + after["id"] + "/history").json()["versions"]
    saved, = [v for v in history if v["source"] == "snapshot"]
    assert preview(after, saved["id"]).json()["rows"][1] == ["A", "0.5"]
    bad = URL + "/" + items["b.csv"]["id"] + "?revision=" + saved["id"]
    assert client.get(bad, headers=AUTH).status_code == 404
    assert not (lab / ".ctb-results").exists()


def test_new_outputs_seen_together_are_kept_even_if_only_one_is_selected(lab):
    table = lab / "outputs/data.csv"
    table.write_text("run,value\n1,0.1010\n")
    chart = lab / "figures/plot.png"
    chart.write_bytes(PNG)
    assert len(listing()) == 2
    table.write_text("run,value\n1,0.2050\n")
    chart.write_bytes(PNG + b"new")
    files = {x["title"]: x for x in listing()}
    for name in files:
        item = files[name]
        prev, = get("/" + item["id"] + "/history").json()["versions"]
        r = preview(item, prev["id"])
        if name == "data.csv":
            assert r.json()["rows"][1][1] == "0.1010"
        else:
            assert r.content == PNG


def test_reordered_markdown_report_matches_the_same_table_when_browsing_history(lab):
    report = lab / "outputs/report.md"
    template = "## {}\n\n|run|value|\n|---|---|\n|1|{}|\n\n"
    report.write_text(template.format("실험 A", "1.10") + template.format("실험 B", "2.10"))
    old = next(x for x in listing() if x["title"] == "실험 A")
    assert preview(old).json()["rows"][1][1] == "1.10"
    report.write_text(template.format("실험 B", "2.20") + template.format("실험 A", "1.20"))
    current = next(x for x in listing() if x["title"] == "실험 A")
    assert current["id"] == old["id"]
    prev, = get("/" + current["id"] + "/history").json()["versions"]
    assert preview(current, prev["id"]).json()["rows"][1][1] == "1.10"
    assert preview(current).json()["rows"][1][1] == "1.20"


def test_replaced_file_never_gets_labelled_with_a_stale_timestamp(lab):
    table = lab / "outputs/live.csv"
    table.write_text("score\n1\n")
    first, = listing()
    mtime = table.stat().st_mtime_ns
    table.write_text("score\n2\n")
    os.utime(table, ns=(mtime, mtime))
    path = URL + "/" + first["id"]
    assert client.get(path, headers=AUTH).status_code == 409
    assert client.get(path + "/history", headers=AUTH).status_code == 409
    second, = listing()
    assert second["version"] != first["version"]
    assert preview(second).json()["rows"][1] == ["2"]


def test_git_history_is_real_and_cannot_open_an_arbitrary_revision(lab):
    def git(*args):
        return subprocess.run(["git", "-C", str(lab), "-c", "core.hooksPath=/dev/null",
                               "-c", "user.name=Test", "-c", "user.email=a@example.org", *args],
                              check=True, text=True, capture_output=True).stdout.strip()
    git("init", "-b", "main")
    f = lab / "outputs/a [1].csv"
    f.write_text("time,value\n0,0.010\n")
    git("add", "--", ".")
    git("commit", "-m", "earlier")
    first = git("rev-parse", "HEAD")
    f.write_text("time,value\n0,0.020\n")
    git("commit", "-am", "new")
    item, = listing()
    prefix = "/" + item["id"]
    history = get(prefix + "/history").json()["versions"]
    earlier = next(x for x in history if x["source"] == "git" and first[:8] in x["id"])
    assert preview(item, earlier["id"]).json()["rows"][1] == ["0", "0.010"]
    assert client.get(URL + prefix + "?revision=HEAD:secrets", headers=AUTH).status_code == 404


def test_unchanged_tree_skips_enumeration_but_finds_edits_adds_and_deletes(lab, monkeypatch):
    path = lab / "outputs/live.csv"
    path.write_text("score\n0.15\n")
    first, = listing()
    visited = []
    scandir = os.scandir

    def watch(folder):
        if isinstance(folder, (Path, str)) and str(folder).startswith(str(lab)):
            visited.append(folder)
        return scandir(folder)

    monkeypatch.setattr(os, "scandir", watch)
    path.write_text("score\n0.18\n")
    refreshed, = listing()
    assert refreshed["version"] != first["version"]
    assert not visited
    nested = lab / "outputs/new"
    nested.mkdir()
    (nested / "chart.png").write_bytes(PNG)
    assert len(listing()) == 2
    path.unlink()
    assert [x["title"] for x in listing()] == ["chart.png"]


TURN_URL = URL.removesuffix("artifacts") + "turns/answer"


def linked_answer(monkeypatch, md, url=TURN_URL):
    def detail(name, uid):
        return {"answer": md, "html": server._turns.render(md), "id": uid,
                "status": "answered", "version": server._turns._hash(md), "question_session": "thread"}

    monkeypatch.setattr(server._turns, "detail", detail)
    return get(url=url).json()


def test_result_opens_exact_local_files_before_indexing_and_keeps_markdown_tables(lab, monkeypatch):
    from test_document_previews import pdf

    folder = lab / "work"
    folder.mkdir()
    (folder / "plan.html").write_text("<!doctype html><button onclick='select()'>채택</button>")
    (folder / "plan.pdf").write_bytes(pdf())
    (folder / "부록 1.csv").write_text("id,test\n01,통과\n")
    (folder / "notes.md").write_text(
        "# 계획\n\n## 팀원별 수정안\n\n|번호|상태|\n|---|---|\n|01|보류|\n\n<script>bad()</script>")
    (folder / "img.png").write_bytes(PNG)
    (lab / "outputs/부록 1.csv").write_text("unrelated\n")
    md = ("[**인터랙티브 기획서 열기**](work/plan.html) · [PDF 기획서](./work/plan.pdf#page=2) "
          "[검증](work/부록%201.csv?v=2&n=4) [공동 기획서](work/notes.md#팀원별-수정안) "
          f"[다시]({folder}/notes.md) ![그래프](work/img.png) [외부](https://example.org/plan.pdf)")
    rollout(lab, "support", codex_row(md))
    assert client.get(TURN_URL).status_code == 403
    data = linked_answer(monkeypatch, md)
    assert '<strong>인터랙티브 기획서 열기</strong>' in data["html"]
    assert '<img' not in data["html"] and "https://example.org/plan.pdf" in data["html"]
    files = data["files"]
    assert len(files) == 6
    doc = files["work/plan.html"]
    assert doc["kind"] == "document" and doc["format"] == "html"
    res = preview(doc)
    assert "text/html" in res.headers["content-type"] and "onclick=" in res.text
    assert "sandbox allow-scripts" in res.headers["content-security-policy"]
    assert "connect-src 'none'" in res.text and "base-uri 'none'" in res.text
    assert "allow-same-origin" not in res.headers["content-security-policy"]
    pdf_doc = files["./work/plan.pdf#page=2"]
    assert pdf_doc["fragment"] == "page=2" and preview(pdf_doc).headers["x-ctb-pages"] == "2"
    assert preview(files["work/부록%201.csv?v=2&n=4"]).json()["rows"][1] == ["01", "통과"]
    assert preview(files["work/img.png"]).content == PNG
    full = files["work/notes.md#팀원별-수정안"]
    assert full["fragment"] == "팀원별-수정안" and full["id"] == files[f"{folder}/notes.md"]["id"]
    html = preview(full).json()["html"]
    assert "<h2>팀원별 수정안</h2>" in html and "<table>" in html and "<script" not in html
    items = listing()
    assert {link["id"] for link in files.values()} <= {item["id"] for item in items}
    assert [item["format"] for item in items if item["path"] == "work/notes.md"] == ["markdown", "md"]
    assert preview(full).json()["html"] == html


def test_older_linked_documents_are_discovered_without_opening_a_turn(lab):
    (lab / "work").mkdir()
    (lab / "work/sample.html").write_text("<h1>interactive</h1>")
    (lab / "work/sample.md").write_text("## 이전 결과")
    (lab / "outputs/private.html").write_text("not referenced")
    rollout(lab, "older", codex_row("[문서](work/sample.md#이전-결과) [HTML](work/sample.html)"))
    assert {(item["format"], item["kind"]) for item in listing()} == {
        ("html", "document"), ("markdown", "document")}


def test_result_links_stay_scoped_and_recheck_replaced_directories(lab, monkeypatch):
    folder = lab / "work"
    folder.mkdir()
    outside = lab.parent / "private"
    outside.mkdir()
    (outside / "a.csv").write_text("private\n")
    (folder / "a.csv").write_text("safe\n")
    (folder / ".env.csv").write_text("hidden\n")
    (folder / "alias.csv").symlink_to(outside / "a.csv")
    (lab / "link").symlink_to(outside)
    os.mkfifo(folder / "pipe.csv")
    (folder / "code.py").write_text("print('code')")
    md = " ".join(f"[file]({url})" for url in (
        "work/a.csv", "work/alias.csv", "work/.env.csv", "work/pipe.csv", "link/a.csv",
        "work/code.py", "work/%00.csv", "work/%2e%2e/work/a.csv", "../private/a.csv",
        "work/missing.csv", "//work/a.csv", "https://work/a.csv", str(outside / "a.csv")))
    files = linked_answer(monkeypatch, md)["files"]
    assert list(files) == ["work/a.csv"]
    uid = files["work/a.csv"]["id"]
    assert client.get(URL + "/" + uid).status_code == 403
    assert client.get(URL.replace("lab", "lab_wt_run") + "/" + uid, headers=AUTH).status_code == 404
    folder.rename(lab / "moved")
    folder.symlink_to(outside)
    assert client.get(URL + "/" + uid, headers=AUTH).status_code == 404
    assert get(url=TURN_URL).json()["files"] == {}
    assert get(url=TURN_URL.replace("codex_lab", "codex_unknown")).json()["answer"] == md


def test_question_reply_can_link_a_local_file_not_yet_in_the_catalogue(lab, monkeypatch):
    (lab / "docs").mkdir()
    (lab / "docs/checklist.csv").write_text("id\n001\n")
    monkeypatch.setattr(server._question_limiter, "allow", lambda: True)
    monkeypatch.setattr(server._questions, "ask", lambda *args: {
        "answer": "검증", "html": '<p><a href="docs/checklist.csv">검증</a></p>'})
    result = client.post(TURN_URL + "/question", headers=AUTH, json={
        "version": "1" * 24, "provider": "codex", "question": "검증 파일은?"})
    doc = result.json()["files"]["docs/checklist.csv"]
    assert preview(doc).json()["rows"] == [["id"], ["001"]]
    assert listing() == [doc]


def download_url(item, revision=""):
    suffix = "?turn=" + item["turn"] if item.get("turn") else "?revision=" + revision
    return URL + "/" + item["id"] + "/download" + suffix


@pytest.fixture
def checkout(lab, tmp_path):
    other = tmp_path / "external checkout"
    for args in (("init", "-b", "main"), ("commit", "--allow-empty", "-m", "seed"),
                 ("worktree", "add", "--detach", str(other))):
        subprocess.run(["git", "-C", str(lab), "-c", "core.hooksPath=/dev/null",
                        "-c", "user.name=Test", "-c", "user.email=test@invalid.test", *args],
                       capture_output=True, check=True)
    return other


def test_external_worktree_documents_open_only_for_the_recorded_answer(lab, checkout, monkeypatch):
    from test_document_previews import pdf

    files = {"docs/plan.md": b"# Plan", "nodes/desk/README.md": b"# Setup",
             ".omc/v24-dev/pool-v24-abc12345/report.pdf": pdf(),
             ".omc/v24-dev/pool-v24-abc12345/README.md": b"# Bundle",
             ".omc/v24-dev/pool-v24-abc12345/check.html": b"<h1>Checks</h1>",
             ".omc/plans/v24/publish/summary.csv": b"name\nok\n"}
    for path, data in files.items():
        file = checkout / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
    md = " ".join(f"[open](<{checkout}/{path}>)" for path in files)
    result = linked_answer(monkeypatch, md)
    assert not result["file_issues"]
    assert {f["path"] for f in result["files"].values()} == set(files)
    assert listing() == []
    for item in result["files"].values():
        assert item["checkout"] == checkout.name and item["turn"] == "answer"
        assert get(url=download_url(item)).content == files[item["path"]]
        endpoint = URL + "/" + item["id"]
        assert client.get(endpoint, headers=AUTH).status_code == 404
        assert client.get(endpoint + "?turn=other", headers=AUTH).status_code == 404
        assert client.get(endpoint + "/history", headers=AUTH).status_code == 404
        res = get(url=endpoint + "?turn=answer")
        assert res.headers["x-ctb-snapshot"] == "none"
        if item["format"] == "html":
            assert "sandbox allow-scripts" in res.headers["content-security-policy"]
    assert listing() == []
    assert not server._with_result_files("codex_lab", {"html": result["html"]})["files"]
    linked_answer(monkeypatch, "replaced")
    assert client.get(download_url(item), headers=AUTH).status_code == 404


def test_linked_release_excludes_state_symlinks_and_sibling_repositories(lab, checkout, monkeypatch):
    blocked = [".env.md", ".omc/state/secret.md", ".omc/plans/draft.md",
               ".omc/v24-dev/temp/README.md", ".omc/v24-dev/pool-v24-abc12345/.private.md",
               ".omc/logs/history.md", "docs/build/internal.md"]
    for path in blocked:
        file = checkout / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("private")
    outside = checkout.parent / "unrelated"
    outside.mkdir()
    (outside / "private.md").write_text("private")
    (checkout / "link").symlink_to(outside)
    md = " ".join(f"[open](<{checkout}/{path}>)" for path in
                  blocked + [".git/config.md", "link/private.md", "../unrelated/private.md", "%2e%2e/unrelated/private.md"])
    data = linked_answer(monkeypatch, md + f" [open]({outside}/private.md)")
    assert list(data["files"]) == [str(outside / "private.md")]
    assert get(url=download_url(data["files"][str(outside / "private.md")])).content == b"private"
    local = lab / ".omc/v23-dev/kit-abcdef1234/README.md"
    local.parent.mkdir(parents=True)
    local.write_text("# Active")
    item, = linked_answer(monkeypatch, f"[read]({local})")["files"].values()
    assert get(url=download_url(item)).content == b"# Active"
    local.rename(local.with_suffix(".old"))
    local.symlink_to(outside / "private.md")
    assert client.get(download_url(item), headers=AUTH).status_code == 404


def test_recheck_checkout_registration_and_file_version(lab, checkout, monkeypatch):
    path = checkout / "plan.md"
    path.write_text("original")
    item, = linked_answer(monkeypatch, f"[plan](<{path}>)")["files"].values()
    path.write_text("replacement")
    assert client.get(download_url(item), headers=AUTH).status_code == 404
    item, = get(url=TURN_URL).json()["files"].values()
    assert get(url=download_url(item)).content == b"replacement"
    (checkout / ".git").rename(checkout / "old-pointer")
    # Git still lists the path as prunable. It cannot become a home attachment.
    assert client.get(download_url(item), headers=AUTH).status_code == 404
    assert not get(url=TURN_URL).json()["files"]
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    assert client.get(download_url(item), headers=AUTH).status_code == 404
    assert not get(url=TURN_URL).json()["files"]


def test_report_links_in_a_shared_output_folder_are_scoped_to_the_answer(lab, monkeypatch):
    from test_document_previews import pdf, workbook

    folder = lab.parent / "worklog" / "work" / "annual-reports" / "2026"
    folder.mkdir(parents=True)
    contents = {"hwpx": b"original", "pdf": pdf(), "xlsx": workbook(), "md": "# 변경 내역".encode()}
    for ext, data in contents.items():
        (folder / ("report." + ext)).write_bytes(data)
    md = (f"[한글 과제보고서 20쪽]({folder}/report.hwpx) [검토용 PDF]({folder}/report.pdf#page=2) "
          f"[취합용 요약문]({folder}/report.md) [검증 근거표 Excel 12개 시트]({folder}/report.xlsx)")
    result = linked_answer(monkeypatch, md)
    files = {entry["title"].split(".")[-1]: entry for entry in result["files"].values()}
    assert set(files) == set(contents) and listing() == []
    assert files["hwpx"]["download"] and files["pdf"]["fragment"] == "page=2"
    for ext, item in files.items():
        assert item["turn"] == "answer"
        assert get(url=download_url(item)).content == contents[ext]
        base = URL + "/" + item["id"]
        assert client.get(base, headers=AUTH).status_code == 404
        assert client.get(base + "/history", headers=AUTH).status_code == 404
        target = base + "?turn=answer"
        assert client.get(target).status_code == 403
        assert client.get(base + "?turn=other", headers=AUTH).status_code == 404
        assert client.get(target + "&revision=old", headers=AUTH).status_code == 404
        if ext == "hwpx":
            assert client.get(target, headers=AUTH).status_code == 404
            continue
        assert not item.get("download") and not Path(item["path"]).is_absolute()
        if ext == "pdf":
            assert get(url=target + "&page=2").headers["x-ctb-pages"] == "2"
        if ext == "xlsx":
            assert get(url=target + "&sheet=결과 표").json()["sheet"] == "결과 표"
        if ext == "md":
            assert "<h1>변경 내역</h1>" in get(url=target).json()["html"]
    assert listing() == []
    summary = URL + "/" + files["md"]["id"] + "?turn=answer"
    (folder / "report.md").write_text("수정됨")
    assert client.get(summary, headers=AUTH).status_code == 404
    assert client.get(download_url(files["md"]), headers=AUTH).status_code == 404
    book = URL + "/" + files["xlsx"]["id"] + "?turn=answer"
    linked_answer(monkeypatch, "이제 링크가 없는 답변")
    assert client.get(book, headers=AUTH).status_code == 404


@pytest.mark.parametrize("name", ["codex_lab", "claude_lab"])
def test_other_projects_html_report_opens_only_from_the_saved_answer(lab, monkeypatch, name):
    project = lab.parent / "worklog"
    folder = project / "work/review-plans/2026-12-22/dpeb-integration"
    folder.mkdir(parents=True)
    (project / ".git").mkdir()
    doc = folder / "index.html"
    doc.write_text('<h1>본문</h1><details id="sources">상세 근거</details><script>void 0</script>')
    md = f"[본문과 상세 근거를 함께 보는 웹 문서]({doc})"
    answer = TURN_URL.replace("codex_lab", name)
    url = URL.replace("codex_lab", name)
    data = linked_answer(monkeypatch, md, answer)
    assert data["file_issues"] == {}
    item = data["files"][str(doc)]
    assert item["format"] == "html" and item["turn"] == "answer"
    assert item["path"] == str(doc.relative_to(lab.parent))
    assert not any(k in item for k in ("checkout", "download", "home"))
    assert not server._with_result_files(name, {"html": data["html"]})["files"]
    endpoint = url + "/" + item["id"]
    target, original = endpoint + "?turn=answer", endpoint + "/download?turn=answer"
    assert client.get(target).status_code == 403
    for suffix in ("", "/history", "?turn=other", "?turn=answer&revision=old"):
        assert client.get(endpoint + suffix, headers=AUTH).status_code == 404
    response = get(url=target)
    assert response.headers["x-ctb-snapshot"] == "none"
    assert response.headers["content-security-policy"] == "sandbox allow-scripts"
    assert "connect-src 'none'" in response.text and response.content.endswith(doc.read_bytes())
    assert get(url=original).content == doc.read_bytes()
    assert not listing(url)
    linked_answer(monkeypatch, "현재 답변에는 링크가 없습니다.", answer)
    assert client.get(target, headers=AUTH).status_code == 404
    linked_answer(monkeypatch, md, answer)
    doc.write_text("<p>변경됨</p>")
    assert client.get(target, headers=AUTH).status_code == 404
    assert client.get(original, headers=AUTH).status_code == 404


def test_shared_html_link_and_download_require_a_designated_output_directory(lab, monkeypatch):
    project = lab.parent / "another"
    paths = [project / folder / "참고 자료.HTM"
             for folder in ("work", "outputs", "results", "reports", "artifacts", "deliverables")]
    private = [project / "internal.html", project / "src/work/app.html",
               project / "reports/keys/backup.html", project / "work/.state/a.html",
               project / "work/other-repo/index.htm", project / "outputs/access-token.html"]
    for path in paths + private:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("<p>report</p>")
    (project / "work/other-repo/.git").mkdir()
    (project / "work/link.html").symlink_to(private[0])
    (project / "work/hard.htm").hardlink_to(private[0])
    private.extend([project / "work/link.html", project / "work/hard.htm"])
    for label in ("열기", "다운로드"):
        md = " ".join(f"[{label}](<{p}>)" for p in paths + private)
        result = linked_answer(monkeypatch, md)
        assert set(result["files"]) == set(map(str, paths))
        assert set(result["file_issues"]) == set(map(str, private))
        assert "공유 자료 폴더" in result["file_issues"][str(private[0])]
        for item in result["files"].values():
            if label == "열기":
                assert item["format"] == "html" and not item.get("download")
            else:
                assert item["download"]
                assert client.get(URL + "/" + item["id"] + "?turn=answer", headers=AUTH).status_code == 404
            assert get(url=download_url(item)).content == b"<p>report</p>"


@pytest.fixture
def reader(lab):
    (lab.parent / "worklog/.claude/worktrees/run").mkdir(parents=True)
    folder = Path.home() / ".local/state/worklog/session-resume-20261220/reader"
    folder.mkdir(parents=True)
    doc = folder / "Worklog-table-preview.html"
    doc.write_text("<!doctype html><button>보충표 찾기</button>")
    return doc


@pytest.mark.parametrize("name", ["codex_worklog", "claude_worklog", "codex_worklog_wt_run"])
def test_worklog_reader_only_opens_from_the_recorded_answer(reader, monkeypatch, name):
    url = URL.replace("codex_lab", name)
    answer = TURN_URL.replace("codex_lab", name)
    md = f"[DPEB 연구검토본 시제품 열기 →]({reader})"
    data = linked_answer(monkeypatch, md, answer)
    assert not data["file_issues"]
    item = data["files"][str(reader)]
    assert item["format"] == "html" and item["turn"] == "answer"
    assert "checkout" not in item and not item.get("download")
    assert listing(url) == []
    endpoint = url + "/" + item["id"]
    preview_url = endpoint + "?turn=answer"
    assert client.get(preview_url).status_code == 403
    for suffix in ("", "/history", "?turn=other", "?turn=answer&revision=saved-x"):
        assert client.get(endpoint + suffix, headers=AUTH).status_code == 404
    response = get(url=preview_url)
    assert response.headers["x-ctb-snapshot"] == "none"
    assert response.headers["content-security-policy"] == "sandbox allow-scripts"
    assert "connect-src 'none'" in response.text and response.content.endswith(reader.read_bytes())
    assert get(url=endpoint + "/download?turn=answer").content == reader.read_bytes()
    assert not server._with_result_files(name, {"html": data["html"]})["files"]
    assert not get(url=TURN_URL).json()["files"]
    linked_answer(monkeypatch, "링크가 사라진 답변", answer)
    assert client.get(preview_url, headers=AUTH).status_code == 404
    assert not listing(url)


def test_worklog_reader_checks_date_directory_filename_and_version(reader, monkeypatch):
    from urllib.parse import unquote

    answer = TURN_URL.replace("codex_lab", "codex_worklog")
    state = reader.parents[2]
    other = state / "session-resume-20270104/reader/연구 검토.htm"
    other.parent.mkdir(parents=True)
    other.write_text("<p>draft</p>")

    def linked():
        data = linked_answer(monkeypatch, f"[열기](<{other}#chapter>)", answer)
        href, item = next(iter(data["files"].items()))
        assert unquote(href) == str(other) + "#chapter" and item["fragment"] == "chapter"
        return download_url(item).replace("codex_lab", "codex_worklog")

    url = linked()
    assert get(url=url).content == other.read_bytes()
    other.write_text("다른 버전")
    assert client.get(url, headers=AUTH).status_code == 404
    url = linked()
    other.parent.rename(other.parent.with_name("moved"))
    other.parent.symlink_to(other.parent.with_name("moved"))
    assert client.get(url, headers=AUTH).status_code == 404
    assert not get(url=answer).json()["files"]


def test_worklog_reader_does_not_grant_access_to_private_state(reader, monkeypatch):
    answer = TURN_URL.replace("codex_lab", "codex_worklog")
    state = reader.parents[2]
    private = [state / "session-resume-latest/reader/x.html",
               state / "session-resume-20261220/other/x.html", state / "x.html",
               state.parent / "elsewhere/session-resume-20261220/reader/x.html",
               reader.parent / ".private.html", reader.parent / "data.json", reader.parent / "private.pdf",
               reader.parent / "nested/x.html", reader.parent / "test.html.bak"]
    for f in private:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("private")
    alias = reader.parent / "alias.html"
    alias.symlink_to(reader)
    bad = [*private, alias, f"{reader.parent}/%2e%2e/other/x.html", f"{reader.parent}/../other/x.html"]
    md = " ".join(f"[다운로드]({f})" for f in bad)
    assert not linked_answer(monkeypatch, md, answer)["files"]
    missing = reader.with_name("missing.html")
    data = linked_answer(monkeypatch, f"[열기]({missing})", answer)
    assert "찾을 수 없" in data["file_issues"][str(missing)]


def test_shared_attachment_exclusions_and_missing_file_reasons(lab, monkeypatch):
    other = lab.parent / "examples"
    folder = other / "outputs"
    folder.mkdir(parents=True)
    (other / "private.md").write_text("private")
    (folder / ".private.md").write_text("private")
    (folder / "moved.md").symlink_to(other / "private.md")
    (other / "script.html").write_text("<script>alert(1)</script>")
    (folder / "report.md").write_text("ok")
    result = linked_answer(monkeypatch,
        f"[다른 문서]({other}/private.md) [숨김]({folder}/.private.md) [링크]({folder}/moved.md) "
        f"[경로]({folder}/../private.md) [문서]({other}/script.html) [삭제]({folder}/missing.pdf) "
        "[로컬](missing.pdf) [다른 형식](example.py)")
    assert result["files"] == {}
    issues = result["file_issues"]
    assert "찾을 수 없" in issues["missing.pdf"] and "찾을 수 없" in issues[f"{folder}/missing.pdf"]
    assert "폴더" in issues[f"{other}/private.md"] and "형식" in issues["example.py"]
    assert "링크" in issues[f"{folder}/moved.md"]
    full = f"[요약문]({folder}/report.md)"
    item, = linked_answer(monkeypatch, full)["files"].values()
    assert get(url=download_url(item)).content == b"ok"
    folder.rename(other / "renamed")
    folder.symlink_to(other / "renamed")
    assert client.get(URL + "/" + item["id"] + "?turn=answer", headers=AUTH).status_code == 404
    assert client.get(download_url(item), headers=AUTH).status_code == 404


def test_explicit_downloads_can_reference_exact_attachments_in_projects_and_downloads(lab, monkeypatch):
    from urllib.parse import unquote

    other = lab.parent / "worklog" / "work"
    downloads = Path.home() / "Downloads" / "검증 보고서"
    other.mkdir(parents=True)
    downloads.mkdir(parents=True)
    for i, folder in enumerate((other, downloads)):
        for suffix in ("pdf", "hwpx"):
            (folder / f"보고서.{suffix}").write_bytes(f"{i}.{suffix}".encode())
    (other / "링크.pdf").symlink_to(downloads / "보고서.pdf")
    (other / ".비공개.pdf").write_bytes(b"hidden")
    (other / "key.json").write_bytes(b"token")
    (Path.home() / "private.pdf").write_bytes(b"private")
    md = ("문서 | HWPX | PDF\n---|---|---\n"
          + "\n".join(f"{i} | [**다운로드**](<{folder}/보고서.hwpx>) | [다운로드](<{folder}/보고서.pdf>)"
                      for i, folder in enumerate((other, downloads)))
          + f"\n\n[다운로드]({other}/링크.pdf) [다운로드]({other}/key.json) "
            f"[다운로드]({other}/.비공개.pdf) [다운로드]({Path.home()}/private.pdf) "
            f"[다운로드]({other}/../work/보고서.pdf)")
    files = linked_answer(monkeypatch, md)["files"]
    assert len(files) == 5
    assert get(url=download_url(files[str(Path.home() / "private.pdf")])).content == b"private"
    assert listing() == []
    for i, folder in enumerate((other, downloads)):
        for fmt in ("pdf", "hwpx"):
            href = next(k for k in files if unquote(k) == str(folder / f"보고서.{fmt}"))
            item = files[href]
            assert item["turn"] == "answer" and item["download"] is True
            url = download_url(item)
            assert client.get(url).status_code == 403
            assert client.get(url.split("?")[0], headers=AUTH).status_code == 404
            assert client.get(URL + "/" + item["id"], headers=AUTH).status_code == 404
            res = get(url=url)
            assert res.content == f"{i}.{fmt}".encode()
            assert res.headers["content-type"] == "application/octet-stream"
            assert res.headers["x-content-type-options"] == "nosniff"
            assert unquote(res.headers["content-disposition"]) == f"attachment; filename*=UTF-8''보고서.{fmt}"
    last = url
    assert client.get(last.replace("turn=answer", "turn=other"), headers=AUTH).status_code == 404
    (downloads / "보고서.hwpx").unlink()
    (downloads / "보고서.hwpx").symlink_to(other / "보고서.hwpx")
    assert client.get(last, headers=AUTH).status_code == 404
    linked_answer(monkeypatch, "링크가 없는 다른 답변")
    assert client.get(url, headers=AUTH).status_code == 404


def test_original_download_is_raw_and_can_follow_a_selected_revision(lab, monkeypatch):
    data = b"test,001\r\n"
    source = lab / "outputs/check.csv"
    source.write_bytes(data)
    (lab / "report.hwpx").write_bytes(b"original hwpx")
    (lab / "plan.html").write_bytes(b"<!doctype html><b>demo</b>")
    md = "[연차보고서](report.hwpx) [계획](plan.html) [점검](outputs/check.csv)"
    files = linked_answer(monkeypatch, md)["files"]
    assert get(url=download_url(files["report.hwpx"])).content == b"original hwpx"
    assert get(url=download_url(files["plan.html"])).content == b"<!doctype html><b>demo</b>"
    item = files["outputs/check.csv"]
    assert get(url=download_url(item)).content == data
    preview(item)
    source.write_bytes(b"test,002\r\n")
    assert client.get(download_url(item), headers=AUTH).status_code == 409
    listing()
    rev = get("/" + item["id"] + "/history").json()["versions"][0]["id"]
    assert get(url=download_url(item, rev)).content == data
    assert get(url=download_url(item)).content == b"test,002\r\n"
    assert client.get(download_url(item, "not-a-version"), headers=AUTH).status_code == 404


def test_link_variants_are_preserved_as_inert_labels_or_resolved_local_paths(lab, monkeypatch):
    image = lab / "figures/그래프.png"
    image.write_bytes(PNG)
    md = (f"[그림]({image.as_uri()}) ![원본](sandbox:{image}) [외부](https://example.org/) "
          "[무효](javascript:alert(1)) ![데이터](data:text/html,bad) "
          "[서버](file://example.org/figures/그래프.png) [잘못된 인코딩](figures/%ff.png)")
    result = linked_answer(monkeypatch, md)
    assert len(result["files"]) == 2
    assert {x["path"] for x in result["files"].values()} == {"figures/그래프.png"}
    assert all(prefix not in result["html"] for prefix in ["file:", "sandbox:", "javascript:", "data:"])
    assert '<img' not in result['html'] and "https://example.org/" in result["html"]


def test_oversized_attachment_names_the_download_limit(lab, monkeypatch):
    with (lab / "report.hwpx").open("wb") as f:
        f.truncate(64 * 1024 * 1024 + 1)
    files = linked_answer(monkeypatch, "[보고서](report.hwpx)")["files"]
    response = client.get(download_url(files["report.hwpx"]), headers=AUTH)
    assert response.status_code == 413
    assert "다운로드" in response.text and "64 MiB" in response.text
