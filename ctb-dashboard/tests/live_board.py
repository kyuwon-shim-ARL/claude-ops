"""The shipped dashboard page, driven in a real browser.

The board's filtering and the console's controls are DOM behaviour: what is
worth asserting is what a browser does with the shipped HTML and JS, and a
fake DOM would only prove the stub. Everything the page asks for is answered
from here -- canned sessions and pins, the real static JS off disk, nothing
off the machine.
"""

import contextlib
import json
import math
import struct
import tempfile
import time
import wave
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

sync_api = pytest.importorskip("playwright.sync_api")

SRC = Path(__file__).resolve().parents[1] / "src" / "ctb_dashboard"
NOW = 1_800_000_000


def _page_html():
    env = Environment(loader=FileSystemLoader(str(SRC / "templates")))
    return env.get_template("index.html").render(
        csp_nonce="test", dashboard_url="", asset_v="test"
    )


def _session(name, *, state="idle", age=60, context=""):
    """`age` is seconds before now, on the same clock the browser uses.

    The board's age filter compares last_activity against the browser's own
    Date.now(), so these have to be wall-clock. They used to be offsets from
    a fixed NOW that sits in the future, which made every session read as
    "recent" no matter what age it was given -- and would have flipped them
    all to "old" on its own, silently, the day real time passed it.
    """
    ts = time.time() - age
    return {
        "name": name,
        "state": state,
        "updated_at": ts,
        "last_activity": ts,
        "work_context": context,
    }


SESSIONS = [
    _session("claude_alpha", state="working"),
    # A repo with a worktree beside it: the grid groups these two under one
    # header, and the header carries a count the filter has to keep honest.
    _session("claude_alpha_wt_topic", state="idle"),
    _session("claude_beta", state="waiting"),
    # Three days since it last did anything: the one session the age filter
    # can reach, and the one the palette must still find while it is
    # filtered away.
    _session("claude_gamma", state="idle", age=3 * 86400),
    _session("claude_delta", state="idle", context="alpha mentioned here"),
]
# A pane worth scrolling and searching: 120 lines, with "needle" on three of
# them so a find has more than one place to go.
LOG = "\n".join(
    ("line %03d needle here" % i) if i in (7, 61, 118) else ("line %03d ordinary output" % i)
    for i in range(120)
)

QUADS = {"Q1": ["claude_alpha", "claude_alpha_wt_topic"],
         "Q2": ["claude_beta"], "Q3": [], "Q4": []}

# Set before open_board() to change what the page meets from its first request:
# STREAM "abort" (default) or "hang"; PIN_READS_TO_FAIL, how many GETs of
# /api/pinned die on the network before they start succeeding.
STREAM = "abort"
PIN_READS_TO_FAIL = 0


def _tone_wav(path):
    """A steady 440 Hz tone, one second, loud enough to clear the console's
    silence gate. Chromium loops it, so the fake microphone never goes quiet
    (its built-in fake source only beeps about once a second)."""
    rate = 16000
    frames = b"".join(
        struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / rate)))
        for i in range(rate))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)


@contextlib.contextmanager
def open_board(theme=None, init=None, touch=False, mic=False, land=False, query=""):
    """The real dashboard page, fed canned sessions, in a real browser.

    `theme` picks one of the console's three palettes ('dark', 'light',
    'parchment'); the default follows the headless browser, which is light.
    `init` is script run before the page's own, for what has to exist from
    the first line -- acquireVsCodeApi, to be the VSCode webview.
    `land` loads the page the way a user does -- no `?board` -- so the console
    opens by itself; by default the board stays up, which is what the tests of
    the board and of an explicitly opened console expect. `query` is an extra
    query string for a `land` load, e.g. a deep link `session=claude_beta`.
    `touch` gives the page a touchscreen, so page.tap() sends real touch events.
    `mic` launches Chromium with its fake media device (a steady tone from a generated WAV), so
    getUserMedia and MediaRecorder really run, and answers the /api/stt routes
    from page.ctb_stt / page.ctb_stt_timings.
    """
    with sync_api.sync_playwright() as p, tempfile.TemporaryDirectory() as tmp:
        tone = Path(tmp) / "tone.wav"
        _tone_wav(tone)
        try:
            # The default headless shell ignores the secure-origin flag below;
            # channel="chromium" is the full browser in new headless mode.
            browser = p.chromium.launch(
                **({"channel": "chromium"} if mic else {}),
                args=["--use-fake-ui-for-media-stream",
                      "--use-fake-device-for-media-stream",
                      "--use-file-for-fake-audio-capture=%s" % tone,
                      # getUserMedia only exists in a secure context, and the
                      # fixture serves plain http.
                      "--unsafely-treat-insecure-origin-as-secure="
                      "http://ctb.test"] if mic else [])
        except Exception as exc:  # no browser installed on this host
            pytest.skip(f"chromium unavailable: {exc}")
        page = browser.new_page(has_touch=touch)
        if mic:
            page.context.grant_permissions(["microphone"],
                                           origin="http://ctb.test")
        # Every write the page makes, in order -- the pin endpoint is the only
        # one under test here, and asserting on what it was sent is the only
        # way to know a control actually did something.
        posted = []
        accepted = []
        page.ctb_posted = posted
        page.ctb_accepted = accepted
        page.ctb_keys = []
        page.ctb_created = []
        page.ctb_projects = [
            {"name": "atlas", "is_git": True, "session_exists": False},
            {"name": "borealis", "is_git": False, "session_exists": False},
        ]
        page.ctb_log = LOG
        page.ctb_log_hash = "h1"
        # See the /log route below: off by default, so no existing expectation
        # about the canned pane changes.
        page.ctb_log_window = False
        page.ctb_hold_log = False
        page.ctb_held = []
        page.ctb_sessions = [dict(x) for x in SESSIONS]
        page.ctb_gone = set()
        page.ctb_uploads = []
        page.ctb_briefs = []
        # Set to a list to hold /brief answers: each request lands there as a
        # route, to be fulfilled by the test when it wants the answer to arrive.
        page.ctb_hold_briefs = None
        # Set to a list to hold /prompt answers the same way: the test
        # releases each one with route.fulfill when it wants the send to land.
        page.ctb_hold_prompts = None
        page.ctb_stream = STREAM
        page.ctb_hung = []
        page.ctb_pin_reads_to_fail = PIN_READS_TO_FAIL
        page.ctb_delete_queue = {}
        # Codex visualization refs the list route answers with, and the page the
        # per-id route serves (a test may swap in a real rendered fragment).
        page.ctb_visuals = []
        page.ctb_visual_html = "<!doctype html><title>v</title><p id=hi>hello vis</p>"
        # What /api/ten-seconds was sent, and what GET gives back.
        page.ctb_ten = []
        # Push-to-talk (mic=True only): what /api/stt received, what
        # /api/stt/timing received, and the status the timing POST answers.
        page.ctb_stt = []
        page.ctb_stt_timings = []
        page.ctb_stt_timing_status = 204
        page.ctb_stt_delay_ms = 0       # held before /api/stt answers
        page.ctb_stt_status = 200       # 200 answers with text; else an error

        def set_state(name, state):
            """Change a session's state and make the board fetch it now.

            The board's own poll is on a 5s timer; the visibility handler
            refetches immediately, which is the same code path.
            """
            for sess in page.ctb_sessions:
                if sess["name"] == name:
                    sess["state"] = state
            page.evaluate(
                "() => document.dispatchEvent(new Event('visibilitychange'))")
            page.wait_for_timeout(120)

        page.ctb_set_state = set_state

        def drop_session(name):
            """End a session for real: it leaves the list AND its pane 404s.

            Without the 404 the console keeps polling a pane that answers
            happily, which hid the path where a poll failure calls
            sessionGone() and rebuilds the rail.
            """
            page.ctb_gone.add(name)
            page.ctb_sessions = [x for x in page.ctb_sessions
                                 if x["name"] != name]
            page.evaluate(
                "() => document.dispatchEvent(new Event('visibilitychange'))")
            page.wait_for_timeout(120)

        page.ctb_drop_session = drop_session

        def release_log(index=0):
            """Answer a request the route was told to hold."""
            route_obj, body = page.ctb_held.pop(index)
            route_obj.fulfill(status=200, content_type="application/json",
                              body=json.dumps(body))

        page.ctb_release_log = release_log
        # A control token the page already has: without one the first write
        # opens a window.prompt(), which a headless browser dismisses.
        # try/catch: the init script also runs inside sandboxed iframes (the Codex
        # visualization sheet), where localStorage throws by design.
        page.add_init_script(
            "try { localStorage.setItem('ctb.controlToken', 'test-token'); } catch (e) {}")
        if init:
            page.add_init_script(init)
        if theme:
            page.add_init_script(
                "try { localStorage.setItem('ctb_theme', %s); } catch (e) {}" % json.dumps(theme))
        # Tailwind is blocked with the rest of the network, and the page hides
        # its empty state with Tailwind's `.hidden`. Without the rule, every
        # visibility assertion below would pass on a visible element.
        # Two stylesheet edits, both so a colour read is the colour that ends
        # up on screen:
        #   .hidden -- Tailwind is blocked with the rest of the network, and
        #     the page hides its empty state with it, so without the rule
        #     every visibility assertion would pass on a visible element;
        #   transitions off -- the controls fade between backgrounds, and
        #     getComputedStyle during a fade reports the interpolated value.
        #     Read immediately after opening the console, that is still the
        #     colour it started from, which quietly made a colour assertion
        #     pass no matter what the rule said.
        page.add_init_script(
            "document.addEventListener('DOMContentLoaded', () => {"
            "  const s = document.createElement('style');"
            "  s.textContent = '.hidden{display:none!important}'"
            "    + '*,*::before,*::after{transition:none!important;"
            "       animation:none!important}';"
            "  document.head.appendChild(s); })"
        )

        # Every path the page fetched, in order. Used to assert that something
        # did NOT refetch.
        requests = []
        page.ctb_requests = requests

        def route(r):
            url = r.request.url
            requests.append(url.split("http://ctb.test", 1)[-1].split("?")[0])
            path = url.split("http://ctb.test", 1)[-1].split("?")[0]
            if mic and path == "/api/stt/config":
                return r.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"enabled": True,
                                                  "model": "gpt-transcribe"}))
            if mic and path == "/api/stt/timing":
                page.ctb_stt_timings.append(json.loads(r.request.post_data or "{}"))
                return r.fulfill(status=page.ctb_stt_timing_status, body="")
            if mic and path == "/api/stt":
                page.ctb_stt.append({
                    "content_type": r.request.headers.get("content-type", ""),
                    "size": len(r.request.post_data_buffer or b""),
                    "token": r.request.headers.get("x-ctb-secret", ""),
                })
                if page.ctb_stt_delay_ms:
                    time.sleep(page.ctb_stt_delay_ms / 1000)
                if page.ctb_stt_status != 200:
                    return r.fulfill(status=page.ctb_stt_status,
                                     content_type="application/json",
                                     body='{"detail":"busy"}')
                return r.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({
                                     "text": "테스트 받아쓰기", "seconds": 1,
                                     "server_ms": {"body": 5, "probe": 3, "hints": 1,
                                                   "transcribe": 400, "total": 409},
                                     "spent_today": 1, "daily_limit": 1800}))
            if path.startswith("/api/pinned"):
                if r.request.method == "POST":
                    body = json.loads(r.request.post_data or "{}")
                    posted.append(body)
                    if getattr(page, "ctb_refuse_writes", False):
                        # What the server sends when the control token is
                        # missing or wrong. A refused write changes nothing:
                        # `posted` records the attempt, `accepted` is state.
                        return r.fulfill(status=403, content_type="application/json",
                                         body='{"detail":"forbidden"}')
                    accepted.append(body)
                    # The real server answers with the set it now holds.
                    return r.fulfill(status=200, content_type="application/json",
                                     body=json.dumps(body))
                # A read that dies on the network: what a phone's first
                # request after coming back from the background often does.
                if page.ctb_pin_reads_to_fail > 0:
                    page.ctb_pin_reads_to_fail -= 1
                    return r.abort()
                return r.fulfill(status=200, content_type="application/json",
                                 body=json.dumps(accepted[-1] if accepted else QUADS))
            if path.startswith("/api/sessions/stream"):
                # "hang": a stream that neither delivers nor errors -- an iOS
                # PWA's EventSource after the app comes back. No onerror, so
                # no reconnect. Held so the route is never answered.
                if page.ctb_stream == "hang":
                    page.ctb_hung.append(r)
                    return None
                return r.abort()
            if (path.startswith("/api/sessions/") and path.endswith("/prompt")
                    and page.ctb_hold_prompts is not None):
                page.ctb_hold_prompts.append(r)
                return None
            if path.startswith("/api/sessions/") and path.endswith("/key"):
                # What key the console actually asked tmux for. "a request was
                # made" is not the assertion worth making about a key.
                page.ctb_keys.append(json.loads(r.request.post_data or "{}"))
                return r.fulfill(status=200, content_type="application/json",
                                 body='{"ok":true}')
            if path.startswith("/api/sessions/") and path.endswith("/brief"):
                page.ctb_briefs.append({
                    "session": path.split("/")[3],
                    "token": r.request.headers.get("x-ctb-secret", ""),
                })
                if page.ctb_hold_briefs is not None:
                    return page.ctb_hold_briefs.append(r)
                return r.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"text": "테스트 요약입니다."}))
            if path.startswith("/api/sessions/") and path.endswith("/upload"):
                # What the page actually sent: the session in the path, the
                # name in the query, the bytes in the body. A test that only
                # counted requests would not notice an upload aimed at the
                # wrong session.
                who = path.split("/")[3]
                qname = ""
                for part in url.split("?", 1)[-1].split("&"):
                    if part.startswith("filename="):
                        from urllib.parse import unquote
                        qname = unquote(part[9:])
                page.ctb_uploads.append({
                    "session": who,
                    "filename": qname,
                    "body": r.request.post_data or "",
                    "token": r.request.headers.get("x-ctb-secret", ""),
                    "content_type": r.request.headers.get("content-type", ""),
                })
                if getattr(page, "ctb_upload_fail", None):
                    return r.fulfill(status=page.ctb_upload_fail,
                                     content_type="application/json",
                                     body='{"detail":"너무 큽니다"}')
                return r.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({
                                     "session": who, "name": qname,
                                     "path": "/home/someone/projects/demo/.ctb-uploads/" + qname,
                                     "dir": "/home/someone/projects/demo/.ctb-uploads",
                                     "bytes": len(r.request.post_data or "")}))
            if path == "/api/ten-seconds":
                if r.request.method == "POST":
                    page.ctb_ten.append({"ts": "2026-12-09T10:15:00+09:00",
                                         **json.loads(r.request.post_data or "{}")})
                    return r.fulfill(status=200, content_type="application/json",
                                     body='{"ok":true}')
                return r.fulfill(status=200, content_type="application/json",
                                 body=json.dumps(list(reversed(page.ctb_ten))))
            if "/visualizations" in path and path.startswith("/api/sessions/"):
                tail = path.split("/visualizations", 1)[1]
                if not tail:
                    return r.fulfill(status=200, content_type="application/json",
                                     body=json.dumps(page.ctb_visuals))
                return r.fulfill(status=200, content_type="text/html",
                                 headers={"Content-Security-Policy": "sandbox allow-scripts"},
                                 body=page.ctb_visual_html)
            if path.startswith("/api/sessions/") and path.endswith("/log"):
                who = path.split("/")[3]
                if who in page.ctb_gone:
                    # What the server says about a pane that is not there.
                    return r.fulfill(status=404, content_type="application/json",
                                     body='{"detail":"no such session"}')
                # A real pane: long enough to scroll, with a word that appears
                # more than once so a find has somewhere to step to.
                body = {"log": page.ctb_log, "hash": page.ctb_log_hash,
                        "cols": 80, "ghost": False}
                if "since=" + page.ctb_log_hash in url:
                    body = {"unchanged": True}
                # Opt-in, because most tests want the whole canned pane at any
                # depth. A test about LOADING history needs the other thing: a
                # window that really only holds the last N lines, so asking for
                # more brings something back.
                elif page.ctb_log_window:
                    asked = 0
                    for part in url.split("?", 1)[-1].split("&"):
                        if part.startswith("lines="):
                            asked = int(part[6:] or 0)
                    if asked:
                        rows = page.ctb_log.split("\n")
                        body["log"] = "\n".join(rows[-asked:])
                        body["hash"] = "%s-%d" % (page.ctb_log_hash,
                                                  min(asked, len(rows)))
                # Held until the test releases it: the only way to assert on
                # what happens while a fetch is still in flight.
                if page.ctb_hold_log:
                    page.ctb_held.append((r, body))
                    return
                return r.fulfill(status=200, content_type="application/json",
                                 body=json.dumps(body))
            if path.startswith("/api/sessions/") and path.endswith("/delete-check"):
                # An unsafe worktree, by default: the one case the trash
                # button still has to ask about.
                return r.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"safe": False, "is_worktree": True,
                                                  "reasons": ["커밋되지 않은 변경사항이 있습니다"]}))
            if path.startswith("/api/sessions/") and path.endswith("/delete"):
                # A test can queue a specific sequence of answers per session
                # (e.g. 409-plain then 409-worktree, to drive the automatic
                # retry); otherwise every delete looks like an unsafe
                # worktree, the one case that still has to ask.
                who = path.split("/")[3]
                queue = page.ctb_delete_queue.get(who)
                if queue:
                    status, body = queue.pop(0)
                    return r.fulfill(status=status, content_type="application/json",
                                     body=json.dumps(body))
                return r.fulfill(status=409, content_type="application/json",
                                 body=json.dumps({"status": "blocked",
                                                  "check": {"is_worktree": True,
                                                            "reasons": ["커밋되지 않은 변경사항이 있습니다"]}}))
            if path.startswith("/api/sessions/create"):
                page.ctb_created.append(json.loads(r.request.post_data or "{}"))
                # What the server answers when tmux really did start one.
                return r.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"session": "claude_fresh",
                                                  "status": "created"}))
            if path.startswith("/api/projects"):
                return r.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({
                                     "root": "/home/someone/projects",
                                     "projects": page.ctb_projects}))
            if path.startswith("/api/sessions/") and path.endswith("/turns"):
                return r.fulfill(json={"turns": [], "revision": "empty"})
            if path.startswith("/api/sessions/") and path.endswith("/controls"):
                return r.fulfill(json={"provider": path.split('/')[3].split('_')[0], "target": "a"*24,
                                       "models": [], "choices": [], "usage": {}})
            if path.startswith("/api/sessions"):
                # Mutable, so a test can change what the board sees next and
                # then force a refetch -- the only way to assert on what the
                # console's rail does when a session changes state under it.
                # A fresh stamp per answer, as the server's poller gives every
                # poll its own updated_at: the board tells snapshots apart by it.
                page.ctb_polls = getattr(page, "ctb_polls", 0) + 1
                return r.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"sessions": page.ctb_sessions,
                                                  "updated_at": NOW + page.ctb_polls}))
            if path.startswith("/static/"):
                f = SRC / path.lstrip("/")
                if not f.exists():
                    return r.fulfill(status=404, body="")
                # Bytes, not text: the parchment theme pulls a jpg, and
                # decoding it as UTF-8 threw inside the route handler, which
                # playwright reports as a pile of unrelated fulfill errors.
                ctype = {
                    ".html": "text/html",
                    ".js": "application/javascript",
                    ".css": "text/css",
                    ".jpg": "image/jpeg",
                    ".png": "image/png",
                }.get(f.suffix, "text/plain")
                return r.fulfill(status=200, content_type=ctype, body=f.read_bytes())
            if path in ("/", ""):
                return r.fulfill(status=200, content_type="text/html",
                                 body=_page_html())
            if path == "/__deny_writes":
                return r.fulfill(status=200, body="")
            return r.fulfill(status=200, content_type="application/json", body="{}")

        # Nothing leaves the machine: the CDN fonts and Tailwind are not what
        # is under test, and a suite that needs the network is a flaky suite.
        # Registered first so the page's own routes, added below, win.
        # An exception thrown inside the page is a failure, not a detail.
        # A missing function left a whole update path dead -- the rail simply
        # stopped following its sessions -- and every one of these tests went
        # on passing, because nothing was watching the console.
        page.ctb_errors = []

        def note_error(exc):
            # The CDN is blocked on purpose (see the catch-all abort below),
            # so the page's own Tailwind config call has nothing to call.
            # That one is the fixture's doing, not the page's.
            if "tailwind is not defined" in str(exc):
                return
            page.ctb_errors.append(str(exc))

        page.on("pageerror", note_error)

        page.route("**", lambda r: r.abort())
        page.route("http://ctb.test/**", route)
        page.goto("http://ctb.test/?" + (query if land else "board=1"))
        if not land:
            page.wait_for_selector('[data-session-name="claude_alpha"]')
        try:
            yield page
            assert not page.ctb_errors, (
                "the page threw: " + " | ".join(page.ctb_errors))
        finally:
            browser.close()


@pytest.fixture
def board():
    with open_board() as page:
        yield page


