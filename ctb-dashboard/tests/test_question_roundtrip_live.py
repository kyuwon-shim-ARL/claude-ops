"""Run the shipped browser, API, CLI adapter and database together, entirely on test data."""

import json
from pathlib import Path
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from test_reading_live import ASK, READER, board, show  # noqa: F401
from test_result_questions import chat  # noqa: F401

from ctb_dashboard import server, turns


def test_browser_and_private_api_round_trip_after_reloading_and_reindexing(board, chat):
    p = board
    client, url, body, recorder = chat
    sent = []
    name = 'claude_alpha'
    box = ASK + ' textarea'
    log = ASK + ' [data-chat]'
    p.set_default_timeout(7000)

    def api(route):
        req = route.request
        assert req.headers.get('x-ctb-secret') == 'test-token'
        location = urlsplit(req.url)
        assert location.path.startswith('/api/sessions/' + name + '/turns')
        endpoint = location.path + ('?' + location.query if location.query else '')
        if location.path.endswith('/question'):
            sent.append(req.post_data_json)
        response = client.request(req.method, endpoint, content=req.post_data,
                                  headers={'Content-Type': 'application/json'})
        assert response.headers['cache-control'] == 'no-store' and response.status_code == 200
        return route.fulfill(json=response.json())

    p.route('**/api/sessions/*/turns**', api)
    show(p, name=name)
    p.wait_for_selector(READER + ' .rd-prose')
    p.keyboard.press('Control+/')
    p.uncheck('[data-resume]')   # this record has no real conversation to copy
    p.select_option('[data-model]', 'opus')
    p.select_option('[data-effort]', 'max')
    p.fill(box, '검토한 수치에 대해 더 설명해 줘')
    p.keyboard.press('Enter')
    p.wait_for_selector(log + ' strong:text("claude")')
    assert len(sent) == 1 and sent[0]['history'] == []
    assert sent[0]['effort'] == 'max' and '--effort' in json.loads(recorder.read_text())['args']
    assert '검토한 수치' not in p.evaluate('JSON.stringify(sessionStorage)+JSON.stringify(localStorage)')
    assert (Path(server._STATE_DIR)/'questions/history.sqlite3').exists()
    client.close()
    turns._index.cache_clear()
    client = TestClient(server.app, headers={'X-CTB-Secret':'key'})
    p.reload()
    show(p, name=name)
    p.wait_for_selector(log + ' strong:text("claude")')
    assert p.locator(log + ' .rd-chat-question').count() == 1 and len(sent) == 1
    assert 'opus · max' in p.inner_text(log + ' .rd-meta')
    assert p.input_value('[data-model]') == 'opus' and p.input_value('[data-effort]') == 'max'
    p.select_option('[data-effort]', '')
    p.fill(box, '다음 항목도 확인해 줘')
    p.keyboard.press('Enter')
    p.wait_for_function("document.querySelectorAll('[data-chat] strong').length === 2")
    assert '--effort' not in json.loads(recorder.read_text())['args']
    with p.expect_download() as download:
        p.click('[data-export-chat]')
    assert 'opus · max' in download.value.path().read_text()
    assert json.loads(recorder.read_text())['input']['history'] == [
        {'question':'검토한 수치에 대해 더 설명해 줘', 'answer':'**claude**'}]
    p.click('[data-clear-chat]')
    p.wait_for_selector('[data-restore-chat]')
    assert not p.locator(log + ' strong').count()
    p.click('[data-restore-chat]')
    p.wait_for_function("document.querySelectorAll('[data-chat] strong').length === 2")
    assert not p.is_checked('[data-include]')
    assert len(sent) == 2 and not p.ctb_keys
    client.close()
