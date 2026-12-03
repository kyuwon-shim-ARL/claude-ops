"""Turn `tmux capture-pane -p -J -e` into plain lines plus per-line style runs.

The console used to paint the plain capture, one colour. The agents' own text
styling (bold, dim, italic, underline, colours) rides in the escape-coded
capture, so one -e capture now yields both: `plain` is the same text a plain
capture would have returned, and `styles` says which character ranges of which
line carried what.

Colours are not forwarded raw. Both agents paint for a dark terminal (Codex's
`#d2d2d2` body text, Claude's white 231) and the console follows a light or
dark theme, so a raw colour is routinely unreadable. Each foreground is mapped
here to one of a handful of hue names the client themes (see COLOR_TOKENS);
near-white and near-black fall to the default text colour, greys to "muted".
Any background becomes the one subtle "code" token.

Offsets are UTF-16 code units, because the client slices JS strings: an
astral character counts 2, a Korean syllable 1.
"""

from __future__ import annotations

import colorsys
import re

# Hue names the client defines CSS variables for (fg), and the single bg token.
COLOR_TOKENS = ("red", "amber", "green", "cyan", "blue", "purple", "muted")
BG_TOKEN = "code"

# CSI (params, then optional final byte), OSC (to BEL / ST / end of line),
# charset selection (ESC ( B), a lone ESC with an optional partner, or a
# newline. Every class stops short of "\n", so an escape cut off at the end of
# a line swallows nothing from the next one.
_TOKEN = re.compile(
    r"\x1b\[([0-?]*)[ -/]*([@-~])?"
    r"|\x1b\][^\x07\x1b\n]*(?:\x07|\x1b\\)?"
    r"|\x1b[()*+#%][ -~]"
    r"|\x1b[@-Z\\-_]?"
    r"|\n"
)
_SGR_PARAMS = re.compile(r"^[0-9;:]*$")

_ANSI16 = [
    (0, 0, 0), (205, 0, 0), (0, 205, 0), (205, 205, 0),
    (0, 0, 238), (205, 0, 205), (0, 205, 205), (229, 229, 229),
    (127, 127, 127), (255, 0, 0), (0, 255, 0), (255, 255, 0),
    (92, 92, 255), (255, 0, 255), (0, 255, 255), (255, 255, 255),
]
_CUBE = (0, 95, 135, 175, 215, 255)
_FLAGS = ("b", "d", "i", "u", "s", "rev", "fg", "bg")


def _rgb256(n: int):
    if 0 <= n < 16:
        return _ANSI16[n]
    if 16 <= n < 232:
        n -= 16
        return _CUBE[n // 36], _CUBE[(n // 6) % 6], _CUBE[n % 6]
    if 232 <= n < 256:
        v = 8 + 10 * (n - 232)
        return v, v, v
    return None


def _rgb(values):
    try:
        rgb = tuple(max(0, min(255, int(x))) for x in values)
    except ValueError:
        return None
    return rgb if len(rgb) == 3 else None


def color_token(rgb) -> str | None:
    """The theme hue for a terminal foreground; None means "default text"."""
    r, g, b = rgb
    h, lum, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
    if max(rgb) - min(rgb) < 30 or s < 0.2:
        # Grey. The ends of the scale are the terminal's own text colour on
        # its own background (white on dark, black on light): leave them.
        return None if lum >= 0.78 or lum <= 0.10 else "muted"
    deg = h * 360
    if deg >= 335 or deg < 15:
        return "red"
    if deg < 70:
        return "amber"
    if deg < 165:
        return "green"
    if deg < 200:
        return "cyan"
    if deg < 255:
        return "blue"
    return "purple"


def _utf16_len(text: str) -> int:
    if text.isascii():
        return len(text)
    return len(text) + sum(1 for ch in text if ord(ch) > 0xFFFF)


class _State:
    __slots__ = _FLAGS

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.b = self.d = self.i = self.u = self.s = self.rev = False
        self.fg = self.bg = None

    def key(self) -> tuple:
        return (self.b, self.d, self.i, self.u, self.s, self.rev, self.fg, self.bg)

    def _color(self, code: str, rgb) -> None:
        if code == "38":
            self.fg = color_token(rgb) if rgb else None
        else:
            self.bg = BG_TOKEN if rgb else None

    def apply(self, params: str) -> None:
        items = params.split(";") if params else [""]
        k = 0
        while k < len(items):
            item = items[k]
            k += 1
            if ":" in item:
                # Colon sub-parameters: 38:5:n, 38:2:r:g:b, 38:2::r:g:b, 4:3
                parts = item.split(":")
                if parts[0] in ("38", "48"):
                    sub = parts[1:]
                    rgb = None
                    if len(sub) > 1 and sub[0] == "5" and sub[1].isdigit():
                        rgb = _rgb256(int(sub[1]))
                    elif len(sub) >= 4 and sub[0] == "2":
                        rgb = _rgb(sub[-3:])
                    self._color(parts[0], rgb)
                elif parts[0] == "4":
                    self.u = len(parts) < 2 or parts[1] != "0"
                continue
            if item == "":
                n = 0
            elif item.isdigit():
                n = int(item)
            else:
                continue
            if n in (38, 48):
                rgb = None
                if k < len(items) and items[k] == "5":
                    if k + 1 < len(items) and items[k + 1].isdigit():
                        rgb = _rgb256(int(items[k + 1]))
                    k += 2
                elif k < len(items) and items[k] == "2":
                    rgb = _rgb(items[k + 1:k + 4])
                    k += 4
                else:
                    k = len(items)
                self._color(str(n), rgb)
            elif n == 0:
                self.reset()
            elif n == 1:
                self.b = True
            elif n == 2:
                self.d = True
            elif n == 3:
                self.i = True
            elif n == 4:
                self.u = True
            elif n == 7:
                self.rev = True
            elif n == 9:
                self.s = True
            elif n == 22:
                self.b = self.d = False
            elif n == 23:
                self.i = False
            elif n == 24:
                self.u = False
            elif n == 27:
                self.rev = False
            elif n == 29:
                self.s = False
            elif 30 <= n <= 37:
                self.fg = color_token(_ANSI16[n - 30])
            elif n == 39:
                self.fg = None
            elif 40 <= n <= 47 or 100 <= n <= 107:
                self.bg = BG_TOKEN
            elif n == 49:
                self.bg = None
            elif 90 <= n <= 97:
                self.fg = color_token(_ANSI16[n - 90 + 8])


def parse_capture(raw: str) -> tuple[str, dict, list]:
    """-> (plain, styles, palette) for an escape-coded capture.

    plain: the capture with every escape removed. styles: {"<line>": [[start,
    end, id], ...]} for lines that carry any styling, ids indexing palette.
    palette: [{"b":1,"fg":"red",...}] holding only the attributes that are set.
    """
    out: list[str] = []
    styles: dict[str, list[list[int]]] = {}
    palette: list[dict] = []
    ids: dict[tuple, int] = {}
    st = _State()
    sid = None        # palette id of the current state; None when it is plain
    dirty = False     # the state changed since sid was last worked out
    line = 0
    pos = 0           # UTF-16 offset within the current line

    def text(seg: str) -> None:
        nonlocal pos, sid, dirty
        out.append(seg)
        n = _utf16_len(seg)
        if dirty:
            dirty = False
            key = st.key()
            if not any(key):
                sid = None
            else:
                sid = ids.get(key)
                if sid is None:
                    sid = ids[key] = len(palette)
                    palette.append({f: (1 if v is True else v)
                                    for f, v in zip(_FLAGS, key) if v})
        if sid is not None:
            runs = styles.setdefault(str(line), [])
            if runs and runs[-1][1] == pos and runs[-1][2] == sid:
                runs[-1][1] = pos + n
            else:
                runs.append([pos, pos + n, sid])
        pos += n

    last = 0
    for m in _TOKEN.finditer(raw):
        if m.start() > last:
            text(raw[last:m.start()])
        last = m.end()
        if m.group(0) == "\n":
            out.append("\n")
            line += 1
            pos = 0
        elif m.group(2) == "m" and _SGR_PARAMS.match(m.group(1)):
            st.apply(m.group(1))
            dirty = True
    if last < len(raw):
        text(raw[last:])
    return "".join(out), styles, palette
