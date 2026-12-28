"""Playback uses the result that's actually open. Never send a prompt to tmux."""

import pytest
from test_reading_live import ASK, READER, board, show  # noqa: F401

SPEAKER = ".con-listen"
PLAYER = "#ctb-result-listen"
SOURCE = "속도는 1.25배입니다. 두 번째 문장입니다."
AUDIO = """() => {
  window.spoken = [];
  window.cancelled = 0;
  window.synth = {
    speak(u) { if (u.volume !== 0) spoken.push(u); },
    cancel() { cancelled++; },
    getVoices() { return [{name:'Konkani', lang:'kok', localService:true},
                          {name:'기기 한국어', lang:'ko-KR', localService:true},
                          {name:'온라인', lang:'ko-KR', localService:false}]; },
    addEventListener() {},
  };
  Object.defineProperty(window, 'speechSynthesis', {value:synth, configurable:true});
  window.SpeechSynthesisUtterance = function(text) {
    this.text = text; this.rate = 1; this.volume = 1;
  };
  window.finish = () => spoken.at(-1).onend?.();
}"""


def ready(p, width=1280):
    p.evaluate(AUDIO)
    row = p.turns[2]
    p.route('**/turns/three', lambda r: r.fulfill(json={
        **row, 'answer': SOURCE + '\n정확도 0.95',
        'html': '<p>속도는 <strong>1.25배</strong>입니다. 두 번째 문장입니다.</p>'
                '<table><tr><th>정확도</th><td>0.95</td></tr></table>',
        'context': {'request': '검증', 'answer': SOURCE, 'shortened': False},
    }))
    show(p, width)
    p.wait_for_selector(READER + ' td')


def said(p):
    return p.evaluate('spoken.map(u => u.text)')


def test_speaker_follows_the_selected_answer_including_tables_without_a_brief(board):
    p = board
    ready(p)
    assert '답변' in p.get_attribute(SPEAKER, 'aria-label')
    p.click(SPEAKER)
    assert said(p) == ['속도는 1.25배입니다.']
    assert p.evaluate('spoken[0].voice.localService && spoken[0].lang === "ko-KR"')
    assert p.evaluate('spoken[0].voice.name') == '기기 한국어'
    assert 'Konkani' not in p.text_content('[data-voice-name]')
    assert p.is_visible(PLAYER) and '1 / 3' in p.inner_text(PLAYER)
    p.evaluate('finish()')
    assert said(p)[-1] == '두 번째 문장입니다.'
    p.evaluate('finish()')
    assert '정확도' in said(p)[-1] and '0.95' in said(p)[-1]
    p.evaluate('finish()')
    assert not p.is_visible(SPEAKER + '[data-speaking]')
    p.click('[data-read-prev]')
    assert '중단' in p.inner_text(READER) and not p.is_visible(PLAYER)
    p.click('[data-read-prev]')
    p.wait_for_selector(READER + ':has-text("최종 결과 one")')
    assert not p.is_visible(PLAYER)
    p.click(SPEAKER)
    assert said(p)[-1] == '최종 결과 one'
    assert not p.ctb_briefs and not p.questions and not p.ctb_keys


def test_speech_cancellation_and_out_of_order_callbacks_are_scoped_to_the_reader(board):
    p = board
    ready(p)
    p.click(SPEAKER)
    p.evaluate('() => { window.late = spoken[0].onend; }')
    p.click('[data-voice-next]')
    p.evaluate('late()')
    assert said(p) == ['속도는 1.25배입니다.', '두 번째 문장입니다.']
    p.click('[data-voice-prev]')
    p.click(SPEAKER)
    assert '일시정지' not in p.inner_text('[data-voice-play]')
    assert p.evaluate('cancelled') == 3
    p.click('[data-voice-play]')
    assert said(p)[-1] == '속도는 1.25배입니다.'
    p.click('[data-read-toggle]')
    assert not p.is_visible(PLAYER) and p.evaluate('cancelled') == 4
    assert not p.is_visible(SPEAKER + '[data-speaking]')
    assert p.get_attribute(SPEAKER, 'aria-label') == '세션 요약 듣기'
    p.click(SPEAKER)
    p.wait_for_function('spoken.at(-1).text === "테스트 요약입니다."')
    assert len(p.ctb_briefs) == 1
    p.click('[data-read-toggle]')
    assert p.evaluate('cancelled') == 5
    p.wait_for_selector('[data-copy-result]:enabled')
    p.click(SPEAKER)
    p.evaluate('window.late = spoken.at(-1).onend; window.ctbConsole.open("claude_beta")')
    n = len(said(p))
    p.evaluate('late()')
    assert p.evaluate('cancelled') == 6 and len(said(p)) == n and not p.is_visible(PLAYER)


def test_step_mode_stops_for_a_question_and_resume_keeps_the_place(board):
    p = board
    ready(p)
    p.fill('.con-input', '본문 초안')
    p.click(SPEAKER)
    p.click('[data-voice-step]')
    p.evaluate('finish()')
    assert len(said(p)) == 1 and not p.is_visible(SPEAKER + '[data-speaking]')
    p.click('[data-voice-next]')
    p.click('[data-voice-ask]')
    assert not p.is_visible(SPEAKER + '[data-speaking]')
    assert p.input_value('[data-question-target]') == 'three'
    assert '두 번째 문장입니다.' in p.inner_text('[data-quote]')
    assert not p.questions and not p.ctb_briefs
    p.fill(ASK + ' textarea', '예를 들어 줄래?')
    p.click('[data-ask-send]')
    p.wait_for_selector('[data-speak-reply]')
    assert p.questions[0]['excerpt'] == '두 번째 문장입니다.'
    p.click('[data-speak-reply]')
    assert '확인한 값은 0.95' in said(p)[-1]
    p.evaluate('finish()')
    p.keyboard.press('Control+/')
    assert not p.is_visible(ASK)
    p.click('[data-voice-next]')
    assert '정확도' in said(p)[-1]
    assert p.input_value('.con-input') == '본문 초안' and not p.ctb_keys


@pytest.mark.parametrize('back', ['arrow', 'browser'])
def test_phone_returns_from_sentence_question_directly_to_paused_player(board, back):
    p = board
    ready(p, 390)
    p.click(SPEAKER)
    p.click('[data-voice-step]')
    p.click('[data-voice-next]')
    p.click('[data-voice-ask]')
    p.wait_for_selector('[data-quote]')
    assert '낭독' in p.inner_text('[data-panel-back]')
    p.fill(ASK + ' textarea', '확인할 질문')
    if back == 'browser':
        p.go_back()
    else:
        p.click('[data-panel-back]')
    p.wait_for_selector('#ctb-artifacts', state='hidden')
    assert p.is_visible(PLAYER) and '2 / 3' in p.inner_text(PLAYER)
    assert len(said(p)) == 2 and not p.questions and not p.ctb_keys
    p.click('[data-voice-next]')
    assert '정확도' in said(p)[-1]


def test_sentence_question_keeps_the_open_library_and_paused_player(board):
    p = board
    ready(p)
    p.click('[data-open-requests]')
    p.fill('#ctb-history-search', '모델')
    p.click(SPEAKER)
    p.click('[data-voice-ask]')
    assert '요청 목록' in p.inner_text('[data-panel-back]')
    p.click('[data-panel-back]')
    assert p.is_visible('#ctb-requests') and p.input_value('#ctb-history-search') == '모델'
    assert p.is_visible(PLAYER) and not p.is_visible(SPEAKER + '[data-speaking]')
    assert not p.questions and not p.ctb_keys


def test_easy_explanation_has_an_explicit_provider_and_preserves_answer_and_question_draft(board):
    p = board
    ready(p)
    p.click('[data-open-questions]')
    p.fill(ASK + ' textarea', '방해받지 않을 초안')
    p.click('[data-panel-back]')
    p.click(SPEAKER)
    p.click('[data-voice-easy]')
    assert not p.questions and 'Codex' in p.inner_text('[data-easy-send]')
    p.select_option('[data-easy-provider]', 'claude')
    p.click('[data-easy-send]')
    p.wait_for_function('spoken.at(-1).text.includes("확인한 값")')
    assert len(p.questions) == 1 and p.questions[0]['version'] == 'vthreeanswered'
    assert p.questions[0]['provider'] == 'claude' and p.questions[0]['history'] == []
    assert '쉬운' in p.questions[0]['question'] and '수치' in p.questions[0]['question']
    assert '쉬운 설명' in p.inner_text(PLAYER)
    assert '속도는 1.25배입니다.' in p.inner_text(READER + ' [data-final]')
    p.click('[data-voice-easy]')
    assert said(p)[-1] == '속도는 1.25배입니다.'
    p.click('[data-voice-easy]')
    assert len(p.questions) == 1 and '확인한 값' in said(p)[-1]
    p.click('[data-open-questions]')
    assert p.input_value(ASK + ' textarea') == '방해받지 않을 초안'
    assert not p.ctb_briefs and not p.ctb_keys


def test_aborted_explanation_and_pending_turn_never_play_a_previous_answer(board):
    p = board
    ready(p)
    p.defer = True
    p.click(SPEAKER)
    p.click('[data-voice-easy]')
    p.click('[data-easy-send]')
    p.wait_for_selector(SPEAKER + '[data-busy]')
    p.click('[data-open-requests]')
    p.click('[data-turn=four]')
    assert p.is_disabled(SPEAKER) and not p.is_visible(PLAYER)
    p.held[0].fulfill(json={'provider': 'codex', 'answer': '지난 요청에 대한 설명'})
    p.wait_for_timeout(100)
    assert said(p) == ['속도는 1.25배입니다.'] and not p.ctb_briefs


@pytest.mark.parametrize('width', [320, 390, 960, 1280])
def test_reader_player_fits_and_keeps_rate_during_playback(board, width):
    p = board
    ready(p, width)
    p.click(SPEAKER)
    p.click('[data-voice-options]')
    p.select_option('[data-voice-rate]', '1.5')
    assert p.evaluate('spoken.at(-1).rate') == 1.5
    for ctrl in ('[data-voice-options]', '[data-voice-easy]'):
        assert p.locator(PLAYER).evaluate("""p => {
          const r = p.getBoundingClientRect();
          return p.scrollWidth <= p.clientWidth + 1 && r.left >= 0 && r.right <= innerWidth &&
              r.bottom <= innerHeight && r.top > 0;
        }""")
        p.click(ctrl)
    p.click('[data-voice-close]')
    assert not p.is_visible(PLAYER) and not p.is_visible(SPEAKER + '[data-speaking]')
    assert not p.ctb_briefs and not p.questions


@pytest.fixture
def dictation():
    from live_board import open_board
    from test_reading_live import turn

    with open_board(mic=True, touch=True) as p:
        p.set_default_timeout(3500)
        p.turns = [turn('one', '이전 결과'), turn('two', '실험 요청'), turn('three', '결과 확인')]
        rows = {'turns': p.turns, 'revision': 'v'}
        p.route('**/turns*', lambda r: r.fulfill(json=rows))
        p.route('**/turns/one', lambda r: r.fulfill(json={
            **p.turns[0], 'answer': '이전 답', 'context': {'request': '이전 결과', 'answer': '이전 답'},
        }))
        ready(p, 390)
        p.fill('.con-input', '기존 작업 초안')
        p.click(SPEAKER)
        p.click('[data-voice-ask]')
        yield p
        assert p.input_value('.con-input') == '기존 작업 초안'
        assert not p.ctb_keys and not any(path.endswith(('/question', '/prompt', '/key')) for path in p.ctb_requests)


def record(p):
    button = p.locator('[data-question-mic]')
    button.click()
    p.wait_for_selector('[data-question-mic][data-listening]')
    p.wait_for_function("""() => {
        const mic = document.querySelector('[data-question-mic]');
        return mic.style.boxShadow && parseFloat(mic.style.boxShadow.split(' ').at(-1)) > 5;
    }""")
    p.wait_for_timeout(520)
    button.click()


def test_microphone_only_fills_the_quoted_question_without_terminal_hints(dictation):
    p = dictation
    requests = []
    p.on('request', lambda r: requests.append(r.url))
    p.fill(ASK + ' textarea', '먼저')
    record(p)
    p.wait_for_function("""() => document.querySelector('#ctb-questions textarea').value.includes('테스트 받아쓰기')""")
    assert len(p.ctb_stt) == 1 and p.ctb_stt[0]['token'] == 'test-token'
    assert any('/api/stt?' in url and 'hints=0' in url for url in requests)
    assert p.input_value(ASK + ' textarea') == '먼저 테스트 받아쓰기'
    assert not p.is_disabled('[data-ask-send]')
    p.keyboard.press('Control+/')
    p.keyboard.press('Control+/')
    assert p.input_value(ASK + ' textarea') == '먼저 테스트 받아쓰기'


@pytest.mark.parametrize('stalled', [True, False])
def test_short_question_only_counts_as_silence_if_the_meter_ran(dictation, stalled):
    p = dictation
    # MediaRecorder can capture a whole word before the Web Audio clock starts.
    # Use real recording and a deterministic analyser for both clock states.
    p.evaluate("""stalled => {
        window.AudioContext = class {
            constructor() { this.start = performance.now(); }
            get currentTime() { return stalled ? 0.011 : (performance.now()-this.start)/1000; }
            createAnalyser() { return {getByteTimeDomainData(buf) { buf.fill(128); }}; }
            createMediaStreamSource() { return {connect() {}}; }
            close() {}
        };
    }""", stalled)
    p.tap('[data-question-mic]')
    p.wait_for_selector('[data-question-mic][data-level]')
    p.wait_for_timeout(700)
    p.tap('[data-question-mic]')
    p.wait_for_selector('[data-question-mic][data-listening]', state='detached')
    if stalled:
        p.wait_for_function("document.querySelector('#ctb-questions textarea').value.includes('테스트 받아쓰기')")
        assert len(p.ctb_stt) == 1
    else:
        assert not p.ctb_stt and '전송 안 함' in p.inner_text('[data-mic-status]')


def test_question_mic_drops_a_delayed_transcription_after_switching_turns(dictation):
    p = dictation
    held = []
    p.route('**/api/stt?**', lambda route: held.append(route))
    record(p)
    p.wait_for_selector('[data-question-mic][data-transcribing]')
    p.select_option('[data-question-target]', 'one')
    p.fill(ASK + ' textarea', '다른 질문')
    held[0].fulfill(json={'text':'이전 질문의 받아쓰기'})
    p.wait_for_timeout(150)
    assert p.input_value(ASK + ' textarea') == '다른 질문'
    assert not p.is_visible('[data-question-mic][data-transcribing]')


def test_leaving_question_closes_an_opening_microphone_instead_of_starting_a_recording(dictation):
    p = dictation
    p.evaluate("""() => {
        const get = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
        navigator.mediaDevices.getUserMedia = () => new Promise(resolve => {
            window.finishGrant = async () => {
                window.stream = await get({audio:true});
                resolve(window.stream);
            };
        });
    }""")
    p.click('[data-question-mic]')
    p.keyboard.press('Control+/')
    p.evaluate('window.finishGrant()')
    p.wait_for_function("window.stream.getTracks().every(t => t.readyState === 'ended')")
    assert not p.ctb_stt


def test_real_markdown_table_reads_whole_rows_instead_of_detached_cells(board):
    from ctb_dashboard.turns import render

    p = board
    p.evaluate(AUDIO)
    data = '|항목|작년|올해|\n|-|-|-|\n|성공률|0.95|0.97|\n|회수|3|6|'
    p.route('**/turns/three', lambda r: r.fulfill(json={
        **p.turns[2], 'answer': data, 'html': render(data),
        'context': {'request': '비교', 'answer': data},
    }))
    show(p)
    p.wait_for_selector(READER + ' td')
    p.click(SPEAKER)
    p.evaluate('finish(); finish()')
    assert said(p) == ['항목, 작년, 올해', '성공률, 0.95, 0.97', '회수, 3, 6']


def test_online_only_voice_needs_a_choice_before_speaking(board):
    p = board
    p.evaluate(AUDIO)
    p.evaluate("() => { synth.getVoices = () => [{lang:'ko', name:'Cloud', localService:false}]; }")
    show(p)
    p.wait_for_selector(READER + ' td')
    p.click(SPEAKER)
    assert p.is_visible('[data-voice-settings]') and '온라인' in p.inner_text('[data-voice-notice]')
    assert said(p) == [] and not p.questions
    p.select_option('[data-voice-name]', 'Cloud')
    p.click('[data-voice-play]')
    assert p.evaluate('spoken[0].voice.name') == 'Cloud'
    p.evaluate('spoken[0].onerror()')
    assert not p.is_visible(SPEAKER + '[data-speaking]')
    assert '재생하지 못했습니다' in p.inner_text('[data-voice-notice]')


def test_full_view_side_reply_does_not_replace_the_terminal_brief_control(board):
    p = board
    ready(p)
    p.click('[data-read-toggle]')
    p.click('[data-open-questions]')
    p.fill(ASK + ' textarea', '읽어 줘.')
    p.click('[data-ask-send]')
    p.click('[data-speak-reply]')
    assert '확인한 값은 0.95' in said(p)[-1]
    p.evaluate('finish()')
    assert p.get_attribute(SPEAKER, 'aria-label') == '세션 요약 듣기'
    assert not p.is_visible(PLAYER)


def test_repeat_clicks_do_not_issue_extra_easy_language_requests_and_errors_allow_retry(board):
    p = board
    ready(p)
    p.defer = True
    p.click(SPEAKER)
    p.click('[data-voice-easy]')
    p.locator('[data-easy-send]').evaluate('b => { b.click(); b.click(); }')
    p.wait_for_selector(SPEAKER + '[data-busy]')
    p.wait_for_timeout(80)
    assert len(p.questions) == 1
    p.held.pop().fulfill(status=429, json={'detail': '다른 질문이 진행 중입니다.'})
    p.wait_for_selector('[data-voice-notice]:has-text("다른 질문")')
    p.click('[data-voice-play]')
    assert said(p)[-1] == '속도는 1.25배입니다.'
    assert not p.ctb_briefs


def test_question_listening_failure_is_visible_inside_the_conversation(board):
    p = board
    ready(p, 390)
    p.click('[data-open-questions]')
    p.fill(ASK + ' textarea', '테스트')
    p.click('[data-ask-send]')
    p.click('[data-speak-reply]')
    p.evaluate('spoken.at(-1).onerror()')
    assert '재생하지 못했습니다' in p.inner_text(ASK)
    assert p.inner_text('[data-speak-reply]') == '답변 듣기'
