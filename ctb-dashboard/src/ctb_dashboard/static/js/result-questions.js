/* Saved replies belong to an exact session and turn. A draft, the selection
 * and in-flight UI state stay in this page, even while another tab is active. */
(function () {
  'use strict';

  window.ctbQuestions = function (panel, {choose, request, refresh, prose, el, labels, flat, prompt, date, speech,
                                          cancelQuestionMic, noteDraft, noteSend, handoff}) {
    const get = s => panel.querySelector(s);
    const target = get('[data-question-target]'), model = get('[data-model]');
    const effort = get('[data-effort]'), followModel = get('[data-follow-model]');
    const providers = [...panel.querySelectorAll('[data-provider]')];
    const box = get('textarea'), send = get('[data-ask-send]'), chat = get('[data-chat]');
    const hint = el('p', '', 'rd-chat-hint');
    const quote = get('[data-quote]'), include = get('[data-include]');
    const review = get('[data-review-change]');
    const archive = get('[data-clear-chat]'), recover = get('[data-restore-chat]');
    const count = get('[data-chat-count]'), download = get('[data-export-chat]');
    const transfer = get('[data-handoff]'), resume = get('[data-resume]');
    transfer.hidden = !handoff;
    const status = get('[data-ask-status]'), scope = get('[data-scope]'), material = get('[data-material]');
    const title = agent => agent === 'codex' ? 'Codex' : 'Claude';
    const chats = new Map();
    let active, turn, detail, available, main = {};
    const context = window.ctbQuestionContext(panel, {request, el, date, title, buttons, preview, setQuote});
    const disclosure = get('[data-context-preview]');
    const prefix = 'ctb.question.draft.', settings = 'ctb.question.settings.';
    // Only model choices cross tabs. Drafts, excerpts, and consent never do.
    const preference = 'ctb.question.model.', memory = new Map();
    const providerOf = c => c.name.split('_')[0];
    function saved(c) {
      try {
        const raw = localStorage.getItem(c.preference);
        if (raw) {
          const value = JSON.parse(raw);
          if (value && typeof value === 'object' && !Array.isArray(value)) return value;
        }
      } catch (_) {}
      return memory.get(c.preference) || {};
    }
    function remember(c) {
      const value = saved(c);
      value.provider = c.follow ? '' : c.provider;
      if (!c.follow) value[c.provider] = {model:c.model, effort:c.effort};
      value.light = c.light;
      memory.set(c.preference, value);
      try { localStorage.setItem(c.preference, JSON.stringify(value)); } catch (_) {}
    }
    function chooseProvider(c, provider, preset) {
      if (c.provider !== provider && c.items.slice(-3).some(x => x.provider !== provider)) c.include = false;
      c.provider = provider;
      const choice = preset || (main.name === c.name && main.provider === provider ? main : {});
      c.model = choice.model || '';
      c.effort = choice.effort || '';
    }
    function mainModel(name, data, loading = false) {
      const next = {name, loading, provider:data?.provider, model:data?.current, effort:data?.effort};
      if (Object.keys(next).every(k => next[k] === main[k])) return;
      main = next;
      if (active && active.name === name && !active.pending && !panel.hidden) options();
    }
    function waiting() {
      return active.follow && main.name === active.name && main.loading;
    }
    // Ask in a read-only copy of the session's own conversation, or only about this result.
    const copies = c => !!available.copy && c.provider === providerOf(c) && (c.provider === 'claude' || available.copyCodex);
    function restoreModel(c) {
      c.light = saved(c).light === true;
      if (c.draft || c.interrupted || c.pending) return;
      const value = saved(c);
      c.follow = !['codex','claude'].includes(value.provider);
      if (!c.follow) chooseProvider(c, value.provider, value[value.provider]);
      // Tabs opened before session-level preferences kept a per-turn choice.
      if (value.provider === undefined) {
        try {
          const legacy = JSON.parse(sessionStorage.getItem(settings + c.key));
          if (legacy && ['claude','codex'].includes(legacy.provider) &&
              (legacy.provider !== providerOf(c) || legacy.model || legacy.effort)) {
            c.follow = false;
            chooseProvider(c, legacy.provider, legacy);
            remember(c);
          }
        } catch (_) {}
      }
    }
    function saveDraft(c) {
      try {
        if (!c.draft) return sessionStorage.removeItem(prefix + c.key);
        const {draft, version, provider, model, effort, excerpt, interrupted, follow} = c;
        sessionStorage.setItem(prefix + c.key, JSON.stringify({draft, version, provider, model, effort, excerpt, interrupted, follow}));
      } catch (_) { /* this page still holds the draft */ }
    }
    function readDraft(c) {
      try {
        const draft = JSON.parse(sessionStorage.getItem(prefix + c.key));
        if (!draft || !['codex','claude'].includes(draft.provider)) return;
        c.follow = draft.follow ?? (draft.provider === providerOf(c) && !draft.model && !draft.effort);
        c.provider = draft.provider;
        c.model = draft.model;
        c.effort = draft.effort || '';
        if (typeof draft.draft !== 'string') return;
        c.draft = draft.draft;
        c.version = draft.version;
        c.excerpt = typeof draft.excerpt === 'string' ? Array.from(draft.excerpt).slice(0,2000).join('') : '';
        c.interrupted = draft.interrupted;
        c.include = false;
      } catch (_) {}
    }
    function clear() {
      chats.clear();
      memory.clear();
      main = {};
      try {
        for (const key of Object.keys(localStorage)) {
          if (key.startsWith(preference)) localStorage.removeItem(key);
        }
      } catch (_) {}
      try {
        for (const key of Object.keys(sessionStorage)) {
          if (key.startsWith(prefix) || key.startsWith(settings)) sessionStorage.removeItem(key);
        }
      } catch (_) {}
    }

    function reset() {
      cancelQuestionMic();
      context.leave();
      active = turn = detail = null;
      box.value = material.textContent = status.textContent = scope.textContent = '';
      box.disabled = send.disabled = true;
      chat.replaceChildren();
      count.textContent = '';
      archive.hidden = recover.hidden = download.hidden = true;
      quote.querySelector('span').textContent = '';
      quote.hidden = true;
      target.replaceChildren();
      disclosure.open = false;
    }
    function position() {
      return {
        selection:[box.selectionStart, box.selectionEnd, box.selectionDirection],
        scroll:box.scrollTop, expanded:disclosure.open,
        chat:chat.scrollTop + chat.clientHeight >= chat.scrollHeight - 2 ? null : chat.scrollTop,
      };
    }
    function restore(place) {
      disclosure.open = place.expanded;
      box.setSelectionRange(...place.selection);
      box.scrollTop = place.scroll;
      if (active.loading && !active.items.length) active.restoreTop = place.chat;
      chat.scrollTop = place.chat ?? chat.scrollHeight;
    }
    function history() {
      return active.include ? active.items.slice(-3).map(pair => ({
        question:pair.question, answer:pair.answer.slice(0,6000)
      })) : [];
    }
    function preview() {
      if (!active) return;
      quote.hidden = !active.excerpt;
      quote.querySelector('span').textContent = active.excerpt ? '인용 · ' + flat(active.excerpt) : '';
      if (!detail) {
        scope.textContent = '· 확인 중';
        material.textContent = '';
        return;
      }
      if (available.context) {
        context.refresh(active);
        return;
      }
      const source = detail.context;
      const texts = ['내 요청\n' + source.request];
      let summary = source.answer ? '요청·답변' : '요청만';
      if (source.answer) texts.push('최종 답변\n' + source.answer);
      if (active.excerpt) {
        texts.push('선택한 부분\n' + active.excerpt);
        summary += ' + 인용';
      }
      const prior = history();
      if (prior.length) summary += ' + 문답 ' + prior.length + '개';
      prior.forEach(p => texts.push('이전 질문\n' + p.question + '\n\n답변\n' + p.answer));
      scope.textContent = '· ' + summary + (source.shortened ? ' · 일부 생략' : '');
      material.textContent = texts.join('\n\n');
    }
    function buttons() {
      if (!active.draft) active.version = turn.version;
      review.hidden = !detail || active.pending || active.version === turn.version;
      box.disabled = !detail && !active.draft;
      box.readOnly = !!active.pending;
      get('[data-question-mic]').disabled = box.disabled || box.readOnly;
      const over = box.value.length > 3000 && Array.from(box.value).length > 3000;
      send.disabled = over || !detail || waiting() || !!active.pending || !!active.loading || !review.hidden || !box.value.trim();
      if (available.context && context.blocked(active)) send.disabled = true;
      send.textContent = active.pending ? '답변 대기 중' : '질문 보내기';
      providers.forEach(b => { b.disabled = !!active.pending; });
      followModel.disabled = model.disabled = effort.disabled = !!active.pending;
      archive.disabled = recover.disabled = download.disabled = include.disabled = transfer.disabled = resume.disabled =
        !!active.pending || !!active.loading || !detail;
      const unsaved = active.items.some(pair => pair.saved === false);
      if (unsaved) archive.disabled = true;
      status.textContent = (over && '질문이 3,000자를 넘습니다. 초안은 유지됩니다. 내용을 줄여 주세요.') || active.error || active.historyError || (unsaved ? '서버에 저장하지 못한 문답이 있습니다. 닫기 전에 내보내세요.' :
        active.interrupted && !active.pending ? '이전 전송의 답변을 확인 중입니다. 다시 보내기 전에 문답을 확인하세요.' : '');
      if (active.interrupted?.id && !active.pending) {
        const check = el('button','전송 상태 확인');
        check.disabled = !!active.checking || active.loading;
        check.onclick = () => checkStatus(active);
        status.append(' ', check);
      }
      if (active.historyError && !active.pending && !active.loading) {
        const retry = el('button', '문답 다시 불러오기');
        retry.dataset.retryQuestions = '';
        retry.onclick = () => loadPage('sync');
        status.append(' ', retry);
      }
      status.hidden = !status.textContent;
      const total = Math.max(active.summary?.count || 0, active.items.length);
      const archived = active.summary?.archived || active.localArchive?.length || 0;
      count.textContent = active.loading ? '불러오는 중…' : total ? '문답 ' + total + '개' :
        archived ? '보관한 문답 ' + archived + '개' : '';
      archive.hidden = download.hidden = !active.items.length;
      recover.hidden = !archived;
      recover.textContent = '복원' + (total ? ' ' + archived : '');
    }
    function options() {
      if (active.follow && !active.pending && !active.interrupted) chooseProvider(active, providerOf(active));
      followModel.setAttribute('aria-pressed', String(active.follow));
      followModel.title = active.follow ? '메인 모델과 강도를 따르는 중 · 누르면 현재 설정 고정'
        : '이 세션의 질문을 메인 모델과 강도에 다시 맞추기';
      providers.forEach(b => b.setAttribute('aria-pressed', String(b.dataset.provider === active.provider)));
      const choices = available.names[active.provider] || [];
      model.replaceChildren(new Option(waiting() ? '메인 확인 중…' : '기본 모델', ''));
      for (const name of choices) model.add(new Option(name, name));
      if (!choices.includes(active.model)) active.model = '';
      model.value = active.model;
      model.title = model.selectedOptions[0].text + (active.follow ? ' · 메인 연동' : ' · 이 세션의 질문 설정');
      const levels = available.efforts[active.provider]?.[active.model] || [];
      effort.hidden = !levels.length;
      effort.replaceChildren(new Option('기본 강도', ''), ...levels.map(level => new Option(level, level)));
      if (!levels.includes(active.effort)) active.effort = '';
      effort.value = active.effort;
      const n = Math.min(3, active.items.length);
      const copy = copies(active);
      get('.rd-send-tools').hidden = !n && !available.context && !copy;
      resume.parentNode.hidden = !copy;
      resume.checked = !active.light;
      include.parentNode.hidden = !n && !available.context;
      transfer.hidden = !n || !handoff;
      include.checked = active.include;
      get('.rd-send-tools label span').textContent = available.context ? '문답 포함' : '최근 문답 ' + n + '개 포함';
      context.activate(active, turn.version, available.context, available.stopped?.includes(active.provider) || false);
      const timeout = available.timeouts[active.effort];
      get('[data-ask-hint]').textContent = copy && !active.light && !waiting()
        ? '세션의 대화를 복사해 이어서 묻습니다. 파일은 읽기만 하며 본 작업에는 전송되지 않습니다. 최대 ' +
          Math.max(timeout || 0, available.copy) / 60 + '분'
        : active.follow && !active.model
        ? (waiting() ? '메인 세션의 모델을 확인하고 있습니다.' : '메인 모델을 확인할 수 없어 기본 모델을 사용합니다.')
        : timeout
        ? title(active.provider) + ' · 본 작업과 별개로 답변 한 건을 받습니다. 최대 ' + timeout / 60 + '분'
        : title(active.provider) + '와 별도로 대화합니다. 본 작업에는 전송되지 않습니다.';
      preview();
      buttons();
    }
    function draw(scroll) {
      if (active.viewVersion && active.viewVersion !== turn.version) active.include = false;
      active.viewVersion = turn.version;
      context.activate(active, turn.version, available.context, available.stopped?.includes(active.provider) || false);
      speech?.leaveChat();
      const content = document.createDocumentFragment();
      if (active.older) {
        const more = el('button','이전 문답 더 보기');
        more.dataset.olderQuestions = '';
        more.onclick = () => loadPage('older');
        content.append(more);
      }
      for (const pair of active.items) {
        const label = [title(pair.provider), pair.model, pair.effort, pair.imported ? '복구한 문답' : date(pair.created)];
        if (pair.version && pair.version !== turn.version) label.push('이전 버전');
        const meta = el('div',label.filter(Boolean).join(' · '),'rd-meta');
        if (pair.excerpt) content.append(el('blockquote', pair.excerpt));
        if (speech) {
          const listen = el('button', '답변 듣기');
          listen.setAttribute('data-speak-reply', '');
          listen.onclick = () => {
            error('');
            speech.readReply(pair, listen, error);
          };
          meta.appendChild(listen);
        }
        const question = el('div',pair.question,'rd-chat-question');
        if (pair.id) question.dataset.exchange = pair.id;
        const answer = prose(pair);
        content.append(question, meta, answer);
        if (available.context) content.append(context.decorate(active, pair, answer));
      }
      if (active.pending) {
        content.append(el('div',active.pending,'rd-chat-question'),
          el('p',title(active.provider) + '에서 답변을 작성하고 있습니다…','rd-chat-hint'));
      } else if (!active.items.length) content.append(hint);
      chat.replaceChildren(content);
      chat.scrollTop = scroll ?? chat.scrollHeight;
      options();
    }
    function sync() {
      const summary = turn.conversation;
      if (!summary || active.loading || active.pending) return;
      if (summary.unavailable) {
        active.include = false;
        active.historyError = '저장된 문답을 확인하지 못했습니다. 새 답변은 내보내기로 보관하세요.';
        options();
        return;
      }
      const seen = active.summary;
      // The poll may have started just before this tab saved a reply.
      if (seen && ((seen.generation || 0) > (summary.generation || 0) ||
          ((seen.generation || 0) === (summary.generation || 0) && (seen.last > summary.last ||
          (seen.last === summary.last && seen.archived === summary.archived && seen.count === summary.count))))) return;
      loadPage('sync');
    }
    // A search hit can predate the newest page. Keep the ordinary chronological
    // order and the most recent three replies used by the composer intact.
    function locate(id) {
      if (!active) return;
      active.locating = id;
      if (!active.loading && !active.items.some(p => p.id === id) && !active.older) loadPage('sync');
      else reveal();
    }
    function reveal() {
      const id = active.locating;
      if (!id || active.loading) return;
      const item = chat.querySelector('[data-exchange="' + id + '"]');
      if (!item && active.older && active.items[0]?.id > id && !active.historyError && !active.pending) {
        loadPage('older');
        return;
      }
      delete active.locating;
      if (!item) {
        if (!active.historyError) error('이 문답을 불러오지 못했습니다. 문답 찾기에서 다시 확인하세요.');
        return;
      }
      chat.querySelector('[data-found]')?.removeAttribute('data-found');
      item.setAttribute('data-found','');
      item.tabIndex = -1;
      item.focus({preventScroll:true});
      chat.scrollTop += item.getBoundingClientRect().top - chat.getBoundingClientRect().top - 12;
    }
    async function loadPage(action) {
      if (!active || active.loading || active.pending) return;
      const c = active, selected = turn, older = action === 'older';
      const change = action === 'archive' || action === 'restore';
      if (change && !c.summary?.last) {
        // A still-running older backend has no history endpoint.
        if (action === 'archive') {
          c.localArchive = [...c.localArchive || [], ...c.items];
          c.items = [];
        } else {
          c.items.unshift(...c.localArchive);
          c.localArchive = null;
        }
        c.include = false;
        draw();
        return;
      }
      c.loading = true;
      c.error = c.historyError = '';
      buttons();
      try {
        const url = '/' + c.uid + '/questions' + (older ? '?before=' + c.items[0].id : '');
        const body = change ? {action, version:selected.version, last:c.summary.last} : null;
        if (body && available.context) body.generation = c.summary.generation || 0;
        const page = await request(url, body);
        if (chats.get(c.key) !== c) return;
        const prior = c.summary;
        const scroll = active === c && position().chat;
        const height = chat.scrollHeight;
        const local = c.items.filter(p => !p.id);
        const sameGeneration = (page.summary.generation || 0) === (prior?.generation || 0);
        if (older && (!sameGeneration || page.summary.last !== prior.last || page.summary.archived !== prior.archived)) {
          throw new Error('문답이 변경됐습니다. 최신 문답을 다시 확인하세요.');
        }
        if (older) {
          c.items.unshift(...page.items);
          c.older = page.older;
        } else if (sameGeneration && !change && prior && prior.archived === page.summary.archived &&
                   page.items.some(p => p.id === prior.last)) {
          // A concurrent reply can have an earlier id than the one this tab
          // just received. Merge overlapping pages by id, not by arrival.
          const saved = new Map(c.items.filter(p => p.id).map(p => [p.id, p]));
          for (const pair of page.items) saved.set(pair.id, pair);
          c.items = [...Array.from(saved.values()).sort((a,b) => a.id - b.id), ...local];
          c.older = saved.size < page.summary.count;
        } else {
          c.items = [...page.items, ...local];
          c.older = page.older;
        }
        c.summary = selected.conversation = page.summary;
        if (c.interrupted && c.items.some(p => c.interrupted.id ? p.send_id === c.interrupted.id :
            p.id > c.interrupted.last && p.question === c.draft.trim() && (p.excerpt || '') === c.excerpt &&
            p.provider === c.provider && p.model === c.model && (p.effort || '') === c.effort &&
            p.version === c.version && !p.imported)) {
          c.draft = c.excerpt = '';
          c.interrupted = null;
          context.sent(c, true);
          saveDraft(c);
          if (active === c) box.value = '';
        }
        if (change || !sameGeneration || (!older && c.items.slice(-3).some(p =>
            p.provider !== c.provider || p.imported || p.restricted || p.version !== c.viewVersion))) {
          if (c.ctx?.extend || c.ctx?.pins.length) context.sent(c, true);
          c.include = false;
        }
        if (active !== c) return;
        turn.conversation = page.summary;
        draw(change ? null : c.restoreTop ?? scroll);
        delete c.restoreTop;
        if (older) chat.scrollTop = (scroll ?? 0) + chat.scrollHeight - height;
      } catch (e) {
        c.historyError = e.message;
        if (!older) c.include = false;
        if (active === c && e.status === 409) refresh(true);
      } finally {
        c.loading = false;
        if (active === c) { options(); reveal(); }
        else delete c.locating;
      }
    }
    async function transcript(c, limit) {
      const rows = limit ? c.items.slice(-limit) : [...c.items];
      let older = !limit && c.older;
      const summary = c.summary;
      while (older) {
        if (active !== c) return '';
        const page = await request('/' + c.uid + '/questions?before=' + rows[0].id);
        if (!page.items.length || page.items[0].id >= rows[0].id ||
            page.summary.last !== summary.last || page.summary.archived !== summary.archived ||
            (page.summary.generation || 0) !== (summary.generation || 0)) {
          throw new Error('문답이 변경됐습니다. 새 문답을 확인한 뒤 다시 시도하세요.');
        }
        rows.unshift(...page.items);
        older = page.older;
      }
      return rows.map((p,i) => [
        '질문 ' + (i+1), p.excerpt && '인용\n' + p.excerpt, p.question,
        [title(p.provider), p.model, p.effort, p.imported ? '복구한 문답' : date(p.created)].filter(Boolean).join(' · '),
        p.answer,
      ].filter(Boolean).join('\n\n')).join('\n\n────────────────\n\n');
    }
    transfer.onclick = () => {
      const c = active;
      if (!handoff || !c || c.loading || c.pending || !c.items.length) return;
      handoff.open(c.name, Math.max(c.items.length, c.summary?.count || 0), limit => transcript(c, limit));
    };
    download.onclick = async () => {
      const c = active;
      if (!c || c.loading || !c.items.length) return;
      c.loading = true;
      buttons();
      try {
        const text = await transcript(c);
        if (active !== c || !text) return;
        const a = el('a');
        a.href = URL.createObjectURL(new Blob([text + '\n'], {type:'text/plain;charset=utf-8'}));
        a.download = '문답-' + c.uid + '.txt';
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 30000);
      } catch (e) {
        c.error = e.message;
      } finally {
        c.loading = false;
        if (active === c) buttons();
      }
    };
    function paint(name, models, turns, selected, data) {
      const key = name + '/' + selected.id;
      if (active && (active.key !== key || turn.version !== selected.version)) cancelQuestionMic();
      turn = selected;
      detail = data;
      box.placeholder = turn.status === 'answered' ? '이 결과에 관해 질문하세요' : '이 요청에 관해 질문하세요';
      hint.textContent = turn.status === 'answered'
        ? '답변에서 문장을 선택하고 ‘이 결과에 질문’을 누르면 그 부분을 인용할 수 있습니다.'
        : '최종 답변이 없어 요청 내용만 사용합니다.';
      available = models;
      // Native maxlength counts UTF-16 units, while the server counts code points.
      if (models.context) box.removeAttribute('maxlength');
      else box.maxLength = 3000;
      const items = [...turns].reverse();
      target.replaceChildren(...items.map(t => new Option(
        t.number + ' · ' + labels[t.status] +
        (t !== selected && t.conversation?.count ? ' · 문답 ' + t.conversation.count + '개' : '') +
        ' · ' + flat(prompt(t)).slice(0,120), t.id)));
      target.value = turn.id;
      target.onchange = () => choose(turns.find(t => t.id === target.value));
      if (active && active.key === key) {
        if (active.viewVersion !== turn.version) draw(position().chat);
        else options();
        sync();
        return;
      }
      if (!chats.has(key)) {
        if (chats.size >= 16) {
          const oldest = [...chats.values()].find(c => !c.pending && !c.draft && !c.loading &&
            !c.localArchive?.length && c.items.every(p => p.id));
          if (oldest) chats.delete(oldest.key);
        }
        chats.set(key, {key, name, uid:turn.id, provider:name.split('_')[0], model:'', effort:'', draft:'', error:'',
                        preference:preference + (models.session || name), follow:true,
                        excerpt:'', items:[], include:true, pending:''});
        readDraft(chats.get(key));
      }
      active = chats.get(key);
      restoreModel(active);
      box.value = active.draft;
      if (active.interrupted?.id && !active.pending) checkStatus(active);
      disclosure.open = false;
      draw();
      sync();
    }
    async function checkStatus(c) {
      if (c.checking || c.pending || !c.interrupted?.id) return;
      const {id} = c.interrupted;
      c.checking = true;
      try {
        const reply = await request('/' + c.uid + '/context/status/' + id);
        if (c.interrupted?.id !== id || chats.get(c.key) !== c) return;
        if (reply.state === 'complete') {
          c.error = reply.archived ? '답변이 보관됐습니다. 복원해서 확인하세요.' : '';
          c.interrupted = null;
          c.draft = c.excerpt = '';
          context.sent(c, true);
          saveDraft(c);
          if (active === c) { box.value = ''; loadPage('sync'); }
        } else if (reply.state === 'failed') {
          c.interrupted = null;
          c.error = '이전 전송에 실패했습니다. 초안을 확인하세요.';
          saveDraft(c);
        } else c.error = reply.state === 'pending' ? '질문이 접수됐습니다. 자동으로 다시 보내지 않습니다.'
          : '이전 전송의 처리 여부를 확인하지 못했습니다. 문답을 확인하고 새 질문은 초안을 편집해 주세요.';
      } catch (e) {
        if (c.interrupted?.id === id) c.error = e.message;
      } finally {
        c.checking = false;
        if (active === c) buttons();
      }
    }
    function error(message) {
      if (active) { active.error = message; buttons(); }
    }
    function setQuote(text) {
      if (!active || active.pending) return;
      active.excerpt = text;
      saveDraft(active);
      preview();
    }
    quote.querySelector('button').onclick = () => setQuote('');
    review.onclick = () => {
      active.version = turn.version;
      saveDraft(active);
      disclosure.open = true;
      disclosure.querySelector('summary').scrollIntoView({block:'nearest'});
      buttons();
    };
    function changedSettings(follow = false) {
      active.interrupted = null;
      active.error = '';
      active.follow = follow;
      options();
      remember(active);
      saveDraft(active);
    }
    followModel.onclick = () => changedSettings(!active.follow);
    providers.forEach(b => { b.onclick = () => {
      if (active.provider === b.dataset.provider) return;
      chooseProvider(active, b.dataset.provider, saved(active)[b.dataset.provider]);
      changedSettings();
    }; });
    model.onchange = () => { active.model = model.value; changedSettings(); };
    effort.onchange = () => { active.effort = effort.value; changedSettings(); };
    resume.onchange = () => {
      active.light = !resume.checked;
      changedSettings(active.follow);
    };
    include.onchange = () => {
      if (available.context) context.toggle(active, include.checked);
      else { active.include = include.checked; preview(); }
    };
    archive.onclick = () => loadPage('archive');
    recover.onclick = () => loadPage('restore');
    box.oninput = () => {
      noteDraft();
      if (active.ctx?.confirmed) {
        active.ctx.confirmed = false;
        get('[data-share-confirm]').checked = false;
      }
      active.draft = box.value;
      active.error = '';
      active.interrupted = null;
      buttons();
      saveDraft(active);
    };
    box.onkeydown = e => {
      if (e.key !== 'Enter' || e.shiftKey || e.isComposing || e.keyCode === 229) return;
      e.preventDefault();
      submit();
    };
    send.onclick = submit;
    async function submit() {
      if (!active || !detail || waiting() || active.version !== detail.version || active.pending || active.loading || !box.value.trim()) return;
      if (box.value.length > 3000 && Array.from(box.value).length > 3000) return;
      const conversation = active, question = box.value.trim();
      const plan = available.context && active.ctx;
      if (plan?.promise) {
        const key = plan.key;
        await plan.promise;
        if (active !== conversation || panel.hidden || !detail || active.pending || active.loading ||
            active.ctx !== plan || key !== plan.key || question !== box.value.trim() || detail.version !== active.version) return;
      }
      const dispatch = plan && context.dispatch(active);
      if (available.context && !dispatch) return;
      cancelQuestionMic();
      noteSend();
      const payload = {provider:active.provider, model:active.model, version:detail.version,
                       excerpt:active.excerpt, history:dispatch ? [] : history(), question};
      if (dispatch) payload.context = dispatch;
      if (active.effort) payload.effort = active.effort;
      if (copies(active) && !active.light) payload.mode = 'session';
      active.pending = question;
      active.interrupted = {last:active.summary?.last || 0, id:dispatch?.send_id};
      saveDraft(active);
      active.error = '';
      draw();
      try {
        const reply = await request('/' + turn.id + '/question', payload);
        if (!reply.answer) throw new Error('답변이 비어 있습니다. 잠시 후 다시 시도하세요.');
        context.sent(conversation, reply.restricted || reply.saved === false || reply.archived);
        if (reply.archived) {
          conversation.error = '보관 이후 도착한 답변입니다. 복원해서 확인하세요.';
          conversation.summary = null;
        } else {
          conversation.items.push({...reply, question, provider:payload.provider, model:payload.model,
                                   effort:payload.effort, version:payload.version, excerpt:payload.excerpt});
          if (conversation.viewVersion !== payload.version) conversation.include = false;
          if (reply.id) conversation.summary = {...conversation.summary, last:reply.id,
            archived:conversation.summary?.archived || 0, count:(conversation.summary?.count || 0) + 1};
        }
        conversation.draft = conversation.excerpt = '';
      } catch (e) {
        const unknown = dispatch && (!e.status || e.status === 504 || e.status === 500);
        conversation.error = unknown ? '응답을 받지 못했습니다. 다시 보내기 전에 전송 상태를 확인하세요.' : e.message;
        if (e.status && !unknown) conversation.interrupted = null;
        if (dispatch) context.invalidate(conversation);
        if (active === conversation && [404,409].includes(e.status)) refresh(true);
      } finally {
        conversation.pending = '';
        if (!conversation.draft) conversation.interrupted = null;
        if (chats.get(conversation.key) === conversation) saveDraft(conversation);
        if (active === conversation) {
          box.value = active.draft;
          draw();
          if (conversation.error && !conversation.summary && !conversation.draft) loadPage('sync');
          else sync();
        }
      }
    }
    return {paint, reset, mainModel, position, restore, error, locate, quote:setQuote, attachable:context.attachable, pending:() => !!active?.pending,
            clear};
  };
})();
