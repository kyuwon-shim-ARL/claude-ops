/* The server chooses the full material. Keep only intent, never another copy of
 * the conversation in web storage. A draft belongs to result-questions.js. */
(function () {
  'use strict';
  window.ctbQuestionContext = function (panel, {request, el, date, title, buttons, preview, setQuote}) {
    const get = s => panel.querySelector(s);
    const summary = get('[data-scope]'), detail = get('[data-context-preview]');
    const material = get('[data-material]'), area = get('.rd-context'), pins = get('[data-pins]');
    const note = get('[data-context-note]'), include = get('[data-include]');
    const more = get('[data-extend]'), share = get('[data-share-confirm]');
    const open = get('[data-open-context]'), quote = get('[data-quote]');
    const dialog = panel.parentElement.querySelector('#ctb-context');
    const body = dialog.querySelector('[data-context-body]');
    const heading = dialog.querySelector('h3');
    let active, dialogRequest;
    const length = s => Array.from(s).length;
    const count = n => n.toLocaleString('ko-KR');
    const button = (name, label, click) => {
      const b = el('button', label);
      b.type = 'button';
      b.dataset[name] = '';
      b.onclick = click;
      return b;
    };

    function clearSelection(c) {
      if (!c?.ctx) return;
      c.ctx.job?.abort();
      c.ctx = {pins:[], extend:false};
    }
    function leave() {
      dialogRequest?.abort();
      dialogRequest = null;
      if (dialog.open) dialog.close();
      body.replaceChildren();
      active = null;
      delete summary.dataset.contextReady;
      material.textContent = '';
      delete material._view;
      pins.replaceChildren();
      note.replaceChildren();
      share.checked = more.checked = false;
    }
    function activate(c, version, enabled, stopped) {
      if (active !== c || active?.ctx?.version !== version) leave();
      if (area.hidden === !!enabled) {
        area.hidden = open.hidden = !enabled;
        get('[data-scope-label]').hidden = !!enabled;
        if (enabled) area.prepend(detail, quote);
        else get('.rd-settings').append(detail, quote);
      }
      if (!enabled) return;
      active = c;
      const generation = c.summary?.generation || 0;
      if (c.ctx && (c.ctx.version !== version || c.ctx.provider !== c.provider ||
          c.ctx.generation !== generation || c.ctx.stopped !== stopped)) {
        if (dialog.open) close();
        clearSelection(c);
        c.include = false;
      }
      c.ctx ||= {pins:[], extend:false};
      Object.assign(c.ctx, {version, generation, provider:c.provider, stopped});
      if (stopped) c.include = false;
    }
    function selection(c) {
      const s = c.ctx;
      return {include:c.include, extend:s.extend, pins:s.pins,
              ...(s.only && s.pins.length ? {only_pins:true} : {}),
              ...(s.grant != null ? {allow_generation:s.grant} : {})};
    }
    function signature(c, plan) {
      return JSON.stringify([plan, c.summary?.last, c.summary?.count, c.summary?.archived,
                             c.ctx.generation, c.ctx.stopped]);
    }
    function describe(v, c) {
      const parts = [title(c.provider) + '에 보낼 자료', v.sources.some(x => x.field === 'answer') ? '현재 결과' : '요청만'];
      const quotes = v.sources.filter(s => s.field.endsWith('excerpt')).length;
      if (v.included || v.omitted) parts.push('문답 ' + v.included + '쌍');
      if (quotes) parts.push('인용 ' + quotes + '개');
      if (v.omitted) parts.push(v.omitted + '쌍 제외');
      if (v.shortened) parts.push('일부 생략');
      return parts.join(' · ');
    }
    function display(c) {
      const s = c.ctx, v = s.view;
      const busy = !!(c.pending || c.loading);
      const has = !!(c.items.length || c.summary?.count || s.pins.length);
      include.closest('label').hidden = !has || s.stopped;
      include.checked = c.include;
      more.closest('label').hidden = !has || s.stopped;
      more.checked = !!s.extend;
      more.disabled = busy || !c.include || !!v?.paused || !!s.only;
      open.disabled = busy;
      share.checked = !!s.confirmed;
      share.disabled = busy;
      share.closest('label').hidden = !v?.confirm;
      if (v?.confirm) {
        get('[data-share-option] span').textContent = '이번에만 ' + title(c.provider) + '에 위 문답 ' +
          v.included + '쌍과 포함된 인용을 공유합니다';
      }
      note.replaceChildren();
      if (s.error) {
        note.append(s.error, ' ', button('retryPreview', '다시 확인', () => {
          s.key = null;
          preview();
        }));
      } else if (s.stopped) {
        note.textContent = '이 공급자의 문답 연결이 중지되었습니다. 현재 결과와 직접 입력만 보냅니다.';
      } else if (v?.paused && c.include) {
        note.textContent = v.reason;
      } else if (v?.omitted && v.reason && c.include && !v.reason.startsWith('최근 문답만')) {
        note.textContent = v.reason;
      } else if (!c.include && c.summary?.locked && has) {
        note.textContent = '복원한 문답을 다시 쓰려면 문답 포함을 켜세요.';
      } else if (!c.include && has && c.items.slice(-3).some(p => p.restricted || p.imported || p.provider !== c.provider)) {
        note.textContent = '이전 문답은 근거 붙이기에서 직접 고를 수 있습니다.';
      }
      note.hidden = !note.textContent;
      if (v) summary.dataset.contextReady = v.included;
      else delete summary.dataset.contextReady;
      summary.textContent = v ? describe(v, c) : s.error ? '보낼 자료 확인 필요' : '보낼 자료 확인 중…';
      const pinned = [...new Set(s.pins.map(p => p.id))];
      pins.hidden = !pinned.length;
      pins.replaceChildren(...pinned.map(id => {
        const remove = button('unpin', '문답 ' + id + ' ×', () => {
          s.pins = s.pins.filter(x => x.id !== id);
          if (!s.pins.length && s.only) { c.include = false; s.only = false; }
          preview();
        });
        remove.setAttribute('aria-label', '문답 ' + id + ' 첨부 해제');
        remove.disabled = busy;
        return remove;
      }));
      if (material._view !== v) {
        material.textContent = v ? [
          v.reason, '추가 자료 ' + count(v.extra_chars) + ' / 12,000자 · 질문 제외 ' + count(v.characters) + '자',
          v.truncated && '읽을 수 있는 요청 기록에 한계가 있습니다.',
          ...v.sources.map(item => '[' + item.id + '] ' + item.label +
            (item.shortened ? ' · 보낸 구간 ' + item.ranges.map(([a,b]) => (a+1)+'–'+b+'자').join(', ') : '') +
            '\n' + item.text),
        ].filter(Boolean).join('\n\n') : '';
        material._view = v;
      }
    }
    function refresh(c) {
      if (c !== active) return;
      const s = c.ctx;
      const plan = {provider:c.provider, model:c.model, effort:c.effort, excerpt:c.excerpt,
                    version:s.version, selection:selection(c)};
      const key = signature(c, plan);
      if (s.key === key || c.loading || c.pending) { display(c); return; }
      s.job?.abort();
      const job = new AbortController();
      Object.assign(s, {key, job, view:null, confirmed:false, error:''});
      display(c);
      buttons();
      s.promise = request('/' + c.uid + '/context', plan, job).then(v => {
        if (s.job !== job || job.signal.aborted) return;
        if (v.generation !== s.generation) {
          throw new Error('보관 상태가 바뀌었습니다. 문답을 다시 확인하세요.');
        }
        s.view = v;
      }).catch(e => {
        if (s.job === job && !job.signal.aborted) s.error = e.message;
      }).finally(() => {
        if (s.job !== job || job.signal.aborted) return;
        s.promise = null;
        if (c === active && c.ctx === s) { display(c); buttons(); }
      });
    }
    function toggle(c, checked) {
      const s = c.ctx;
      c.include = checked;
      Object.assign(s, {pins:[], extend:false, only:false, grant:checked && c.summary?.locked ? s.generation : null});
      preview();
    }
    more.onchange = () => { active.ctx.extend = more.checked; preview(); };
    share.onchange = () => { active.ctx.confirmed = share.checked; buttons(); };
    function blocked(c) {
      const s = c.ctx;
      return !s?.view || (s.view.confirm && !s.confirmed) || !!c.interrupted?.id;
    }
    function dispatch(c) {
      const s = c.ctx;
      if (blocked(c)) return null;
      // crypto.randomUUID is unavailable on HTTP over a private tailnet.
      const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2,'0')).join('');
      return {fingerprint:s.view.fingerprint, send_id:id, selection:selection(c), confirmed:s.confirmed};
    }
    function sent(c, restricted) {
      const s = c.ctx;
      if (!s) return;
      if (restricted || s.only) {
        s.grant = null;
        c.include = s.extend = false;
      }
      s.pins = [];
      s.confirmed = s.only = false;
      s.key = null;
    }
    function invalidate(c) {
      if (c.ctx) { c.ctx.confirmed = false; c.ctx.key = null; }
    }

    // Opening a source is a reading operation. Never select a different result,
    // redraw the underlying chat, or start or stop playback.
    const close = () => {
      dialogRequest?.abort();
      dialogRequest = null;
      dialog.close();
      body.replaceChildren();
    };
    dialog.querySelector('[data-close-context]').onclick = close;
    dialog.oncancel = e => { e.preventDefault(); close(); };
    dialog.onkeydown = e => {
      // Escape belongs to the inspector, not the workspace underneath it.
      e.stopPropagation();
      if (e.key === 'Escape' && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault();
        close();
      }
    };
    function screen(label, ...nodes) {
      dialogRequest?.abort();
      dialogRequest = null;
      heading.textContent = label;
      body.replaceChildren(...nodes);
      body.scrollTop = 0;
      if (!dialog.open) dialog.showModal();
    }
    async function load(path, payload, view, show) {
      dialogRequest?.abort();
      const job = dialogRequest = new AbortController();
      view.replaceChildren(el('p', '원문 확인 중…'));
      try {
        const data = await request('/' + active.uid + path, payload, job);
        if (dialogRequest === job && dialog.open) show(data);
      } catch (e) {
        if (dialogRequest === job && dialog.open) view.replaceChildren(el('p', e.message));
      }
    }
    function manual(c) {
      const input = el('textarea');
      input.dataset.quoteInput = '';
      input.setAttribute('aria-label', '직접 인용할 문장');
      input.rows = 7;
      input.value = c.excerpt;
      const counter = el('span');
      const use = button('useQuote', '인용 붙이기', () => {
        if (c !== active || c.pending) return;
        close();
        setQuote(input.value);
      });
      const check = () => {
        const n = length(input.value);
        counter.textContent = count(n) + ' / 2,000자';
        use.disabled = !input.value.trim() || n > 2000;
      };
      input.oninput = check;
      check();
      screen('인용 직접 입력', el('p', '현재 인용을 이 문장으로 바꿉니다. 사용자 제공 자료로 표시됩니다.'),
        input, counter, use);
      input.focus();
    }
    function choosePair(c, pair, back, term) {
      const s = c.ctx;
      if (pair.version !== s.version || !pair.id || pair.saved === false || s.stopped) {
        screen('문답 확인', el('p', '이 문답은 열람만 할 수 있습니다.'));
        return;
      }
      const answer = el('textarea');
      answer.value = pair.answer;
      answer.readOnly = true;
      answer.dataset.pinAnswer = '';
      answer.setAttribute('aria-label', '첨부할 답변 구간 선택');
      answer.rows = 9;
      // A textarea folds CRLF to LF. Pin coordinates refer to the stored string.
      function offset(limit) {
        const chars = length(answer.value.slice(0,limit));
        if (!pair.answer.includes('\r\n')) return chars;
        let n = 0, i = 0;
        for (const part of pair.answer.matchAll(/\r\n|[\s\S]/gu)) {
          if (i++ === chars) break;
          n += length(part[0]);
        }
        return n;
      }
      const info = el('p');
      const use = button('pinPair', '이번 질문에 붙이기', () => {
        if (c !== active || s !== c.ctx || c.pending) return;
        const pin = {id:pair.id};
        if (answer.selectionStart !== answer.selectionEnd) {
          pin.start = offset(answer.selectionStart);
          pin.end = offset(answer.selectionEnd);
        }
        if (!c.include) { s.only = true; c.include = true; }
        s.pins = [...s.pins, pin];
        close();
        preview();
      });
      function check() {
        const a = answer.selectionStart, b = answer.selectionEnd;
        const n = length(pair.question) + length(pair.excerpt || '') + (a === b ? length(pair.answer) : offset(b) - offset(a));
        info.textContent = (a === b ? '답변 전체' : '선택한 부분') + ' · 질문과 인용 포함 ' + count(n) +
          '자' + (n > 12000 ? ' · 12,000자 이내로 선택하세요.' : '');
        use.disabled = n > 12000 || s.pins.length >= 32;
      }
      answer.onselect = answer.onkeyup = answer.onmouseup = check;
      const parts = [el('p', pair.question, 'qc-question')];
      if (back) parts.unshift(button('backResults', '검색 결과로', back));
      if (pair.excerpt) parts.push(el('blockquote', pair.excerpt));
      parts.push(el('p', title(pair.provider) + ' · ' + (pair.imported ? '복구한 문답' : date(pair.created)) +
        ' · 답변에서 보낼 부분만 선택할 수 있습니다.'), answer, info, use);
      screen('문답 ' + pair.id + ' 붙이기', ...parts);
      if (term && length(pair.answer) > 12000) {
        const at = answer.value.toLowerCase().indexOf(term.toLowerCase());
        if (at >= 0) {
          answer.focus({preventScroll:true});
          answer.setSelectionRange(at, at + term.length);
          answer.scrollTop = Math.max(0, at / answer.value.length * answer.scrollHeight - answer.clientHeight / 2);
        }
      }
      check();
    }
    function search(c, initial = c.draft.trim()) {
      const input = el('input');
      input.type = 'search';
      input.value = initial;
      input.setAttribute('aria-label', '이 결과의 질문·인용·답변 검색');
      input.placeholder = '질문, 인용, 답변에서 검색';
      const form = el('div', '', 'qc-row');
      const hint = el('p'), results = el('div');
      function find() {
        const query = input.value.trim();
        if (length(query) > 3000) { hint.textContent = '검색어는 3,000자 이내로 입력하세요.'; return; }
        load('/context/search', {version:c.ctx.version, query}, results, data => {
          results.replaceChildren();
          hint.textContent = data.scope;
          results.append(el('p', data.items.length ?
            (query ? '관련 문답 ' : '최근 문답 ') + data.items.length + '건' + (data.more ? ' · 검색어를 좁혀 더 찾아보세요.' : '') :
            '이 범위에서 일치하는 문답을 찾지 못했습니다.'));
          for (const hit of data.items) {
            const b = button('hitPair', '', () => {
              load('/questions/' + hit.id, null, results, pair => {
                choosePair(c, pair, () => search(c, query), hit.match === 'answer' ? query : '');
              });
            });
            b.dataset.hitPair = hit.id;
            b.append(el('small', title(hit.provider) + ' · ' + (hit.imported ? '복구' : date(hit.created)) +
              (hit.restricted ? ' · 직접 선택 필요' : '')), el('strong', hit.question));
            if (hit.match !== 'question') b.append(el('span', (hit.match === 'excerpt' ? '인용 · ' : '답변 · ') + hit.preview));
            results.append(b);
          }
        });
      }
      input.onkeydown = e => {
        if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); find(); }
      };
      form.append(input, button('findContext', '검색', find),
        button('recentContext', '최근', () => { input.value = ''; find(); }));
      screen('근거 붙이기', ...(!c.ctx.stopped ? [form, hint] : []),
        button('manualQuote', '인용 직접 입력', () => manual(c)), results);
      if (!c.ctx.stopped) { input.focus(); input.select(); find(); }
    }
    open.onclick = () => search(active);

    function source(pair, code) {
      screen('보낸 자료 · ' + code);
      load('/context/source/' + pair.id + '/' + code, null, body, data => {
        const text = el('div', '', 'qc-original');
        const switcher = button('wholeSource', '전체 원문', () => paint(!whole));
        let whole = false;
        function paint(expand) {
          whole = expand;
          switcher.textContent = whole ? '보낸 구간만' : '전체 원문';
          text.replaceChildren();
          if (!whole) text.append(el('mark', data.text));
          else {
            const chars = Array.from(data.original);
            let last = 0;
            for (const [a,b] of data.ranges) {
              text.append(chars.slice(last, a).join(''), el('mark', chars.slice(a, b).join('')));
              last = b;
            }
            text.append(chars.slice(last).join(''));
            text.querySelector('mark')?.scrollIntoView({block:'nearest'});
          }
        }
        switcher.hidden = !data.shortened;
        body.replaceChildren(el('strong', data.label), el('p', '보낸 구간을 강조했습니다. 인용의 뜻은 원문과 대조하세요.'), switcher, text);
        paint(false);
      });
    }
    function decorate(c, pair, prose) {
      const footer = el('div', '', 'qc-reply');
      if (pair.sources?.length) {
        const known = new Map(pair.sources.map(x => [x.id, x]));
        const cited = new Set();
        const walker = document.createTreeWalker(prose, NodeFilter.SHOW_TEXT);
        const nodes = [];
        while (walker.nextNode()) {
          if (!walker.currentNode.parentElement.closest('a,button,code,pre')) nodes.push(walker.currentNode);
        }
        const available = pair.id && pair.version === c.ctx.version && pair.saved !== false;
        for (const node of nodes) {
          const pieces = node.nodeValue.split(/(\[S\d+\])/g);
          if (pieces.length < 2) continue;
          node.replaceWith(...pieces.map((text, at) => {
            if (!(at % 2)) return text;
            const id = text.slice(1,-1);
            if (!available || !known.has(id)) return el('span', text + ' 확인 불가', 'qc-missing');
            const ref = button('reference', text, () => source(pair, id));
            ref.dataset.reference = id;
            ref.setAttribute('aria-label', id + ' 원문 · ' + known.get(id).label);
            ref.title = known.get(id).label;
            cited.add(id);
            return ref;
          }));
        }
        const list = el('details');
        list.append(el('summary', '보낸 자료 ' + known.size + '건 · ' +
          (cited.size ? '인용 ' + cited.size + '건' : '확인 가능한 인용 없음')));
        if (available) {
          for (const [id, ref] of known) {
            const item = button('sentSource', '[' + id + '] ' + ref.label + (ref.shortened ? ' · 일부' : ''), () => source(pair, id));
            item.dataset.sentSource = id;
            list.append(item);
          }
        } else list.append(el('p','이 판본의 원문을 확인할 수 없습니다.'));
        footer.append(list);
      }
      if (pair.id && pair.version === c.ctx.version && pair.saved !== false && !c.ctx.stopped) {
        const attach = button('attachPair', '이번 질문에 붙이기', () => {
          if (active === c && !c.pending && !c.loading) choosePair(c, pair);
        });
        attach.dataset.attachPair = pair.id;
        footer.append(attach);
      }
      return footer;
    }
    function attachable(hit, pair) {
      const c = active;
      if (!c || panel.hidden || c.loading || c.pending || c.ctx.stopped ||
          c.name !== hit.session || c.uid !== hit.turn || pair.version !== c.ctx.version) return null;
      return () => {
        if (c === active && !panel.hidden && !c.pending && !c.loading) choosePair(c, pair);
      };
    }
    return {activate, leave, refresh, invalidate, toggle, dispatch, sent, blocked, decorate, attachable};
  };
})();
