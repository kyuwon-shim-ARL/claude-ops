"""Only an explicit, reviewed handoff can type in the chosen AI composer."""
# ruff: noqa: F811 (the imported control is a pytest fixture)

import pytest
from test_session_models import A, API, C, CLAUDE, EMPTY, control  # noqa: F401

from ctb_dashboard import cli_controls as cli, server


@pytest.mark.parametrize('name,screen', [(C, EMPTY), (A, CLAUDE)], ids=['codex','claude'])
def test_handoff_checks_the_exact_target_and_keeps_both_values_out_of_audit(control, name, screen):
    f = control
    f.screen = screen
    url = API + name + '/handoff'
    payload = {'target':f.get(name)['target'], 'instruction':'이 문제를 확인해 줘', 'context':'인용문 일부'}
    assert f.client.post(url, json=payload, headers={'X-CTB-Secret':''}).status_code == 403
    for invalid in ({'target':'n/a'}, {'instruction':'   '}, {'context':'  '}, {'shell':True},
                    {'instruction':'\x1b[200~ls'}, {'context':'제어\x00문자'}):
        assert f.client.post(url, json={**payload, **invalid}).status_code == 422
    f.pid += 1
    assert f.client.post(url, json=payload).status_code == 409
    f.pid -= 1
    f.state = server.SessionState.WAITING_INPUT
    assert f.client.post(url, json=payload).status_code == 409
    f.state = server.SessionState.IDLE
    assert not f.log
    assert f.client.post(url, json=payload).json()['status'] == 'sent'
    assert len(f.log) == 2 and f.log[-1] == 'Enter'
    assert f.log[0].startswith('[결과 질문 전달]') and payload['context'] in f.log[0] and payload['instruction'] in f.log[0]
    assert 'handoff' in str(f.audit) and payload['context'] not in str(f.audit) and payload['instruction'] not in str(f.audit)


def test_handoff_never_confirms_a_partial_paste_or_clobbers_an_existing_draft(control, monkeypatch):
    f = control
    payload = {'target':f.get()['target'], 'instruction':'이 문답을 검토해 줘', 'context':'내용'}
    url = API + C + '/handoff'
    f.screen = EMPTY.replace('\x1b[2mAsk Codex anything\x1b[0m', '작성 중')
    assert f.client.post(url, json=payload).status_code == 409
    f.screen = EMPTY
    monkeypatch.setattr(cli, 'paste', lambda *_: None)
    assert f.client.post(url, json=payload).status_code == 409
    assert not f.log


@pytest.mark.parametrize('name,screen,marker', [(C, EMPTY, '[Pasted Content {} chars]'),
                                                 (A, CLAUDE, '[Pasted text #2 +{} lines]')], ids=['codex','claude'])
def test_handoff_can_submit_a_long_quoted_conversation_in_a_collapsed_paste(control, name, screen, marker, monkeypatch):
    f = control
    f.screen = screen
    payload = {'target':f.get(name)['target'], 'instruction':'검토해줘', 'context':'문답입니다.\n' * 310}
    paste = cli.paste
    monkeypatch.setattr(cli, 'paste', lambda pane, text:
                        paste(pane, marker.format(len(text) if name == C else text.count('\n'))))
    r = f.client.post(API + name + '/handoff',json=payload)
    assert r.status_code == 200
    assert len(f.log) == 2 and f.log[1] == 'Enter'
