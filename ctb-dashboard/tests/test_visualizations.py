"""Codex's `visualize{...}` references, read from the rollout and rendered.

The TUI cannot draw them; the console can. The client never names a path: the
allowed set is re-derived from the session's own rollout on every request.
"""

import json
import os
import sys

import pytest
from fastapi.testclient import TestClient

import ctb_dashboard.server as srv
from ctb_dashboard import answer_source, visualize

client = TestClient(srv.app)


def _msg(text, role="assistant", typ="response_item", ts=None):
    return json.dumps({"type": typ, **({"timestamp": ts} if ts else {}), "payload": {
        "type": "message", "role": role,
        "content": [{"type": "output_text", "text": text}]}})


@pytest.fixture
def env(tmp_path, monkeypatch):
    frag = tmp_path / "a.html"
    frag.write_text("<section>one</section>")
    frag2 = tmp_path / "b.html"
    frag2.write_text("<section>two</section>")
    secret = tmp_path / "secret.txt"
    secret.write_text("nope")
    rollout = tmp_path / "rollout.jsonl"
    rows = [
        _msg("hi"),
        _msg('first\n\nvisualize{"path":"%s"}\n\nmore' % frag),
        # A user message and a non-.html path and a missing file are all ignored.
        _msg('visualize{"path":"%s"}' % frag2, role="user"),
        _msg('visualize{"path":"%s"}' % secret),
        _msg('visualize{"path":"%s/missing.html"}' % tmp_path),
        _msg('second visualize{"path":"%s","mode":"wide","title":"T"}' % frag2),
        # The same text echoed as an event is not a second reference.
        _msg('visualize{"path":"%s"}' % frag2, typ="event_msg"),
    ]
    rollout.write_text("\n".join(rows) + "\n")
    monkeypatch.setattr(answer_source, "codex_rollout", lambda name, **k: str(rollout))
    monkeypatch.setattr(visualize, "codex_rollouts", lambda name, **k: [str(rollout)])
    monkeypatch.setattr(visualize, "CACHE_DIR", str(tmp_path / "cache"))
    stub = tmp_path / "render.py"
    stub.write_text(
        "import sys\n"
        "src, out = sys.argv[1], sys.argv[2]\n"
        "open(out, 'w').write('<html>RENDERED:' + open(src).read() + '</html>')\n")
    monkeypatch.setattr(visualize, "find_render_script", lambda: str(stub))
    return {"frag": frag, "frag2": frag2, "rollout": rollout, "stub": stub, "tmp": tmp_path}


def test_list_parses_assistant_refs_in_order_and_filters(env):
    r = client.get("/api/sessions/codex_x/visualizations")
    assert r.status_code == 200
    items = r.json()
    assert [i["path"] for i in items] == [str(env["frag"]), str(env["frag2"])]
    assert items[1]["mode"] == "wide" and items[1]["title"] == "T"
    assert items[0]["mode"] == "" and items[0]["title"] == ""
    assert all(len(i["id"]) >= 8 for i in items)
    assert items[0]["id"] == visualize.ref_id(str(env["frag"]))
    assert items[0]["id"] != items[1]["id"]


def test_claude_session_is_404(env):
    assert client.get("/api/sessions/claude_x/visualizations").status_code == 404
    assert client.get("/api/sessions/claude_x/visualizations/abc").status_code == 404


def test_render_returns_sandboxed_html(env):
    vid = client.get("/api/sessions/codex_x/visualizations").json()[0]["id"]
    r = client.get(f"/api/sessions/codex_x/visualizations/{vid}")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["content-security-policy"] == "sandbox allow-scripts"
    assert "RENDERED:<section>one</section>" in r.text


def test_an_id_not_in_the_rollout_is_404(env):
    # The secret file exists and ends in .txt; even an .html file that exists
    # on disk is refused unless this session's rollout names it.
    other = env["tmp"] / "other.html"
    other.write_text("<p>x</p>")
    for vid in (visualize.ref_id(str(other)), visualize.ref_id(str(env["tmp"] / "secret.txt")), "zzzz"):
        assert client.get(f"/api/sessions/codex_x/visualizations/{vid}").status_code == 404


def test_path_in_the_url_cannot_smuggle_a_file(env):
    r = client.get("/api/sessions/codex_x/visualizations/..%2F..%2Fetc%2Fpasswd")
    assert r.status_code in (404, 422)


def test_cache_rerenders_when_the_fragment_changes(env):
    vid = client.get("/api/sessions/codex_x/visualizations").json()[0]["id"]
    url = f"/api/sessions/codex_x/visualizations/{vid}"
    assert "one" in client.get(url).text
    # Unchanged: served from cache, the renderer is not run again.
    env["stub"].write_text("raise SystemExit(3)")
    assert "one" in client.get(url).text
    env["stub"].write_text(
        "import sys\nopen(sys.argv[2], 'w').write('<html>V2:' + open(sys.argv[1]).read() + '</html>')\n")
    env["frag"].write_text("<section>changed</section>")
    st = os.stat(env["frag"])
    os.utime(env["frag"], ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    r = client.get(url)
    assert "V2:<section>changed</section>" in r.text
    # Only the current render is kept for this id.
    left = [f for f in os.listdir(visualize.CACHE_DIR) if f.startswith(vid)]
    assert len(left) == 1


def test_render_failure_is_502_in_korean(env):
    env["stub"].write_text("import sys; sys.stderr.write('boom'); sys.exit(1)")
    vid = client.get("/api/sessions/codex_x/visualizations").json()[0]["id"]
    r = client.get(f"/api/sessions/codex_x/visualizations/{vid}")
    assert r.status_code == 502
    assert "시각화" in r.json()["detail"]


def test_render_timeout_is_502(env, monkeypatch):
    monkeypatch.setattr(visualize, "RENDER_TIMEOUT_S", 0.5)
    env["stub"].write_text("import time; time.sleep(5)")
    vid = client.get("/api/sessions/codex_x/visualizations").json()[0]["id"]
    r = client.get(f"/api/sessions/codex_x/visualizations/{vid}")
    assert r.status_code == 502


def test_missing_plugin_is_404(env, monkeypatch):
    monkeypatch.setattr(visualize, "find_render_script", lambda: None)
    vid = client.get("/api/sessions/codex_x/visualizations").json()[0]["id"]
    r = client.get(f"/api/sessions/codex_x/visualizations/{vid}")
    assert r.status_code == 404


def test_locator_picks_the_highest_version(tmp_path, monkeypatch):
    for v in ("1.0.9", "1.0.131", "1.0.100"):
        d = tmp_path / v / "skills" / "visualize" / "scripts"
        d.mkdir(parents=True)
        (d / "render.py").write_text("")
    monkeypatch.setattr(visualize, "PLUGIN_ROOT", str(tmp_path))
    assert "/1.0.131/" in visualize.find_render_script()
    monkeypatch.setattr(visualize, "PLUGIN_ROOT", str(tmp_path / "nope"))
    assert visualize.find_render_script() is None


def test_refs_are_read_from_every_rollout_the_codex_process_holds(env, monkeypatch):
    """One Codex process keeps several rollouts open (the main thread and its
    sub-agents'). The newest-modified one is often a sub-agent's, with no
    reference in it; the main thread's references must still be found, and
    all of them come back in time order across files."""
    main = env["tmp"] / "main.jsonl"
    main.write_text(_msg('visualize{"path":"%s"}' % env["frag"], ts="2026-12-08T09:00:00Z") + "\n"
                    + _msg('visualize{"path":"%s"}' % env["frag2"], ts="2026-12-08T11:00:00Z") + "\n")
    sub = env["tmp"] / "sub.jsonl"
    sub.write_text(_msg('visualize{"path":"%s"}' % env["frag2"], ts="2026-12-08T10:00:00Z") + "\n"
                   + _msg("sub-agent work, no picture", ts="2026-12-08T12:00:00Z") + "\n")
    monkeypatch.setattr(visualize, "codex_rollouts", lambda name, **k: [str(main), str(sub)])
    items = client.get("/api/sessions/codex_x/visualizations").json()
    assert [i["path"] for i in items] == [str(env["frag"]), str(env["frag2"]), str(env["frag2"])]


def test_codex_rollouts_lists_every_open_rollout_oldest_first(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    (proc / "42" / "fd").mkdir(parents=True)
    (proc / "42" / "comm").write_text("codex\n")
    files = []
    for i, n in enumerate(["rollout-2026-12-08T09-00-00-a.jsonl", "rollout-2026-12-08T10-00-00-b.jsonl"]):
        day = tmp_path / "sessions/2026/12/08"
        day.mkdir(parents=True, exist_ok=True)
        f = day / n
        f.write_text("{}\n")
        os.utime(f, (1000 + i, 1000 + i))
        os.symlink(f, proc / "42" / "fd" / str(10 + i))
        files.append(str(f))
    monkeypatch.setattr(answer_source, "pane_of", lambda name, tmux: (None, 41))
    monkeypatch.setattr(answer_source, "descendants", lambda pid, root: [42])
    assert answer_source.codex_rollouts("codex_x", proc_root=str(proc)) == files
    assert answer_source.codex_rollout("codex_x", proc_root=str(proc)) == files[-1]


def test_real_codex_reference_markers_are_understood(env, monkeypatch):
    """Codex wraps the reference in private-use markers -- U+E200 before the
    name, U+E202 between the name and the JSON, U+E201 after it. Copied from
    a real rollout (2026-12-08, worklog)."""
    real = env["tmp"] / "real.jsonl"
    real.write_text(_msg('보입니다.\n\nvisualize{"path":"%s"}\n\n다음' % env["frag"]) + "\n")
    monkeypatch.setattr(visualize, "codex_rollouts", lambda name, **k: [str(real)])
    items = client.get("/api/sessions/codex_x/visualizations").json()
    assert [i["path"] for i in items] == [str(env["frag"])]


def test_a_reference_older_than_the_answer_tail_is_still_found(env, monkeypatch):
    """The answer reader keeps only the last 8MB; a busy Codex session writes
    that in a few hours, and the picture still on screen can be further back."""
    big = env["tmp"] / "big.jsonl"
    filler = _msg("x" * 1000)
    big.write_text(_msg('visualize{"path":"%s"}' % env["frag"]) + "\n"
                   + (filler + "\n") * 200)
    monkeypatch.setattr(visualize, "codex_rollouts", lambda name, **k: [str(big)])
    import ctb_dashboard.answer_source as a
    monkeypatch.setattr(a, "TAIL_BYTES", 10_000)
    items = client.get("/api/sessions/codex_x/visualizations").json()
    assert [i["path"] for i in items] == [str(env["frag"])]
