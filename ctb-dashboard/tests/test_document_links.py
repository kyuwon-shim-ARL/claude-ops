"""Links inside an opened HTML or PDF lead to the file the document names."""

import json
import os
from pathlib import Path
from urllib.parse import quote

import pytest

from test_artifacts import AUTH, URL, client, get, lab, linked_answer, listing  # noqa: F401


def linked_pdf(*links, rotate=0):
    """One 200x100 page. Each link is a PDF action on its own rectangle."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Count 2 /Kids [3 0 R 4 0 R] >>"]
    annots = " ".join(f"<< /Type /Annot /Subtype /Link /Rect [{20*i} 10 {20*i+10} 30] {action} >>"
                      for i, action in enumerate(links))
    for extra in (f"/Rotate {rotate} /Annots [{annots}]", ""):
        objects.append(f"<< /Type /Page /Parent 2 0 R /Resources << >> /MediaBox [0 0 200 100] {extra} >>")
    out, offsets = b"%PDF-1.4\n", []
    for i, item in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{item}\nendobj\n".encode()
    xref = len(out)
    out += b"xref\n0 5\n0000000000 65535 f \n" + b"".join(f"{p:010d} 00000 n \n".encode() for p in offsets)
    return out + f"trailer\n<< /Root 1 0 R /Size 5 >>\nstartxref\n{xref}\n%%EOF".encode()


def follow(item, href, turn="", status=200):
    query = "?href=" + quote(href, safe="") + (f"&turn={turn}" if turn else "")
    res = client.get(f"{URL}/{item['id']}/link{query}", headers=AUTH)
    assert res.status_code == status, res.text
    return res.json()


def pages(lab, monkeypatch):  # noqa: F811
    (lab / "work/B").mkdir(parents=True)
    (lab / "work/index.html").write_text("<a href='B/reply.pdf'>x</a>")
    (lab / "work/B/reply.pdf").write_bytes(linked_pdf())
    (lab / "work/B/한글 문서.html").write_text("<p id=p2>둘</p>")
    files = linked_answer(monkeypatch, "[목차](work/index.html)")["files"]
    return files["work/index.html"]


def test_relative_links_open_beside_the_document_that_contains_them(lab, monkeypatch):  # noqa: F811
    index = pages(lab, monkeypatch)
    pdf = follow(index, "B/reply.pdf#page=2")
    assert (pdf["path"], pdf["format"], pdf["fragment"]) == ("work/B/reply.pdf", "pdf", "page=2")
    assert get("/" + pdf["id"]).headers["content-type"] == "image/png"
    html = follow(pdf, quote("한글 문서.html") + "#p2")
    assert (html["path"], html["fragment"]) == ("work/B/한글 문서.html", "p2")
    assert "둘" in get("/" + html["id"]).text
    assert follow(html, "../index.html")["path"] == "work/index.html"
    assert follow(html, (lab / "work/index.html").as_uri())["path"] == "work/index.html"
    assert client.get(f"{URL}/{index['id']}/link?href=B/reply.pdf").status_code == 403


@pytest.mark.parametrize("href", [
    "../../../outside.html", "../.env", "../.git/config.html", "/etc/passwd.html", "B/missing.pdf",
    "https://example.org/a.pdf", "//host/a.html", "javascript:alert(1)", "B/%2e%2e/%2e%2e/%2e%2e/%2e%2e/x.html", "#p"])
def test_a_document_cannot_reach_what_an_answer_could_not(lab, href, monkeypatch):  # noqa: F811
    index = pages(lab, monkeypatch)
    Path(lab.parent / "outside.html").write_text("secret")
    (lab / ".env").write_text("secret")
    assert follow(index, href, status=404)["detail"]


def test_a_symlink_or_a_later_swap_is_refused(lab, monkeypatch):  # noqa: F811
    index = pages(lab, monkeypatch)
    (lab.parent / "secret.pdf").write_bytes(linked_pdf())
    (lab / "work/B/link.pdf").symlink_to(lab.parent / "secret.pdf")
    follow(index, "B/link.pdf", status=404)
    pdf = follow(index, "B/reply.pdf")
    os.replace(lab / "work/B/link.pdf", lab / "work/B/reply.pdf")
    assert client.get(f"{URL}/{pdf['id']}", headers=AUTH).status_code in (404, 409)


def test_office_files_are_offered_as_downloads(lab, monkeypatch):  # noqa: F811
    index = pages(lab, monkeypatch)
    (lab / "work/B/원고.docx").write_bytes(b"PK docx")
    item = follow(index, "B/원고.docx")
    assert item["download"] and item["title"] == "원고.docx"
    assert client.get(f"{URL}/{item['id']}/download", headers=AUTH).content == b"PK docx"
    (lab / "work/B/run.py").write_text("x")
    assert "형식" in follow(index, "B/run.py", status=404)["detail"]


def test_unsupported_type_is_named_as_the_reason_in_a_worktree(lab, monkeypatch):  # noqa: F811
    from test_artifacts import linked_answer as answer

    run = lab / ".claude/worktrees/run"
    (run / "work").mkdir()
    (run / "work/index.html").write_text("x")
    (run / "work/data.json").write_text("{}")
    (run / "work/two.html").write_text("둘")
    url = URL.replace("codex_lab", "codex_lab_wt_run")
    index = answer(monkeypatch, "[a](work/index.html)", url.replace("/artifacts", "/turns/answer"))["files"]["work/index.html"]
    res = client.get(f"{url}/{index['id']}/link?href=data.json", headers=AUTH)
    assert res.status_code == 404 and "형식" in res.json()["detail"]
    assert client.get(f"{url}/{index['id']}/link?href=two.html", headers=AUTH).json()["title"] == "two.html"


def test_shared_folder_of_another_project_and_its_siblings(lab, monkeypatch):  # noqa: F811
    other = lab.parent / "other/work"
    other.mkdir(parents=True)
    (other / "a.html").write_text("<a href='b.html'>b</a>")
    (other / "b.html").write_text("<p>형제</p>")
    (lab.parent / "other/private.html").write_text("secret")
    index = pages(lab, monkeypatch)
    a = follow(index, (other / "a.html").as_uri())
    b = follow(a, "b.html")
    assert "형제" in get("/" + b["id"]).text
    # The file changed after it was linked: show what is there now.
    (other / "b.html").write_text("<p>수정본 문서</p>")
    assert "수정본" in get("/" + b["id"]).text
    assert client.get(f"{URL}/{b['id']}/history", headers=AUTH).json() == {"versions": []}
    follow(a, "../private.html", status=404)


def test_home_document_only_leads_to_its_own_folder(lab, tmp_path, monkeypatch):  # noqa: F811
    for name in ("report/index.html", "report/part/two.html", "notes/private.html"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(name)
    href = str(tmp_path / "report/index.html")
    home = linked_answer(monkeypatch, f"[보고서]({href})")["files"][href]
    two = follow(home, "part/two.html", home["turn"])
    assert "two.html" in get("/" + two["id"]).text
    assert follow(two, "../index.html")["title"] == "index.html"
    follow(home, "../notes/private.html", home["turn"], status=404)
    follow(two, "../../notes/private.html", status=404)
    index = pages(lab, monkeypatch)
    follow(index, href, status=404)


def test_pdf_page_reports_where_its_links_are(lab):  # noqa: F811
    (lab / "outputs/report.pdf").write_bytes(linked_pdf(
        "/A << /S /URI /URI (B/reader.html#p2) >>", "/A << /S /URI /URI (https://example.org/a) >>",
        "/Dest [4 0 R /Fit]", "/A << /S /GoTo /D [4 0 R /Fit] >>",
        "/A << /S /Launch /F (other.pdf) >>", "/A << /S /JavaScript /JS (x) >>"))
    item, = listing()
    res = get("/" + item["id"])
    links = json.loads(res.headers["x-ctb-links"])
    assert [x[4] for x in links] == ["B/reader.html#p2", "https://example.org/a", 2, 2, "other.pdf"]
    assert links[0][:4] == pytest.approx([0, .7, .05, .2], abs=.002)
    assert "x-ctb-links" not in get("/" + item["id"] + "?page=2").headers
    webview = client.get(f"{URL}/{item['id']}", headers={**AUTH, "Origin": "vscode-webview://dashboard"})
    assert "x-ctb-links" in webview.headers["access-control-expose-headers"].lower()


def test_link_positions_follow_a_rotated_page(lab):  # noqa: F811
    (lab / "outputs/report.pdf").write_bytes(linked_pdf("/A << /S /URI /URI (a.html) >>", rotate=90))
    item, = listing()
    x, y, w, h, _ = json.loads(get("/" + item["id"]).headers["x-ctb-links"])[0]
    assert (x, y, w, h) == pytest.approx((.1, 0, .2, .05), abs=.002)


def test_too_many_pdf_links_never_break_the_page(lab):  # noqa: F811
    (lab / "outputs/report.pdf").write_bytes(linked_pdf(*["/A << /S /URI /URI (%s.html) >>" % ("a" * 1000)] * 400))
    item, = listing()
    res = get("/" + item["id"])
    assert res.content.startswith(b"\x89PNG") and len(res.headers["x-ctb-links"]) < 33_000
