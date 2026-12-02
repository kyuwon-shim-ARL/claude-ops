"""The search palette strips both claude_ and codex_ from a name, so
claude_main and codex_main both read "main". A Codex row carries a "codex"
tag (and says so to a screen reader); a Claude row stays unmarked, the same
convention the board card follows. Runs the real JS in node."""

import json

from test_strip_context_gauge_js import _run


def _palette(items):
    return f"""
      window.ctbSessionAll = {json.dumps(items)};
      window.ctbSessionOrder = window.ctbSessionAll;
      c.openPalette();
      var root = document.body.children[document.body.children.length - 1];
      var list = root.children[0].children[1];
      function text(n) {{
        return (n.textContent || '') + n.children.map(text).join('');
      }}
      var out = list.children.map(function (row) {{
        var tag = row.querySelector('[data-agent-tag]');
        return {{
          name: row.getAttribute('data-search-session'),
          tag: tag ? tag.textContent : null,
          who: row.getAttribute('data-who'),
        }};
      }});
      process.stdout.write(JSON.stringify(out));
    """


def _item(name):
    return {"name": name, "label": "main", "branch": None, "state": "idle",
            "context_percent": None}


def test_codex_row_is_tagged_and_claude_row_is_not():
    out = {r["name"]: r for r in _run(_palette([_item("claude_main"), _item("codex_main")]))}
    assert out["codex_main"]["tag"] == "codex"
    assert "codex" in out["codex_main"]["who"]
    assert out["claude_main"]["tag"] is None
    assert "codex" not in out["claude_main"]["who"]
