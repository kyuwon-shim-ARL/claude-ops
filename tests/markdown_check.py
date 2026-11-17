"""Shared checker for Telegram legacy Markdown (parse_mode="Markdown")."""


def legacy_markdown_ok(text: str) -> bool:
    """Would Telegram's legacy Markdown (parse_mode="Markdown") accept this?

    The rules that bite: `*` and `_` open an entity that must close and cannot
    nest inside another; a backtick span is literal; outside one, a backslash
    escapes the next character. A URL is parsed like any other text: live
    2026-11-17 a lone `_` in `?session=codex_alerttest` got the message
    rejected even with the name itself in a code span. Live 2026-11-17: `✅ *codex_alerttest* 작업 완료`
    was rejected three times out of three (the `_` opens italics inside bold)
    and went out as plain text with raw asterisks.
    """
    open_ent = None
    i = 0
    while i < len(text):
        c = text[i]
        if open_ent == "`":
            if c == "`":
                open_ent = None
        elif c == "\\":
            i += 1
        elif c == "`":
            if open_ent:
                return False
            open_ent = "`"
        elif c in "*_":
            if open_ent == c:
                open_ent = None
            elif open_ent:
                return False
            else:
                open_ent = c
        i += 1
    return open_ent is None
