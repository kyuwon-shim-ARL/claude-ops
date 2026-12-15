"""The listen button, in a real browser: a tap asks the server for a brief
and hands the words to speechSynthesis; a tap while speaking cancels. The
engine itself is wrapped, not replaced, so what is asserted is what the page
asked it to say."""

import pytest  # noqa: F401

import json

from live_board import board, open_board  # noqa: F401  (board is a fixture)

LISTEN = "#ctb-console button[aria-label='세션 요약 듣기']"

SPY = """() => {
  window.__said = []; window.__cancels = 0;
  const synth = window.speechSynthesis;
  synth.speak = u => { window.__said.push({text: u.text, lang: u.lang, volume: u.volume}); };
  synth.cancel = () => { window.__cancels++; };
}"""


def open_console(page, name="claude_alpha"):
    page.evaluate("name => window.ctbConsole.open(name)", name)
    page.wait_for_selector("#ctb-console", state="visible")
    page.wait_for_selector("#ctb-console [data-line]")


def test_tap_fetches_a_brief_and_speaks_it_in_korean(board):
    open_console(board)
    board.evaluate(SPY)
    board.click(LISTEN)
    board.wait_for_function("window.__said.length >= 2")
    said = board.evaluate("window.__said")
    # The first utterance is the silent one that unlocks iOS inside the tap.
    assert said[0]["volume"] == 0
    assert said[1] == {"text": "테스트 요약입니다.", "lang": "ko-KR", "volume": 1}
    assert board.ctb_briefs == [{"session": "claude_alpha", "token": "test-token"}]


def test_tap_while_speaking_cancels(board):
    open_console(board)
    board.evaluate(SPY)
    board.click(LISTEN)
    board.wait_for_selector(LISTEN + "[data-speaking]")
    board.click(LISTEN)
    assert board.evaluate("window.__cancels") == 1
    assert board.query_selector(LISTEN + "[data-speaking]") is None


def _hidden(page):
    open_console(page)
    return page.eval_on_selector(LISTEN, "el => getComputedStyle(el).display") == "none"


def test_hidden_without_speech_synthesis():
    with open_board(init="delete window.speechSynthesis; "
                         "Object.defineProperty(window, 'speechSynthesis', {value: undefined});") as page:
        assert _hidden(page)


def test_hidden_in_the_vscode_webview():
    with open_board(init="window.acquireVsCodeApi = () => ({});") as page:
        assert _hidden(page)


def test_shown_in_a_plain_browser(board):
    assert not _hidden(board)


def test_tap_on_a_touchscreen_speaks():
    # A touch never produces a click once touchstart is cancelled; the key has
    # to act on pointerup or it is dead on a phone.
    with open_board(touch=True) as page:
        open_console(page)
        page.evaluate(SPY)
        page.tap(LISTEN)
        page.wait_for_function("window.__said.length >= 2")
        assert page.evaluate("window.__said")[1]["text"] == "테스트 요약입니다."


def test_prime_is_a_silent_dot(board):
    open_console(board)
    board.evaluate(SPY)
    board.click(LISTEN)
    board.wait_for_function("window.__said.length >= 2")
    assert board.evaluate("window.__said")[0]["text"] == "."


def test_late_brief_after_switching_session_is_dropped(board):
    open_console(board)
    board.evaluate(SPY)
    board.ctb_hold_briefs = []
    board.click(LISTEN)
    board.wait_for_selector(LISTEN + "[data-busy]")
    board.evaluate("window.ctbConsole.open('claude_beta')")
    board.wait_for_timeout(300)  # the console re-renders for the new session
    board.ctb_hold_briefs.pop().fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"text": "알파 요약"}))
    board.wait_for_selector(LISTEN + ":not([data-busy])")
    assert board.evaluate("window.__said.length") == 1  # the prime only
    assert board.query_selector(LISTEN + "[data-speaking]") is None


def test_tap_while_busy_aborts_and_drops_the_answer(board):
    open_console(board)
    board.evaluate(SPY)
    board.ctb_hold_briefs = []
    board.click(LISTEN)
    board.wait_for_selector(LISTEN + "[data-busy]")
    board.click(LISTEN)
    assert board.query_selector(LISTEN + "[data-busy]") is None
    try:
        board.ctb_hold_briefs.pop().fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"text": "늦은 요약"}))
    except Exception:
        pass  # the aborted request may already be gone
    board.wait_for_timeout(300)
    assert board.evaluate("window.__said.length") == 1
    assert board.query_selector(LISTEN + "[data-speaking]") is None


def test_speak_failure_is_not_reported_as_network(board):
    open_console(board)
    board.evaluate("""() => {
      let n = 0;
      window.speechSynthesis.speak = () => { if (++n > 1) throw new Error('no voice'); };
      window.speechSynthesis.cancel = () => {};
    }""")
    board.click(LISTEN)
    board.wait_for_function("document.querySelector('#ctb-console').innerText.includes('음성')")
    text = board.inner_text("#ctb-console")
    assert "네트워크" not in text
    assert board.query_selector(LISTEN + "[data-speaking]") is None


def _mic_width(page):
    open_console(page)
    page.set_viewport_size({"width": 390, "height": 800})
    page.wait_for_timeout(100)
    # The mic stays hidden until speech-to-text is configured; its width is
    # what the phone rule changes, so show it.
    return page.eval_on_selector(
        "#ctb-console button[aria-label='음성 입력']",
        "el => { el.style.display = ''; return el.getBoundingClientRect().width; }")


def test_phone_shrink_applies_only_when_listen_is_shown():
    with open_board() as page:
        shown = _mic_width(page)
    with open_board(init="window.acquireVsCodeApi = () => ({});") as page:
        hidden = _mic_width(page)
    assert shown < hidden


VOICES = """voices => {
  window.__said = [];
  const synth = window.speechSynthesis;
  synth.getVoices = () => voices;
  synth.speak = u => { window.__said.push({text: u.text, voice: u.voice && u.voice.name, uri: u.voice && u.voice.voiceURI}); };
  synth.cancel = () => {};
  // A plain object is not a SpeechSynthesisVoice, so u.voice = it would throw.
  window.SpeechSynthesisUtterance = function (text) { this.text = text; };
}"""

COMPACT = {"name": "Yuna", "lang": "ko-KR",
           "voiceURI": "com.apple.voice.compact.ko-KR.Yuna"}
ENHANCED = {"name": "Yuna (Enhanced)", "lang": "ko-KR",
            "voiceURI": "com.apple.voice.enhanced.ko-KR.Yuna"}
PREMIUM = {"name": "Yuna (Premium)", "lang": "ko-KR",
           "voiceURI": "com.apple.voice.premium.ko-KR.Yuna"}
ENGLISH = {"name": "Samantha", "lang": "en-US",
           "voiceURI": "com.apple.voice.premium.en-US.Samantha"}


def _spoken_voice(page, voices):
    open_console(page)
    page.evaluate(VOICES, voices)
    page.click(LISTEN)
    page.wait_for_function("window.__said.length >= 2")
    return page.evaluate("window.__said[1].voice")


@pytest.mark.parametrize("order", [
    [COMPACT, ENGLISH, ENHANCED, PREMIUM],
    [PREMIUM, ENHANCED, COMPACT],
    [ENHANCED, COMPACT, ENGLISH, PREMIUM],
])
def test_premium_korean_voice_wins(board, order):
    assert _spoken_voice(board, order) == "Yuna (Premium)"


def test_enhanced_beats_compact(board):
    assert _spoken_voice(board, [COMPACT, ENGLISH, ENHANCED]) == "Yuna (Enhanced)"


def test_compact_is_used_when_it_is_all_there_is(board):
    assert _spoken_voice(board, [ENGLISH, COMPACT]) == "Yuna"


def test_quality_named_only_in_korean_still_counts(board):
    plain = {"name": "유나", "lang": "ko-KR", "voiceURI": "ko.a"}
    enhanced = {"name": "유나(향상된 품질)", "lang": "ko-KR", "voiceURI": "ko.b"}
    assert _spoken_voice(board, [plain, enhanced]) == "유나(향상된 품질)"


def test_premium_named_only_in_korean_still_counts(board):
    plain = {"name": "유나", "lang": "ko-KR", "voiceURI": "ko.a"}
    enhanced = {"name": "유나(향상된 품질)", "lang": "ko-KR", "voiceURI": "ko.b"}
    premium = {"name": "유나 (프리미엄)", "lang": "ko-KR", "voiceURI": "ko.c"}
    assert _spoken_voice(board, [plain, enhanced, premium]) == "유나 (프리미엄)"


def test_quality_read_from_the_voice_id_when_names_match(board):
    # iOS Safari can report plain "Yuna" for every quality; only the id differs.
    voices = [dict(v, name="Yuna") for v in (COMPACT, ENHANCED, PREMIUM)]
    open_console(board)
    board.evaluate(VOICES, voices)
    board.click(LISTEN)
    board.wait_for_function("window.__said.length >= 2")
    assert board.evaluate("window.__said[1].uri") == PREMIUM["voiceURI"]


def test_konkani_is_not_korean_even_if_its_language_code_starts_with_ko(board):
    kok = {"name": "Konkani espeak-ng", "lang": "kok"}
    ko = {"name": "Korean espeak-ng", "lang": "ko"}
    assert _spoken_voice(board, [kok, ko]) == "Korean espeak-ng"
