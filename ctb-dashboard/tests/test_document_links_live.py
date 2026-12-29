"""Click links inside opened documents with the real server behind the browser."""

from urllib.parse import urlsplit

import pytest

from ctb_dashboard import server
from test_artifact_panel_live import PANEL, PREVIEW, board, show  # noqa: F401
from test_artifacts import AUTH, client, lab, linked_answer  # noqa: F401
from test_document_links import linked_pdf
from test_reading_live import turn

INDEX = """<h1>목차</h1><div style="height:1500px"></div>
<a id=pdf href="B/reply.pdf">PDF</a> <a id=html target=_blank href="B/two.html#p2">HTML</a>
<a id=web href="https://outside.invalid/a?x=1">웹</a> <a id=missing href="B/none.html">없음</a>
<a id=data download="표.csv" href="data:text/csv,a%2Cb">내장</a> <a id=doc href="B/원고.docx">워드</a>
<a id=own href="B/two.html" onclick="event.preventDefault(); this.textContent='직접 처리'">자체</a>
<a id=top href="#end">끝으로</a><p id=end>끝</p>
<button onclick="document.getElementById('pdf').click()">스크립트</button><div style="height:900px"></div>"""


@pytest.fixture
def docs(board, lab, monkeypatch):  # noqa: F811
    p = board
    (lab / "work/B").mkdir(parents=True)
    (lab / "work/index.html").write_text(INDEX)
    (lab / "work/B/two.html").write_text(
        "<h1>둘째 문서</h1><div style='height:2000px'></div><h2 id=p2>목표 위치</h2>"
        "<a href='../index.html'>목차로</a><div style='height:2000px'></div>")
    (lab / "work/B/reply.pdf").write_bytes(linked_pdf(
        "/A << /S /URI /URI (two.html#p2) >>", "/Dest [4 0 R /Fit]",
        "/A << /S /URI /URI (https://outside.invalid/b) >>"))
    (lab / "work/B/원고.docx").write_bytes(b"PK")
    server._artifacts.library.cache_clear()
    p.outside = []
    p.context.route("https://outside.invalid/**", lambda r: (p.outside.append(r.request.url), r.abort()))
    # The shipped policy, not the harness page, decides what a frame may load.
    shipped = client.get("/")
    p.route("http://ctb.test/?board=1", lambda r: r.fulfill(
        content_type="text/html", body=shipped.content,
        headers={"Content-Security-Policy": shipped.headers["content-security-policy"]}))

    def real(r):
        url = urlsplit(r.request.url)
        res = client.get(url.path.replace("codex_alpha", "codex_lab") + "?" + url.query, headers=AUTH)
        r.fulfill(status=res.status_code, body=res.content, headers=dict(res.headers))

    p.route("**/api/sessions/codex_alpha/artifacts**", real)
    answer = linked_answer(monkeypatch, "[목차](work/index.html)")
    row = turn("answer", "목차를 만들어 줘")
    p.route("**/codex_alpha/turns**", lambda r: r.fulfill(json=(
        {"turns": [row], "revision": "a"} if urlsplit(r.request.url).path.endswith("/turns")
        else {**answer, **row, "context": {"request": "목차", "answer": "목차"}})))
    p.reload()

    def open_index(width=1440):
        show(p, width=width)
        p.click('#ctb-reader [data-open-artifact]')
        return p.frame_locator(PREVIEW + " iframe")

    p.open_index = open_index
    return p


def title(p, text):
    p.wait_for_selector(PANEL + f' [data-title]:text-is("{text}")')


@pytest.mark.parametrize("width", [1440, 390])
def test_html_links_open_the_named_document_and_return_to_the_same_place(docs, width):
    p = docs
    frame = p.open_index(width)
    frame.locator("#html").click()
    title(p, "two.html")
    frame.locator("h2").wait_for()
    p.wait_for_function("() => true")
    assert abs(frame.locator("h2").bounding_box()["y"] - p.locator(PREVIEW + " iframe").bounding_box()["y"]) < 40
    p.click(PREVIEW + " .ar-return")
    title(p, "index.html")
    frame.locator("#pdf").wait_for()
    p.wait_for_timeout(150)
    assert frame.locator("body").evaluate("() => scrollY") > 300
    assert not p.locator(PREVIEW + " .ar-return").count()
    frame.locator("#pdf").click()
    title(p, "reply.pdf")
    p.wait_for_selector(PREVIEW + " .ar-stage img")
    assert p.outside == []


def test_pdf_links_lead_to_pages_and_documents_and_blank_areas_still_zoom(docs):
    p = docs
    p.open_index().locator("#pdf").click()
    image = p.locator(PREVIEW + " .ar-stage img")
    image.wait_for()
    p.wait_for_function("s => document.querySelector(s).offsetWidth > 100", arg=PREVIEW + " .ar-stage img")
    def tap(x, y):
        box = image.bounding_box()
        p.mouse.click(box["x"] + box["width"]*x, box["y"] + box["height"]*y)

    tap(.7, .3)
    assert "ar-zoom" in image.get_attribute("class")
    tap(.7, .3)
    tap(.125, .8)
    p.wait_for_function("s => document.querySelector(s).value === '2'", arg=PANEL + " [data-page]")
    p.click(PANEL + " [data-page-prev]")
    p.wait_for_function("s => document.querySelector(s)?.value === '1'", arg=PANEL + " [data-page]")
    p.wait_for_selector(PREVIEW + " .ar-links button")
    tap(.225, .8)
    assert "https://outside.invalid/b" in p.inner_text(PREVIEW + " [data-link-note]")
    assert p.outside == []
    p.click(PANEL + " [data-expand]")
    p.locator(PREVIEW + " .ar-links button").first.press("Enter")
    viewing = PANEL + '.ar-viewer [data-viewer-title]:text-is("%s")'
    p.wait_for_selector(viewing % "two.html")
    p.click(PREVIEW + " .ar-return")
    p.wait_for_selector(viewing % "reply.pdf")
    p.click(PREVIEW + " .ar-return")
    p.wait_for_selector(viewing % "index.html")


def test_other_links_never_replace_the_document(docs):
    p = docs
    frame = p.open_index()
    note = p.locator(PREVIEW + " [data-link-note]")
    frame.locator("#web").click()
    outside = note.locator("a")
    assert outside.get_attribute("href") == "https://outside.invalid/a?x=1"
    assert outside.get_attribute("rel") == "noopener noreferrer" and p.outside == []
    frame.locator("#missing").click()
    p.wait_for_selector(PREVIEW + " [data-link-note]:has-text('파일을 찾을 수 없습니다')")
    frame.locator("#own").click()
    assert frame.locator("#own").inner_text() == "직접 처리"
    frame.locator("button").click()
    frame.locator("#top").click()
    p.wait_for_timeout(200)
    assert frame.locator("h1").inner_text() == "목차"
    assert p.inner_text(PANEL + " [data-title]") == "index.html"
    with p.expect_download() as got:
        frame.locator("#data").click()
    assert got.value.suggested_filename == "표.csv"
    with p.expect_download() as got:
        frame.locator("#doc").click()
    assert got.value.suggested_filename == "원고.docx"
    assert frame.locator("h1").inner_text() == "목차"
