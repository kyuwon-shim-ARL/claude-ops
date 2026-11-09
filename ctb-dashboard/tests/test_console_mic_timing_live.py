"""Push-to-talk timing, in a real browser with Chromium's fake microphone:
hold the mic key, let go, and the clip goes to /api/stt; the phases of that
round trip are shown on the status line and reported to /api/stt/timing.

The fake microphone plays a steady tone (see live_board), so the console's
silence gate -- which drops a clip whose level meter never peaked -- always
sees signal; the key is released once the meter has actually heard it.
"""

import re

from live_board import open_board

MIC = "#ctb-console button[aria-label='음성 입력']"
TEXTAREA = "#ctb-console textarea"


def _ready(page):
    page.evaluate("name => window.ctbConsole.open(name)", "claude_alpha")
    page.wait_for_selector("#ctb-console [data-line]")
    # Hidden until /api/stt/config has answered.
    page.wait_for_function(
        "sel => { const b = document.querySelector(sel);"
        " return b && getComputedStyle(b).display !== 'none'; }", arg=MIC)


def _wait_for_signal(page):
    # The meter draws its level as the box-shadow spread (2px + level * 12px);
    # a spread past 5px is a level of 0.25, well over the gate's 0.10.
    page.wait_for_function(
        "sel => { const m = document.querySelector(sel).style.boxShadow"
        ".match(/([\\d.]+)px$/); return !!m && parseFloat(m[1]) > 5; }",
        arg=MIC)
    # speak_ms is asserted >= 800: keep the key down that long.
    page.wait_for_timeout(900)


def _hold_mic(page):
    _ready(page)
    box = page.locator(MIC).bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.wait_for_selector(MIC + "[data-listening]")
    _wait_for_signal(page)
    page.mouse.up()


def _draft(page):
    return page.evaluate("sel => document.querySelector(sel).value", TEXTAREA)


def _wait_for_timing(page):
    for _ in range(80):
        if page.ctb_stt_timings:
            return page.ctb_stt_timings[-1]
        page.wait_for_timeout(100)
    raise AssertionError("no /api/stt/timing report arrived")


def test_hold_sends_audio_fills_draft_and_reports_phases():
    with open_board(mic=True) as page:
        page.ctb_stt_delay_ms = 700
        _hold_mic(page)
        page.wait_for_function(
            "sel => document.querySelector(sel).value.includes('테스트 받아쓰기')",
            arg=TEXTAREA)
        assert len(page.ctb_stt) == 1
        sent = page.ctb_stt[0]
        assert sent["size"] > 0
        assert sent["content_type"].startswith(("audio/webm", "audio/ogg", "audio/mp4"))
        assert sent["token"] == "test-token"
        assert _draft(page).strip() == "테스트 받아쓰기"

        page.wait_for_function("() => document.body.innerText.includes('받아쓰기 0.4s')")
        text = page.evaluate("() => document.body.innerText")
        line = next(l for l in text.splitlines() if "마이크" in l and "받아쓰기" in l)
        shown = dict(re.findall(r"(마이크|마무리|전송|받아쓰기) (\d+\.\d)s", line))
        assert set(shown) == {"마이크", "마무리", "전송", "받아쓰기"}, line

        t = _wait_for_timing(page)
        assert len(page.ctb_stt_timings) == 1
        for k in ("mic_open_ms", "speak_ms", "finalize_ms", "request_ms", "upload_ms"):
            assert isinstance(t[k], (int, float)) and t[k] >= 0, k
        assert t["speak_ms"] >= 800
        assert t["bytes"] > 0
        assert t["outcome"] == "ok"
        assert t["hidden"] is False
        assert (t["srv_body_ms"], t["srv_transcribe_ms"], t["srv_total_ms"]) == (5, 400, 409)
        # The numbers add up to the wait the user felt: what the round trip
        # took, less what the server spent probing/hinting/transcribing, is
        # what 전송 shows (the server's own `body` clock includes the upload,
        # so `total` must not be taken off).
        assert t["request_ms"] >= 700
        expected = t["request_ms"] - (3 + 1 + 400)
        assert abs(t["upload_ms"] - expected) < 1
        assert shown["전송"] == "%.1f" % (t["upload_ms"] / 1000)
        assert shown["받아쓰기"] == "0.4"
        assert shown["마이크"] == "%.1f" % (t["mic_open_ms"] / 1000)
        assert shown["마무리"] == "%.1f" % (t["finalize_ms"] / 1000)


def test_failing_timing_post_leaves_the_draft_alone():
    with open_board(mic=True) as page:
        page.ctb_stt_timing_status = 500
        _hold_mic(page)
        page.wait_for_function(
            "sel => document.querySelector(sel).value.includes('테스트 받아쓰기')",
            arg=TEXTAREA)
        _wait_for_timing(page)
        page.wait_for_timeout(300)
        assert _draft(page).strip() == "테스트 받아쓰기"
        assert page.query_selector(MIC + "[data-transcribing]") is None


def test_a_refused_clip_is_still_reported_without_touching_the_status_line():
    with open_board(mic=True) as page:
        page.ctb_stt_status = 503
        _hold_mic(page)
        t = _wait_for_timing(page)
        assert t["outcome"] == "http_503"
        assert t["bytes"] > 0
        assert "srv_total_ms" not in t
        page.wait_for_function("() => document.body.innerText.includes('전사 실패 (503)')")
        assert "마이크 " not in page.evaluate("() => document.body.innerText").replace("마이크 확인", "")
        assert _draft(page) == ""


def test_a_second_stop_before_the_recorder_closes_keeps_the_end_of_the_clip():
    with open_board(mic=True) as page:
        _ready(page)
        box = page.locator(MIC).bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.down()
        page.wait_for_selector(MIC + "[data-listening]")
        _wait_for_signal(page)
        # Two stops in one task, as a release plus a tap landing together:
        # MediaRecorder reads 'inactive' straight after stop(), long before
        # its final dataavailable.
        page.evaluate("""sel => {
          const b = document.querySelector(sel);
          const ev = () => new PointerEvent('pointerdown', {bubbles: true, button: 0});
          b.dispatchEvent(ev()); b.dispatchEvent(ev());
        }""", MIC)
        page.mouse.up()
        page.wait_for_function(
            "sel => document.querySelector(sel).value.includes('테스트 받아쓰기')",
            arg=TEXTAREA)
        assert len(page.ctb_stt) == 1
        assert page.ctb_stt[0]["size"] > 1200
