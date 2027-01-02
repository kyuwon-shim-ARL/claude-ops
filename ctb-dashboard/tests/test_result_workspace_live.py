"""The panel actions stay by the prompt, including when the reader is narrow."""
from urllib.parse import parse_qs, urlsplit

import pytest
from ctb_dashboard import turns

from test_reading_live import (  # noqa: F401
    ASK, DOCK, LIST, PANEL, READER, TOGGLE, board, show, turn,
)
from test_session_tools_live import CHOICES, CODEX, tools  # noqa: F401
from test_turns import assistant, claude_log, notification, queued, user, write  # noqa: F401

LINKS = DOCK + " .rd-panel-links"
ACTIONS = ['artifacts','requests','choices','questions']


@pytest.mark.parametrize("width,height", [(320, 568), (390,820), (568,320), (948,735), (1344,760)])
def test_actions_remain_adjacent_in_both_modes_without_waiting_questions(board, width, height):  # noqa: F811
    p = board
    # Both modes address the same completed result in this layout test.
    p.turns = [turn("last", "테스트")]
    show(p, width)
    p.set_viewport_size(dict(width=width,height=height))
    for mode in ('results','full'):
        if mode == 'full':
            p.click(TOGGLE)
        p.wait_for_selector(LINKS)
        labels = p.locator(LINKS + ' button').all_inner_texts()
        assert [' '.join(s.split()) for s in labels] == ['그림·표','요청 목록','답할 질문','이 결과에 질문']
        assert p.locator(LINKS).evaluate("""e=>{
            const rects = [...e.children].map(b=>b.getBoundingClientRect());
            return rects.every((r,i)=>r.width>0 && r.left>=0 && r.right<=innerWidth &&
              Math.abs(r.top-rects[0].top)<3 && (!i || r.left-rects[i-1].right<16))
              && e.scrollWidth<=e.clientWidth+1;
        }""")
        assert p.locator(DOCK).evaluate("e=>e.scrollWidth<=e.clientWidth+1")
        assert p.locator('.con-input').evaluate("e=>e.getBoundingClientRect().bottom<=innerHeight")
    assert not p.ctb_keys


@pytest.mark.parametrize("width",[390,1380])
def test_four_shortcuts_navigate_from_composer_search_custom_answer_and_chat(tools, width):  # noqa: F811
    p = tools
    show(p, width)
    p.fill('.con-input','다른 초안')
    p.keyboard.press("Control+Period")
    p.wait_for_selector('#ctb-figures')
    assert not p.evaluate('window.ctbConsole._sendArmed()')
    p.keyboard.press("Control+Period")
    assert not p.is_visible(PANEL)
    p.keyboard.press("Control+Shift+Period")
    p.wait_for_selector(LIST)
    p.fill('#ctb-history-search','실험')
    p.keyboard.press("Control+Shift+Slash")
    p.wait_for_selector(CHOICES)
    p.locator('[data-choice-other]').first.click()
    p.locator('[data-choice-text]').first.fill('기타 답변')
    p.keyboard.press("Control+Slash")
    p.wait_for_selector(ASK)
    p.fill(ASK+' textarea','추가 질문')
    p.keyboard.press("Control+Slash")
    p.wait_for_selector(CHOICES)
    assert p.locator('[data-choice-text]').first.input_value()=='기타 답변'
    p.keyboard.press("Control+Shift+Slash")
    assert not p.is_visible(PANEL)
    p.keyboard.press("Control+Shift+Period")
    assert p.input_value('#ctb-history-search')=='실험'
    p.keyboard.press("Control+Shift+Period")
    assert not p.is_visible(PANEL)
    assert p.input_value('.con-input')=='다른 초안'
    assert not p.actions and not p.questions
    for entry, chord in [('choices','Ctrl+Shift+/'),('requests','Ctrl+Shift+.'),
                         ('artifacts','Ctrl+.'),('questions','Ctrl+/')]:
        btn=p.locator(LINKS+' [data-open-'+entry+']')
        assert chord in btn.get_attribute('title')
        assert chord.replace('Ctrl','Control')==btn.get_attribute('aria-keyshortcuts')


def test_comma_arms_in_the_composer_then_period_cancels_and_switches_panels(board):  # noqa: F811
    p = board
    show(p)
    p.fill('.con-input', '초안')
    p.keyboard.press('Control+Comma')
    assert p.evaluate('window.ctbConsole._sendArmed()')
    assert 'Ctrl+,' in p.evaluate('window.ctbConsole._el().status.textContent')
    p.keyboard.press('Control+Shift+Period')
    p.wait_for_selector(LIST)
    assert not p.evaluate('window.ctbConsole._sendArmed()')
    assert 'Ctrl+,' not in p.evaluate('window.ctbConsole._el().status.textContent')
    p.focus('#ctb-history-search')
    p.keyboard.press('Control+Comma')
    assert not p.evaluate('window.ctbConsole._sendArmed()')
    p.keyboard.press('Control+Period')
    p.wait_for_selector('#ctb-figures')
    assert not p.ctb_keys and p.input_value('.con-input') == '초안'


def test_toolbar_switches_in_one_click_and_keeps_independent_panel_state(tools):  # noqa: F811
    p = tools
    show(p)
    for name, panel in zip(ACTIONS, ['#ctb-figures', LIST, CHOICES, ASK]):
        btn=p.locator(LINKS+' [data-open-'+name+']')
        btn.click()
        p.wait_for_selector(panel)
        assert btn.get_attribute('aria-expanded')=='true'
        assert p.locator(LINKS+' [aria-expanded=true]').count()==1
        assert p.locator(DOCK).evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    p.click('[data-panel-back]')
    assert p.is_visible(LIST)
    assert not p.actions


def test_panel_shortcuts_ignore_composition_repeat_and_open_modals(board):  # noqa: F811
    p = board
    show(p)
    for code, key, shift in [('Period','.',False),('Period','>',True),('Slash','?', True)]:
        for flags in ({'isComposing':True},{'repeat':True},{'altKey':True},{'metaKey':True}):
            p.dispatch_event('.con-input', 'keydown', dict(code=code,key=key,ctrlKey=True,shiftKey=shift,**flags))
            assert not p.is_visible(PANEL)
    p.click('#ctb-console [aria-label="단축키 도움말"]')
    for chord in ('Ctrl+,','Ctrl+.','Ctrl+Shift+.','Ctrl+Shift+/','Ctrl+/'):
        assert chord in p.inner_text('#con-help-panel')
    p.keyboard.press('Control+Shift+Slash')
    p.keyboard.press('Control+Shift+Period')
    p.keyboard.press('Control+Period')
    p.keyboard.press('Control+Comma')
    assert not p.evaluate('window.ctbConsole._sendArmed()')
    assert not p.is_visible(PANEL) and not p.ctb_keys


BANNER = READER + ' [data-read-banner]'
PROGRESS = READER + ' [data-read-progress]'
PROMPT = '이번 요청이 제대로 갔는지 알려줘.'


def submit(p, text=PROMPT):
    p.ctb_hold_prompts = []
    with p.expect_request('**/prompt'):
        p.fill('.con-input', text)
        p.press('.con-input','Enter')
    p.wait_for_selector(BANNER + ':has-text("전송 중")', timeout=1200)
    assert len(p.ctb_hold_prompts)==1
    assert p.ctb_hold_prompts[0].request.post_data_json == {'text':text}
    return p.ctb_hold_prompts[0]


def changed(p):
    p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")


@pytest.fixture
def claude_reader(board, claude_log):  # noqa: F811
    """Serve an incrementally written Claude transcript to the shipped reader."""
    name = "claude_alpha"
    write(claude_log, user("첫 요청"), assistant("첫 답변", mid="first"))

    def serve(route):
        url = urlsplit(route.request.url)
        query = parse_qs(url.query)
        if "copy" in query:
            data = turns.selected_answers(name, query["copy"][0])
        elif url.path.endswith("/turns"):
            data = turns.listing(name, query.get("since", [""])[0], live=True)
        else:
            data = turns.detail(name, url.path.split("/")[-1])
        route.fulfill(json=data)

    board.route("**/api/sessions/claude_alpha/turns**", serve)
    show(board, name=name)
    board.wait_for_selector(READER + ' [data-final]:has-text("첫 답변")')
    return board, claude_log


def test_claude_new_output_refreshes_results_without_waiting_for_the_idle_poll(claude_reader):
    p, path = claude_reader
    write(path, notification(), assistant("비동기 후속 결과", mid="second"))
    p.ctb_log_hash = "changed"
    p.ctb_log += "\nterminal output must not be used as the result"
    p.wait_for_selector(READER + ' [data-final]:has-text("비동기 후속 결과")', timeout=3900)
    assert "Claude 후속 답변" in p.inner_text(READER)
    assert "내 요청" not in p.inner_text(READER) and "terminal output" not in p.inner_text(READER)
    p.keyboard.press("Control+Shift+BracketLeft")
    p.wait_for_selector(READER + ' [data-final]:has-text("첫 답변")')
    assert "첫 요청" in p.inner_text(READER)
    write(path, notification(), assistant("마지막 결과", mid="third"))
    changed(p)
    p.wait_for_selector(BANNER + ':has-text("더 최근")')
    assert "첫 답변" in p.inner_text(READER) and "마지막 결과" not in p.inner_text(READER)
    p.click("[data-jump-live]")
    p.wait_for_selector(READER + ' [data-final]:has-text("마지막 결과")')
    p.click("[data-open-requests]")
    assert "1 / 1건" in p.inner_text("[data-history-count]")
    assert p.locator('[data-turn]:has-text("후속 답변")').count() == 2
    assert not p.ctb_keys


def test_claude_receipt_and_background_result_can_arrive_in_a_single_poll(claude_reader):
    p, path = claude_reader
    request = submit(p)
    write(path, user("두 번째 요청"), queued(PROMPT), assistant("답변 도착", mid="second"),
          notification(), assistant("검토 결과 도착", mid="third"))
    request.fulfill(json={"submitted": True, "confirmed": True})
    p.wait_for_selector(READER + ' [data-final]:has-text("검토 결과 도착")')
    assert not p.is_visible(BANNER)
    p.keyboard.press("Control+Shift+BracketLeft")
    p.wait_for_selector(READER + ' [data-final]:has-text("답변 도착")')
    assert PROMPT in p.inner_text(READER) and "두 번째 요청" in p.inner_text(READER)
    p.keyboard.press("Control+Shift+BracketRight")
    p.wait_for_selector(READER + ' [data-final]:has-text("검토 결과 도착")')
    assert PROMPT not in p.inner_text(READER) and not p.ctb_keys


def test_claude_unconfirmed_receipt_does_not_cover_an_unrelated_reply(claude_reader):
    p, path = claude_reader
    p.set_viewport_size({"width": 390, "height": 815})
    request = submit(p)
    write(path, notification(), assistant("다른 작업 결과", mid="second"))
    request.fulfill(json={"submitted": True, "confirmed": False})
    p.wait_for_selector(BANNER + ':has-text("접수 미확인")')
    p.wait_for_selector(READER + ' [data-final]:has-text("다른 작업 결과")')
    assert PROMPT in p.inner_text(BANNER) and "접수됨" not in p.inner_text(READER)
    write(path, queued(PROMPT))
    changed(p)
    p.wait_for_selector(PROGRESS + ':has-text("접수됨")')
    assert not p.is_visible(BANNER) and PROMPT in p.inner_text("[data-original]")
    write(path, assistant("요청한 답변", mid="last"))
    changed(p)
    p.wait_for_selector(READER + ' [data-final]:has-text("요청한 답변")')
    assert len(p.ctb_hold_prompts) == 1 and not p.ctb_keys


def test_claude_followup_copy_has_no_notification_or_fictitious_prompt(claude_reader):
    p, path = claude_reader
    p.evaluate("""Object.defineProperty(navigator, 'clipboard', {configurable:true,
      value:{writeText:async text => {window.copied = text}}})""")
    write(path, notification(), assistant("최종 보고서", mid="last"))
    changed(p)
    p.wait_for_selector(READER + ' [data-final]:has-text("최종 보고서")')
    p.click("[data-open-requests]")
    p.locator("[data-select-turn]").first.check()
    p.click("[data-copy-turns]")
    p.wait_for_function("!!window.copied")
    copied = p.evaluate("window.copied")
    assert "후속" in copied and "최종 보고서" in copied and "요청" not in copied and "hidden" not in copied
    assert not p.ctb_keys


@pytest.mark.parametrize("name,width", [("codex_alpha", 390), ("claude_alpha", 1380)])
def test_shell_command_preserves_reader_and_opens_terminal_with_one_click_return(board, name, width):  # noqa: F811
    p = board
    p.turns.pop()
    show(p, width, name=name)
    p.wait_for_selector(READER+" td")
    if name == CODEX:
        p.click("[data-read-prev]")
        assert '중단' in p.inner_text(READER)
        p.click("[data-read-prev]")
        p.wait_for_selector(READER + ':has-text("최종 결과 one")')
    before = p.inner_text(READER + " [data-final]")
    # An older result already has a "newer answer" notice. Keep it intact.
    notice = p.inner_text(BANNER) if p.is_visible(BANNER) else None
    p.locator(READER+" .rd-scroll").evaluate("""e=>{
        e.querySelector('article').style.minHeight='1800px'; e.scrollTop=260;
    }""")
    p.ctb_hold_prompts = []
    with p.expect_request('**/prompt'):
        p.fill('.con-input', '!pwd')
        p.press('.con-input', 'Enter')
    assert (p.inner_text(BANNER) if p.is_visible(BANNER) else None) == notice
    assert p.is_enabled("[data-copy-result]")
    req, = p.ctb_hold_prompts
    assert req.request.post_data_json == {"text":"!pwd"}
    req.fulfill(json={"submitted":True, "confirmed":True})
    p.wait_for_selector(TOGGLE+':has-text("실행 결과")')
    assert before == p.inner_text(READER+" [data-final]")
    assert (p.inner_text(BANNER) if p.is_visible(BANNER) else None) == notice
    p.click(TOGGLE)
    p.wait_for_selector(".con-well")
    assert p.inner_text(TOGGLE) == '보던 답변'
    p.click(TOGGLE)
    p.wait_for_selector(READER + ' td')
    assert p.locator(READER+" .rd-scroll").evaluate("e=>e.scrollTop") == 260
    assert before == p.inner_text(READER+" [data-final]") and p.inner_text(TOGGLE) == '전체 보기'
    assert not p.ctb_keys and len(p.ctb_hold_prompts) == 1


def test_shell_command_does_not_replace_a_waiting_prompt_or_mistake_an_image_for_a_command(board):  # noqa: F811
    p = board
    show(p)
    p.wait_for_selector(READER + ' td')
    request = submit(p, "![그림](plot.png) 설명해 줘")
    request.fulfill(json={"submitted":True, "confirmed":True})
    p.wait_for_selector(BANNER + ':has-text("접수 확인 중")')
    with p.expect_request("**/prompt"):
        p.fill(".con-input", "! pwd")
        p.press(".con-input", "Enter")
    req = p.ctb_hold_prompts[-1]
    req.fulfill(status=409, json={"reason":"waiting"})
    p.wait_for_function("document.querySelector('.con-input').value==='! pwd'")
    assert '![그림]' in p.inner_text(BANNER) and p.inner_text(TOGGLE) == '전체 보기'


@pytest.mark.parametrize('width', [390, 1390])
def test_now_sending_then_received_then_updated_and_done_without_opening_log(board, width):  # noqa: F811
    p = board
    show(p,width)
    p.wait_for_selector(READER+' td')
    request = submit(p)
    assert PROMPT in p.inner_text(BANNER)
    assert '최종 결과 three' not in p.inner_text(READER)
    assert not p.is_enabled('[data-copy-result]')
    request.fulfill(json={'submitted':True, 'confirmed':True})
    p.wait_for_selector(BANNER+':has-text("접수 확인 중")')
    assert '접수됨' not in p.inner_text(BANNER)
    p.turns[-1]=turn('four','정확도를 확인해 줘.','answered')
    p.turns.append(turn('recent',PROMPT,'pending'))
    p.wait_for_selector(PROGRESS+':has-text("접수됨")',timeout=2200)
    assert PROMPT in p.inner_text(READER) and '최종 결과' not in p.inner_text(READER)
    assert p.is_visible(READER) and not p.is_visible('.con-well')
    p.turns[-1].update(plan={'done':1,'total':3},progress={'time':'2026-12-15T00:12:34Z',
        'text':'첫 단계 완료 <img src=x>','step':'차이 확인'})
    changed(p)
    p.wait_for_selector(PROGRESS+':has-text("첫 단계 완료")')
    assert '1/3' in p.inner_text(PROGRESS) and '차이 확인' in p.inner_text(PROGRESS)
    assert not p.locator(PROGRESS+' img').count()
    p.turns[-1]['progress']['text']='두 번째 단계 완료'
    changed(p)
    p.wait_for_selector(PROGRESS+':has-text("두 번째 단계 완료")')
    assert '첫 단계' not in p.inner_text(READER)
    p.turns[-1] = turn('recent',PROMPT,'answered')
    changed(p)
    p.wait_for_selector(READER+':has-text("최종 결과 recent")')
    assert not p.is_visible(PROGRESS) and not p.is_visible(BANNER)
    assert p.is_enabled('[data-copy-result]') and not p.ctb_keys


@pytest.mark.parametrize('code,body,label', [(200, {'submitted':False},'입력창에 남음'),
    (200, {'confirmed':False},'접수 미확인'),(409, {'reason':'waiting'},'전송 거부'),
    (500,{},'전송 실패'),(0,{},'전송 확인 불가')])
def test_outgoing_failure_or_uncertainty_never_implies_progress_or_sends_twice(board, code, body, label):  # noqa: F811
    p=board
    show(p)
    p.wait_for_selector(READER+' td')
    request=submit(p)
    if code:
        request.fulfill(status=code, json=body)
    else:
        request.abort()
    p.wait_for_selector(BANNER+':has-text("'+label+'")')
    assert '접수됨' not in p.inner_text(BANNER)
    assert p.input_value('.con-input')==('' if code==200 else PROMPT)
    assert p.is_visible(READER)
    p.click('[data-dismiss-send]')
    assert '최종 결과 three' in p.inner_text(READER)
    assert len(p.ctb_hold_prompts)==1 and not p.ctb_keys


def test_new_prompt_repeated_text_matches_only_a_later_request_and_preserves_other_sessions(board):  # noqa: F811
    p=board
    p.turns = [turn('same',PROMPT,'answered')]
    show(p)
    p.wait_for_selector(READER+' td')
    request=submit(p)
    p.evaluate("window.ctbConsole.open('claude_alpha')")
    p.wait_for_selector(READER+':has-text("다른 세션")')
    request.fulfill(json={'submitted':True})
    p.wait_for_timeout(100)
    assert PROMPT not in p.inner_text(READER)
    p.evaluate("window.ctbConsole.open('codex_alpha')")
    p.wait_for_selector(BANNER+':has-text("접수 확인 중")')
    assert '접수됨' not in p.inner_text(BANNER)
    p.turns.append(turn('new','새 작업','pending',PROMPT))
    changed(p)
    p.wait_for_selector(PROGRESS+':has-text("접수됨")')
    p.evaluate("window.ctbConsole.open('claude_alpha')")
    p.wait_for_selector(READER+':has-text("다른 세션")')
    p.evaluate("window.ctbConsole.open('codex_alpha')")
    p.wait_for_selector(PROGRESS+':has-text("접수됨")')
    assert PROMPT in p.inner_text(READER) and '최종 결과 same' not in p.inner_text(READER)


def test_active_chat_holds_its_target_while_main_makes_progress(board):  # noqa: F811
    p=board
    show(p)
    p.wait_for_selector(READER+' td')
    p.click('[data-open-questions]')
    p.fill(ASK+' textarea','이전 답변 질문 초안')
    request=submit(p)
    request.fulfill(json={'submitted':True,'confirmed':True})
    p.turns[-1] = turn('four','정확도를 확인해 줘.','pending',PROMPT)
    changed(p)
    p.wait_for_selector(BANNER+':has-text("접수됨")')
    assert PROMPT in p.inner_text(BANNER) and '최종 결과 three' in p.inner_text(READER)
    assert p.input_value('[data-question-target]')=='three'
    assert p.input_value(ASK+' textarea')=='이전 답변 질문 초안'
    p.turns[-1] = turn('four','정확도를 확인해 줘.','answered',PROMPT)
    changed(p)
    p.wait_for_selector(BANNER+':has-text("더 최근")')
    assert p.input_value('[data-question-target]')=='three'
    assert p.input_value(ASK+' textarea')=='이전 답변 질문 초안'


def test_existing_pending_banner_jumps_to_request_and_never_guesses_progress(board):  # noqa: F811
    p=board
    show(p)
    p.wait_for_selector(READER+' td')
    assert '정확도를 확인해 줘.' in p.inner_text(BANNER) and '1/4' in p.inner_text(BANNER)
    p.click('[data-jump-live]')
    assert '최종 결과 three' not in p.inner_text(READER)
    assert p.is_visible(PROGRESS)
    p.turns[-1].pop('plan')
    changed(p)
    p.wait_for_function("!document.querySelector('[data-read-progress]').innerText.includes('1/4')")
    assert '%' not in p.inner_text(PROGRESS)
    p.click('[data-read-prev]')
    p.wait_for_selector(READER+' td')
    p.turns[-1]['progress']=dict(text='현재 작업을 확인합니다.')
    changed(p)
    p.wait_for_selector(BANNER+':has-text("현재 작업을 확인합니다")')
    assert '최종 결과 three' in p.inner_text(READER)


@pytest.mark.parametrize("width", [320, 390, 970, 1380])
def test_both_question_actions_are_side_by_side_with_the_same_shortcuts_in_the_library(tools, width):  # noqa: F811
    p=tools
    show(p,width)
    p.click('[data-open-requests]')
    p.wait_for_selector(LIST)
    a=p.locator('#ctb-tab-choices')
    b=p.locator('[data-panel-question]')
    a.wait_for()
    b.wait_for()
    left,right=a.bounding_box(),b.bounding_box()
    assert abs(left['y']-right['y'])<4 and abs(right['x']-left['x']-left['width'])<16
    assert a.get_attribute('aria-keyshortcuts')=='Control+Shift+/'
    assert b.get_attribute('aria-keyshortcuts')=='Control+/'
    assert a.evaluate('e=>e.scrollWidth<=e.clientWidth') and b.evaluate('e=>e.scrollWidth<=e.clientWidth')
    a.click()
    p.wait_for_selector(CHOICES)
    p.click('[data-panel-back]')
    assert p.is_visible(LIST)
    b.click()
    p.wait_for_selector(ASK)
    p.click('[data-panel-back]')
    assert p.is_visible(LIST) and not p.actions


def test_recorded_queue_notice_does_not_claim_processing_before_acceptance(board):  # noqa: F811
    p=board
    show(p)
    p.wait_for_selector(READER+' td')
    request=submit(p)
    request.fulfill(json={'submitted':True,'confirmed':True,'queued':True})
    p.wait_for_selector(BANNER+':has-text("대기열에 추가됨")')
    assert '접수됨' not in p.inner_text(BANNER)
    assert '진행 중' not in p.inner_text(BANNER)
    p.turns[-1] = turn('four','정확도를 확인해 줘.','pending',PROMPT)
    changed(p)
    p.wait_for_selector(PROGRESS+':has-text("접수됨")')
    assert PROMPT in p.inner_text(READER)
    assert not p.is_visible(BANNER)


def test_main_claude_free_text_is_a_choice_and_does_not_replace_the_result(tools):  # noqa: F811
    from test_session_tools_live import CLAUDE
    p=tools
    show(p,name=CLAUDE)
    p.wait_for_selector(READER+' td')
    p.click('[data-open-choices]')
    p.wait_for_selector(CHOICES+' fieldset')
    request=submit(p)
    p.data[CLAUDE]['choices']=[]
    request.fulfill(json={'submitted':True, 'confirmed':True, 'answer_field':True})
    p.wait_for_selector(CHOICES + ' fieldset',state='detached',timeout=1700)
    assert not p.is_visible(BANNER)
    assert '최종 결과 other' in p.inner_text(READER)
    assert not p.actions


@pytest.mark.parametrize("before,after", [
    ("\n\n", "\n"),                       # several lines are recorded as a paste
    ("남아 있던 초안\n\n", "\n"),           # behind text already in the input box
])
def test_a_request_recorded_with_paste_marks_is_still_recognized(claude_reader, before, after):
    p, path = claude_reader
    text = "첫 줄입니다.  \n\n\t- 둘째 줄\n셋째 줄"
    request = submit(p, text)
    request.fulfill(json={"submitted": True, "confirmed": False})
    p.wait_for_selector(BANNER + ':has-text("접수 미확인")')
    write(path, user(f'{before}<pasted_content id="a1b2">\n{text}\n</pasted_content id="a1b2">{after}'))
    changed(p)
    p.wait_for_selector(PROGRESS + ':has-text("접수됨")')
    assert not p.is_visible(BANNER)
    write(path, assistant("여러 줄 요청의 답변", mid="last"))
    changed(p)
    p.wait_for_selector(READER + ' [data-final]:has-text("여러 줄 요청의 답변")')
    assert not p.is_visible(BANNER) and not p.ctb_keys


def test_a_short_request_is_not_found_inside_another_one(claude_reader):
    p, path = claude_reader
    request = submit(p, "진행")
    request.fulfill(json={"submitted": True, "confirmed": False})
    p.wait_for_selector(BANNER + ':has-text("접수 미확인")')
    write(path, user("다른 창에서 진행 상황을 물음"))
    changed(p)
    p.wait_for_timeout(600)
    assert "접수 미확인" in p.inner_text(BANNER)
