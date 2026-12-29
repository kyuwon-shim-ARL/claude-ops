"""The result composer follows the verified main model until a local override."""

from urllib.parse import urlsplit

import pytest
from test_reading_live import ASK, READER, board, show  # noqa: F401
from test_session_tools_live import CLAUDE, CODEX, controls

FOLLOW = ASK + " [data-follow-model]"
BOX = ASK + " textarea"
MODEL = ASK + " [data-model]"
EFFORT = ASK + " [data-effort]"
TARGET = ASK + " [data-question-target]"


@pytest.fixture
def models(board):  # noqa: F811
    p = board
    p.question_session = {CODEX: "a" * 24, CLAUDE: "b" * 24}
    p.main = {CODEX: controls("codex"), CLAUDE: controls("claude")}
    p.main[CLAUDE]["effort"] = "max"
    p.add_init_script("window.tailwind = {}")  # offline page fixture
    p.errors = []
    p.on("pageerror", lambda e: p.errors.append(str(e)))

    def route(r):
        name = urlsplit(r.request.url).path.split("/")[3]
        r.fulfill(json={**p.main[name], "choices":[]})

    p.route("**/api/sessions/*/controls", route)
    yield p
    assert not p.ctb_keys and not any(path.endswith("/model") for path in p.ctb_requests)
    assert not p.errors


def open_chat(p, name=CODEX, width=1380):
    show(p, width, name=name)
    p.wait_for_selector(READER + " td")
    if not p.is_visible(ASK):
        p.keyboard.press("Control+/")
    p.wait_for_selector(BOX + ":enabled")


def poll(p):
    with p.expect_response("**/controls"):
        p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")


def selected(p, agent, model, effort, following):
    p.wait_for_function("""([provider, model, effort, follow]) => {
        const get = attr => document.querySelector('#ctb-questions [data-'+attr+']');
        return get('provider='+provider)?.getAttribute('aria-pressed') === 'true'
          && get('model').value === model && get('effort').value === effort
          && get('follow-model').getAttribute('aria-pressed') === String(follow);
    }""", arg=[agent, model, effort, following])


@pytest.mark.parametrize("name,model,effort,width", [
    (CODEX, "gpt-test", "high", 1380), (CLAUDE, "opus", "max", 390)
])
def test_follows_main_and_sends_the_effective_values(models, name, model, effort, width):
    p = models
    open_chat(p, name, width)
    agent = name.split("_")[0]
    selected(p, agent, model, effort, True)
    if name == CODEX:
        p.select_option(TARGET, "four")
        assert "이 요청" in p.get_attribute(BOX, "placeholder")
        selected(p, agent, model, effort, True)
    p.fill(BOX, "현재 요청을 설명해 줘")
    p.keyboard.press("Enter")
    p.wait_for_selector(ASK + " [data-chat] strong")
    assert len(p.questions) == 1
    assert [p.questions[0][k] for k in ("provider", "model", "effort")] == [agent, model, effort]
    assert p.locator(ASK + " .rd-model").evaluate("e=>e.scrollWidth<=e.clientWidth")
    assert not p.evaluate("Object.keys(localStorage).some(k => k.startsWith('ctb.question.model.'))")


def test_override_survives_new_turn_new_tab_and_provider_switch_then_resets(models):
    p = models
    open_chat(p)
    selected(p, "codex", "gpt-test", "high", True)
    p.select_option(EFFORT, "persistent")
    p.click('[data-provider="claude"]')
    p.select_option(MODEL, "sonnet")
    p.select_option(EFFORT, "low")
    p.select_option(TARGET, "one")
    selected(p, "claude", "sonnet", "low", False)
    p.evaluate("sessionStorage.clear()")
    p.reload()
    open_chat(p)
    selected(p, "claude", "sonnet", "low", False)
    p.click('[data-provider="codex"]')
    selected(p, "codex", "gpt-test", "persistent", False)
    p.main[CODEX]["effort"] = "low"
    poll(p)
    selected(p, "codex", "gpt-test", "persistent", False)
    p.click(FOLLOW)
    selected(p, "codex", "gpt-test", "low", True)
    p.main[CODEX]["effort"] = "high"
    poll(p)
    selected(p, "codex", "gpt-test", "high", True)
    p.reload()
    open_chat(p)
    selected(p, "codex", "gpt-test", "high", True)
    assert not p.questions


def test_keeps_a_drafts_recipient_and_never_applies_preferences_to_a_new_transcript(models):
    p = models
    open_chat(p)
    p.click('[data-provider="claude"]')
    p.select_option(MODEL, "sonnet")
    p.select_option(EFFORT, "low")
    p.fill(BOX, "작성 중인 원문")
    p.select_option(TARGET, "one")
    p.click(FOLLOW)
    selected(p, "codex", "gpt-test", "high", True)
    p.select_option(TARGET, "three")
    selected(p, "claude", "sonnet", "low", False)
    assert p.input_value(BOX) == "작성 중인 원문"
    assert "작성 중인 원문" not in p.evaluate("JSON.stringify(localStorage)")
    p.fill(BOX, "")
    p.select_option(EFFORT, "high")
    open_chat(p, CLAUDE)
    selected(p, "claude", "opus", "max", True)
    p.question_session[CODEX] = "c" * 24
    p.reload()
    open_chat(p, CODEX)
    selected(p, "codex", "gpt-test", "high", True)
    assert not p.questions


def test_manual_choice_wins_over_slow_controls_and_bad_preferences(models):
    p = models
    hold = []
    p.route("**/codex_alpha/controls", lambda r: hold.append(r))
    p.evaluate("localStorage.setItem('ctb.question.model.'+'a'.repeat(24),'bad')")
    open_chat(p)
    p.fill(BOX, "확인")
    p.keyboard.press("Enter")
    assert p.is_disabled("[data-ask-send]") and not p.questions
    p.select_option(MODEL, "gpt-test")
    p.select_option(EFFORT, "low")
    hold.pop().fulfill(json={**p.main[CODEX], "choices":[]})
    p.wait_for_selector('#ctb-session-model:has-text("GPT-Test")')
    selected(p, "codex", "gpt-test", "low", False)
    p.click("[data-ask-send]")
    p.wait_for_selector(ASK + " [data-chat] strong")
    assert len(p.questions) == 1 and p.questions[0]["effort"] == "low"


RESUME = ASK + " [data-resume]"


@pytest.mark.parametrize("name,other,width", [(CLAUDE, "codex", 390), (CLAUDE, "codex", 1380), (CODEX, "claude", 390)])
def test_a_question_continues_the_conversation_unless_asked_lightly(models, name, other, width):
    p = models
    p.copy = 300
    open_chat(p, name, width)
    selected(p, *(("claude", "opus", "max") if name == CLAUDE else ("codex", "gpt-test", "high")), True)
    assert p.is_checked(RESUME) and "읽기만" in p.inner_text(ASK + " [data-ask-hint]")
    assert p.locator(ASK).evaluate("e=>e.scrollWidth<=e.clientWidth+1")

    def send(text):
        n = len(p.questions)
        p.fill(BOX, text)
        p.keyboard.press("Enter")
        p.wait_for_function("n => document.querySelectorAll('#ctb-questions .rd-chat-question').length > n", arg=n)
        p.wait_for_selector(BOX + ":enabled")
        return p.questions[-1]
    assert send("왜?")["mode"] == "session"
    p.uncheck(RESUME)
    assert "mode" not in send("짧게?")
    p.reload()
    open_chat(p, name, width)
    p.wait_for_selector(RESUME)
    assert not p.is_checked(RESUME), "the choice belongs to the session"
    p.click(ASK + f" [data-provider={other}]")
    assert not p.is_visible(RESUME)


def test_an_older_server_offers_no_copy(models):
    p = models
    open_chat(p, CLAUDE)
    assert not p.is_visible(RESUME)
