"""A Codex table wraps a long URL inside its own cell: the address stops at
the cell's right edge and resumes on the next row at the cell's left edge,
not at column 0 and not after Claude's gutter. linkifyLines rejoins that --
and only that: the first half has to end where an address cannot end, and
the second half has to start exactly at the cell's column, after a column
gap. Columns are display columns (Korean is two wide). Runs the real JS."""

import json

from test_strip_context_gauge_js import _run

DRIVE = "https://drive.google.com/open?id=AbC123xyz"
DOC = "https://docs.google.com/document/d/1WAxyz9/edit"


def _links(lines, cols=200, table=False):
    """table=True puts the rule a Codex table draws above the rows, segments
    starting where _row's cells start, and drops it from the answer."""
    if table:
        lines = [_rule()] + lines
    body = f"""
      var segs = c._linkifyLines({json.dumps(lines)}, {cols});
      process.stdout.write(JSON.stringify(segs.map(function (row) {{
        return row.filter(function (s) {{ return s.url; }})
                  .map(function (s) {{ return [s.text, s.url]; }});
      }})));
    """
    out = _run(body)
    return out[1:] if table else out


def _rule(w1=20, w2=50):
    return "  " + "\u2500" * (w1 - 2) + "  " + "\u2500" * (w2 - 2) + "  " + "\u2500" * 10


def _row(first, cell, rest="", w1=20, w2=50):
    """A table row: first column padded to w1 display columns, then the cell
    padded to w2, then the next column. Korean counts two."""
    def pad(t, w):
        width = sum(2 if "가" <= ch <= "힣" else 1 for ch in t)
        return t + " " * (w - width)
    return "  " + pad(first, w1) + pad(cell, w2) + rest


def test_cell_wrapped_after_question_mark_is_one_link():
    lines = [_row("① 판정 기준", "판정 기준표 (https://drive.google.com/open?", "원실험에서"),
             _row("", "id=AbC123xyz)").rstrip()]
    out = _links(lines, table=True)
    assert out[0] == [["https://drive.google.com/open?", DRIVE]]
    assert out[1] == [["id=AbC123xyz", DRIVE]]


def test_bare_scheme_at_cell_end_joins_the_host_below():
    lines = [_row("④ 구조", "검토표 (https://", "깨지나?"),
             _row("", "docs.google.com/document/d/1WAxyz9/edit), 보충").rstrip()]
    out = _links(lines, table=True)
    assert out[0] == [["https://", DOC]]
    assert out[1] == [["docs.google.com/document/d/1WAxyz9/edit", DOC]]


def test_slash_break_joins_an_id_like_rest():
    lines = [_row("⑤ 논문", "보고서 (https://docs.google.com/document/", "선행"),
             _row("", "d/1WAxyz9/edit)").rstrip()]
    out = _links(lines, table=True)
    assert out[0][0][1] == DOC and out[1][0][1] == DOC


def test_three_rows():
    lines = [_row("a", "x (https://", "y"),
             _row("", "docs.google.com/document/", "z"),
             _row("", "d/1WAxyz9/edit)").rstrip()]
    out = _links(lines, table=True)
    assert [r[0][1] for r in out] == [DOC, DOC, DOC]


def test_complete_url_is_not_glued_to_the_next_word():
    lines = [_row("a", "see https://example.com/page", "y"),
             _row("", "and more").rstrip()]
    out = _links(lines, table=True)
    assert out[0] == [["https://example.com/page", "https://example.com/page"]]
    assert out[1] == []


def test_slash_end_is_not_glued_to_a_plain_word():
    lines = [_row("a", "see https://example.com/docs/", "y"),
             _row("", "notes here").rstrip()]
    out = _links(lines, table=True)
    assert out[0][0][1] == "https://example.com/docs/"
    assert out[1] == []


def test_rest_in_another_column_is_not_joined():
    lines = [_row("a", "x (https://drive.google.com/open?", "y"),
             "   " + _row("", "id=AbC123xyz)").rstrip()]
    out = _links(lines, table=True)
    assert all(DRIVE not in json.dumps(r) for r in out)


def test_rest_without_a_column_gap_is_not_joined():
    first = _row("a", "x (https://drive.google.com/open?", "y")
    col = first.index("x (")
    second = " " * (col - 2) + "q id=AbC123xyz)"   # one space, then the text
    out = _links([first, second], table=True)
    assert all(DRIVE not in json.dumps(r) for r in out)


def test_url_not_at_cell_end_is_untouched():
    lines = [_row("a", "x https://drive.google.com/open? more", "y"),
             _row("", "id=AbC123xyz)").rstrip()]
    out = _links(lines, table=True)
    assert all(DRIVE not in json.dumps(r) for r in out)


# Shapes seen in live panes that are indented output, not a table. Each one
# satisfied the cell rule alone and was glued into a wrong address.

def test_count_listing_is_not_a_table():
    lines = ["     200 1027 https://www.kddf.org/",
             "     === https://www.syntekabio.com"]
    out = _links(lines)
    assert out[0] == [["https://www.kddf.org/", "https://www.kddf.org/"]]


def test_uniq_counts_are_not_a_table():
    lines = ["          78 https://xr-1-vla.github.io/",
             "          42 https://anonymtest1.github.io"]
    out = _links(lines)
    assert out[0][0][1] == "https://xr-1-vla.github.io/"


def test_truncated_transcript_line_is_not_a_table():
    lines = ["    **검토:** [요약](https://docs.google.com/document/",
             "    +96 lines (^t to view transcript)"]
    out = _links(lines)
    assert all("+96" not in json.dumps(r) for r in out)


def test_rule_line_far_from_the_column_does_not_count():
    rule = "  " + "─" * 30 + "  " + "─" * 30
    lines = [rule,
             "          78 https://xr-1-vla.github.io/",
             "          42 https://anonymtest1.github.io"]
    out = _links(lines)
    assert out[0] == [] and out[1][0][1] == "https://xr-1-vla.github.io/"
