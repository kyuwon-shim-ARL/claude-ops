"""Bounded PDF and spreadsheet rendering from already authorised files.

The same file runs as an isolated worker. A malformed native document cannot
crash the dashboard process. Only PNG pixels or a JSON table cross back.
"""

from __future__ import annotations

import io
import itertools
import json
import math
import os
import subprocess
import sys
import threading
import zipfile

_run = subprocess.run
_slots = threading.BoundedSemaphore(2)
MAX_LINK_BYTES = 32_000  # They travel in one response header beside the page.


def render(data, fmt, page, sheet):
    from .answer_source import AnswerError
    from .artifact_sources import MAX_CELL, MAX_COLS, MAX_ROWS, MAX_TEXT, table_preview

    if not _slots.acquire(timeout=2):
        raise AnswerError(429, "다른 문서를 여는 중입니다. 잠시 후 다시 시도하세요.")
    try:
        # No project paths, API credentials or user-supplied command line.
        args = [sys.executable, "-I", os.path.abspath(__file__), fmt, str(page),
                str(MAX_ROWS), str(MAX_COLS), str(MAX_CELL), str(MAX_TEXT)]
        # The checked descriptor lets PDFium seek to a page without copying
        # a large PDF through the web process and a pipe on every click.
        source = {"stdin": data} if fmt == "pdf" and not isinstance(data, bytes) else {"input": data}
        result = _run(args, **source, capture_output=True, timeout=8, cwd="/",
                      env={"LANG": "C.UTF-8", "CTB_PREVIEW_SHEET": sheet})
    except subprocess.TimeoutExpired:
        raise AnswerError(422, "문서 처리 시간이 길어 미리보기를 중단했습니다.")
    except (OSError, ValueError):
        raise AnswerError(422, "문서 미리보기를 시작하지 못했습니다.")
    finally:
        _slots.release()
    if result.returncode == 4:
        raise AnswerError(404, "이 기록에 해당 페이지 또는 시트가 없습니다.")
    if result.returncode == 0:
        if fmt == "pdf":
            count, _, rest = result.stdout.partition(b"\n")
            links, _, image = rest.partition(b"\n")
            if (count.isdigit() and len(count) <= 8 and len(links) <= MAX_LINK_BYTES and links.isascii()
                    and image.startswith(b"\x89PNG\r\n\x1a\n")):
                return "image/png", image, (int(count), links.decode("ascii"))
        else:
            try:
                book = json.loads(result.stdout)
                preview = table_preview(book.pop("rows"))
                preview["truncated"] |= book.pop("clipped")
            except (ValueError, TypeError, AttributeError, KeyError, RecursionError) as exc:
                raise AnswerError(422, "시트의 미리보기 데이터를 읽을 수 없습니다.") from exc
            return "application/json", {**preview, **book}, 0
    raise AnswerError(422, "문서를 열 수 없습니다. 암호, 파일 형식과 크기를 확인하세요.")


def _links(doc, page):
    """[x, y, width, height, target] as fractions of the drawn page.

    A target is a page number in this PDF or the address as it was written.
    """
    import ctypes

    import pypdfium2.raw as pdfium

    def text(read, *args):
        size = read(*args, None, 0)
        if not 1 < size <= 4096:
            return ""
        buffer = ctypes.create_string_buffer(size)
        read(*args, buffer, size)
        return buffer.value.decode("utf-8", "replace")

    def point(x, y):
        # PDFium applies the page's crop box and rotation.
        across, down = ctypes.c_int(), ctypes.c_int()
        pdfium.FPDF_PageToDevice(page, 0, 0, 10_000, 10_000, 0, x, y, across, down)
        return tuple(min(1, max(0, n.value / 10_000)) for n in (across, down))

    found, used = [], 2
    position, link = ctypes.c_int(0), pdfium.FPDF_LINK()
    while pdfium.FPDFLink_Enumerate(page, position, link):
        dest = pdfium.FPDFLink_GetDest(doc, link)
        target = ""
        if not dest:
            action = pdfium.FPDFLink_GetAction(link)
            kind = pdfium.FPDFAction_GetType(action)
            if kind == pdfium.PDFACTION_GOTO:
                dest = pdfium.FPDFAction_GetDest(doc, action)
            elif kind == pdfium.PDFACTION_URI:
                target = text(pdfium.FPDFAction_GetURIPath, doc, action)
            elif kind in (pdfium.PDFACTION_LAUNCH, pdfium.PDFACTION_REMOTEGOTO):
                target = text(pdfium.FPDFAction_GetFilePath, action)
        if dest:
            target = pdfium.FPDFDest_GetDestPageIndex(doc, dest) + 1
        rect = pdfium.FS_RECTF()
        if not target or not pdfium.FPDFLink_GetAnnotRect(link, rect):
            continue
        (x1, y1), (x2, y2) = point(rect.left, rect.top), point(rect.right, rect.bottom)
        entry = [min(x1, x2), min(y1, y2), round(abs(x2-x1), 4), round(abs(y2-y1), 4), target]
        used += len(json.dumps(entry)) + 2
        if used > MAX_LINK_BYTES:
            break
        found.append(entry)
    return found


def _page(data, page):
    import pypdfium2

    with pypdfium2.PdfDocument(data) as doc:
        if page < 1 or page > len(doc):
            raise SystemExit(4)
        p = doc[page-1]
        w, h = p.get_size()
        if not all(math.isfinite(n) and n > 0 for n in (w, h)):
            raise ValueError("invalid page dimensions")
        bitmap = p.render(scale=2200 / max(w, h))
        try:
            links = json.dumps(_links(doc, p))
        except Exception:  # A page with damaged links is still worth reading.
            links = "[]"
        sys.stdout.buffer.write(f"{len(doc)}\n{links}\n".encode("ascii"))
        bitmap.to_pil().save(sys.stdout.buffer, format="PNG")


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e16:
        return str(int(value))
    return str(value)


def _sheet(data, sheet, max_rows, max_cols, max_cell, budget):
    from python_calamine import CalamineWorkbook, SheetTypeEnum, SheetVisibleEnum

    fp = io.BytesIO(data)
    if data.startswith(b"PK"):
        with zipfile.ZipFile(fp) as z:
            files = z.infolist()
            if len(files) > 4096 or sum(f.file_size for f in files) > 128 << 20:
                raise ValueError("workbook too large")
        fp.seek(0)
    with CalamineWorkbook.from_filelike(fp) as workbook:
        sheets = [s.name for s in workbook.sheets_metadata
                  if s.typ == SheetTypeEnum.WorkSheet and s.visible == SheetVisibleEnum.Visible]
        if not sheets or len(sheets) > 1024 or any(len(n) > 128 for n in sheets):
            raise ValueError("no readable worksheets")
        sheet = sheet or sheets[0]
        if sheet not in sheets:
            raise SystemExit(4)
        tab = workbook.get_sheet_by_name(sheet)
        top, left = tab.start or (0, 0)
        clipped = tab.width > max_cols or tab.height > max_rows
        rows = []
        if tab.height:
            # Calamine includes leading empty rows but skips leading columns.
            for raw in itertools.islice(tab.iter_rows(), top, top + max_rows):
                if budget <= 0:
                    clipped = True
                    break
                row = [_cell(v)[:max_cell+1] for v in raw[:max_cols]]
                budget -= sum(map(len, row))
                rows.append(row)
        payload = dict(rows=rows, sheets=sheets, sheet=sheet, row_offset=top, col_offset=left,
                       height=tab.height, width=tab.width, clipped=clipped)
        sys.stdout.buffer.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (5, 6))
    resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    source = sys.stdin.buffer
    try:
        if sys.argv[1] == "pdf":
            _page(source if source.seekable() else source.read(), int(sys.argv[2]))
        else:
            _sheet(source.read(), os.environ.get("CTB_PREVIEW_SHEET"), *map(int, sys.argv[3:]))
    except Exception:
        raise SystemExit(2)
