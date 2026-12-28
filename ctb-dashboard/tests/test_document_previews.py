"""Render untrusted project documents as bounded pixels and inert text only."""

import io
import subprocess
from xml.sax.saxutils import escape
import zipfile

import pytest

from test_artifacts import AUTH, URL, client, get, lab, listing, preview  # noqa: F401


def pdf():
    """Two pages with different aspect ratios, no external sample files."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Count 2 /Kids [3 0 R 4 0 R] >>"]
    for size in ("100 200", "200 100"):
        objects.append("<< /Type /Page /Parent 2 0 R /Resources << >> /MediaBox [0 0 " + size + "] >>")
    parts = [b"%PDF-1.4\n"]
    offsets = []
    for i, item in enumerate(objects, start=1):
        offsets.append(sum(map(len, parts)))
        parts.append(f"{i} 0 obj\n{item}\nendobj\n".encode())
    xref = sum(map(len, parts))
    parts.append(b"xref\n0 5\n0000000000 65535 f \n")
    parts.extend(f"{p:010d} 00000 n \n".encode() for p in offsets)
    parts.append(f"trailer\n<< /Root 1 0 R /Size 5 >>\nstartxref\n{xref}\n%%EOF".encode())
    return b"".join(parts)


def large_pdf(path, size):
    """Leave sparse PDF whitespace before xref so the file is exactly size bytes."""
    body, trailer = pdf().split(b"\nxref\n", 1)
    index = b"xref\n" + trailer.split(b"startxref\n")[0] + b"startxref\n"
    offset = size - len(index) - len(str(size)) - len(b"\n%%EOF")
    with path.open("wb") as fp:
        fp.write(body + b"\n")
        fp.seek(offset)
        fp.write(index + str(offset).encode("ascii") + b"\n%%EOF")
    assert path.stat().st_size == size


def test_100_mib_pdf_passes_verified_file_to_worker_without_snapshot(lab, monkeypatch):  # noqa: F811
    from ctb_dashboard import artifact_history, document_preview

    path = lab / "outputs/report.PDF"
    large_pdf(path, 100 << 20)
    run = document_preview._run

    def worker(args, **kw):
        assert "input" not in kw and kw["stdin"].seekable()
        assert str(path) not in str(args) and str(path) not in str(kw["env"])
        return run(args, **kw)

    monkeypatch.setattr(document_preview, "_run", worker)
    monkeypatch.setattr(artifact_history, "remember", lambda *a: pytest.fail("oversized snapshot"))
    item, = listing()
    url = "/" + item["id"]
    first, last = get(url), get(url+"?page=2")
    assert first.content.startswith(b"\x89PNG") and first.content != last.content
    assert first.headers["x-ctb-pages"] == "2" and first.headers["x-ctb-snapshot"] == "none"
    assert get(url+"/history").json() == {"versions": []}
    assert client.get(URL+url+"?page=3", headers=AUTH).status_code == 404
    assert len(get(url+"/download").content) == 100 << 20


@pytest.mark.parametrize(("suffix", "mib"), [("pdf", 100), ("png", 16), ("xlsx", 16), ("csv", 16)])
def test_per_format_preview_limit(lab, suffix, mib):  # noqa: F811
    with (lab / ("outputs/test." + suffix)).open("wb") as fp:
        fp.truncate((mib << 20)+1)
    item, = listing()
    url = URL + "/" + item["id"]
    result = client.get(url, headers=AUTH)
    assert result.status_code == 413 and f"{mib} MiB" in result.text
    if suffix == "pdf":
        result = client.get(url + "/download", headers=AUTH)
        assert result.status_code == 413 and "100 MiB" in result.text and "다운로드" in result.text


def test_git_pdf_over_16_mib_can_be_opened_and_current_is_not_duplicated(lab):  # noqa: F811
    path = lab / "outputs/report.pdf"
    large_pdf(path, 17 << 20)
    for args in (["init", "-q"], ["add", "outputs/report.pdf"],
                 ["-c", "user.email=test@example.invalid", "-c", "user.name=Test",
                  "-c", "commit.gpgSign=false", "commit", "-qm", "first"]):
        subprocess.run(["git", "-C", str(lab), "-c", "core.hooksPath=/dev/null", *args], check=True)
    item, = listing()
    url = "/" + item["id"]
    assert get(url+"/history").json() == {"versions": []}
    path.write_bytes(pdf())
    listing()
    version, = get(url+"/history").json()["versions"]
    assert version["source"] == "git"
    assert get(url+"?page=2&revision="+version["id"]).headers["x-ctb-pages"] == "2"


def workbook(value="0.014", *, first_sheet=None):
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    link = "http://schemas.openxmlformats.org/package/2006/relationships"
    fp = io.BytesIO()
    with zipfile.ZipFile(fp, "w") as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" '
                   'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '</Types>')
        z.writestr("_rels/.rels", f'<Relationships xmlns="{link}"><Relationship Id="rId1" '
                   f'Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        sheets, refs = [], []
        for i, (name, state, text) in enumerate([("관측값", "visible", "001"), ("hidden", "hidden", "private"),
                                                  ("결과 표", "visible", "<script>x</script>")], 1):
            sheets.append(f'<sheet name="{name}" sheetId="{i}" state="{state}" r:id="rId{i}"/>')
            refs.append(f'<Relationship Id="rId{i}" Type="{rel}/worksheet" Target="worksheets/sheet{i}.xml"/>')
            data = (f'<row r="1"><c r="A1" t="inlineStr"><is><t>{escape(text)}</t></is></c>'
                    f'<c r="B1"><f>1+1</f><v>{value}</v></c></row>')
            if i == 1 and first_sheet is not None:
                data = first_sheet
            z.writestr(f"xl/worksheets/sheet{i}.xml",
                       f'<worksheet xmlns="{main}"><sheetData>{data}</sheetData></worksheet>')
        z.writestr("xl/workbook.xml", f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'
                   + "".join(sheets) + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels",
                   f'<Relationships xmlns="{link}">' + "".join(refs) + "</Relationships>")
    return fp.getvalue()


def test_pdf_is_rasterized_one_page_at_a_time(lab):  # noqa: F811
    (lab / "outputs/report.pdf").write_bytes(pdf())
    item, = listing()
    assert item["kind"] == "document"
    url = "/" + item["id"]
    assert client.get(URL+url).status_code == 403
    one, two = get(url), get(url+"?page=2")
    assert one.headers["content-type"] == "image/png"
    assert one.headers["x-ctb-pages"] == "2"
    webview = client.get(URL+url, headers={**AUTH, "Origin": "vscode-webview://dashboard"})
    assert "x-ctb-pages" in webview.headers.get("access-control-expose-headers", "").lower()
    assert one.content.startswith(b"\x89PNG") and two.content != one.content
    assert client.get(URL+url+"?page=0", headers=AUTH).status_code == 422
    assert client.get(URL+url+"?page=3", headers=AUTH).status_code == 404


def test_excel_sheet_selection_and_history(lab):  # noqa: F811
    path = lab / "outputs/values.xlsx"
    path.write_bytes(workbook())
    item, = listing()
    assert item["kind"] == "table"
    sheet1 = preview(item).json()
    assert sheet1["sheets"] == ["관측값", "결과 표"] and sheet1["sheet"] == "관측값"
    assert sheet1["rows"] == [["001", "0.014"]]
    url = "/" + item["id"]
    assert get(url+"?sheet=결과 표").json()["rows"] == [["<script>x</script>", "0.014"]]
    assert client.get(URL+url+"?sheet=hidden", headers=AUTH).status_code == 404
    path.write_bytes(workbook("0.25"))
    newer, = listing()
    assert preview(newer).json()["rows"][0][1] == "0.25"
    prev = get(url+"/history").json()["versions"][0]
    old = get(url+"?sheet=결과 표&revision=" + prev["id"]).json()
    assert old["sheet"] == "결과 표" and old["rows"][0][1] == "0.014"


def test_empty_and_sparse_sheets_preserve_offsets_and_preview_limits(lab):  # noqa: F811
    file = lab / "outputs/large.xlsm"
    file.write_bytes(workbook(first_sheet=""))
    item, = listing()
    first = preview(item).json()
    assert first["rows"] == [] and first["height"] == 0 and not first["truncated"]
    data = ('<row r="4"><c r="C4" t="inlineStr"><is><t>first</t></is></c>'
            '<c r="D4"><v>0</v></c></row><row r="600"><c r="CM600"><v>90</v></c></row>')
    file.write_bytes(workbook(first_sheet=data))
    item, = listing()
    table = preview(item).json()
    assert (table["row_offset"], table["col_offset"]) == (3, 2)
    assert table["rows"][0][:2] == ["first", "0"]
    assert (table["height"], table["width"]) == (597, 89)
    assert len(table["rows"]) == 500 and len(table["rows"][0]) == 60 and table["truncated"]


def test_damaged_worker_response_does_not_escape_as_an_internal_error(lab, monkeypatch):  # noqa: F811
    from ctb_dashboard import document_preview
    (lab / "report.xlsx").write_bytes(workbook())
    item, = listing()
    monkeypatch.setattr(document_preview, "_run", lambda *a, **kw: subprocess.CompletedProcess([], 0, b"{"))
    assert client.get(URL + "/" + item["id"], headers=AUTH).status_code == 422


@pytest.mark.parametrize("ext", ["pdf", "xls", "xlsx", "xlsm", "xlsb"])
def test_invalid_documents_report_clean_errors_and_cannot_follow_links(lab, ext):  # noqa: F811
    path = lab / ("file." + ext)
    path.write_bytes(b"not valid PRIVATE")
    (lab / ("outputs/link." + ext)).symlink_to(path)
    item, = listing()
    result = client.get(URL + "/" + item["id"], headers=AUTH)
    assert result.status_code == 422 and "PRIVATE" not in result.text and str(lab) not in result.text


def test_worker_timeout_is_bounded(lab, monkeypatch):  # noqa: F811
    from ctb_dashboard import document_preview
    (lab / "report.pdf").write_bytes(pdf())
    item, = listing()

    def slow(args, **kw):
        assert 0 < kw["timeout"] <= 10
        assert "CTB_CONTROL_SECRET" not in kw["env"]
        assert kw["input"] == pdf()
        raise subprocess.TimeoutExpired(args, 10)

    monkeypatch.setattr(document_preview, "_run", slow)
    assert client.get(URL + "/" + item["id"], headers=AUTH).status_code == 422
