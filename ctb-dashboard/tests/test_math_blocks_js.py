"""Display math in the console. Codex prints the TeX source verbatim, so a
\\[ ... \\] or $$ ... $$ block can be typeset from the screen. Claude Code's
markdown renderer eats backslashes before punctuation and prints JSON `[`/`]`
lines that look like delimiters, so on Claude the screen only nominates
candidates; the TeX comes from the transcript and is used only when its
`shown` form equals what the screen displays. Runs the real JS."""

import json

from test_strip_context_gauge_js import _run


def _find(lines, codex, cols=0):
    body = f"""
      process.stdout.write(JSON.stringify(
        c._findMathBlocks({json.dumps(lines)}, {json.dumps(codex)}, {cols})));
    """
    return _run(body)


CODEX_1 = ["  \\[", "  1083852209 \\bmod 2048 = 1457,\\qquad",
           "  662511025 \\bmod 2048 = 1457", "  \\]"]
CODEX_2 = ["  \\[", "  \\Pr(W\\ \\text{또는}\\ E\\mid x)",
           "  =\\Pr(W\\mid x)+\\Pr(E\\mid x)", "  \\]"]


def test_codex_bracket_block():
    out = _find(["intro"] + CODEX_1 + ["after"], True, 120)
    assert out == [{"start": 1, "end": 4,
                    "body": "1083852209 \\bmod 2048 = 1457,\\qquad\n662511025 \\bmod 2048 = 1457"}]


def test_codex_korean_text_block():
    out = _find(CODEX_2, True, 120)
    assert out[0]["body"] == "\\Pr(W\\ \\text{또는}\\ E\\mid x)\n=\\Pr(W\\mid x)+\\Pr(E\\mid x)"


def test_codex_dollar_block():
    out = _find(["  $$", "  a^2+b^2=c^2", "  $$"], True, 80)
    assert out == [{"start": 0, "end": 2, "body": "a^2+b^2=c^2"}]


def test_bullet_prefix_opens_block():
    out = _find(["• \\[", "  x=1", "  \\]"], True, 80)
    assert out == [{"start": 0, "end": 2, "body": "x=1"}]
    out = _find(["● $$", "  x=1", "  $$"], False, 80)
    assert out[0]["start"] == 0 and out[0]["end"] == 2


def test_codex_block_skipped_when_a_body_line_reaches_cols():
    # a hard-wrapped line may be cut mid-token: rendering it would be wrong
    cols = 30
    long = "  " + "x" * (cols - 3)          # width cols-1
    assert _find(["  \\[", long, "  \\]"], True, cols) == []
    short = "  " + "x" * (cols - 5)
    assert len(_find(["  \\[", short, "  \\]"], True, cols)) == 1
    # unknown width: no guard
    assert len(_find(["  \\[", long, "  \\]"], True, 0)) == 1


def test_claude_lone_brackets_are_a_candidate():
    out = _find(["  [", "  \\frac{1}{2}", "  ]"], False, 80)
    assert out == [{"start": 0, "end": 2, "body": "\\frac{1}{2}"}]


def test_claude_does_not_take_codex_delimiters_and_vice_versa():
    assert _find(CODEX_1, False, 120) == []
    assert _find(["  [", "  x", "  ]"], True, 120) == []


def test_shell_lines_make_no_block():
    lines = ['● Bash(grep -n "\\[\\[링크" notes.md)', "  ⎿  12:foo", "  ]",
             "  find $R \\( -path x \\)", "  sed 's/\\[//'", "  $$"]
    assert _find(lines, False, 120) == []
    assert _find(lines, True, 120) == []


def test_unclosed_delimiter_and_too_long_body():
    assert _find(["  \\[", "  x=1", "more"], True, 80) == []
    body = ["  y"] * 20
    assert len(_find(["  $$"] + body + ["  $$"], True, 80)) == 1
    assert _find(["  $$"] + body + ["  y", "  $$"], True, 80) == []
    assert _find(["  $$", "  $$"], True, 80) == []     # empty body


def test_two_blocks_in_one_screen():
    lines = CODEX_1 + ["text"] + CODEX_2
    out = _find(lines, True, 120)
    assert [(b["start"], b["end"]) for b in out] == [(0, 3), (5, 8)]


def _match(body, blocks):
    return _run(f"""process.stdout.write(JSON.stringify(
      c._matchClaudeMath({json.dumps(body)}, {json.dumps(blocks)})));""")


def test_match_normalizes_whitespace():
    blocks = [{"tex": "\\{x\\} + 1", "shown": "{x} + 1"}]
    assert _match("{x}   +\n  1 ", blocks) == "\\{x\\} + 1"


def test_match_picks_equal_shown_not_substring():
    blocks = [{"tex": "A", "shown": "a"}, {"tex": "B", "shown": "a b"}]
    assert _match("a b", blocks) == "B"
    assert _match("a", blocks) == "A"
    assert _match("b", blocks) is None


def test_json_tool_output_never_matches():
    cands = _find(["  [", "    {", '      "a": 1', "    }", "  ]"], False, 80)
    assert len(cands) == 1
    blocks = [{"tex": "\\frac{1}{2}", "shown": "\\frac{1}{2}"}]
    assert _match(cands[0]["body"], blocks) is None


# --- rendering ----------------------------------------------------------------

_RENDER = """
  El.prototype.insertBefore = function (n, ref) {{
    n.parentNode = this;
    var i = ref ? this.children.indexOf(ref) : -1;
    if (i < 0) this.children.push(n); else this.children.splice(i, 0, n);
    return n;
  }};
  Object.defineProperty(El.prototype, 'nextSibling', {{ get: function () {{
    var p = this.parentNode; if (!p) return null;
    return p.children[p.children.indexOf(this) + 1] || null; }} }});
  document.createDocumentFragment = function () {{ return new El('frag'); }};
  var plainAppend = El.prototype.appendChild;
  El.prototype.appendChild = function (c) {{
    if (c.tag !== 'frag') return plainAppend.call(this, c);
    var self = this;
    c.children.splice(0).forEach(function (k) {{ plainAppend.call(self, k); }});
    return c;
  }};
  window.katex = {{ render: function (tex, node, opts) {{
    node.attrs['data-tex'] = tex;
    if ({fail}) {{ var e = new El('span'); e.className = 'katex-error'; node.appendChild(e); }}
  }} }};
  var el = c._els();
  el.tail = new El('div');
  c._state.session = {session};
  c._state.cols = 120;
  c._renderTail({text});
  var out = el.tail.children.map(function (n) {{
    if (n.attrs['data-math'] !== undefined) return 'M:' + (n.attrs['data-tex'] || '');
    /* H: a source line the typeset block stands in for -- kept in the DOM
     * (the line numbers and the copy read it) but not shown. */
    var hidden = n.attrs['data-math-src'] !== undefined && n.style.display === 'none';
    return (hidden ? 'H' : 'L') + n.attrs['data-line'];
  }});
  process.stdout.write(JSON.stringify(out));
"""


def _render(session, text, fail="false"):
    return _run(_RENDER.format(session=json.dumps(session), text=json.dumps(text),
                               fail=fail))


def test_codex_block_renders_after_end_line_in_place_of_its_source():
    out = _render("codex_a", "hi\n" + "\n".join(CODEX_2) + "\nbye")
    assert out == ["L0", "H1", "H2", "H3", "H4", "M:\\Pr(W\\ \\text{또는}\\ E\\mid x)\n=\\Pr(W\\mid x)+\\Pr(E\\mid x)", "L5"]


def test_broken_render_is_removed_raw_lines_stay():
    out = _render("codex_a", "\n".join(CODEX_1), fail="true")
    assert out == ["L0", "L1", "L2", "L3"]


def test_claude_screen_alone_renders_nothing():
    out = _render("claude_a", "  [\n  \\frac{1}{2}\n  ]")
    assert out == ["L0", "L1", "L2"]


# --- vendored KaTeX -----------------------------------------------------------

def test_vendored_katex_is_served_with_its_fonts():
    import re
    from fastapi.testclient import TestClient
    from ctb_dashboard.server import app

    client = TestClient(app)
    base = "/static/vendor/katex/"
    assert client.get(base + "katex.min.js").status_code == 200
    css = client.get(base + "katex.min.css")
    assert css.status_code == 200
    fonts = set(re.findall(r"url\((fonts/[^)]+)\)", css.text))
    assert fonts and all(f.endswith(".woff2") for f in fonts)
    for f in fonts:
        assert client.get(base + f).status_code == 200, f


def test_vendored_katex_flags_bad_tex_with_katex_error():
    # the render path drops a block when this class shows up
    from test_strip_context_gauge_js import SRC
    path = SRC / "static/vendor/katex/katex.min.js"
    out = _run(f"""
      var k = require({json.dumps(str(path))});
      var good = k.renderToString('\\\\frac{{1}}{{2}}', {{throwOnError:false}});
      var bad = k.renderToString('\\\\frac{{1}}{{', {{throwOnError:false}});
      process.stdout.write(JSON.stringify([good.indexOf('katex-error') >= 0,
                                           bad.indexOf('katex-error') >= 0]));
    """)
    assert out == [False, True]
