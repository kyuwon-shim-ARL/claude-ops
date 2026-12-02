"""Display-math TeX for Claude panes, read from the transcript.

Claude Code's markdown renderer strips the backslash before ASCII punctuation
(`\\{` shows as `{`), so the pane is a lossy copy and must never be rendered
as TeX. The assistant's raw markdown in the session transcript is lossless;
`shown` is what the pane displays for a block, which lets the client pair a
screen block with its source by comparing text."""

import json
import os
import re

_TAIL_BYTES = 4 * 1024 * 1024
_TAIL_LINES = 400
_BLOCK_RE = re.compile(r"\$\$(.+?)\$\$|\\\[(.+?)\\\]", re.S)
_ESCAPE_RE = re.compile(r"\\([!-/:-@\[-`{-~])")


def apply_md_escapes(s: str) -> str:
    """CommonMark: a backslash before an ASCII punctuation char is dropped."""
    return _ESCAPE_RE.sub(r"\1", s)


def extract_blocks(text: str) -> list:
    out = []
    for m in _BLOCK_RE.finditer(text):
        tex = (m.group(1) if m.group(1) is not None else m.group(2)).strip("\n")
        tex = tex.strip()
        if tex:
            out.append({"tex": tex, "shown": apply_md_escapes(tex)})
    return out


def blocks_from_lines(lines) -> list:
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("type") != "assistant":
            continue
        msg = row.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                out.extend(extract_blocks(str(part.get("text", ""))))
    return out


def read_blocks(cwd: str, home: str = "") -> dict:
    """Blocks from the newest transcript of the project at `cwd`."""
    if not cwd:
        return {"blocks": []}
    base = os.path.join(home or os.path.expanduser("~"), ".claude", "projects")
    # Claude Code names the directory after the cwd with every character
    # that is not a letter or digit turned into '-' ('.claude' -> '-claude');
    # older versions kept '_'. Look in both.
    names = {re.sub(r"[^A-Za-z0-9]", "-", cwd), cwd.replace("/", "-")}
    files = []
    for name in names:
        d = os.path.join(base, name)
        try:
            files += [os.path.join(d, f) for f in os.listdir(d) if f.endswith(".jsonl")]
        except OSError:
            continue
    if not files:
        return {"blocks": []}
    try:
        newest = max(files, key=os.path.getmtime)
        with open(newest, "rb") as fh:
            # Only the tail matters, and a transcript runs to tens of MB.
            fh.seek(0, os.SEEK_END)
            start = max(0, fh.tell() - _TAIL_BYTES)
            fh.seek(start)
            lines = fh.read().decode("utf-8", errors="replace").splitlines()
        if start:
            lines = lines[1:]   # landed mid-line
        lines = lines[-_TAIL_LINES:]
    except OSError:
        return {"blocks": []}
    return {"blocks": blocks_from_lines(lines)}
