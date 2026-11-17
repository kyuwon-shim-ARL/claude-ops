"""Ctrl+; (이전 요청) and 가져오기 in a Codex session.

Codex marks a submitted request with "›" at column 0, not Claude's "❯", so the
console found no request at all in a Codex pane (user report 2026-11-17).
The live input box starts with "›" too and must never count: it is the last
"›" line, with only its indented continuation rows and the footer below.
These run the shipped JS.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

CONSOLE_JS = (
    Path(__file__).resolve().parents[1]
    / "src" / "ctb_dashboard" / "static" / "js" / "session-control.js"
)

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node not available to run the real JS"
)

_HARNESS = """
global.window = {{ location: {{search:'', pathname:'/'}}, addEventListener(){{}}, history:{{}} }};
global.document = {{
  addEventListener(){{}}, readyState:'complete',
  createElement: () => ({{style:{{}}, setAttribute(){{}}, addEventListener(){{}}, appendChild(){{}}}}),
  body: {{appendChild(){{}}, removeChild(){{}}}},
}};
global.navigator = {{}};
global.fetch = () => Promise.resolve();
require({path});
var c = window.ctbConsole;
process.stdout.write(JSON.stringify([
  c._submittedLines({payload}, {codex}),
  c._findLastSubmitted({payload}, {codex}),
]));
"""

# A Codex pane as captured live (codex-cli 0.167): two turns, then the box.
CODEX = [
    "› 첫 번째 요청",
    "",
    "• Ran ls",
    "  └ a.txt",
    "",
    "• 답변입니다.",
    "",
    "› 두 번째 요청인데",
    "  두 줄로 썼다",
    "",
    "• Working (12s • esc to interrupt)",
    "",
    "› Ask Codex to do anything",
    "",
    "  Context 90% left · GPT-6-Astra high · ~/projects/x",
    "  ← for agents · ? for shortcuts",
]


def run(lines, codex):
    script = _HARNESS.format(
        path=json.dumps(str(CONSOLE_JS)), payload=json.dumps(lines),
        codex=json.dumps(codex),
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_codex_requests_are_found_and_the_live_box_is_not():
    at, last = run(CODEX, True)
    assert at == [0, 7]
    assert last == "두 번째 요청인데 두 줄로 썼다"


def test_a_draft_in_the_codex_box_is_not_a_request():
    lines = CODEX[:-4] + ["› 아직 안 보낸 초안", "  둘째 줄", "", "  Context 90% left · ~/x"]
    at, last = run(lines, True)
    assert at == [0, 7]


def test_a_codex_menu_cursor_is_not_a_request():
    lines = [
        "› 요청",
        "• 끝.",
        "  Approaching rate limits",
        "› 1. Switch to gpt-6-luna",
        "  2. Keep current model",
        "• 다음 출력",
    ]
    at, _ = run(lines, True)
    assert at == [0]


def test_claude_sessions_are_unchanged():
    # "›" means nothing in a Claude pane; "❯" still does.
    at, last = run(["› not a prompt", "❯ 클로드 요청", "● 답", "❯ 두번째", "● 답2"], False)
    assert at == [1, 3]
    assert last == "두번째"
