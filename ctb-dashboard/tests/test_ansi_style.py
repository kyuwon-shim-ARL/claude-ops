"""The console paints the agents' own styling. One `capture-pane -p -J -e`
yields the plain log (byte-identical to the plain capture) and per-line style
runs; the client turns runs into spans. Runs the real parser, the real JS,
and -- for the identity claim -- the live tmux sessions on this host."""

import json
import re
import shutil
import subprocess
import time

import pytest

from ctb_dashboard.ansi_style import COLOR_TOKENS, color_token, parse_capture
from test_strip_context_gauge_js import _run

ESC = "\x1b"


def P(raw):
    return parse_capture(raw)


# --- parser ------------------------------------------------------------------

def test_plain_text_passes_through_with_no_styles():
    plain, styles, palette = P("a\nb  \n\nc")
    assert (plain, styles, palette) == ("a\nb  \n\nc", {}, [])


def test_bold_run_and_reset():
    plain, styles, palette = P(f"x {ESC}[1mbold{ESC}[0m y")
    assert plain == "x bold y"
    assert styles == {"0": [[2, 6, 0]]}
    assert palette == [{"b": 1}]


def test_empty_param_is_reset():
    plain, styles, _ = P(f"{ESC}[1mA{ESC}[mB")
    assert plain == "AB" and styles == {"0": [[0, 1, 0]]}


def test_attribute_set_and_cleared():
    raw = (f"{ESC}[1;2;3;4;7;9mA{ESC}[22mB{ESC}[23mC{ESC}[24mD{ESC}[27mE{ESC}[29mF")
    plain, styles, palette = P(raw)
    assert plain == "ABCDEF"
    flags = [{k for k in palette[r[2]]} for r in styles["0"]]
    assert flags[0] == {"b", "d", "i", "u", "rev", "s"}
    assert flags[1] == {"i", "u", "rev", "s"}
    assert flags[2] == {"u", "rev", "s"}
    assert flags[3] == {"rev", "s"}
    assert flags[4] == {"s"}
    assert len(styles["0"]) == 5          # F is plain again


def test_colour_forms_all_reach_a_token():
    cases = {
        f"{ESC}[31mx": "red", f"{ESC}[32mx": "green", f"{ESC}[94mx": "blue",
        f"{ESC}[38;5;114mx": "green", f"{ESC}[38;5;246mx": "muted",
        f"{ESC}[38;5;153mx": "blue", f"{ESC}[38;5;186mx": "amber",
        f"{ESC}[38;2;210;15;57mx": "red", f"{ESC}[38;2;30;102;245mx": "blue",
        f"{ESC}[38;2;160;101;20mx": "amber", f"{ESC}[38;2;114;114;114mx": "muted",
        f"{ESC}[38:5:114mx": "green", f"{ESC}[38:2::210:15:57mx": "red",
        f"{ESC}[38:2:30:102:245mx": "blue",
    }
    for raw, tok in cases.items():
        _, styles, palette = P(raw)
        assert palette[styles["0"][0][2]] == {"fg": tok}, raw


def test_near_default_foregrounds_are_not_coloured():
    for raw in (f"{ESC}[37mx", f"{ESC}[38;5;231mx", f"{ESC}[38;2;210;210;210mx",
                f"{ESC}[97mx", f"{ESC}[30mx", f"{ESC}[39mx", f"{ESC}[38;5;16mx"):
        assert P(raw)[1] == {}, raw


def test_every_token_the_server_can_emit_is_a_known_token():
    seen = set()
    for n in range(256):
        _, styles, palette = P(f"{ESC}[38;5;{n}mx")
        if styles:
            seen.add(palette[0]["fg"])
    assert seen <= set(COLOR_TOKENS) and len(seen) >= 6


def test_background_is_the_one_subtle_token_and_reset():
    for sgr in ("44", "48;5;196", "48;2;243;243;243", "101", "48:2::1:2:3"):
        _, styles, palette = P(f"{ESC}[{sgr}mx{ESC}[49my")
        assert palette[styles["0"][0][2]] == {"bg": "code"}, sgr
        assert styles["0"] == [[0, 1, 0]]


def test_colour_and_attribute_in_one_sequence_with_extended_args():
    _, styles, palette = P(f"{ESC}[1;38;5;114;48;2;1;2;3mx")
    assert palette[0] == {"b": 1, "fg": "green", "bg": "code"}


def test_palette_is_deduplicated_across_lines():
    _, styles, palette = P(f"{ESC}[1ma{ESC}[0m\n{ESC}[1mb{ESC}[0m\n{ESC}[2mc")
    assert [r[0][2] for r in styles.values()] == [0, 0, 1]
    assert palette == [{"b": 1}, {"d": 1}]


def test_different_raw_colours_with_one_token_share_a_palette_entry():
    _, _, palette = P(f"{ESC}[38;5;114ma{ESC}[38;5;120mb")
    assert palette == [{"fg": "green"}]


def test_style_carries_across_lines_until_reset():
    plain, styles, _ = P(f"{ESC}[1mab\ncd\nef{ESC}[0mgh")
    assert plain == "ab\ncd\nefgh"
    assert styles == {"0": [[0, 2, 0]], "1": [[0, 2, 0]], "2": [[0, 2, 0]]}


def test_adjacent_same_style_runs_merge():
    _, styles, _ = P(f"{ESC}[1ma{ESC}[1mb{ESC}[1mc")
    assert styles == {"0": [[0, 3, 0]]}


def test_offsets_are_utf16_units_for_korean_and_astral():
    # 한 = 1 unit, an emoji outside the BMP = 2 units
    raw = f"한😀{ESC}[1m굵게😀x{ESC}[0m끝"
    plain, styles, _ = P(raw)
    assert plain == "한😀굵게😀x끝"
    start = len("한") + 2
    assert styles == {"0": [[start, start + 2 + 2 + 1, 0]]}
    # the same offsets slice a UTF-16 view of the line to exactly the styled text
    u16 = plain.encode("utf-16-le")
    s, e, _ = styles["0"][0]
    assert u16[2 * s:2 * e].decode("utf-16-le") == "굵게😀x"


def test_osc8_hyperlink_is_stripped_without_output():
    raw = f"see {ESC}]8;;https://x.test/a{ESC}\\link{ESC}]8;;{ESC}\\ now{ESC}]8;;http://y\x07z{ESC}]8;;\x07"
    plain, styles, _ = P(raw)
    assert plain == "see link nowz" and styles == {}


def test_other_csi_and_private_sequences_are_stripped():
    raw = f"a{ESC}[2Kb{ESC}[?25lc{ESC}[1;5Hd{ESC}[>4;1me{ESC}(Bf"
    plain, styles, _ = P(raw)
    assert plain == "abcdef"
    assert styles == {}


def test_private_csi_ending_in_m_is_not_sgr():
    _, styles, _ = P(f"{ESC}[>4;1mx")
    assert styles == {}


def test_truncated_escape_at_line_end_eats_no_text():
    for tail in (f"{ESC}", f"{ESC}[", f"{ESC}[3", f"{ESC}[38;5;", f"{ESC}]8;;http://x"):
        plain, _, _ = P(f"abc{tail}\ndef")
        assert plain == "abc\ndef", tail
    plain, _, _ = P(f"abc{ESC}[1")
    assert plain == "abc"


def test_unknown_and_malformed_params_are_ignored():
    plain, styles, _ = P(f"{ESC}[99;38;5mx{ESC}[38;5;999mY{ESC}[38;2;1;2mZ")
    assert plain == "xYZ" and styles == {}


def test_trailing_newline_and_empty_lines_keep_line_numbers():
    plain, styles, _ = P(f"\n\n{ESC}[1mx\n")
    assert plain == "\n\nx\n" and list(styles) == ["2"]


def test_color_token_boundaries():
    assert color_token((255, 255, 255)) is None
    assert color_token((0, 0, 0)) is None
    assert color_token((127, 127, 127)) == "muted"
    assert color_token((0, 200, 200)) == "cyan"
    assert color_token((200, 0, 200)) == "purple"


# --- identity with a real plain capture -------------------------------------

def _tmux(*args):
    return subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=10)


@pytest.mark.skipif(shutil.which("tmux") is None, reason="no tmux")
def test_plain_log_is_byte_identical_to_plain_capture_on_every_live_session(monkeypatch):
    monkeypatch.undo()          # conftest refuses tmux; this test only reads
    ls = _tmux("ls", "-F", "#{session_name}")
    names = ls.stdout.split() if ls.returncode == 0 else []
    if not names:
        pytest.skip("no live tmux sessions")
    checked = skipped = 0
    for n in names:
        pair = None
        for _ in range(5):
            a = _tmux("capture-pane", "-t", n, "-p", "-J", "-e", "-S-5000").stdout
            b = _tmux("capture-pane", "-t", n, "-p", "-J", "-S-5000").stdout
            c = _tmux("capture-pane", "-t", n, "-p", "-J", "-e", "-S-5000").stdout
            if a == c:              # the pane held still across both captures
                pair = (a, b)
                break
            time.sleep(0.2)
        if pair is None:
            skipped += 1
            continue
        plain, _, _ = parse_capture(pair[0])
        assert plain == pair[1], f"plain text drifted for {n}"
        checked += 1
    print(f"identity checked on {checked} sessions, skipped {skipped} (kept changing)")
    assert checked >= 1


# --- endpoint ----------------------------------------------------------------

def _client():
    from fastapi.testclient import TestClient
    from ctb_dashboard import server
    return TestClient(server.app)


def _stub_capture(monkeypatch, raw):
    from ctb_dashboard import server
    real = subprocess.run

    def fake(args, *a, **k):
        if args[:2] == ["tmux", "capture-pane"] and "-e" in args and "-J" in args:
            return subprocess.CompletedProcess(args, 0, raw, "")
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(server.subprocess, "run", fake)
    monkeypatch.setattr(server, "_box_ghost", lambda n: None)
    monkeypatch.setattr(server, "_pane_cols", lambda n: 80)
    return real


def test_log_endpoint_returns_plain_log_styles_and_palette(monkeypatch):
    _stub_capture(monkeypatch, f"hi {ESC}[1mthere{ESC}[0m\nplain")
    body = _client().get("/api/sessions/claude_x/log").json()
    assert body["log"] == "hi there\nplain"
    assert body["styles"] == {"0": [[3, 8, 0]]}
    assert body["palette"] == [{"b": 1}]
    assert "\x1b" not in body["log"]


def test_digest_moves_when_only_the_styling_moves(monkeypatch):
    c = _client()
    _stub_capture(monkeypatch, f"hi {ESC}[2mthere{ESC}[0m")
    h1 = c.get("/api/sessions/claude_x/log").json()["hash"]
    _stub_capture(monkeypatch, f"hi {ESC}[1mthere{ESC}[0m")
    r = c.get(f"/api/sessions/claude_x/log?since={h1}").json()
    assert "unchanged" not in r and r["hash"] != h1


def test_same_pane_answers_unchanged_without_parsing(monkeypatch):
    from ctb_dashboard import server
    c = _client()
    _stub_capture(monkeypatch, f"hi {ESC}[2mthere{ESC}[0m")
    h1 = c.get("/api/sessions/claude_x/log").json()["hash"]
    monkeypatch.setattr(server, "parse_capture",
                        lambda raw: (_ for _ in ()).throw(AssertionError("parsed")))
    assert c.get(f"/api/sessions/claude_x/log?since={h1}").json() == {
        "session": "claude_x", "unchanged": True, "hash": h1}


def test_ghost_still_part_of_the_digest(monkeypatch):
    from ctb_dashboard import server
    c = _client()
    _stub_capture(monkeypatch, "same")
    h1 = c.get("/api/sessions/claude_x/log").json()["hash"]
    monkeypatch.setattr(server, "_box_ghost", lambda n: True)
    r = c.get(f"/api/sessions/claude_x/log?since={h1}").json()
    assert r["ghost"] is True and r["hash"] != h1


# --- performance (reported, bounded generously) ------------------------------

def test_parse_5000_styled_lines_is_fast():
    line = (f"{ESC}[38;5;114m●{ESC}[39m {ESC}[1mBash{ESC}[0m(cd /x && grep -n "
            f"{ESC}[38;5;153msession_id{ESC}[39m 한글 😀 text here to fill the row up a bit)")
    raw = "\n".join([line] * 5000)
    t = time.perf_counter()
    for _ in range(5):
        parse_capture(raw)
    per = (time.perf_counter() - t) / 5
    print(f"parse 5000 styled lines: {per * 1000:.1f} ms")
    assert per < 0.5


# --- client ------------------------------------------------------------------

_TREE = """
  El.prototype.insertBefore = function (n, ref) {
    n.parentNode = this;
    var i = ref ? this.children.indexOf(ref) : -1;
    if (i < 0) this.children.push(n); else this.children.splice(i, 0, n);
    return n;
  };
  document.createTextNode = function (t) { var n = new El('#text'); n.nodeValue = t; return n; };
  document.createDocumentFragment = function () { return new El('frag'); };
  var plainAppend = El.prototype.appendChild;
  El.prototype.appendChild = function (c) {
    if (c.tag !== 'frag') return plainAppend.call(this, c);
    var self = this;
    c.children.splice(0).forEach(function (k) { plainAppend.call(self, k); });
    return c;
  };
  function dump(n) {
    if (n.tag === '#text') return n.nodeValue;
    var o = { t: n.tag };
    if (n.className) o.c = n.className;
    if (n.tag === 'a') o.href = n.href;
    if (n.children.length) o.k = n.children.map(dump);
    else if (n.textContent) o.k = [n.textContent];
    return o;
  }
  var el = c._els();
  el.tail = new El('div');
  c._state.session = 'claude_a';
  c._state.cols = %(cols)d;
  c._renderTail(%(text)s, %(sty)s);
  var rows = el.tail.children.filter(function (n) { return n.attrs['data-line'] !== undefined; });
  var out = rows.map(function (r) {
    function text(n) { return n.tag === '#text' ? n.nodeValue
      : (n.children.length ? n.children.map(text).join('') : n.textContent); }
    return { text: text(r), tree: dump(r) };
  });
  process.stdout.write(JSON.stringify(out));
"""


def _paint(text, sty, cols=0):
    return _run(_TREE % {"text": json.dumps(text), "sty": json.dumps(sty), "cols": cols})


def test_a_styled_line_becomes_text_span_text():
    out = _paint("ab cd ef", {"palette": [{"b": 1, "fg": "red"}],
                              "styles": {"0": [[3, 5, 0]]}})
    assert out[0]["text"] == "ab cd ef"
    assert out[0]["tree"]["k"] == ["ab ", {"t": "span", "c": "ca-b ca-red", "k": ["cd"]}, " ef"]


def test_unstyled_lines_stay_one_text_node():
    out = _paint("plain\nx", {"palette": [], "styles": {}})
    assert out[0]["tree"] == {"t": "div", "k": ["plain"]}


def test_missing_styles_paint_plain():
    out = _run(_TREE.replace("%(text)s, %(sty)s", "%(text)s") % {"text": json.dumps("a\nb"), "cols": 0})
    assert [r["text"] for r in out] == ["a", "b"]


def test_a_link_is_split_by_style_boundaries_and_keeps_one_anchor():
    line = "go http://x.test/path now"
    s = line.index("http")
    out = _paint(line, {"palette": [{"b": 1, "fg": "red"}, {"u": 1}],
                        "styles": {"0": [[0, 2, 1], [s + 4, s + 8, 0]]}})
    assert out[0]["text"] == line
    k = out[0]["tree"]["k"]
    assert k[0] == {"t": "span", "c": "ca-u", "k": ["go"]}
    a = next(x for x in k if isinstance(x, dict) and x["t"] == "a")
    assert a["href"] == "http://x.test/path"
    # inside the link the colour is the link's, the weight is the agent's
    assert a["k"][1] == {"t": "span", "c": "ca-b", "k": ["://x"]}


def test_runs_cut_text_by_utf16_offsets():
    line = "한😀굵게😀x끝"
    start = 1 + 2
    out = _paint(line, {"palette": [{"i": 1}], "styles": {"0": [[start, start + 5, 0]]}})
    assert out[0]["tree"]["k"] == ["한😀", {"t": "span", "c": "ca-i", "k": ["굵게😀x"]}, "끝"]


def test_pending_input_lines_keep_their_span_and_styles():
    out = _run(_TREE.replace("c._state.session = 'claude_a';", """c._state.session = 'claude_a';
  c._state.pending = null;""") % {"text": json.dumps("❯ hello world"),
                                  "sty": json.dumps({"palette": [{"d": 1}], "styles": {"0": [[2, 7, 0]]}}),
                                  "cols": 0})
    flat = json.dumps(out[0]["tree"], ensure_ascii=False)
    assert "ca-d" in flat and out[0]["text"] == "❯ hello world"


def test_text_nodes_of_a_styled_line_concatenate_to_the_line():
    body = _TREE % {"text": json.dumps("ab cd ef gh"),
                    "sty": json.dumps({"palette": [{"b": 1}], "styles": {"0": [[3, 5, 0]]}}),
                    "cols": 0}
    # markRange (find) walks text nodes and counts characters, so this is the
    # contract it needs; the browser run in the live check exercises the rest.
    out = _run(body)
    assert out[0]["text"] == "ab cd ef gh"


# --- themes ------------------------------------------------------------------

def _lum(hexv):
    r, g, b = (int(hexv[i:i + 2], 16) / 255 for i in (1, 3, 5))
    f = lambda v: v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def _ratio(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _themes():
    return _run("process.stdout.write(JSON.stringify(c._themes));")


def test_every_ansi_token_has_a_variable_and_a_css_class_in_every_theme():
    from test_strip_context_gauge_js import CONSOLE_JS
    css = CONSOLE_JS.read_text()
    for name, t in _themes().items():
        for tok in COLOR_TOKENS:
            if tok != "muted":
                assert f"ansi-{tok}" in t, (name, tok)
        assert "ansi-code" in t and "ansi-rev" in t
    for tok in COLOR_TOKENS:
        assert f".ca-{tok}{{" in css
    assert ".ca-code{" in css and ".ca-rev{" in css


def test_contrast_of_every_token_is_at_least_4_5(capsys):
    rows = []
    for name, t in _themes().items():
        fg = {tok: t[f"ansi-{tok}"] for tok in COLOR_TOKENS if tok != "muted"}
        fg["muted"] = t["muted"]
        fg["text"] = t["text"]
        for tok, colour in fg.items():
            for bgname in ("well", "ansi-code"):
                r = _ratio(colour, t[bgname])
                rows.append((name, tok, bgname, round(r, 2)))
                assert r >= 4.5, (name, tok, bgname, r)
        # reverse video forces the default text colour on its own wash
        r = _ratio(t["text"], t["ansi-rev"])
        rows.append((name, "text", "ansi-rev", round(r, 2)))
        assert r >= 4.5, (name, "rev", r)
    with capsys.disabled():
        for row in rows:
            print("contrast", *row)
