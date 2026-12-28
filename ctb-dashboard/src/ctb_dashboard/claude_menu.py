"""Identify active Claude dialogs and read the live /model picker."""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import claude_picker, terminal_prompt


# Enter saves the default. Only drive menus that explicitly offer session-only s.
_FOOTER = re.compile(
    r"(?:Enter to set as default · s to use this session only(?: · Esc to cancel)?|"
    r"(?:↑/↓ to navigate · )?s to use this session only · enter to save · esc to cancel)", re.I)
_ROW = re.compile(r"([❯↑↓])?\s*([1-9]\d?)\.\s+(.+)")


@dataclass
class Picker:
    rows: dict[int, dict]
    cursor: int
    total: int
    effort: str

    def model(self, number):
        return self.rows[number]["label"].split()[0].lower()

    def describe(self):
        first = min(self.rows)
        return dict(kind="model", options=list(self.rows.values()), cursor=self.cursor-first,
                    previous=first > 1, next=max(self.rows) < self.total)


def parse(screen):
    """Keep absolute CLI numbers internally. Never include surrounding history."""
    lines = [line.rstrip() for line in screen.rstrip().splitlines()[-60:] if line.strip()]
    head = next((i for i in reversed(range(len(lines))) if lines[i].strip() == "Select model"), None)
    if head is None:
        return None
    end = next((i for i in range(len(lines)-1, max(head, len(lines)-4), -1)
                if _FOOTER.fullmatch(" ".join(s.strip() for s in lines[i:]))), None)
    if end is None:
        return None
    rows = {}
    cursor = above = below = None
    effort = ""
    for line in lines[head+1:end]:
        text = line.strip()
        if match := _ROW.fullmatch(text):
            number = int(match[2])
            if below or number > 12 or (rows and number != max(rows)+1):
                return None
            if match[1] == "❯":
                if cursor is not None:
                    return None
                cursor = number
            label, _, desc = re.sub(r"\s+✔", " ✔", match[3]).partition("  ")
            if label.endswith(" ✔"):
                label = label[:-2] + " (current)"
            rows[number] = dict(label=label, description=desc.strip())
        elif marker := re.fullmatch(r"↑ ([1-9]\d?) more", text):
            if rows or above:
                return None
            above = int(marker[1])
        elif marker := re.fullmatch(r"(?:↓ ([1-9]\d?) more|… \+([1-9]\d?) models?)", text):
            if not rows or below:
                return None
            below = int(marker[1] or marker[2])
        elif text.startswith("❯") or re.match(r"^\d+\.", text):
            return None
        elif rows and " effort" in text and "to adjust" in text:
            effort = text
        elif rows and text.startswith("(recommended)") and rows[max(rows)]["label"].startswith("Default"):
            # At 43 columns both the Default label and its description wrap.
            row = rows[max(rows)]
            row["label"] = row["label"].replace("Default", "Default (recommended)", 1)
            row["description"] += " " + text.removeprefix("(recommended)").strip()
        elif rows and line.startswith(" " * 10) and not (below or effort):
            # Descriptions wrap at their own column. The unindented hint for
            # the focused row on a narrow pane changes as the cursor moves.
            rows[max(rows)]["description"] += " " + text
    if cursor is None or (above is not None and min(rows) != above+1):
        return None
    total = max(rows) + (below or 0)
    return Picker(rows, cursor, total, effort) if total <= 12 else None


def confirmation(screen):
    rows = [line.strip() for line in screen.splitlines() if line.strip()][-14:]
    if rows and rows[-1].lower() == "enter to confirm · esc to cancel":
        rows.pop()
    if (len(rows) < 5 or "Switch model?" not in rows or rows[-1] != "2. No, go back"
            or "cached for the current model" not in " ".join(rows)):
        return ""
    yes = re.fullmatch(r"❯\s*1\. Yes, switch to (?:Claude )?(\w+)(?: [\d.]+)?", rows[-2], re.I)
    return yes[1].lower() if yes else ""


def active(screen):
    """All of these dialogs own the keyboard, even above an old composer."""
    return bool(("Select model" in screen and parse(screen))
                or ("Switch model?" in screen and confirmation(screen))
                or claude_picker.frame(screen)
                or terminal_prompt.parse("claude", screen))
