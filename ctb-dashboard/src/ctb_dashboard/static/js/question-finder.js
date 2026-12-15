/* Search is an explicit private read. Previewing an exchange never navigates
 * the console, changes a draft or includes an old answer in a new question. */
(function () {
  'use strict';

  window.ctbQuestionFinder = function (dialog, {api, el, date, renderProse, icon, openExchange, attachable}) {
    const get = s => dialog.querySelector(s);
    const input = get('[data-find-text]'), list = get('[data-find-hits]'), detail = get('[data-find-detail]');
    const all = get('[data-find-all]'), here = get('[data-find-current]'), saved = get('[data-find-archived]');
    const more = get('[data-find-more]'), message = get('[data-find-state]'), action = get('.qf-action');
    const narrow = matchMedia('(max-width:720px)');
    let session, current, archived, timer, searchJob, detailJob, selected, pattern;

    function highlight(root) {
      if (!pattern) return;
      const words = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      const nodes = [];
      while (words.nextNode()) nodes.push(words.currentNode);
      for (const node of nodes) {
        const parts = node.data.split(pattern);
        if (parts.length > 1) node.replaceWith(...parts.map((s,i) => i % 2 ? el('mark',s) : s));
      }
    }
    function context(hit) {
      const line = el('span', '', 'qf-meta');
      const agent = hit.session.startsWith('codex_') ? 'codex' : 'claude';
      const symbol = icon(agent, 16);
      symbol.style.color = 'var(--con-' + agent + ')';
      const source = hit.session.replace(/^(codex|claude)_/, '').replace('_wt_', ' ⎇ ');
      const name = el('span', source);
      name.title = hit.session;
      line.append(symbol, name, el('span', hit.number), el('time', date(hit.created) || '복구한 문답'));
      return line;
    }
    function clearDetail() {
      detailJob?.abort();
      detailJob = selected = null;
      dialog.removeAttribute('data-reading');
      action.hidden = true;
      get('[data-find-attach]').hidden = true;
      get('[data-find-attach]').onclick = null;
      detail.replaceChildren();
      list.querySelector('[aria-current]')?.removeAttribute('aria-current');
    }
    function back() {
      dialog.removeAttribute('data-reading');
      selected?.focus({preventScroll:true});
    }
    async function preview(hit, button, explicit) {
      clearDetail();
      selected = button;
      selected.setAttribute('aria-current','true');
      if (explicit) {
        dialog.setAttribute('data-reading','');
        detail.focus({preventScroll:true});
      }
      const job = detailJob = new AbortController();
      detail.textContent = '문답을 불러오는 중…';
      try {
        const path = '/api/sessions/' + encodeURIComponent(hit.session) + '/turns/' + hit.turn +
          '/questions/' + hit.id + (archived ? '?archived=true' : '');
        const pair = await api(path, null, job);
        if (detailJob !== job) return;
        const request = el('p', hit.request, 'qf-source');
        const question = el('h3', pair.question);
        const by = [pair.provider === 'codex' ? 'Codex' : 'Claude', pair.model, pair.effort];
        const answer = renderProse(pair);
        detail.replaceChildren(context(hit), request, question);
        if (pair.excerpt) detail.append(el('blockquote', pair.excerpt));
        detail.append(el('div', by.filter(Boolean).join(' · '), 'qf-by'), answer);
        highlight(detail);
        detail.scrollTop = 0;
        const mark = detail.querySelector('mark');
        if (mark && mark.getBoundingClientRect().bottom > detail.getBoundingClientRect().bottom) {
          mark.scrollIntoView({block:'center'});
        }
        action.hidden = archived;
        const attach = get('[data-find-attach]');
        const choose = !archived && attachable?.(hit, pair);
        if (choose) {
          attach.hidden = false;
          attach.onclick = () => { close(); choose(); };
        }
        get('[data-find-open]').onclick = () => { close(); openExchange(hit); };
      } catch (e) {
        if (detailJob === job) detail.textContent = e.message;
      }
    }
    function row(hit) {
      const button = el('button');
      button.dataset.hit = hit.id;
      const prefix = {request:'요청 · ', excerpt:'인용 · '}[hit.match] || '';
      button.append(context(hit), el('strong',hit.question), el('span', prefix + hit.preview, 'qf-snippet'));
      highlight(button);
      button.onfocus = () => {
        if (!narrow.matches && selected !== button) preview(hit, button, false);
      };
      button.onclick = () => {
        if (selected === button && !narrow.matches) detail.focus({preventScroll:true});
        else preview(hit, button, true);
      };
      return button;
    }
    async function search(append=false) {
      const job = searchJob = new AbortController();
      const body = {query:input.value.trim(), archived};
      if (current) body.session = session;
      if (append) body.before = Number(list.lastElementChild.dataset.hit);
      more.disabled = true;
      message.textContent = '문답을 찾는 중…';
      try {
        const page = await api('/api/question-search', body, job);
        if (searchJob !== job) return;
        const rows = page.items.map(row);
        list.append(...rows);
        more.hidden = !page.more;
        message.textContent = rows.length || append ? '' : body.query ? '일치하는 문답이 없습니다.'
          : archived ? '보관한 문답이 없습니다.' : '이 범위에 저장된 문답이 없습니다.';
        if (rows.length && !append && !narrow.matches) preview(page.items[0], rows[0], false);
        if (append && rows.length) rows[0].focus({preventScroll:true});
      } catch (e) {
        if (searchJob !== job) return;
        const retry = el('button','다시 시도');
        retry.onclick = () => search(append);
        message.replaceChildren(e.message, ' ', retry);
      } finally {
        if (searchJob === job) { searchJob = null; more.disabled = false; }
      }
    }
    function clear() {
      clearTimeout(timer);
      searchJob?.abort();
      searchJob = null;
      clearDetail();
      list.replaceChildren();
      message.textContent = '';
      more.hidden = true;
      get('[data-find-open]').onclick = null;
      pattern = null;
    }
    function update(delay=0) {
      clear();
      all.setAttribute('aria-pressed', String(!current));
      here.setAttribute('aria-pressed', String(current));
      saved.setAttribute('aria-pressed', String(archived));
      const words = input.value.normalize('NFC').trim().split(/\s+/).filter(Boolean)
        .map(word => word.replace(/[.*+?^$(){}|[\]\\]/g, '\\$&'));
      if (words.length) pattern = new RegExp('(' + words.join('|') + ')', 'iu');
      timer = setTimeout(search, delay);
    }
    function close() {
      if (!dialog.open) return;
      dialog.close();
      clear();
      input.value = '';
    }
    function open(name, query='') {
      if (!name || dialog.open || !window.ctbControl.token()) return false;
      session = name;
      current = archived = false;
      here.title = name;
      input.value = query.slice(0, input.maxLength);
      dialog.showModal();
      if (!narrow.matches) { input.focus(); input.select(); }
      update();
      return true;
    }
    input.oninput = e => { if (!e.isComposing) update(220); };
    input.oncompositionend = () => update(220);
    more.onclick = () => search(true);
    all.onclick = () => { current = false; update(); };
    here.onclick = () => { current = true; update(); };
    saved.onclick = () => { archived = !archived; update(); };
    get('[data-find-back]').onclick = back;
    get('[data-find-close]').onclick = close;
    function dismiss() {
      if (narrow.matches && dialog.hasAttribute('data-reading')) back();
      else close();
    }
    dialog.oncancel = e => { e.preventDefault(); dismiss(); };
    dialog.onclick = e => { if (e.target === dialog) close(); };
    dialog.onkeydown = e => {
      e.stopPropagation();
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        dismiss();
      } else if (e.target === input && e.key === 'Enter') {
        e.preventDefault();
        list.firstElementChild?.click();
      } else if ((e.target === input || list.contains(e.target)) && ['ArrowUp','ArrowDown'].includes(e.key)) {
        e.preventDefault();
        const next = e.key === 'ArrowDown' ? (e.target === input ? list.firstElementChild : e.target.nextElementSibling)
          : e.target === input ? null : e.target.previousElementSibling || input;
        next?.focus();
      }
    };
    return {open, close};
  };
})();
