/* A transcript reader for the current console. Full answers are fetched only
 * when opened or copied. The live terminal remains mounted beneath the reader. */
(function () {
  'use strict';
  const control = window.ctbControl;
  const labels = {answered:'답변 있음', pending:'진행 중', stopped:'중단됨', incomplete:'답변 미확인'};
  const last = rows => rows[rows.length - 1];
  const countRequests = rows => rows.reduce((n,t) => n + t.requests.length, 0);
  const flat = s => s.replace(/\s+/g, ' ').trim();
  const isFollowup = turn => turn.requests[0].kind === 'followup';
  const prompt = turn => isFollowup(turn) ? 'Claude 후속 답변' : turn.requests.map(r => r.text).join('\n\n');
  function formatPair(turn, data) {
    if (data?.version !== turn.version || (turn.status === 'answered' && !data.answer)) {
      throw new Error('기록 변경 · 새로고침 후 다시 복사하세요.');
    }
    if (isFollowup(turn)) return '## Claude ' + turn.number + ' 답변\n' + data.answer;
    const text = turn.requests.map(r => r.text).join('\n\n### 추가 요청\n');
    const reply = turn.status === 'answered' ? data.answer : '[' + labels[turn.status] + ']';
    return '## 요청 ' + turn.number + '\n' + text + '\n\n### 답변\n' + reply;
  }
  const compact = text => text.replace(/\s+/g, '').normalize('NFC');
  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function date(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    const pair = n => String(n).padStart(2,'0');
    if (Number.isNaN(d.getTime())) return '';
    return (d.getFullYear() === new Date().getFullYear() ? '' : d.getFullYear() + '.') +
      pair(d.getMonth()+1) + '.' + pair(d.getDate()) + ' ' + pair(d.getHours()) + ':' + pair(d.getMinutes());
  }
  function fileInfo(href, label, description, sidebar, blocked) {
    let path = href;
    try { path = decodeURI(href); } catch (_) { /* Keep malformed links selectable. */ }
    const info = el('button', 'ⓘ');
    info.type = 'button';
    info.dataset[blocked ? 'fileReason' : 'fileInfo'] = '';
    info.title = description + '\n' + path;
    info.setAttribute('aria-label', label + (blocked ? ' · 파일 경로와 사유 확인' : ' · 파일 경로 확인'));
    info.setAttribute('aria-expanded', 'false');
    const note = el('small', description, 'rd-file-reason');
    const address = el('bdi', path);
    address.dataset.filePath = '';
    const copy = el('button', '경로 복사');
    copy.type = 'button';
    copy.dataset.copyPath = '';
    const status = el('span');
    status.setAttribute('role', 'status');
    note.append(address, copy, status);
    note.hidden = true;
    info.onclick = () => {
      note.hidden = !note.hidden;
      status.textContent = '';
      info.setAttribute('aria-expanded', String(!note.hidden));
    };
    copy.onclick = async () => {
      const current = () => note.isConnected && !note.hidden;
      const ok = await sidebar.writePlain(path, current);
      if (current()) status.textContent = ok ? '복사됨' : '위 경로를 직접 선택해 복사하세요.';
    };
    return [info, note];
  }
  // Claude Code wraps a paste in these lines. They are not the person's words.
  const PASTE_MARK = /^<\/?pasted_content(?: id="[\w-]*")?>(?:\n|$)/gm;
  // The recorded request in a form to compare. The CLI adds marks and changes
  // blank space, and text already in the input box goes along with a new one.
  const recorded = text => compact(text.replace(PASTE_MARK, ''));
  const sameRequest = (text, sent) => {
    const a = recorded(text), b = compact(sent);
    return a === b || (b.length >= 6 && a.includes(b));
  };
  function renderProse(data, sidebar) {
    // The server sanitizes Markdown. Keep external navigation explicit and
    // never let a relative link target this dashboard.
    const box = el('div', '', 'rd-prose');
    if (!data.html) { box.textContent = data.answer; return box; }
    const template = document.createElement('template');
    template.innerHTML = data.html;
    template.content.querySelectorAll('a').forEach(link => {
      const href = link.getAttribute('href') || '';
      if (/^https?:\/\//i.test(href)) {
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        return;
      }
      link.removeAttribute('href');
      const item = data.files?.[href];
      if (!sidebar || !item?.id) {
        if (sidebar && href && (data.file_issues?.[href] || /^[^?#]+\.[a-z0-9]{1,12}(?:[?#]|$)/i.test(href))) {
          const reason = data.file_issues?.[href] || '이 세션에서 파일 위치를 확인하지 못했습니다.';
          link.replaceWith(...link.childNodes, ...fileInfo(href, link.textContent, reason, sidebar, true));
        }
        return;
      }
      const save = item.download || /다운로드|(?:파일\s*)?받기|\bdownload\b/i.test(link.textContent);
      const action = el('button', '', 'rd-file');
      action.type = 'button';
      action.append(...link.childNodes);
      if (!action.textContent.trim()) action.textContent = item.title;
      const filename = item.path || item.title;
      if (save) {
        action.dataset.downloadArtifact = item.id;
        action.title = '다운로드 · ' + filename;
        action.setAttribute('aria-label', action.textContent + ' · ' + filename);
        action.appendChild(sidebar.downloadIcon.cloneNode(true));
        action.onclick = () => sidebar.download(item, action);
      } else {
        action.dataset.openArtifact = item.id;
        action.title = '오른쪽 패널에서 열기 · ' + filename;
        action.setAttribute('aria-controls', 'ctb-artifacts');
        action.onclick = () => sidebar.openFile(item, action);
      }
      const details = fileInfo(href, action.textContent, save ? '원본 다운로드' : '미리보기 · 원본 다운로드', sidebar);
      if (item.home) {
        // The link's label may have nothing to do with the actual file.
        const short = filename.split('/').slice(-2).join('/');
        const origin = el('bdi', short, 'rd-file-origin');
        origin.title = filename;
        action.setAttribute('aria-label', action.textContent + ' · ' + filename);
        link.replaceWith(action, origin, ...details);
      } else link.replaceWith(action, ...details);
    });
    template.content.querySelectorAll('table').forEach(table => {
      const wrap = el('div', '', 'rd-table');
      table.before(wrap);
      wrap.appendChild(table);
    });
    box.appendChild(template.content);
    return box;
  }

  window.ctbReading = function (panel, consoleView, sidebar) {
    const {tail, answerBtn, copyAnswer, submitted, beforeRead, reflow} = consoleView;
    const tailWrap = tail.parentNode;
    const fragment = panel.querySelector('#ctb-reading-template').content.cloneNode(true);
    const reader = fragment.querySelector('#ctb-reader');
    const dock = fragment.querySelector('#ctb-request-dock');
    tailWrap.appendChild(reader);
    tailWrap.parentElement.querySelector('.con-grip').before(dock);
    const get = s => dock.querySelector(s) || reader.querySelector(s) || panel.querySelector(s);
    const current = get('[data-request]'), full = get('[data-full-request]'), toggle = get('[data-read-toggle]');
    const requests = get('#ctb-requests'), ask = get('#ctb-questions'), empty = get('.rd-empty');
    const list = get('[data-history]'), search = get('#ctb-history-search');
    const selection = get('.rd-selection'), copyTurns = get('[data-copy-turns]'), copyStatus = get('[data-copy-status]');
    const picked = new Set();
    let anchor, copying;
    const answers = get('[data-final]'), original = get('[data-original]'), banner = get('[data-read-banner]');
    const progress = get('[data-read-progress]'), scroll = get('.rd-scroll');
    const jumpLive = get('[data-jump-live]'), dismissSend = get('[data-dismiss-send]');
    const answerHeading = get('[data-final-heading]'), positionLabel = get('[data-position]');
    const jumpAnswer = el('button', '답변으로 ↓', 'rd-jump');
    jumpAnswer.type = 'button';
    jumpAnswer.dataset.jumpAnswer = '';
    jumpAnswer.setAttribute('aria-controls', 'ctb-final');
    jumpAnswer.hidden = true;
    const jumpQuestion = get('[data-jump-question]');
    const fold = el('button', '', 'rd-jump');
    fold.type = 'button';
    fold.dataset.foldRequest = '';
    fold.hidden = true;
    const unfolded = new Set();  // requests opened in this tab
    const navigation = get('.rd-bar');
    const prev = get('[data-read-prev]'), next = get('[data-read-next]'), latest = get('[data-read-latest]');
    const openRequests = get('[data-open-requests]'), openQuestions = get('[data-open-questions]');
    const openChoices = get('[data-open-choices]'), openArtifacts = get('[data-open-artifacts]');
    const inbox = get('#ctb-choice-alert');
    prev.title += ' (' + consoleView.prevAnswerShortcut + ')';
    next.title += ' (' + consoleView.nextAnswerShortcut + ')';
    openArtifacts.title = get('#ctb-tab-artifacts').title = '그림·표와 문서 보기 (' + consoleView.artifactShortcut + ')';
    get('#ctb-tab-requests').title = '요청 목록 (' + consoleView.requestShortcut + ')';
    get('#ctb-tab-choices').title = '답할 질문 (' + consoleView.choiceShortcut + ')';
    get('#ctb-tab-choices kbd').textContent = consoleView.choiceShortcut;
    openChoices.title = get('#ctb-tab-choices').title;
    openQuestions.setAttribute('aria-keyshortcuts', 'Control+/');
    // Both entry points follow the same turn, including when the reader
    // is showing an older result than the last request in the session.
    const panelQuestion = openQuestions.cloneNode(true);
    panelQuestion.removeAttribute('data-open-questions');
    panelQuestion.setAttribute('data-panel-question', '');
    panelQuestion.hidden = true;
    panelQuestion.append(el('small'), el('kbd', consoleView.questionShortcut));
    get('.rd-panel-actions').appendChild(panelQuestion);
    const prose = data => renderProse(data, sidebar);
    const speech = window.ctbResultListen(reader, consoleView, {
      request, ask:excerpt => { quote = excerpt; sidebar.openQuestion(get('[data-voice-ask]')); },
    });
    const {cancelQuestionMic, noteDraft, noteSend} = consoleView;
    const handoff = window.ctbQuestionHandoff?.(get('#ctb-handoff'), {
      ...consoleView, lock:() => { lock(); sidebar.lock(); },
      onSameSession:() => { sidebar.close(false); choose(recentAnswer(), true); },
    });
    const questions = window.ctbQuestions(ask, {choose, request, refresh, prose, el, labels, flat, prompt, date, speech,
                                                cancelQuestionMic, noteDraft, noteSend, handoff});
    const finder = window.ctbQuestionFinder(panel.parentElement.querySelector('#ctb-question-finder'), {
      api, el, date, renderProse, icon:consoleView.icon, openExchange, attachable:questions.attachable,
    });
    const findQuestions = () => finder.open(name);
    get('[data-find-questions]').onclick = findQuestions;
    // Only the toggle changes a session's preference for this page. Jumping
    // to the terminal for a search or a native picker is temporary.
    const fullViews = new Set();
    let preferReader = true;
    let name, mode, timer, fetching, loading, filter = 'all', newest = true, lastCheck = 0;
    let turns = [], models = {}, revision = '', limited = false, message = '';
    let selected, detail, follow = false, onscreen, visiblePrompt, lines = [], raf, quote = '', landing;
    let returning, historyTop, terminalPlace, commandReady = false;
    // Only the latest in-flight prompt per session. Do not put an outgoing
    // message in browser storage, the result history or a side-chat context.
    const deliveries = new Map(), tracking = new Map();
    // The last list and answers of the sessions already visited. Going back
    // to one paints these at once and then checks them. In memory only: a
    // private answer must not outlive the page, or the token (see lock).
    const KEPT_SESSIONS = 40, KEPT_ANSWERS = 5;
    const kept = new Map();
    // '' once the server has confirmed what is on screen.
    let unchecked = '', arrived = null;
    const answerKey = t => t.id + '/' + t.version;
    function keep(session, data) {
      const entry = kept.get(session) || {answers:new Map()};
      if (data) {
        // A restarted conversation under the same name owns none of these.
        if (entry.data && entry.data.question_session !== data.question_session) entry.answers.clear();
        entry.data = data;
      }
      kept.delete(session);
      kept.set(session, entry);
      if (kept.size > KEPT_SESSIONS) kept.delete(kept.keys().next().value);
      return entry;
    }
    function keepAnswer(data) {
      const {answers:saved} = keep(name);
      saved.delete(answerKey(data));
      saved.set(answerKey(data), data);
      if (saved.size > KEPT_ANSWERS) saved.delete(saved.keys().next().value);
    }
    function foreground() {
      const send = deliveries.get(name);
      return !!send?.front && !send.showAnswer && mode !== 'questions';
    }
    function beginPrompt(session, text) {
      if (!name || session !== name || reader.hidden || !control.token({silent:true})) return;
      // Native ! commands produce terminal output, not an AI turn. Leave
      // both the visible answer and any outstanding prompt receipt alone.
      // A Markdown image or ordinary punctuation can also start with '!'.
      if (/^!(?![!?\[])\s*\S/u.test(text.trimStart())) {
        return (status, body) => {
          if (session !== name || reader.hidden || status !== 200 || body?.answer_field || body?.submitted === false) return;
          commandReady = true;
          paintDock();
        };
      }
      commandReady = false;
      const prior = new Set(turns.flatMap(t => t.requests.map(r => r.id)));
      const send = {text, prior, at:Date.now(), front:mode !== 'questions', state:'전송 중'};
      deliveries.set(session, send);
      paintStatus();
      paintActions();
      paintDock();
      return (status, body) => {
        if (deliveries.get(session) !== send) return;
        if (status === 409 && body?.reason === 'awaiting_choice') {
          // The draft was restored. Keep the result visible beside the chooser.
          deliveries.delete(session);
        } else if (status !== 200) {
          send.state = !status ? '전송 확인 불가' : status === 409 ? '전송 거부' : '전송 실패';
          send.hint = !status ? '연결이 끊겼습니다. 다시 보내기 전에 전체 보기를 확인하세요.'
            : '입력창에 요청을 복원했습니다.';
          send.front = false;
        } else if (body?.submitted === false) {
          send.state = '터미널 입력창에 남음';
          send.hint = '전체 보기에서 입력 내용을 확인한 뒤 Enter를 눌러 주세요.';
        } else if (body?.answer_field) {
          // Claude routed this input to an existing question. No new turn
          // will appear for it, so keep the selected result in place.
          deliveries.delete(session);
        } else if (body?.queued) {
          send.state = '대기열에 추가됨';
          send.hint = 'Codex가 이 요청을 읽으면 진행 상황을 표시합니다.';
        } else if (body?.confirmed === false) {
          send.state = '접수 미확인';
          send.hint = '터미널 화면 변화가 없습니다. 다시 보내기 전에 전체 보기를 확인하세요.';
        } else {
          send.state = '전송됨 · 접수 확인 중';
        }
        if (name !== session) return;
        paintStatus();
        paintActions();
        paintDock();
        refresh(true);
      };
    }
    function menuReceived(command) {
      const send = deliveries.get(name);
      if (!send || send.text.trim() !== command) return;
      deliveries.delete(name);
      paintStatus();
      paintActions();
      paintDock();
    }
    function reconcile() {
      const send = deliveries.get(name);
      if (!send) return;
      const match = turns.find(t => t.requests.some(r => !send.prior.has(r.id) && sameRequest(r.text, send.text)));
      if (!match) {
        // A background reply can beat the queued user input into Claude's
        // transcript. Keep the receipt open without covering that answer.
        if (name.startsWith('claude_') && turns.some(t => t.status === 'answered' && !send.prior.has(t.id))) {
          send.showAnswer = true;
        }
        return;
      }
      const focus = send.front && mode !== 'questions' && preferReader;
      deliveries.delete(name);
      if (focus) tracking.set(name, match.id);
      return focus && match;
    }
    function write(node, text) {
      if (node.textContent !== text) node.textContent = text;
    }
    function paintStatus() {
      const send = deliveries.get(name), front = foreground();
      const top = last(turns);
      const pending = top?.status === 'pending';
      const newer = top && top !== selected && top.status === 'answered';
      const stage = top?.plan ? top.plan.done+'/'+top.plan.total+'단계 완료' : '';
      scroll.hidden = front;
      banner.hidden = !send && !(pending && top !== selected) && !newer;
      banner.classList.toggle('rd-delivery', front);
      let title = '', when = '', text = '', info = '';
      if (send) {
        title = send.state;
        text = send.text;
        when = date(send.at);
        info = send.hint || '';
      } else if (!banner.hidden) {
        title = newer ? '더 최근에 도착한 답변이 있습니다.' : '접수됨 · 진행 중 ' + top.number;
        const request = last(top.requests);
        when = date(request.time);
        text = isFollowup(top) ? prompt(top) : request.text;
        if (pending) info = [stage, top.progress?.step, top.progress?.text].filter(Boolean).join(' · ');
      }
      write(get('[data-delivery]'), title);
      write(banner.querySelector('time'), when);
      write(get('[data-sent-prompt]'), text);
      write(get('[data-sent-info]'), info);
      dismissSend.hidden = !send;
      write(dismissSend, front ? '이전 결과 보기' : '닫기');
      jumpLive.hidden = !!send;
      write(jumpLive, newer ? '답변 보기' : '요청 보기');

      progress.hidden = !pending || top !== selected || front;
      if (progress.hidden) return;
      const plan = get('[data-plan]');
      plan.hidden = !stage;
      if (stage) {
        plan.querySelector('progress').max = top.plan.total;
        plan.querySelector('progress').value = top.plan.done;
        write(plan.querySelector('b'), stage);
      }
      const at = date(top.progress?.time);
      write(progress.querySelector('time'), at ? at + ' 업데이트' : '');
      write(get('[data-step]'), top.progress?.step || '');
      write(get('[data-update]'), top.progress?.text || '');
    }
    dismissSend.onclick = () => {
      const send = deliveries.get(name);
      if (send?.front) send.front = false;
      else deliveries.delete(name);
      paintStatus();
      paintActions();
      paintDock();
    };
    jumpLive.onclick = () => {
      if (mode === 'questions') sidebar.close(false);
      const top = last(turns);
      tracking.set(name, top.id);
      choose(top, true);
    };

    function expanded(on) {
      full.hidden = !on;
      current.setAttribute('aria-expanded', String(on));
    }
    function focusedTurn() {
      return selected || onscreen || last(turns);
    }
    function choicesChanged(batch, dialogTitle) {
      const count = batch.length + (dialogTitle ? 1 : 0);
      inbox.hidden = !count;
      inbox.textContent = count || '';
      const title = dialogTitle || batch[0]?.title;
      openChoices.title = get('#ctb-tab-choices').title + (title ? ' · '+title : '');
      paintDock();
    }
    function paintDock() {
      const turn = focusedTurn();
      dock.hidden = !turn && reader.hidden && inbox.hidden;
      toggle.hidden = !turn && reader.hidden;
      navigation.hidden = !turn || reader.hidden;
      openQuestions.hidden = !turn;
      openQuestions.disabled = panelQuestion.disabled = foreground();
      openRequests.title = '요청 목록 (' + consoleView.requestShortcut + ') · 전체 ' + countRequests(turns) + '건';
      openRequests.setAttribute('aria-expanded', String(mode === 'requests'));
      openChoices.setAttribute('aria-expanded', String(mode === 'choices'));
      openArtifacts.setAttribute('aria-expanded', String(mode === 'artifacts'));
      openQuestions.setAttribute('aria-expanded', String(mode === 'questions'));
      panelQuestion.hidden = !turn || (mode !== 'artifacts' && mode !== 'requests');
      current.hidden = !turn || !reader.hidden;
      prev.hidden = next.hidden = latest.hidden = reader.hidden;
      toggle.classList.toggle('rd-command', commandReady || !!terminalPlace);
      if (terminalPlace || commandReady) {
        toggle.textContent = reader.hidden ? '보던 답변' : '실행 결과';
        toggle.title = reader.hidden ? '보던 답변으로 돌아가기' : '터미널에서 명령 실행 결과 보기';
      } else {
        toggle.textContent = reader.hidden ? '결과만' : '전체 보기';
        toggle.title = reader.hidden ? '요청과 최종 답변만 보기' : '터미널 전체 보기';
      }
      toggle.title += ' (Ctrl+Shift+,)';
      toggle.setAttribute('aria-pressed', String(!reader.hidden));
      if (!turn) return;
      const visible = !selected && turn === onscreen && visiblePrompt;
      current.querySelector('b').textContent = isFollowup(turn) ? '후속 답변' : '내 요청';
      current.querySelector('span').textContent = isFollowup(turn) ? date(turn.finished) : flat(visible || last(turn.requests).text);
      full.textContent = prompt(turn);
      const label = turn.status === 'answered' ? '이 결과에 질문' : '이 요청에 질문';
      openQuestions.querySelector('span').textContent = panelQuestion.querySelector('span').textContent = label;
      openQuestions.title = label + ' (' + consoleView.questionShortcut + ') · 선택한 부분을 인용할 수 있습니다';
      panelQuestion.querySelector('small').textContent = turn.number;
      panelQuestion.title = label + ' (' + consoleView.questionShortcut + ') · ' + flat(prompt(turn)).slice(0, 100);
    }
    // Viewing a result and selecting rows to copy are independent. Keep the
    // range anchor stable even when polling replaces the DOM or the order flips.
    function cancelCopy() {
      copying?.abort();
      copying = null;
      copyTurns.disabled = false;
    }
    function updateSelection() {
      cancelCopy();
      selection.hidden = !picked.size;
      copyStatus.textContent = picked.size ? picked.size + '개 선택' : '';
      for (const box of list.querySelectorAll('[data-select-turn]')) box.checked = picked.has(box.dataset.selectTurn);
    }
    function clearSelection() {
      if (!picked.size) return false;
      if (selection.contains(document.activeElement)) list.querySelector(':checked')?.focus({preventScroll:true});
      picked.clear();
      anchor = null;
      updateSelection();
      return true;
    }
    function pick(e, rows, turn) {
      if (e.shiftKey) {
        const from = rows.findIndex(t => t.id === (anchor || focusedTurn()?.id));
        const to = rows.indexOf(turn);
        const start = from < 0 ? to : from;
        anchor = rows[start].id;
        if (!e.ctrlKey && !e.metaKey) picked.clear();
        for (const t of rows.slice(Math.min(start,to), Math.max(start,to)+1)) picked.add(t.id);
      } else {
        anchor = turn.id;
        if (picked.has(turn.id)) picked.delete(turn.id);
        else picked.add(turn.id);
      }
      updateSelection();
    }
    async function copySelection() {
      if (copying || !picked.size || mode !== 'requests') return;
      const job = copying = new AbortController();
      const valid = () => copying === job && mode === 'requests' && !!control.token({silent:true});
      // The transcript is chronological even when the list shows newest first.
      const rows = turns.filter(t => picked.has(t.id));
      copyTurns.disabled = true;
      copyStatus.textContent = '복사 중…';
      try {
        const text = request('?copy=' + rows.map(t => t.id).join(','), null, job).then(data => {
          if (!valid() || rows.some(t => !turns.some(now => now.id === t.id && now.version === t.version))) {
            throw new Error('기록 변경 · 다시 복사하세요.');
          }
          return rows.map(t => formatPair(t, data.answers?.[t.id])).join('\n\n---\n\n');
        });
        const ok = await consoleView.writePlain(text, valid);
        if (valid()) copyStatus.textContent = ok ? rows.length + '개 복사됨' : '복사 권한을 확인하세요.';
      } catch (err) {
        if (valid()) copyStatus.textContent = err.message || '복사 실패 · 다시 시도하세요.';
      } finally {
        if (copying === job) cancelCopy();
      }
    }
    copyTurns.onclick = copySelection;
    get('[data-clear-turns]').onclick = clearSelection;
    list.addEventListener('keydown', e => {
      if (!picked.size || e.defaultPrevented || e.isComposing || e.keyCode === 229 || e.altKey || e.shiftKey) return;
      if ((e.ctrlKey || e.metaKey) && (e.code === 'KeyC' || e.key === 'c') && window.getSelection()?.isCollapsed) {
        e.preventDefault();
        if (!e.repeat) copySelection();
      }
    });
    function showHistory() {
      const visible = mode === 'requests' || mode === 'questions';
      empty.hidden = !visible || !!turns.length;
      requests.hidden = mode !== 'requests' || !turns.length;
      ask.hidden = mode !== 'questions' || !turns.length;
      if (!empty.hidden) {
        empty.querySelector('p').textContent = message || '이 세션에 기록된 요청이 아직 없습니다.';
        get('[data-retry]').textContent = control.token({silent:true}) ? '새로고침' : '제어 토큰 입력';
      }
      if (requests.hidden) return;
      const human = turns.filter(t => !isFollowup(t));
      const total = countRequests(human), extra = turns.length - human.length;
      const completed = countRequests(human.filter(t => t.status === 'answered'));
      get('[data-history-count]').textContent = (total ? '답변 도착 ' + completed + ' / ' + total + '건' : '') +
        (extra ? (total ? ' · ' : '') + '후속 답변 ' + extra + '건' : '');
      get('[data-percent]').textContent = total ? Math.round(100 * completed / total) + '%' : '';
      requests.querySelector('progress').hidden = !total;
      requests.querySelector('progress').max = total || 1;
      requests.querySelector('progress').value = completed;
      const keyword = search.value.toLowerCase().trim();
      const matches = turns.filter(t => !keyword || prompt(t).toLowerCase().includes(keyword));
      const fits = (t,key) => key === 'all' || (key === 'attention' ?
        ['stopped','incomplete'].includes(t.status) : t.status === key);
      requests.querySelectorAll('[data-status]').forEach(btn => {
        const key = btn.dataset.status;
        const count = countRequests(matches.filter(t => fits(t,key)));
        btn.textContent = ({all:'전체', attention:'확인 필요'}[key] || labels[key]) + ' ' + count;
        btn.setAttribute('aria-pressed', String(filter === key));
      });
      const note = get('[data-history-note]');
      note.textContent = message || (limited ? '최근 기록만 표시합니다.' : '');
      note.hidden = !note.textContent;
      const rows = matches.filter(t => fits(t,filter));
      if (newest) rows.reverse();
      const visibleIds = new Set(rows.map(t => t.id));
      if (!visibleIds.has(anchor)) anchor = null;
      const before = picked.size;
      for (const id of picked) if (!visibleIds.has(id)) picked.delete(id);
      if (before !== picked.size) updateSelection();
      const content = document.createDocumentFragment();
      const active = document.activeElement.dataset;
      const top = list.scrollTop;
      let restore;
      for (const t of rows) {
        const entry = el('div', '', 'rd-entry'), label = el('label'), box = el('input');
        box.type = 'checkbox';
        box.dataset.selectTurn = t.id;
        box.checked = picked.has(t.id);
        box.setAttribute('aria-label', '요청 ' + t.number + ' 및 답변 복사 선택');
        label.title = 'Shift+클릭으로 범위 선택 · Ctrl+클릭으로 개별 선택 · Ctrl+C로 복사';
        box.onclick = e => pick(e, rows, t);
        label.appendChild(box);
        const row = el('button');
        row.dataset.turn = t.id;
        if (active.turn === t.id) restore = row;
        if (active.selectTurn === t.id) restore = box;
        row.setAttribute('aria-current', String(t === focusedTurn()));
        const meta = el('span','','rd-meta');
        meta.append(el('span', t.number + ' · ' + date(t.requests[0].time)), el('b',labels[t.status],t.status));
        row.append(meta, el('span', isFollowup(t) ? prompt(t) : t.requests.map(r => flat(r.text)).join(' / '), 'rd-preview'));
        if (t.plan) row.append(el('div', '계획 단계 ' + t.plan.done + '/' + t.plan.total + ' 완료', 'rd-stage'));
        row.onclick = e => {
          if (e.ctrlKey || e.metaKey || e.shiftKey) return pick(e, rows, t);
          clearSelection();
          anchor = t.id;
          choose(t);
          if (sidebar.covers()) { sidebar.close(); toggle.focus({preventScroll:true}); }
        };
        const thread = t.conversation;
        if (thread?.count || thread?.archived) {
          const wrap = el('div', '', 'rd-thread');
          const link = el('button', thread.count ? '문답 ' + thread.count + '개' : '보관한 문답 ' + thread.archived + '개');
          link.dataset.openThread = t.id;
          link.setAttribute('aria-label', '요청 ' + t.number + ' · ' + link.textContent + ' 열기');
          if (active.openThread === t.id) restore = link;
          link.onclick = () => openThread(t);
          wrap.append(row, link);
          entry.append(label, wrap);
        } else entry.append(label, row);
        content.appendChild(entry);
      }
      if (!rows.length) {
        const none = el('div','조건에 맞는 요청이 없습니다.','rd-no-match');
        if (keyword) {
          const find = el('button','이 검색어로 문답 찾기');
          find.dataset.findInQuestions = '';
          find.onclick = () => finder.open(name, search.value.trim());
          none.append(find);
        }
        content.append(none);
      }
      list.replaceChildren(content);
      list.scrollTop = top;
      if (restore) restore.focus({preventScroll:true});
    }

    function tailChanged() {
      mapLines();
      // A changed Claude pane is a hint to recheck its authenticated log.
      // Never parse an answer from terminal text or interrupt a faster send poll.
      if (name?.startsWith('claude_') && !reader.hidden && revision && !deliveries.has(name)
          && Date.now() - lastCheck >= 1000) refresh();
    }

    // Match prompt markers from the end. Identical requests can appear more
    // than once. Ignore the live input box and unrelated terminal text.
    function mapLines() {
      lines = [];
      if (!turns.length) return;
      const source = submitted();
      // Rendered math and visualizations are siblings, so a child index
      // is not a terminal line number. Keep the actual line nodes.
      const nodes = tail.querySelectorAll('[data-line]');
      const prompts = turns.flatMap(t => t.requests.map(r => ({turn:t, raw:r.text, text:recorded(r.text)})));
      let before = prompts.length;
      for (let i = source.length - 1; i >= 0 && before; i--) {
        const {line, text} = source[i], key = compact(text);
        if (!key) continue;
        for (let j = before - 1; j >= 0; j--) {
          const p = prompts[j];
          if (p.text === key || (key.length >= 6 && p.text.startsWith(key))) {
            lines.push({node:nodes[line], turn:p.turn, text:p.raw});
            before = j;
            break;
          }
        }
      }
      position();
    }
    function position() {
      if (raf || !name || !reader.hidden || !turns.length) return;
      raf = requestAnimationFrame(() => {
        raf = null;
        if (!reader.hidden || !turns.length) return;
        let match;
        if (tail.scrollHeight - tail.scrollTop - tail.clientHeight > 6) {
          const top = tail.getBoundingClientRect().top + Math.min(consoleView.promptHead + 2, tail.clientHeight);
          match = lines.find(entry => entry.node && entry.node.getBoundingClientRect().top <= top);
        }
        const visible = match && match.turn;
        if (onscreen === visible && visiblePrompt === (match && match.text)) return;
        onscreen = visible;
        visiblePrompt = match && match.text;
        paintDock();
        if (!requests.hidden) showHistory();
      });
    }
    tail.addEventListener('scroll', position, {passive:true});

    function visibleAnswer() {
      return !reader.hidden && !foreground() && selected && selected.status === 'answered' && detail?.answer &&
        detail.id === selected.id && detail.version === selected.version ? detail : null;
    }
    async function reloadAnswerFiles(item, button) {
      const before = visibleAnswer();
      if (!before || before.id !== item.turn) return;
      const data = await request('/' + before.id);
      if (before !== visibleAnswer() || !button.isConnected) return;
      if (data.id !== before.id || data.version !== before.version || data.question_session !== before.question_session) {
        await refresh(true);
        return;
      }
      // The final text is unchanged. Update its links in place without
      // reloading a draft or opening a newly replaced file automatically.
      if (mode === 'artifacts' && !answers.contains(button)) sidebar.close(false);
      const links = () => [...answers.querySelectorAll('.rd-file,[data-file-reason]')];
      const index = links().findIndex(b => (b.dataset.openArtifact || b.dataset.downloadArtifact) === item.id);
      detail = data;
      sidebar.answerFiles(data.files);
      answers.querySelector('.rd-prose').replaceWith(prose(data));
      const updated = links()[index];
      if (updated) {
        updated.focus({preventScroll:true});
        updated.scrollIntoView({block:'nearest'});
      }
    }
    let jumpFrame = 0;
    function updateJumps() {
      cancelAnimationFrame(jumpFrame);
      jumpFrame = 0;
      // Exclude the header so showing a button cannot change the threshold.
      const height = scroll.clientHeight;
      // Only the full text says whether it needs folding. Nothing is painted in between.
      original.classList.remove('rd-folded');
      const tall = selected?.status === 'answered' && !original.hidden && height && original.firstElementChild &&
        original.clientHeight - original.firstElementChild.offsetHeight > Math.max(136, Math.min(268, height * .48));
      const folded = !!tall && !unfolded.has(selected.id);
      const long = tall && !folded && visibleAnswer();
      original.classList.toggle('rd-folded', folded);
      fold.hidden = !tall;
      fold.textContent = folded ? '펼치기 ▾' : '접기 ▴';
      fold.title = folded ? '요청 전체 보기' : '요청을 몇 줄만 보기';
      fold.setAttribute('aria-expanded', String(!folded));
      jumpAnswer.hidden = jumpQuestion.hidden = !long;
      // Even a one-line answer should reach the top of the reader.
      answerHeading.parentElement.style.minHeight = long ? Math.max(0, height - 24) + 'px' : '';
    }
    const jumpSize = new ResizeObserver(updateJumps);
    jumpSize.observe(original);
    jumpSize.observe(scroll);
    fold.onclick = () => {
      if (!unfolded.delete(selected.id)) unfolded.add(selected.id);
      scroll.scrollTop = 0;
      updateJumps();
    };
    jumpAnswer.onclick = () => {
      scroll.scrollTop += answerHeading.getBoundingClientRect().top - scroll.getBoundingClientRect().top - 12;
      jumpQuestion.focus({preventScroll:true});
    };
    jumpQuestion.onclick = () => {
      scroll.scrollTop = 0;
      jumpAnswer.focus({preventScroll:true});
    };
    function paintActions() {
      const answer = visibleAnswer();
      const ready = !!answer;
      // Measuring here would lay the page out several times per switch.
      jumpFrame ||= requestAnimationFrame(updateJumps);
      speech?.sync(name, answer);
      get('[data-copy-result]').disabled = !ready;
      answerBtn.disabled = !reader.hidden && !ready;
      answerBtn.title = reader.hidden ? '마지막 답변 복사' : '보고 있는 답변 복사';
      answerBtn.setAttribute('aria-label', answerBtn.title);
    }
    function setReader(enabled) {
      if (enabled === !reader.hidden) return;
      if (enabled) beforeRead();
      reader.hidden = !enabled;
      tailWrap.classList.toggle('rd-covered', enabled);
      tailWrap.parentNode.classList.toggle('rd-active', enabled);
      tail.inert = enabled;
      paintActions();
      expanded(false);
      reflow();
    }
    function showLog() {
      commandReady = false;
      preferReader = false;
      if (deliveries.has(name)) deliveries.get(name).front = false;
      setReader(false);
      if (mode !== 'questions') selected = null;
      follow = false;
      position();
      paintDock();
      showHistory();
    }
    function recentAnswer() {
      const latest = last(turns);
      if (latest && tracking.get(name) === latest.id) return latest;
      return last(turns.filter(t => t.status === 'answered')) || last(turns);
    }
    function choose(turn, auto = false) {
      if (!turn) return;
      terminalPlace = null;
      commandReady = false;
      if (deliveries.has(name)) deliveries.get(name).front = false;
      preferReader = true;
      follow = auto;
      selected = turn;
      setReader(true);
      paintDock();
      showHistory();
      paintReader();
    }
    function move(direction) {
      const index = turns.indexOf(selected);
      if (index >= 0) choose(turns[index + direction]);
    }
    function label(text, when) {
      const line = el('div', text, 'rd-label');
      if (when) line.appendChild(el('time', date(when)));
      return line;
    }
    function paintPosition() {
      if (selected) write(positionLabel, (turns.indexOf(selected) + 1) + ' / ' + turns.length + (unchecked && ' · ' + unchecked));
    }
    function paintReader() {
      if (!selected) return;
      const turn = selected;
      original.hidden = isFollowup(turn);
      answerHeading.firstChild.nodeValue = isFollowup(turn) ? prompt(turn) : '최종 답변';
      const same = detail && detail.id === turn.id && detail.version === turn.version;
      if (!same && detail) {
        detail = null;
        sidebar.answerFiles();
      }
      // Navigate every recorded turn, including one still waiting for a reply.
      const index = turns.indexOf(turn);
      prev.disabled = index <= 0;
      next.disabled = index < 0 || index === turns.length - 1;
      latest.disabled = follow && turn === recentAnswer();
      positionLabel.title = labels[turn.status];
      paintPosition();
      paintActions();
      paintStatus();
      if (mode === 'questions') questions.paint(name, models, turns, turn, detail);
      const key = answerKey(turn);
      if (same || (loading && loading.key === key)) return;
      if (loading) loading.abort();
      answerHeading.hidden = true;
      original.replaceChildren();
      original.classList.remove('rd-folded');
      original.style.setProperty('--rd-lines', {1:3, 2:2}[turn.requests.length] || 1);
      const previous = el('details');
      if (turn.status === 'pending' && turn.requests.length > 1) {
        previous.append(el('summary', '앞선 요청 '+(turn.requests.length-1)+'개'));
      }
      turn.requests.forEach((r,i) => {
        if (r.kind === 'followup') return;
        const older = turn.status === 'pending' && r !== last(turn.requests);
        (older ? previous : original).append(label(i ? '추가 요청' : '내 요청 ' + turn.number, r.time), el('p', r.text.replace(PASTE_MARK, '')));
      });
      if (previous.childElementCount) original.append(previous);
      if (turn.status === 'answered' && !original.hidden) original.firstElementChild?.append(jumpAnswer, fold);
      const note = {pending:'답변을 기다리고 있습니다. 도착하면 여기에 표시됩니다.',
        stopped:'작업이 중단되었습니다.', incomplete:'이 요청의 최종 답변을 확인하지 못했습니다.'};
      answers.replaceChildren(el('div', note[turn.status] || '답변을 불러오는 중…', 'rd-note'));
      get('.rd-scroll').scrollTop = 0;
      // Coming back to a question restores its place after the load, below.
      const saved = !returning && kept.get(name)?.answers.get(key);
      if (saved) {
        showDetail(saved);
        if (mode === 'questions') questions.paint(name, models, turns, turn, detail);
      }
      // The list request in flight brings the latest answer along with it.
      if (saved !== arrived && !(saved && unchecked)) loadDetail(turn, key);
    }
    function showDetail(data) {
      detail = data;
      sidebar.answerFiles(data.files);
      if (data.status === 'answered') {
        answerHeading.querySelector('time').textContent = date(data.finished);
        answerHeading.hidden = false;
        answers.replaceChildren(prose(data));
        window.ctbAnswerUsage(answers, data.usage);
        paintActions();
      } else if (data.last_progress) {
        const {text, step, time} = data.last_progress;
        const update = el('section', '', 'rd-last-progress');
        update.append(label('마지막 진행 상황', time));
        if (step) update.append(el('strong', step));
        if (text) update.append(el('p', text));
        answers.append(update);
      }
    }
    // The answer on screen came from memory. Its text is fixed by the version,
    // but linked files and usage can have changed since.
    function confirmDetail(data) {
      if (!detail || answerKey(detail) !== answerKey(data) || detail === data) return;
      if (JSON.stringify(detail) === JSON.stringify(data)) return;
      const top = scroll.scrollTop;
      answers.querySelector('.rd-last-progress')?.remove();
      showDetail(data);
      scroll.scrollTop = top;
    }
    function settle(data) {
      unchecked = '';
      paintPosition();
      if (!detail || !selected || answerKey(detail) !== answerKey(selected)) return;
      if (data.latest && answerKey(data.latest) === answerKey(detail)) confirmDetail(data.latest);
      else if (!loading) loadDetail(selected, answerKey(selected));
    }
    async function loadDetail(turn, key) {
      const job = loading = new AbortController();
      job.key = key;
      try {
        const data = await request('/' + turn.id, null, job);
        if (job !== loading) return;
        if (data.id !== turn.id || data.version !== turn.version) {
          refresh(true);
          return;
        }
        keepAnswer(data);
        if (detail) confirmDetail(data);
        else showDetail(data);
        if (mode === 'questions') questions.paint(name, models, turns, selected, data);
        if (returning?.id === data.id) {
          if (returning.version === data.version) get('.rd-scroll').scrollTop = returning.top;
          restoreQuestionFocus();
          returning = null;
        }
      } catch (e) {
        if (job !== loading) return;
        if (e.status === 429) {
          setTimeout(() => { if (selected === turn && !detail && !loading) loadDetail(turn, key); }, 1500);
          return;
        }
        if (detail) return;  // Already readable. The next poll reports a lost session.
        const retry = el('button','다시 불러오기');
        retry.onclick = () => refresh(true);
        answers.replaceChildren(el('p', e.message, 'rd-note'),retry);
        if (mode === 'questions') questions.error(e.message);
      } finally {
        if (loading === job) loading = null;
      }
    }
    function openReader() {
      if (onscreen) choose(onscreen);
      else choose(recentAnswer(), true);
    }
    function readView(nextMode) {
      if (mode === 'requests' && nextMode !== 'requests' && copying) updateSelection();
      if (mode === 'requests' && nextMode === 'questions') historyTop = list.scrollTop;
      if (mode === 'questions' && nextMode !== 'questions') {
        returning = null;
        speech?.leaveChat();
        cancelQuestionMic();
      }
      mode = nextMode;
      expanded(false);
      if (mode === 'questions' && turns.length) {
        if (!selected) selected = focusedTurn();
        paintReader();
        if (quote) questions.quote(quote);
      } else if (reader.hidden) selected = null;
      quote = '';
      showHistory();
      if (mode === 'requests' && historyTop != null) {
        list.scrollTop = historyTop;
        historyTop = null;
      }
      paintDock();
    }
    function captureQuote() {
      const selection = window.getSelection();
      quote = selection && !selection.isCollapsed && answers.contains(selection.anchorNode)
        && answers.contains(selection.focusNode) ? selection.toString().trim() : '';
      if (quote.length > 2000) {
        const chars = Array.from(quote);
        if (chars.length <= 2000) return;
        const end = chars.slice(0,2000).join('').length;
        const segments = window.Intl?.Segmenter && new Intl.Segmenter().segment(quote);
        quote = quote.slice(0, segments?.containing(end)?.index ?? end);
      }
    }
    for (const button of [openQuestions, panelQuestion]) {
      button.addEventListener('pointerdown', captureQuote);
      button.onclick = () => sidebar.openQuestion();
    }
    function askQuestion() {
      if (!focusedTurn() || foreground()) return false;
      captureQuote();
      sidebar.openQuestion();
      return true;
    }
    function openThread(turn, entry) {
      choose(turn);
      sidebar.openQuestion();
      if (entry) questions.locate(entry);
    }
    function openExchange(hit) {
      if (hit.session !== name) {
        consoleView.openExchange(hit);
        return;
      }
      const turn = turns.find(t => t.id === hit.turn);
      if (turn) openThread(turn, hit.id);
      else { sidebar.open('requests'); refresh(true); }
    }
    current.onclick = () => expanded(full.hidden);
    document.addEventListener('pointerdown', e => {
      if (!full.hidden && !dock.contains(e.target)) expanded(false);
    });
    function visitTerminal() {
      // Opening a command or an approval does not change the session's default.
      if (!reader.hidden && selected) {
        terminalPlace = {id:selected.id, version:selected.version, top:scroll.scrollTop, follow};
      }
      consoleView.resumeLive(false);
      if (!toggle.hidden) toggle.focus({preventScroll:true});
    }
    toggle.onclick = () => {
      if (commandReady && !reader.hidden) {
        visitTerminal();
      } else if (reader.hidden && terminalPlace) {
        const place = terminalPlace;
        const turn = turns.find(t => t.id === place.id);
        if (!turn) return openReader();
        choose(turn, place.follow && turn === recentAnswer());
        if (turn.version === place.version) scroll.scrollTop = place.top;
      } else if (reader.hidden) {
        fullViews.delete(name);
        openReader();
      } else {
        fullViews.add(name);
        showLog();
      }
    };
    openArtifacts.onclick = () => sidebar.toggleSection('artifacts');
    openRequests.onclick = () => sidebar.toggleSection('requests');
    openChoices.onclick = () => sidebar.toggleSection('choices');
    prev.onclick = () => move(-1);
    next.onclick = () => move(1);
    latest.onclick = () => choose(recentAnswer(), true);
    get('[data-copy-result]').onclick = copyAnswer;
    get('[data-order]').onclick = e => {
      newest = !newest;
      e.currentTarget.textContent = newest ? '최신순 ↓' : '오래된순 ↑';
      showHistory();
      list.scrollTop = 0;
    };
    requests.querySelectorAll('[data-status]').forEach(btn => {
      btn.onclick = () => { filter = btn.dataset.status; showHistory(); list.scrollTop = 0; };
    });
    search.oninput = () => { showHistory(); list.scrollTop = 0; };
    get('[data-history-refresh]').onclick = () => refresh(true);
    get('[data-retry]').onclick = () => { if (control.token()) refresh(true); };

    function reset(covered = false) {
      terminalPlace = null;
      commandReady = false;
      finder.close();
      clearSelection();
      anchor = null;
      handoff?.close(true);
      clearTimeout(timer);
      if (fetching) fetching.abort();
      if (loading) loading.abort();
      fetching = loading = detail = selected = onscreen = visiblePrompt = arrived = null;
      unchecked = '';
      sidebar.answerFiles();
      turns = []; lines = [];
      revision = quote = '';
      follow = false;
      expanded(false);
      original.replaceChildren();
      paintStatus();
      get('[data-update]').textContent = get('[data-step]').textContent = '';
      answerHeading.hidden = true;
      answers.replaceChildren();
      full.textContent = current.querySelector('span').textContent = '';
      list.replaceChildren();
      search.value = '';
      filter = 'all';
      historyTop = null;
      questions.reset();
      if (!covered) setReader(false);
      paintDock();
    }
    function lock() {
      returning = null;
      deliveries.clear();
      tracking.clear();
      kept.clear();
      reset();
      questions.clear();
      message = '요청과 답변을 보려면 이 기기의 제어 토큰이 필요합니다.';
      showHistory();
    }
    function request(suffix, body, job) {
      return api('/api/sessions/' + encodeURIComponent(name) + '/turns' + suffix, body, job);
    }
    async function api(path, body, job = new AbortController()) {
      const token = control.token({silent:true});
      if (!name || !token) { lock(); throw new Error('제어 토큰을 확인하세요.'); }
      const url = control.api(path);
      const options = {cache:'no-store', signal:job.signal, headers:{'X-CTB-Secret':token}};
      if (body) {
        options.method = 'POST';
        options.headers['Content-Type'] = 'application/json';
        options.body = JSON.stringify(body);
      }
      // Allow the server's question deadline plus time to deliver the response.
      const wait = body && path.endsWith('/question') ? Math.max(models.timeouts?.[body.effort] || 120,
                                                                body.mode === 'session' ? models.copy : 0) : 0;
      const timeout = setTimeout(() => job.abort(), (wait + 15) * 1000);
      try {
        const response = await fetch(url, options);
        const data = await response.json().catch(() => ({}));
        if (response.ok) return data;
        if (response.status === 403 && !job.signal.aborted && control.token({silent:true}) === token) {
          control.clear();
          lock();
          sidebar.lock();
        }
        const error = new Error(typeof data.detail === 'string' ? data.detail : '요청을 처리하지 못했습니다.');
        error.status = response.status;
        throw error;
      } catch (e) {
        if (job.signal.aborted) throw new Error('응답 시간이 길어졌습니다. 잠시 후 다시 시도하세요.');
        throw e;
      } finally { clearTimeout(timeout); }
    }
    function apply(data) {
      if (!Array.isArray(data.turns)) throw new Error('요청 기록을 읽을 수 없습니다.');
      models = {session:data.question_session, context:data.question_context, stopped:data.context_stopped || [],
                names:data.models || {}, efforts:data.model_efforts || {}, timeouts:data.effort_timeouts || {},
                copy:data.session_question || 0, copyCodex:!!data.session_question_codex};
      revision = data.revision;
      limited = data.truncated;
      if (!data.turns.length) {
        reset();
        if (returning) { returning = null; sidebar.open('requests', false); }
        showHistory();
        return;
      }
      const first = !turns.length;
      let count = 0, extra = 0;
      turns = data.turns;
      for (const t of turns) {
        if (isFollowup(t)) {
          t.number = '후속 ' + (++extra);
          continue;
        }
        t.number = '#' + (count + 1);
        count += t.requests.length;
        if (t.requests.length > 1) t.number += '–' + count;
      }
      const received = reconcile();
      onscreen = onscreen && turns.find(t => t.id === onscreen.id);
      if (first && returning) {
        selected = turns.find(t => t.id === returning.id);
        if (selected) {
          follow = returning.follow && selected === recentAnswer();
          filter = returning.filter;
          search.value = returning.query;
          historyTop = returning.historyTop;
          newest = returning.newest;
          get('[data-order]').textContent = newest ? '최신순 ↓' : '오래된순 ↑';
        } else {
          // A different transcript must never inherit this session's question.
          returning = null;
          sidebar.open('requests', false);
        }
      }
      if (first && (preferReader || landing?.entry) && !returning) {
        // Only select a result already in this session. A URL never triggers a file read.
        const target = landing && turns.find(t => t.id === landing.id && (landing.entry || t.status === 'answered'));
        const entry = landing?.entry;
        const openChat = target && landing.questions;
        landing = null;
        selected = target || recentAnswer();
        follow = !target && mode !== 'questions';
        setReader(true);
        if (openChat) {
          sidebar.openQuestion();
          if (entry) questions.locate(entry);
        } else if (entry) {
          message = '찾은 문답의 원래 요청이 이 세션에 없습니다.';
          sidebar.open('requests');
        }
      } else if (!first && selected) {
        const match = turns.find(t => t.id === selected.id);
        // A newer answer must not move an open conversation to another
        // request. Just opening and closing it should keep following.
        if (mode === 'questions' && match !== recentAnswer()) follow = false;
        if (!match && !follow) {
          // A resumed thread or an expired request must never silently
          // retarget a question or carry a draft into its replacement.
          questions.reset();
          selected = detail = null;
          sidebar.answerFiles();
          setReader(false);
          if (mode === 'questions') sidebar.open('requests');
        } else selected = follow ? recentAnswer() : match;
      }
      if (received && mode !== 'questions') {
        // Both the receipt and subsequent final replies can land in a single poll.
        selected = turns.slice(turns.indexOf(received) + 1).every(isFollowup) ? last(turns) : received;
        follow = selected === last(turns);
        setReader(true);
      }
      if (!selected && mode === 'questions') selected = focusedTurn();
      if (selected) paintReader();
      paintDock();
      showHistory();
      if (first && returning) {
        questions.restore(returning.chat);
        restoreQuestionFocus();
      }
      mapLines();
      if (first) reflow();
    }
    async function refresh(force=false) {
      if (!name || document.hidden || (fetching && !force)) return;
      if (!control.token({silent:true})) return lock();
      lastCheck = Date.now();
      clearTimeout(timer);
      if (fetching) fetching.abort();
      const job = fetching = new AbortController();
      let delay = 5000;
      try {
        // Opening a session asks for its answer too, instead of waiting for
        // the list before requesting it.
        const query = [];
        if (revision && !force) query.push('since=' + encodeURIComponent(revision));
        if (!turns.length || unchecked) query.push('latest=1');
        const data = await request(query.length ? '?' + query.join('&') : '', null, job);
        if (fetching !== job) return;
        message = '';
        if (Array.isArray(data.turns)) keep(name, data);
        if (data.latest) keepAnswer(arrived = data.latest);
        const checking = !!unchecked;
        if (!data.unchanged) apply(data);
        if (checking) settle(data);
        arrived = null;
        const send = deliveries.get(name);
        if (send) {
          const age = Date.now()-send.at;
          if (age < 12000) delay = age < 2500 ? 400 : 1500;
          else if (!send.hint && send.state !== '전송 중') {
            send.state = '접수 미확인';
            send.hint = '아직 요청 기록이 없습니다. 전체 보기에서 터미널을 확인하세요.';
            paintStatus();
          }
        } else if (last(turns)?.status === 'pending' && !reader.hidden) delay = 2500;
      } catch (e) {
        if (fetching !== job) return;
        if (e.status === 429) {
          // Nothing is wrong with the session. Keep whatever is on screen.
          delay = 1500;
        } else {
          if (e.status === 404 || e.status === 409) kept.delete(name);
          if (!turns.length || e.status === 404 || e.status === 409 || e.status === 503) reset();
          message = e.message;
          revision = '';
          if (unchecked) unchecked = '최신 확인 실패';
          paintPosition();
          showHistory();
          delay = 10000;
        }
      } finally {
        if (fetching === job || !fetching) {
          fetching = null;
          if (name && !document.hidden && control.token({silent:true})) {
            clearTimeout(timer);
            timer = setTimeout(refresh, delay);
          }
        }
      }
    }
    function questionPosition() {
      if (mode !== 'questions') return null;
      if (!selected) return returning;
      return {id:selected.id, version:selected.version, follow, top:get('.rd-scroll').scrollTop,
              query:search.value, filter, historyTop, newest, chat:questions.position()};
    }
    function restoreQuestionFocus() {
      // The back button holds focus only while this question is loading.
      // A user who moved to another control in the meantime takes priority.
      if (returning.focus && document.activeElement === get('[data-panel-back]') && !consoleView.blocked()) {
        ask.querySelector('textarea:enabled')?.focus({preventScroll:true});
      }
    }
    function bind(nextName, place, hit) {
      if (nextName === name) return;
      name = nextName;
      const query = new URLSearchParams(window.location.search);
      landing = query.get('session') === name && query.get('turn')
        ? {id:query.get('turn'), questions:query.get('view') === 'questions'} : null;
      if (hit && hit.session === name) landing = {id:hit.turn, questions:true, entry:hit.id};
      returning = place;
      const saved = !place && !landing && control.token({silent:true}) && kept.get(name)?.data;
      const ready = !!saved?.turns?.length;
      preferReader = !fullViews.has(name);
      // The next answer replaces this one at once, so leave the reader up.
      reset(ready && preferReader);
      if (ready) {
        message = '';
        unchecked = '갱신 중';
        apply(saved);
        refresh();
        return;
      }
      message = '요청을 불러오는 중…';
      if (name && preferReader && control.token({silent:true})) {
        // Cover even a cached terminal immediately. Leave the toggle usable
        // if the first history request takes a while.
        original.hidden = true;
        paintStatus();
        answers.replaceChildren(el('div', message, 'rd-note'));
        setReader(true);
        paintDock();
      }
      showHistory();
      if (name) refresh();
    }
    document.addEventListener('visibilitychange', () => {
      clearTimeout(timer);
      if (name && !document.hidden) refresh();
    });
    function escape() {
      if (!full.hidden) { expanded(false); return true; }
      if (reader.hidden) return false;
      showLog();
      return true;
    }
    function stepAnswer(direction) {
      // An empty loading screen has no answer navigation yet.
      if (reader.hidden || !selected) return false;
      // Even at either end, keep this shortcut in the current session.
      if (!reader.closest('[inert]')) (direction < 0 ? prev : next).click();
      return true;
    }
    function toggleReader() {
      if (!name || dock.hidden || toggle.hidden) return false;
      if (sidebar.covers()) sidebar.close(false);
      toggle.click();
      return true;
    }
    return {bind, readView, lock, refresh, reloadAnswerFiles, escape, clearSelection, stepAnswer, showLog, mapLines:tailChanged, renderProse, visibleAnswer, askQuestion,
      questionPosition, choicesChanged, visitTerminal, toggleReader, beginPrompt, menuReceived, findQuestions, closeHandoff:() => handoff?.close(),
      questionPending:() => mode === 'questions' && questions.pending(),
      mainModel:questions.mainModel,
      listen:() => speech?.toggle(), pauseSpeech:() => speech?.pause(),
      ownsKeys: () => reader.contains(document.activeElement) || dock.contains(document.activeElement)};
  };
})();
