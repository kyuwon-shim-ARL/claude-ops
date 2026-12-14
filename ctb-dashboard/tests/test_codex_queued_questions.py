"""Codex 0.176 queued questions: the agent asks while its turn still runs.

Real captures: working_0176_queued_questions.txt (the notice above the box) and
question_0176_answering.txt (the answer view, opened with Shift+Left; Shift+Right
returns to the main prompt -- Esc is NOT its close key and interrupts the turn).
"""

from pathlib import Path

import pytest

from ctb_dashboard.codex_state import answering_questions, detect_codex_state, queued_questions
from ctb_dashboard.state_detector import SessionState

FIX = Path(__file__).parent / "fixtures" / "codex"
RULE = "─" * 60


def lines_of(name: str) -> list[str]:
    return (FIX / name).read_text().rstrip().split("\n")


def box(notice: list[str]) -> list[str]:
    return ["• thinking (8m 39s • esc to interrupt)", "", *notice, RULE,
            "› Ask Codex to do anything", RULE, "  Context 79% left · ~/p"]


def test_queued_notice_counts_the_questions():
    assert queued_questions(lines_of("working_0176_queued_questions.txt")) == 2


def test_singular_is_accepted():
    notice = ["• Queued follow-up inputs", "  ? 1 question", "    shift+← to answer"]
    assert queued_questions(box(notice)) == 1


def test_no_notice_is_zero():
    assert queued_questions(lines_of("working_0176_ruled_synth.txt")) == 0
    assert queued_questions(lines_of("idle_0176_ruled.txt")) == 0


def test_prose_far_above_the_box_is_not_a_notice():
    lines = ["• ? 2 questions", "  ? 2 questions", "• Queued follow-up inputs", "  ? 2 questions"]
    lines += ["• filler line %d" % i for i in range(8)]
    lines += box([])
    assert queued_questions(lines) == 0


def test_question_line_without_header_is_not_a_notice():
    assert queued_questions(box(["  ? 2 questions", "    shift+← to answer"])) == 0


def test_header_with_a_transcript_line_between_it_and_the_box_is_not_a_notice():
    notice = ["• Queued follow-up inputs", "  ? 2 questions", "• later transcript prose"]
    assert queued_questions(box(notice)) == 0


def test_queued_notice_keeps_working_state():
    assert detect_codex_state("\n".join(lines_of("working_0176_queued_questions.txt"))) \
        == SessionState.WORKING


def test_answer_view_gives_position_and_total():
    assert answering_questions(lines_of("question_0176_answering.txt")) == (1, 2)


def test_answer_view_is_not_the_notice():
    assert queued_questions(lines_of("question_0176_answering.txt")) == 0


@pytest.mark.parametrize("name", ["working_0176_queued_questions.txt", "idle_0176_ruled.txt",
                                  "working_0176_ruled_synth.txt"])
def test_other_screens_are_not_the_answer_view(name):
    assert answering_questions(lines_of(name)) is None


def test_footer_alone_without_position_is_not_the_answer_view():
    lines = ["• Queued follow-up inputs", "",
             "  enter submit   ^] skip   shift+→ main prompt   shift+← next question"]
    assert answering_questions(lines) is None


def test_position_text_in_prose_is_not_the_answer_view():
    lines = ["  1 of 2", "• some answer", "  enter submit   ^] skip   shift+→ main prompt"] \
        + ["• tail %d" % i for i in range(20)]
    assert answering_questions(lines) is None


def test_answer_view_is_waiting_input():
    assert detect_codex_state("\n".join(lines_of("question_0176_answering.txt"))) \
        == SessionState.WAITING_INPUT
