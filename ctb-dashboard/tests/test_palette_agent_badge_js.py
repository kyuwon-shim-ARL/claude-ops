"""The search palette strips both claude_ and codex_ from a name, so
claude_main and codex_main both read "main". Identify both agents visually
and to a screen reader. Runs the real JS in node."""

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
          tag: tag ? text(tag) : null,
          title: tag && tag.title,
          label: row.getAttribute('aria-label'),
          who: row.getAttribute('data-who'),
        }};
      }});
      process.stdout.write(JSON.stringify(out));
    """


def _item(name):
    return {"name": name, "label": "main", "branch": None, "state": "idle",
            "context_percent": None}


def test_both_agents_have_accessible_names_without_visible_badge_text():
    out = {r["name"]: r for r in _run(_palette([_item("claude_main"), _item("codex_main")]))}
    for agent in ("codex", "claude"):
        row = out[agent + "_main"]
        assert row["tag"] == ""
        assert row["title"].lower() == agent
        assert agent in row["label"].lower()
        assert agent in row["who"].lower()
