"""Codex 0.176 queued questions on the board and in the console.

A working Codex session can queue questions for you. It reads 작업중 and still
needs you, so it wears ❓ N, counts as not busy for attention, and the console
offers the keys of the answer view -- never Escape, which does not close that
view and interrupts the turn.
"""

from pathlib import Path

import pytest

import live_board
from live_board import _session, open_board

FIX = Path(__file__).parent / "fixtures" / "codex"
QUEUED = (FIX / "working_0176_queued_questions.txt").read_text().rstrip()
ANSWERING = (FIX / "question_0176_answering.txt").read_text().rstrip()


def asking(name, n, state="working"):
    return dict(_session(name, state=state), questions=n)


@pytest.fixture
def board():
    saved = live_board.SESSIONS, live_board.QUADS
    live_board.SESSIONS = [
        _session("claude_alpha", state="working"),   # the harness waits for this card
        _session("codex_plain", state="working"),
        asking("codex_ask", 2),
        _session("codex_quiet", state="idle"),
    ]
    live_board.QUADS = {"Q1": [], "Q2": [], "Q3": [], "Q4": [], "queue": []}
    try:
        with open_board() as page:
            page.ctb_log = QUEUED
            page.ctb_log_hash = "h-queued"
            yield page
    finally:
        live_board.SESSIONS, live_board.QUADS = saved


def open_console(page, name):
    page.evaluate("n => window.ctbConsole.open(n)", name)
    page.wait_for_selector("#ctb-console", state="visible")
    page.wait_for_timeout(300)


def qbar(page):
    return page.evaluate("""() => {
      const bar = document.querySelector('#ctb-console .con-qbar');
      if (!bar || getComputedStyle(bar).display === 'none') return [];
      return [...bar.querySelectorAll('button')].map(b => [b.dataset.qkey, b.textContent]);
    }""")


def badge(page, where, name="codex_ask"):
    sel = {"chip": '#ctb-console [data-switch-session="%s"] .ctb-q' % name,
           "card": '[data-session-name="%s"] .ctb-q' % name}[where]
    return page.evaluate(
        "s => { const b = document.querySelector(s);"
        " return b && b.style.display !== 'none' ? [b.textContent, b.title] : null; }", sel)


def test_card_and_chip_wear_the_question_badge(board):
    expected = ["❓ 2", "Codex가 답을 기다리는 질문 2개"]
    assert badge(board, "card") == expected
    assert badge(board, "card", "codex_plain") is None
    open_console(board, "codex_ask")
    assert badge(board, "chip") == expected
    assert badge(board, "chip", "codex_plain") is None


def test_questions_make_a_working_session_not_busy_for_attention(board):
    open_console(board, "codex_quiet")
    busy = board.evaluate("""() => Object.fromEntries([...document.querySelectorAll(
      '#ctb-console [data-switch-session]')].map(c => [c.dataset.switchSession, c.hasAttribute('data-busy')]))""")
    assert busy == {"claude_alpha": True, "codex_plain": True, "codex_ask": False, "codex_quiet": False}
    # The state word is still the truth: it is working.
    assert board.evaluate("""() => window.ctbSessionAll.find(s => s.name === 'codex_ask').state""") == "working"
    order = board.evaluate("""() => [...document.querySelectorAll('#ctb-console [data-switch-session]')]
      .map(c => c.dataset.switchSession)""")
    assert order[0] == "codex_plain"          # the busy block stays in front


def test_a_working_session_with_questions_is_a_next_candidate(board):
    open_console(board, "codex_quiet")
    assert board.evaluate("() => window.ctbIsBusyItem({state: 'working', questions: 2})") is False
    assert board.evaluate("() => window.ctbIsBusyItem({state: 'working', questions: 0})") is True
    assert board.evaluate("() => window.ctbIsBusyItem({state: 'working'})") is True


def test_ask_button_opens_the_answer_view_with_shift_left(board):
    open_console(board, "codex_ask")
    assert qbar(board) == [["S-Left", "질문 답하기 (2)"]]
    board.click('#ctb-console .con-qbar [data-qkey="S-Left"]')
    board.wait_for_timeout(300)
    assert board.ctb_keys[-1]["key"] == "S-Left"


def test_no_button_without_questions(board):
    open_console(board, "codex_plain")
    assert qbar(board) == []
    open_console(board, "codex_quiet")
    assert qbar(board) == []


def test_answer_view_offers_its_own_keys_and_never_escape(board):
    board.ctb_log = ANSWERING
    board.ctb_log_hash = "h-answering"
    open_console(board, "codex_ask")
    board.wait_for_timeout(1500)
    keys = qbar(board)
    assert [k for k, _ in keys] == ["Enter", "C-]", "S-Left", "S-Right"]
    assert [t for _, t in keys] == ["제출", "건너뛰기", "다음 질문", "본 입력창으로"]
    assert "질문 답하기" not in " ".join(t for _, t in keys)
    for key, _ in keys:
        board.click('#ctb-console .con-qbar [data-qkey="%s"]' % key)
        board.wait_for_timeout(150)
    assert [k["key"] for k in board.ctb_keys] == ["Enter", "C-]", "S-Left", "S-Right"]
    assert "Escape" not in [k["key"] for k in board.ctb_keys]
    assert "Escape" not in " ".join(
        board.evaluate("() => [...document.querySelectorAll('#ctb-console .con-qbar button')]"
                       ".map(b => b.title + b.textContent)"))


def test_answer_bar_in_a_narrow_terminal(board):
    board.ctb_log = ANSWERING.replace("   shift+", "\n  shift+")
    board.ctb_log_hash = "h-narrow"
    open_console(board, "codex_ask")
    board.wait_for_selector(".con-qbar [data-qkey=Enter]")
    assert [k for k, _ in qbar(board)] == ["Enter", "C-]", "S-Left", "S-Right"]
    assert not board.ctb_keys


def test_bar_goes_back_to_the_ask_button_once_the_view_closes(board):
    board.ctb_log = ANSWERING
    board.ctb_log_hash = "h-answering"
    open_console(board, "codex_ask")
    board.wait_for_timeout(1500)
    assert len(qbar(board)) == 4
    board.ctb_log = QUEUED
    board.ctb_log_hash = "h-queued-2"
    board.click('#ctb-console .con-qbar [data-qkey="S-Right"]')
    board.wait_for_timeout(1500)
    assert qbar(board) == [["S-Left", "질문 답하기 (2)"]]


def test_vscode_webview_gets_the_same_bar_and_posts_the_same_key():
    saved = live_board.SESSIONS
    live_board.SESSIONS = [_session("claude_alpha", state="working"), asking("codex_ask", 1)]
    try:
        with open_board(init="window.acquireVsCodeApi = () => ({postMessage(){}});") as page:
            page.ctb_log = QUEUED
            page.ctb_log_hash = "h-vs"
            open_console(page, "codex_ask")
            assert qbar(page) == [["S-Left", "질문 답하기 (1)"]]
            page.click('#ctb-console .con-qbar [data-qkey="S-Left"]')
            page.wait_for_timeout(300)
            assert page.ctb_keys[-1]["key"] == "S-Left"
    finally:
        live_board.SESSIONS = saved


@pytest.mark.parametrize('position,footer,back', [
    ('', 'main prompt', '본 입력창으로'),
    ('  2 of 2\n', 'prev question', '이전 질문'),
])
def test_last_question_offers_only_navigation_supported_by_the_terminal(board, position, footer, back):
    board.ctb_log = ("• Queued follow-up inputs\n\n" + position + "  의견이 있나요?\n\n  Type your answer\n\n"
                     "  enter submit   ^] skip   shift+→ " + footer)
    board.ctb_log_hash = "answer-last"
    open_console(board, "codex_ask")
    board.wait_for_selector('.con-qbar [data-qkey=Enter]')
    assert qbar(board) == [["Enter","제출"],["C-]","건너뛰기"],["S-Right",back]]
    assert not board.ctb_keys
