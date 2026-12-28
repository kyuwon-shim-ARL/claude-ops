"""Home documents qualify only through the exact saved answer, never the catalogue."""

import os
import socket
from urllib.parse import quote, unquote

import pytest

from ctb_dashboard import artifacts, server, turns
from test_artifacts import AUTH, PNG, TURN_URL, URL, client, download_url, get, linked_answer, listing
from test_artifacts import lab, reader  # noqa: F401
from test_document_previews import large_pdf, pdf, workbook
from test_turns import assistant, event, response, user, write

pytestmark = pytest.mark.usefixtures("lab")
MARKER = b"unlinked-contents-7103"


def endpoint(item):
    return download_url(item).replace("/download?", "?")


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_saved_answer_two_unregistered_folders_no_siblings_or_index(agent, tmp_path, monkeypatch):
    name = agent + "_lab"
    folders = [tmp_path / "배포 1" / "reader", tmp_path / "another" / "proof"]
    refs = []
    for i, folder in enumerate(folders):
        folder.mkdir(parents=True)
        (folder / "index.html").write_text(f"<h1>verified {i}</h1>")
        (folder / "hidden.md").write_bytes(MARKER)
        refs.append(f"[보고서](<{folder}/index.html>)")
    hidden = f"[다른 문서]({folders[1]}/hidden.md)"
    md = " ".join(refs)
    log = tmp_path / "transcript.jsonl"
    if agent == "claude":
        write(log, user(hidden), assistant(hidden, "tool_use"), assistant(md, mid="final"))
    else:
        write(log, event("user_message", message=hidden), response(hidden, "commentary"),
              {"type": "response_item", "payload": {"type": "function_call_output", "output": hidden}},
              response(md), event("task_complete"))
    monkeypatch.setattr(turns, "_source", lambda n: (str(log), False))
    row, = turns.listing(name)["turns"]
    url = f"/api/sessions/{name}"
    result = get(url=url + "/turns/" + row["id"]).json()
    assert not result["file_issues"] and len(result["files"]) == 2
    assert MARKER.decode() not in str(result)
    assert listing(url + "/artifacts") == []
    for i, (href, item) in enumerate(result["files"].items()):
        doc = folders[i] / "index.html"
        assert unquote(href) == str(doc)
        assert item["home"] and item["path"] == "~/" + str(doc.relative_to(tmp_path))
        assert item["turn"] == row["id"] and not item.get("checkout")
        dashed = url + "/artifacts/" + item["id"]
        preview = get(url=dashed + "?turn=" + row["id"])
        assert preview.content.endswith(doc.read_bytes()) and MARKER not in preview.content
        assert preview.headers["x-ctb-snapshot"] == "none"
        assert "connect-src 'none'" in preview.text and preview.headers["content-security-policy"] == "sandbox allow-scripts"
        assert get(url=dashed + "/download?turn=" + row["id"]).content == doc.read_bytes()
        assert client.get(dashed + "/history", headers=AUTH).status_code == 404
    assert listing(url + "/artifacts") == []


def test_link_forms_images_fragment_pages_and_sheets(tmp_path, monkeypatch):
    folder = tmp_path / "그림 노트"
    folder.mkdir()
    pic = folder / "자료.png"
    pic.write_bytes(PNG)
    (folder / "보기.pdf").write_bytes(pdf())
    (folder / "셀.xlsx").write_bytes(workbook())
    md = (f"[절대](<{pic}>) [축약](~/{quote(folder.name)}/자료.png) "
          f"![그림]({pic.as_uri()}) [표](<sandbox:{folder}/셀.xlsx>) "
          "[두 쪽](~/그림%20노트/보기.pdf#page=2) [외부](https://example.org/x.pdf)")
    result = linked_answer(monkeypatch, md)
    files = result["files"]
    assert len(files) == 5 and not result["file_issues"]
    assert "https://example.org/x.pdf" in result["html"]
    pics = [doc for doc in files.values() if doc["format"] == "png"]
    assert len(pics) == 3 and len({doc["id"] for doc in pics}) == 1
    assert all(get(url=endpoint(doc)).content == PNG for doc in pics)
    page = files["~/그림%20노트/보기.pdf#page=2"]
    assert page["fragment"] == "page=2"
    assert get(url=endpoint(page) + "&page=2").headers["x-ctb-pages"] == "2"
    book = next(doc for doc in files.values() if doc["format"] == "xlsx")
    assert get(url=endpoint(book) + "&sheet=결과 표").json()["sheet"] == "결과 표"
    (folder / "보기.pdf").unlink()
    (folder / "셀.xlsx").write_bytes(workbook(value="7"))
    for url in (endpoint(page) + "&page=2", endpoint(book) + "&sheet=결과 표"):
        assert client.get(url, headers=AUTH).status_code == 404


@pytest.mark.parametrize("folder", ["proof", "projects/other/reports", "projects/lab/.omc/outputs"])
def test_large_pdf_is_still_a_page_link_in_saved_answers(tmp_path, monkeypatch, folder):
    path = tmp_path / folder / "sample.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    large_pdf(path, 67 << 20)
    result = linked_answer(monkeypatch, f"[보고서]({path}#page=2)")
    doc, = result["files"].values()
    assert doc["fragment"] == "page=2" and not doc.get("download")
    res = get(url=endpoint(doc)+"&page=2")
    assert res.headers["x-ctb-pages"] == "2" and res.headers["x-ctb-snapshot"] == "none"
    assert res.content.startswith(b"\x89PNG")
    download, = linked_answer(monkeypatch, f"[다운로드]({path})")["files"].values()
    assert download["download"]
    with path.open("wb") as fp:
        fp.truncate((100 << 20)+1)
    assert client.get(endpoint(doc), headers=AUTH).status_code == 404
    result = linked_answer(monkeypatch, f"[보고서]({path})")
    assert "100 MiB" in result["file_issues"][str(path)]


def test_recheck_home_path_after_large_pdf_render(tmp_path, monkeypatch):
    path = tmp_path / "proof/report.pdf"
    path.parent.mkdir()
    large_pdf(path, 17 << 20)
    doc, = linked_answer(monkeypatch, f"[보고서]({path})")["files"].values()

    def renamed(*args):
        path.parent.rename(tmp_path / "other")
        return "image/png", MARKER, 2

    monkeypatch.setattr(artifacts.document_preview, "render", renamed)
    response = client.get(endpoint(doc), headers=AUTH)
    assert response.status_code == 409 and MARKER not in response.content


def test_home_download_modes_and_size_limits_without_automatic_reads(tmp_path, monkeypatch):
    mib = 1024 * 1024
    for name, size in (("view.html", 16 * mib), ("big.html", 16 * mib + 1), ("limit.zip", 64 * mib),
                       ("over.csv", 64 * mib + 1), ("explicit.md", 4), ("letter.docx", 4)):
        with (tmp_path / name).open("wb") as fp:
            fp.truncate(size)
    md = ("[미리보기](~/view.html) [큰 파일](~/big.html) [ZIP](~/limit.zip) "
          "[초과](~/over.csv) [다운로드](~/explicit.md) [첨부](~/letter.docx)")
    with monkeypatch.context() as m:
        m.setattr(artifacts, "_read", lambda *a, **kw: pytest.fail("read file before click"))
        m.setattr(artifacts.os, "walk", lambda *a, **kw: pytest.fail("walked the home folder"))
        result = linked_answer(monkeypatch, md)
    files = result["files"]
    assert len(files) == 5 and not files["~/view.html"].get("download")
    view = get(url=endpoint(files["~/view.html"]))
    assert view.content.endswith((tmp_path / "view.html").read_bytes())
    assert "64 MiB" in result["file_issues"]["~/over.csv"]
    for file in ("big.html", "limit.zip", "explicit.md", "letter.docx"):
        item = files["~/" + file]
        assert item["download"] and item["home"]
        assert client.get(endpoint(item), headers=AUTH).status_code == 404
        res = get(url=download_url(item))
        assert len(res.content) == (tmp_path / file).stat().st_size
        assert res.headers["content-disposition"].endswith("''" + file)
    assert listing() == []


def test_shared_html_checks_owner_and_size_without_reading_or_indexing(tmp_path, monkeypatch):
    folder = tmp_path / "projects/other/reports"
    folder.mkdir(parents=True)
    sizes = {"view.html": 16 << 20, "save.htm": (16 << 20) + 1, "huge.html": (64 << 20) + 1}
    for name, size in sizes.items():
        with (folder / name).open("wb") as fp:
            fp.truncate(size)
    md = " ".join(f"[보고서]({folder / name})" for name in sizes)
    with monkeypatch.context() as m:
        m.setattr(artifacts, "_read", lambda *a, **kw: pytest.fail("read file before click"))
        m.setattr(artifacts.os, "walk", lambda *a, **kw: pytest.fail("walked another project"))
        result = linked_answer(monkeypatch, md)
    files = result["files"]
    assert len(files) == 2 and files[str(folder / "view.html")]["format"] == "html"
    assert files[str(folder / "save.htm")]["download"]
    assert "64 MiB" in result["file_issues"][str(folder / "huge.html")]
    monkeypatch.setattr(artifacts.os, "getuid", lambda: folder.stat().st_uid + 1)
    assert not get(url=TURN_URL).json()["files"]
    assert client.get(download_url(files[str(folder / "save.htm")]), headers=AUTH).status_code == 404


def test_link_scope_authentication_and_rollback(tmp_path, monkeypatch, reader):  # noqa: F811
    (tmp_path / "one.md").write_bytes(MARKER)
    (tmp_path / "unlinked.md").write_text("other")
    local = tmp_path / "projects/lab/guide.md"
    local.write_text("# Project")
    md = "[one](~/one.md) [same project](guide.md)"
    saved = linked_answer(monkeypatch, md)
    item = saved["files"]["~/one.md"]
    url = endpoint(item)
    assert MARKER in get(url=url).content
    for request in (url, download_url(item)):
        assert client.get(request).status_code == 403
        assert client.get(request, headers={"X-CTB-Secret": "invalid"}).status_code == 403
        with monkeypatch.context() as m:
            m.setattr(server, "_CONTROL_SECRET", "")
            assert client.get(request, headers=AUTH).status_code == 503
        for invalid in (request.replace("codex_lab", "claude_lab"), request.split("?")[0],
                        request + "&revision=old", request.replace("?turn=answer", "?turn=other"),
                        request.replace(item["id"], "f"*24), request.replace(item["id"], "unlinked.md")):
            denied = client.get(invalid, headers=AUTH)
            assert denied.status_code == 404 and MARKER not in denied.content
        for key, value in (("question_session", "other"), ("version", "edited"), ("id", "different"),
                           ("status", "incomplete"), ("status", "pending"), ("status", "stopped")):
            with monkeypatch.context() as m:
                m.setattr(turns, "detail", lambda *_: {**saved, key: value})
                denied = client.get(request, headers=AUTH)
                assert denied.status_code == 404 and MARKER not in denied.content
    assert "~/one.md" not in server._with_result_files("codex_lab", saved)["files"]
    for status in ("stopped", "pending", "incomplete"):
        assert "~/one.md" not in server._with_result_files("codex_lab", {**saved, "status": status}, "answer")["files"]
    monkeypatch.setenv("CTB_HOME_ANSWER_FILES", "0")
    assert client.get(url, headers=AUTH).status_code == 404
    assert client.get(download_url(item), headers=AUTH).status_code == 404
    assert "중지" in get(url=TURN_URL).json()["file_issues"]["~/one.md"]
    assert get(url=download_url(saved["files"]["guide.md"])).content == local.read_bytes()
    worklog = TURN_URL.replace("codex_lab", "codex_worklog")
    doc, = linked_answer(monkeypatch, f"[reader]({reader})", worklog)["files"].values()
    assert get(url=endpoint(doc).replace("codex_lab", "codex_worklog")).content.endswith(reader.read_bytes())
    monkeypatch.delenv("CTB_HOME_ANSWER_FILES")
    linked_answer(monkeypatch, "[다른 자료](~/unlinked.md)")
    assert client.get(url, headers=AUTH).status_code == 404


def test_protected_names_and_nonregular_paths(tmp_path, monkeypatch, caplog):
    safe = tmp_path / "regular.md"
    safe.write_bytes(MARKER)
    private = [".env", ".ssh/x.md", "build/a.pdf", "logs/debug.md", "cache/report.csv", "credentials.csv",
               "ToKeN.md", "my-SeCrEt.csv", "passwords/notes.pdf", "api_key.csv", "private-key.md",
               "key.pem", "key.crt", "file.sh", "page.py", "Downloads/token.csv", "nested/.settings/a.md",
               "projects/other/private.md", "projects/other/src/internal.html", "othergit/summary.md"]
    for path in private:
        file = tmp_path / path
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(MARKER)
    (tmp_path / "othergit/.git").symlink_to("not-there")
    (tmp_path / "directory.md").mkdir()
    (tmp_path / "link.md").symlink_to(safe)
    (tmp_path / "linked").symlink_to(tmp_path)
    (tmp_path / "hard.md").hardlink_to(safe)
    os.mkfifo(tmp_path / "pipe.md")
    with socket.socket(socket.AF_UNIX) as sock:
        sock.bind(str(tmp_path / "sock.md"))
        targets = private + ["directory.md", "link.md", "linked/regular.md", "hard.md", "regular.md",
                             "pipe.md", "sock.md", "missing.csv"]
        for label in ("open", "다운로드"):
            # Existing explicit project downloads keep their own policy.
            md = " ".join(f"[{label}]({tmp_path}/{p})" for p in targets
                          if not (label == "다운로드" and p.startswith("projects/")))
            result = linked_answer(monkeypatch, md)
            assert not result["files"] and MARKER.decode() not in str(result)
            reasons = result["file_issues"]
            assert "인증" in reasons[str(tmp_path / "credentials.csv")]
            assert "형식" in reasons[str(tmp_path / "page.py")]
            assert "찾을 수 없" in reasons[str(tmp_path / "missing.csv")]
    assert not listing() and MARKER.decode() not in caplog.text


def test_paths_are_decoded_once_and_cannot_leave_home(tmp_path, monkeypatch):
    (tmp_path / "legit.md").write_bytes(MARKER)
    (tmp_path / "%2e%2e").mkdir()
    (tmp_path / "%2e%2e/legit.md").write_bytes(MARKER)
    (tmp_path / "sub").mkdir()
    (tmp_path / "%6cegit.md").write_bytes(MARKER)
    refs = ["~/sub/../legit.md", "~/sub/%2e%2E/legit.md", "~/%252e%252e/legit.md",
            "~/%256cegit.md", "///legit.md", "/etc/legit.md", "~someone/legit.md",
            "file://host" + str(tmp_path / "legit.md"), "sandbox://host" + str(tmp_path / "legit.md"),
            f"{tmp_path}/sub/../legit.md", "~/%00legit.md", "~/sub%5Clegit.md",
            f"//{str(tmp_path).lstrip('/')}/legit.md", "~/%ff.md", "~/%2flegit.md"]
    result = linked_answer(monkeypatch, " ".join(f"[open](<{ref}>)" for ref in refs))
    assert not result["files"] and MARKER.decode() not in str(result)
    assert "홈" in result["file_issues"]["/etc/legit.md"]


def test_recheck_metadata_owner_and_file_changed_during_read(tmp_path, monkeypatch):
    doc = tmp_path / "release/plan.md"
    doc.parent.mkdir()
    doc.write_text("# version 1")
    item, = linked_answer(monkeypatch, f"[결과]({doc})")["files"].values()
    url = endpoint(item)
    with monkeypatch.context() as m:
        m.setattr(artifacts.os, "getuid", lambda: doc.stat().st_uid + 1)
        assert not get(url=TURN_URL).json()["files"]
        assert client.get(url, headers=AUTH).status_code == 404
    with monkeypatch.context() as m:
        real_open = os.open

        def refuse(path, *args, **kwargs):
            if path == doc.name:
                raise PermissionError()
            return real_open(path, *args, **kwargs)

        m.setattr(artifacts.os, "open", refuse)
        assert "권한" in get(url=TURN_URL).json()["file_issues"][str(doc)]
    doc.write_text("# version 2")
    assert client.get(url, headers=AUTH).status_code == 404
    current, = get(url=TURN_URL).json()["files"].values()
    assert "version 2" in get(url=endpoint(current)).text
    real_fdopen = os.fdopen

    def changing(*args, **kwargs):
        f = real_fdopen(*args, **kwargs)
        read = f.read

        def while_reading(*a):
            data = read(*a)
            doc.write_bytes(MARKER)
            return data

        f.read = while_reading
        return f

    with monkeypatch.context() as m:
        m.setattr(artifacts.os, "fdopen", changing)
        res = client.get(endpoint(current), headers=AUTH)
        assert res.status_code == 409 and MARKER not in res.content and "version 2" not in res.text
    latest, = get(url=TURN_URL).json()["files"].values()
    doc.parent.rename(tmp_path / "moved")
    doc.parent.symlink_to(tmp_path / "moved")
    assert client.get(download_url(latest), headers=AUTH).status_code == 404


def test_link_limit_and_unlinked_home_files_do_not_enter_the_catalogue(tmp_path, monkeypatch):
    for n in range(130):
        (tmp_path / f"{n}.csv").write_text(f"{n},x\n")
    result = linked_answer(monkeypatch, " ".join(f"[점검](~/{n}.csv)" for n in range(130)))
    assert len(result["files"]) == 128
    assert "128" in result["file_issues"]["~/129.csv"]
    item = result["files"]["~/127.csv"]
    assert get(url=endpoint(item)).json()["rows"] == [["127", "x"]]
    assert listing() == []
    assert client.get(URL + "/" + item["id"] + "/history", headers=AUTH).status_code == 404
    assert not list((tmp_path / "state").rglob("*"))


def test_hidden_key_folders_and_git_registration_do_not_fall_through(tmp_path, monkeypatch):
    paths = ["keys/backup.md", "certs/table.csv", "ssh-keys/account.xlsx", "OAuth/secrets.md",
             "files/ab\u202e.md", "files/.env", "foreign/top.md"]
    for name in paths:
        doc = tmp_path / name
        doc.parent.mkdir(exist_ok=True)
        doc.write_bytes(MARKER)
    (tmp_path / "foreign/.git").mkdir()
    saved = linked_answer(monkeypatch, " ".join(f"[다운로드](~/{p})" for p in paths))
    assert not saved["files"] and MARKER.decode() not in str(saved)
    assert "인증" in saved["file_issues"]["~/files/.env"]
    assert "저장소" in saved["file_issues"]["~/foreign/top.md"]


def test_home_destination_cannot_follow_a_relocated_projects_root(tmp_path, monkeypatch):
    projects = tmp_path / "projects"
    (projects / "other").mkdir()
    private = projects / "other/private.md"
    private.write_bytes(MARKER)
    alias = tmp_path / "project-alias"
    alias.symlink_to(projects, target_is_directory=True)
    monkeypatch.setenv("CTB_PROJECTS_ROOT", str(alias))
    result = linked_answer(monkeypatch, f"[문서]({private}) [바로가기]({alias}/other/private.md)")
    assert result["files"] == {} and MARKER.decode() not in str(result)


@pytest.mark.parametrize("rel", ["answer/note.md", "projects/other/work/index.html"])
def test_answer_file_rechecks_the_original_directory_after_reading(tmp_path, monkeypatch, rel):
    path = tmp_path / rel
    folder = path.parent
    folder.mkdir(parents=True)
    path.write_bytes(MARKER)
    item, = linked_answer(monkeypatch, f"[자료]({path})")["files"].values()
    real = os.fdopen

    def moving(*args, **kwargs):
        file = real(*args, **kwargs)
        read = file.read

        def while_reading(*a):
            data = read(*a)
            folder.rename(tmp_path / "archived")
            folder.mkdir()
            path.write_text("replaced")
            return data

        file.read = while_reading
        return file

    monkeypatch.setattr(artifacts.os, "fdopen", moving)
    res = client.get(download_url(item), headers=AUTH)
    assert res.status_code == 409 and MARKER not in res.content
