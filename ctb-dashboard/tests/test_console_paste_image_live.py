"""Pasting a copied image (a screenshot) into the console's box uploads it.

A clipboard image arrives as a File on the paste event, named "image.png" by
every browser, so it is renamed with the time: two screenshots pasted a minute
apart must not land on the same name. Text on the clipboard wins -- copying a
range of cells or a web page puts both an image and the text there, and the
text is what was meant.
"""

import re

import pytest  # noqa: F401

from live_board import board  # noqa: F401  (fixture)

CONSOLE = "#ctb-console"
BOX = "#ctb-console textarea"


def open_console(page, name="claude_alpha"):
    page.evaluate("name => window.ctbConsole.open(name)", name)
    page.wait_for_selector(CONSOLE, state="visible")
    page.wait_for_selector("#ctb-console [data-line]")


def paste(page, files=(), text=None):
    """A real paste event whose clipboard holds files and/or text. Returns
    whether the page cancelled the default paste."""
    cancelled = page.evaluate(
        """({files, text}) => {
            const dt = new DataTransfer();
            for (const f of files) dt.items.add(new File([f.body], f.name, {type: f.type}));
            if (text !== null) dt.setData('text/plain', text);
            const el = document.querySelector('#ctb-console textarea');
            el.focus();
            const ev = new ClipboardEvent('paste', {bubbles: true, cancelable: true, clipboardData: dt});
            return !el.dispatchEvent(ev);
        }""",
        {"files": list(files), "text": text},
    )
    page.wait_for_timeout(250)
    return cancelled


def box(page):
    return page.eval_on_selector(BOX, "el => el.value")


def test_a_pasted_screenshot_is_uploaded_and_its_path_lands_in_the_box(board):
    open_console(board)
    cancelled = paste(board, [{"name": "image.png", "body": "PNGDATA", "type": "image/png"}])
    assert cancelled
    assert len(board.ctb_uploads) == 1
    up = board.ctb_uploads[0]
    assert up["session"] == "claude_alpha" and up["body"] == "PNGDATA"
    assert re.fullmatch(r"paste-\d{8}-\d{6}(-\d+)?\.png", up["filename"]), up["filename"]
    assert "/.ctb-uploads/" + up["filename"] in box(board)
    # Nothing was sent to the session.
    assert not [u for u in board.ctb_requests if u.endswith("/prompt")]


def test_text_on_the_clipboard_is_pasted_as_text_even_beside_an_image(board):
    open_console(board)
    cancelled = paste(board, [{"name": "image.png", "body": "X", "type": "image/png"}], text="a\tb")
    assert not cancelled
    assert board.ctb_uploads == []


def test_a_plain_text_paste_is_untouched(board):
    open_console(board)
    assert not paste(board, text="hello")
    assert board.ctb_uploads == []


def test_two_images_in_one_paste_get_different_names(board):
    open_console(board)
    paste(board, [{"name": "image.png", "body": "A", "type": "image/png"},
                  {"name": "image.png", "body": "B", "type": "image/png"}])
    names = [u["filename"] for u in board.ctb_uploads]
    assert len(names) == 2 and len(set(names)) == 2, names


def test_a_copied_file_keeps_its_own_name(board):
    """Copying a file in a file manager puts it on the clipboard by name."""
    open_console(board)
    paste(board, [{"name": "report.pdf", "body": "%PDF", "type": "application/pdf"}])
    assert [u["filename"] for u in board.ctb_uploads] == ["report.pdf"]
