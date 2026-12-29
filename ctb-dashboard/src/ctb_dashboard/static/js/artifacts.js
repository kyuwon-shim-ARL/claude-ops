/* The right pane belongs to the open console. Its data is private:
 * no URL tokens, localStorage contents, page HTML or shell sessions. */
(function () {
  'use strict';

  const control = window.ctbControl;
  const OPEN = 'ctb.artifacts.open', WIDTH = 'ctb.artifacts.width';
  const bookmarkKey = 'ctb.question.position';
  const BATCH = 50;
  function stored(key) {
    try { return localStorage.getItem(key); } catch (_) { return null; }
  }
  function save(key, value) {
    try { localStorage.setItem(key, value); } catch (_) { /* this tab only */ }
  }
  function label(item) {
    return ({codex:'Codex', 'codex-exec':'Codex 실행', claude:'Claude'})[item.source] || '';
  }
  function origin(item) {
    const agent = item.checkout || label(item);
    return item.path ? (agent ? agent + ' · ' : '') + item.path : agent + ' · 대화';
  }
  function date(ts, compact) {
    if (!ts) return '시각 미상';
    const d = new Date(ts * 1000);
    const pair = n => String(n).padStart(2, '0');
    const year = compact && d.getFullYear() === new Date().getFullYear() ? '' : d.getFullYear() + '.';
    return year + pair(d.getMonth() + 1) + '.' + pair(d.getDate()) +
      ' ' + pair(d.getHours()) + ':' + pair(d.getMinutes()) + (compact ? '' : ':' + pair(d.getSeconds()));
  }
  function node(tag, text, cls) {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  }

  function tableView(data) {
    const table = node('table');
    const head = table.createTHead(), body = table.createTBody();
    const numeric = new Set();
    const sheet = data.sheet;
    if (sheet) {
      table.dataset.worksheet = sheet;
      const tr = head.insertRow();
      tr.insertCell();
      for (let col = 0; col < data.rows[0].length; col++) {
        let label = '';
        for (let i = col + data.col_offset + 1; i; i = Math.floor((i-1)/26)) {
          label = String.fromCharCode(65 + (i-1)%26) + label;
        }
        const cell = node('th', label);
        cell.scope = 'col';
        tr.append(cell);
      }
    }
    data.rows.forEach((row, index) => {
      const header = !sheet && index === 0;
      const tr = (header ? head : body).insertRow();
      if (sheet) {
        const label = node('th', data.row_offset+index+1);
        label.scope = 'row';
        tr.append(label);
      }
      row.forEach((value, col) => {
        const cell = node(header ? 'th' : 'td', value);
        if (header) cell.scope = 'col';
        else if (/^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?%?$/i.test(value)) {
          if (!sheet) numeric.add(col);
          cell.className = 'ar-number';
        }
        tr.appendChild(cell);
      });
    });
    numeric.forEach(col => {
      const th = head.rows[0].cells[col];
      if (th) th.className = 'ar-number';
    });
    return table;
  }

  function compareTables(preview, manual) {
    const [before, after] = preview.querySelectorAll('table');
    if (!before || !after || before.rows.length !== after.rows.length) return;
    if (before.dataset.worksheet !== after.dataset.worksheet) return;
    // Matching columns and unique row labels in the same order are needed
    // before attributing a change to any one cell.
    const keys = new Set();
    const pairs = [];
    for (let i = 0; i < before.rows.length; i++) {
      const a = before.rows[i].cells, b = after.rows[i].cells;
      if (a.length !== b.length || !a.length || a[0].textContent !== b[0].textContent) return;
      if (i) {
        const key = a[0].textContent;
        if (!key || keys.has(key)) return;
        keys.add(key);
      }
      for (let j = 1; j < a.length; j++) {
        if (a[j].textContent === b[j].textContent) continue;
        if (!i) return;
        pairs.push([a[j], b[j]]);
      }
    }
    for (const [a, b] of pairs) {
      a.classList.add('ar-changed');
      b.classList.add('ar-changed');
      a.title = (manual ? '다른 표의 값 ' : '현재 값 ') + b.textContent;
      b.title = (manual ? '다른 표의 값 ' : '이전 값 ') + a.textContent;
    }
    for (const [left, right] of [[before, after], [after, before]]) {
      left.parentNode.onscroll = () => {
        right.parentNode.scrollTop = left.parentNode.scrollTop;
        right.parentNode.scrollLeft = left.parentNode.scrollLeft;
      };
    }
  }

  window.ctbArtifacts = function (workspace, closeConsole, reflow, consoleView) {
    const fragment = document.getElementById('ctb-artifacts-template').content.cloneNode(true);
    const toggle = fragment.querySelector('#ctb-artifacts-toggle');
    const grip = fragment.querySelector('#ctb-artifacts-grip');
    const panel = fragment.querySelector('aside');
    closeConsole.before(toggle);
    workspace.appendChild(fragment);
    const behind = [...workspace.parentNode.children].filter(node => node !== workspace);
    behind.push(workspace.firstElementChild);
    const find = selector => panel.querySelector(selector);
    const list = find('[data-list]'), search = find('input'), lib = find('.ar-library');
    const detail = find('[data-detail]'), empty = find('[data-empty]'), notice = find('[data-notice]');
    const preview = find('[data-preview]'), select = find('[data-versions]');
    const saveOriginal = find('[data-download]'), downloads = new Set();
    const follow = find('[data-follow]'), compare = find('[data-compare]'), expand = find('[data-expand]');
    const filters = [...panel.querySelectorAll('[data-kind]')];
    const tablist = find('[role=tablist]'), tabs = [...tablist.querySelectorAll('[role=tab]')];
    const inbox = find('[data-view=choices]'), back = find('[data-panel-back]');
    const heading = find('#ctb-panel-heading'), dismiss = find('[data-close]');
    const small = matchMedia('(max-width:939px)');
    const widthDefault = 0.38;
    let fraction = Number(stored(WIDTH)) || widthDefault;
    let name, scope, path, open = false, big = false, drag;
    let items = [], shown = [], kind = 'all', count = BATCH, selected, partner, revision = '', comparing = false;
    let tracking = true, signature = '', timer, fetching, painting, versions, urls = [];
    // Pages around the open one, only for the PDF on screen. In memory only.
    let warming, pdfPages = new Map();
    let location = {}, otherLocation = {}, linked, attachments = [], viewer;
    // Documents left through a link inside them, with the place to return to.
    let trail = [];
    // The library keeps its own selection underneath either conversation.
    // Back returns to that selection. Closing the panel returns to the console.
    let library = 'artifacts', mode = library, activeView, opener, autoChoices = false;
    let questionOrigin, fileOrigin, leavingChat = false;
    // Park open conversations per session. On page replacement remember just
    // the current location in this tab, never the text of a conversation.
    const parked = new Map();
    function bookmark() {
      try {
        const place = name && activeView === 'questions' && reading.questionPosition();
        if (!place) return sessionStorage.removeItem(bookmarkKey);
        const {id, version, top, chat} = place;
        sessionStorage.setItem(bookmarkKey, JSON.stringify({
          name, id, version, top, chat, library, origin:questionOrigin?.view || '',
        }));
      } catch (_) { /* tab storage may be disabled */ }
    }
    function takeBookmark(next) {
      try {
        const mark = JSON.parse(sessionStorage.getItem(bookmarkKey));
        if (!mark || mark.name !== next) return;
        sessionStorage.removeItem(bookmarkKey);
        const url = new URLSearchParams(window.location.search);
        if (url.get('session') === next && url.get('turn') && url.get('turn') !== mark.id) return;
        if (!mark.id || !Array.isArray(mark.chat?.selection)) return;
        const tab = mark.library === 'requests' ? 'requests' : 'artifacts';
        return {library:tab, origin:{view:mark.origin ? tab : '', target:workspace.querySelector('.con-input')},
          place:{id:mark.id, version:mark.version, top:mark.top, chat:mark.chat, follow:false,
                 query:'', filter:'all', newest:true, focus:false}};
      } catch (_) { /* ignore invalid or unavailable tab state */ }
    }
    window.addEventListener('pagehide', bookmark);
    document.addEventListener('visibilitychange', () => { if (document.hidden) bookmark(); });
    const reading = window.ctbReading(panel, consoleView, {
      covers, close, open:start, toggleSection, openQuestion, openFile, answerFiles, download,
      writePlain:consoleView.writePlain, downloadIcon:saveOriginal.querySelector('svg'),
      lock:() => { tools.lock(); locked(); },
    });
    const tools = window.ctbSessionTools(workspace, panel, {
      offerChoices, choicesChanged:reading.choicesChanged, noteDraft:consoleView.noteDraft,
      menuReceived:reading.menuReceived,
      finishUsage:() => { if (activeView === 'choices') close(false); },
      mainModel:reading.mainModel, writePlain:consoleView.writePlain,
      visitTerminal:() => { if (covers()) close(false); reading.visitTerminal(); },
      afterAnswer:() => { consoleView.noteSend(); reading.refresh(true); },
      lock:() => { tools.lock(); reading.lock(); locked(); },
    });

    function covers() { return open && (big || small.matches); }
    // Give the browser's Back gesture the same destination as the arrow.
    // No transcript, session identifier or query parameter goes into history.
    function syncChatHistory(view) {
      if (leavingChat) return;
      try {
        if (view === 'questions' && !history.state?.ctbResult) {
          history.pushState({ctbResult:true}, '');
        } else if (activeView === 'questions' && history.state?.ctbResult) {
          history.back();
          leavingChat = true;
        }
      } catch (_) { /* Embedded browsers can disable navigation. */ }
    }
    window.addEventListener('popstate', () => {
      // A quick switch back can restore the chat before history.back() lands.
      if (leavingChat) {
        leavingChat = false;
        if (activeView === 'questions' && !history.state?.ctbResult) syncChatHistory(activeView);
      } else if (activeView === 'questions' && !history.state?.ctbResult) goBack();
    });
    function size(px) {
      const total = workspace.clientWidth;
      const max = Math.max(300, total - 560 - grip.offsetWidth);
      const w = Math.max(300, Math.min(max, Math.round(px === undefined ? fraction * total : px)));
      panel.style.width = w + 'px';
      grip.setAttribute('aria-valuemin', '300');
      grip.setAttribute('aria-valuemax', String(max));
      grip.setAttribute('aria-valuenow', String(w));
      if (px !== undefined && total) fraction = w / total;
    }
    function inViewer() {
      return open && big && mode === 'artifacts' && !comparing &&
        ['pdf', 'html', 'visualize'].includes(selected?.format);
    }
    function syncViewer() {
      const active = inViewer();
      panel.classList.toggle('ar-viewer', active);
      if (active) {
        const title = find('[data-viewer-title]');
        title.textContent = selected.title + (revision ? ' · 이전 기록' : '');
        title.title = origin(selected);
      }
      if (!viewer) return;
      // Move only the controls. Reparenting a live iframe reloads the page
      // and loses its scroll position and interactive state.
      const {bar, box} = viewer;
      if (active && bar.parentNode !== saveOriginal.parentNode) saveOriginal.before(bar);
      if (!active && bar.parentNode !== box.parentNode) box.before(bar);
      viewer.expand(active);
    }
    function focusDocument() {
      (preview.querySelector('iframe, .ar-image') || expand).focus({preventScroll:true});
    }
    function toggleExpanded() {
      big = !big;
      if (inViewer()) track(false);
      layout();
      if (inViewer()) focusDocument();
      else expand.focus({preventScroll:true});
    }
    function layout() {
      panel.hidden = !open;
      grip.hidden = !open || covers();
      panel.classList.toggle('ar-overlay', small.matches);
      panel.classList.toggle('ar-expanded', big);
      syncViewer();
      toggle.setAttribute('aria-expanded', String(open));
      toggle.title = open ? '오른쪽 패널 접기' : '자료 패널 열기 · 그림·표, 요청 목록';
      toggle.setAttribute('aria-label', toggle.title);
      toggle.title += ' (' + consoleView.panelShortcut + ')';
      toggle.querySelector('span').textContent = open ? '접기' : '자료';
      const inLibrary = mode === library;
      tablist.hidden = inbox.hidden = !inLibrary;
      back.hidden = heading.hidden = inLibrary;
      heading.textContent = inLibrary ? '' : mode === 'questions' ? '결과 질문' : '답할 질문';
      const player = returnsToPlayer();
      const destination = player ? '낭독' : tabs.find(tab => tab.dataset.view === library).textContent;
      back.querySelector('span').textContent = destination;
      back.setAttribute('aria-label', destination + (player || library === 'requests' ? '으로' : '로') + ' 돌아가기');
      panel.setAttribute('aria-label', inViewer() ? selected.title : inLibrary ? '세션 자료' : heading.textContent);
      if (covers()) {
        panel.setAttribute('role','dialog');
        panel.setAttribute('aria-modal','true');
      } else {
        panel.removeAttribute('role');
        panel.removeAttribute('aria-modal');
      }
      tabs.forEach(tab => {
        const current = open && tab.dataset.view === mode;
        tab.setAttribute('aria-selected', String(current));
        tab.tabIndex = current ? 0 : -1;
      });
      find('#ctb-figures').hidden = mode !== 'artifacts';
      const view = open ? mode : '';
      if (activeView !== view) {
        syncChatHistory(view);
        activeView = view;
        reading.readView(view);
        tools.view(view);
      }
      expand.setAttribute('aria-pressed', String(big));
      expand.title = big ? '목록으로 돌아가기' : '미리보기 확대';
      expand.setAttribute('aria-label', expand.title);
      if (big) expand.title += ' (Esc)';
      if (open) size();
      behind.forEach(node => { node.inert = covers(); });
      if (covers() && !panel.contains(document.activeElement)) focusPanel();
      reflow(true);
    }
    panel.onkeydown = e => {
      if (e.target.closest('dialog[open]')) return;
      if (inViewer() && !consoleView.blocked()) viewer?.keydown(e);
      if (!covers() || e.key !== 'Tab' || e.ctrlKey || e.metaKey || e.altKey) return;
      const tab = [...panel.querySelectorAll('button, input, textarea, summary, select, iframe, a[href], [tabindex="0"]')]
        .filter(n => !n.disabled && n.tabIndex >= 0 && n.getClientRects().length);
      if (!tab.length) return;
      const first = tab[0], last = tab[tab.length - 1];
      if (e.target === (e.shiftKey ? first : last)) {
        e.preventDefault();
        (e.shiftKey ? last : first).focus();
      }
    };
    function finishDrag(e) {
      if (!drag || drag.id !== e.pointerId) return;
      drag = null;
      save(WIDTH, fraction);
      reflow(true);
    }
    grip.onpointerdown = e => {
      if (e.button !== 0 || drag) return;
      e.preventDefault();
      grip.focus({preventScroll:true});
      grip.setPointerCapture(e.pointerId);
      drag = { id: e.pointerId, x: e.clientX, w: panel.offsetWidth };
    };
    grip.onpointermove = e => {
      if (!drag || e.pointerId !== drag.id) return;
      size(drag.w + drag.x - e.clientX);
      reflow(false);
    };
    grip.onpointerup = grip.onpointercancel = grip.onlostpointercapture = finishDrag;
    grip.ondblclick = () => { fraction = widthDefault; save(WIDTH, fraction); layout(); };
    grip.onkeydown = e => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const step = e.shiftKey ? 60 : 20;
      const deltas = {ArrowLeft: step, ArrowRight: -step, Home: -Infinity, End: Infinity};
      if (!(e.key in deltas)) return;
      e.preventDefault();
      size(panel.offsetWidth + deltas[e.key]);
      save(WIDTH, fraction);
      reflow(true);
    };
    // WebKit can deliver resize before updating the media query.
    function fitPanel() { if (open) layout(); }
    window.addEventListener('resize', fitPanel);
    small.addEventListener('change', fitPanel);

    function note(msg) {
      notice.textContent = msg;
      notice.hidden = !msg;
    }
    function blank(title, description, unlock) {
      compare.setAttribute('aria-pressed', 'false');
      saveOriginal.hidden = true;
      detail.hidden = true;
      empty.hidden = false;
      empty.querySelector('strong').textContent = title;
      empty.querySelector('span').textContent = description || '';
      find('[data-unlock]').hidden = !unlock;
      expand.disabled = true;
    }
    function clearPreview() {
      if (painting) painting.abort();
      painting = null;
      dropPages();
      releaseContent();
    }
    function dropPages() {
      warming?.abort();
      warming = null;
      pdfPages = new Map();
    }
    function releaseContent() {
      viewer?.bar.remove();
      viewer = null;
      urls.forEach(url => URL.revokeObjectURL(url));
      urls = [];
      preview.replaceChildren();
    }
    function pause() {
      clearTimeout(timer);
      if (fetching) fetching.abort();
      fetching = null;
    }
    function reset() {
      pause();
      fileOrigin = null;
      for (const job of downloads) job.abort();
      downloads.clear();
      linked = null;
      trail = [];
      attachments = [];
      if (versions) versions.abort();
      clearPreview();
      signature = '';
      items = shown = [];
      list.replaceChildren();
      select.replaceChildren();
      lib.hidden = true;
      note('');
      find('[data-workspace]').textContent = '';
      blank('그림과 표를 찾는 중…');
    }
    function close(remember = true) {
      open = big = false;
      if (remember && !small.matches) save(OPEN, '0');
      pause();
      layout();
      (opener && opener.getClientRects().length ? opener : toggle).focus({preventScroll:true});
      if (fileOrigin && opener === fileOrigin.source && opener.getClientRects().length) {
        // Docking can clamp scrollTop near the bottom, even when the
        // reader's text wraps exactly as it did before opening the file.
        const {scroll, offset} = fileOrigin;
        scroll.scrollTop += opener.getBoundingClientRect().top - scroll.getBoundingClientRect().top - offset;
      }
      fileOrigin = null;
      opener = null;
    }
    function focusPanel() {
      if (inViewer()) return focusDocument();
      const input = mode === 'questions' && !covers() && find('#ctb-questions textarea:enabled');
      // A hidden picker can still contain enabled buttons. Skip its entire
      // subtree so a text-only question receives focus on the first visit.
      const choice = mode === 'choices' && find('#ctb-choices :is([data-review-command],[data-review-menu],[data-review-choice],[data-menu-cancel],[data-usage-open],input,textarea):enabled:not([hidden],[hidden] *)');
      const target = mode === library ? tablist.querySelector('[aria-selected=true]') : input || choice || back;
      target.focus({preventScroll:true});
    }
    function offerChoices(requested=false) {
      // A command typed here can open a picker before the first result exists.
      // Unsolicited questions should never cover a phone or a live terminal.
      if ((!requested && (!consoleView.tail.inert || small.matches)) || big || drag || consoleView.blocked()) return;
      if (!requested && !open && stored(OPEN) === '0') return;
      if (open && (mode !== library || panel.contains(document.activeElement))) return;
      const input = workspace.querySelector('.con-input');
      if (small.matches && input.value) return;
      // A number-key switch places the caret in an empty composer first.
      // Preserve an actual draft, including one restored for this session.
      start('choices', !input.value);
      autoChoices = true;
    }
    function openQuestion(playerButton) {
      if (activeView !== 'questions') {
        questionOrigin = {view:activeView, target:playerButton || document.activeElement, expanded:big,
                          player:!!playerButton && !open};
      }
      start('questions');
    }
    function returnsToPlayer() {
      return mode === 'questions' && questionOrigin?.player;
    }
    function goBack() {
      if (returnsToPlayer()) toggleQuestions();
      else start(library);
    }
    function start(view, focus = true, expanded = false) {
      autoChoices = false;
      if (view === 'choices') find('#ctb-choices .su-list').scrollTop = 0;
      if (!open && focus) opener = document.activeElement;
      if (view === 'requests' || view === 'artifacts') library = view;
      if (mode !== view) {
        if (mode === 'artifacts') pause();
        mode = view;
        big = expanded;
      } else if (open && focus && view === 'questions') reading.readView(view);
      open = true;
      layout();
      if (focus) focusPanel();
      if (view === 'artifacts') {
        if (attachments.length || selected?.checkout) applyFilters();
        refresh();
      }
    }
    function toggleQuestions() {
      if (toggle.hidden) return false;
      if (activeView !== 'questions') return reading.askQuestion();
      const origin = questionOrigin;
      if (!origin.view) close(false);
      else start(origin.view, true, origin.expanded);
      if (origin.target.getClientRects().length) origin.target.focus({preventScroll:true});
      return true;
    }
    function toggleSection(view) {
      if (toggle.hidden) return false;
      if (activeView === view) close(false);
      else start(view);
      return true;
    }
    // A registered worktree's linked documents belong to the current answer,
    // not the shared checkout index. Never crawl or persist the other tree.
    function answerFiles(files) {
      const current = Object.values(files || {});
      const docs = current.filter(x => x.checkout && x.turn && !x.download);
      // A document reached through an answer's file leaves with that file.
      const stale = item => (item?.turn || item?.owner) && !current.some(x => x.id === (item.owner || item.id));
      for (const job of downloads) if (stale(job.item)) job.abort();
      if (!attachments.length && !docs.length && !stale(linked) && !stale(selected) && !stale(partner)) return;
      attachments = [...new Map(docs.map(x => [x.id, x])).values()];
      if (stale(linked)) linked = null;
      if (stale(selected) || stale(partner)) {
        clearPreview();
        selected = partner = null;
        trail = [];
        comparing = false;
        revision = '';
        list.replaceChildren();
        blank('자료를 선택하세요.');
      }
      if (open && mode === 'artifacts') applyFilters();
      else signature = '';
    }
    function openFile(item, source) {
      if (!source.isConnected || !name) return;
      const scroll = source.closest('.rd-scroll');
      fileOrigin = scroll && {source, scroll, offset:source.getBoundingClientRect().top - scroll.getBoundingClientRect().top};
      if (open && mode === 'artifacts') focusPanel();
      else start('artifacts');
      if (!panel.contains(source)) opener = source;
      visit(item);
    }
    function visit(item, position = place(item), from = []) {
      search.value = '';
      kind = 'all';
      count = BATCH;
      linked = item;
      choose(items.find(x => x.id === item.id) || item, false, false, position, from);
      applyFilters();
      const row = list.querySelector('[aria-current=true]');
      if (row) list.scrollTop += row.getBoundingClientRect().top - list.getBoundingClientRect().top;
    }
    function place(item) {
      const fragment = item.fragment || '';
      const position = {fragment};
      const page = /^page=(\d{1,6})\b/i.exec(fragment);
      if (item.format === 'pdf' && page) position.page = Number(page[1]) || 1;
      return position;
    }

    // A link inside a document. Its script can change the address, so an
    // outside address is only shown until the person chooses to open it.
    async function followLink(job, box, item, {href, name:filename, top}) {
      if (painting !== job) return;
      const area = box.parentNode;
      area.querySelector('[data-link-note]')?.remove();
      const status = node('div', '', 'ar-note');
      status.dataset.linkNote = '';
      status.setAttribute('role', 'status');
      const show = (...content) => { status.replaceChildren(...content); area.append(status); };
      if (/^(?:https?:)?\/\//i.test(href)) {
        const outside = node('a', '새 탭에서 열기');
        outside.href = href.startsWith('//') ? 'https:' + href : href;
        outside.target = '_blank';
        outside.rel = 'noopener noreferrer';
        return show(node('bdi', outside.href), ' ', outside);
      }
      if (/^data:/i.test(href)) {
        try {
          const blob = await (await fetch(href)).blob();
          return saveBlob(blob, filename || '첨부.' + (blob.type.split('/')[1] || 'bin').replace(/\W.*/, ''));
        } catch (_) { return show('문서에 포함된 파일을 읽지 못했습니다.'); }
      }
      if (/^(?!file:|run:)[a-z][a-z\d+.-]*:/i.test(href)) return show('이 링크는 열 수 없습니다 · ' + href.slice(0, 200));
      const query = new URLSearchParams({href});
      if (item.turn) query.set('turn', item.turn);
      show('링크를 여는 중…');
      let file;
      try {
        file = await (await request('/' + item.id + '/link?' + query, job)).json();
      } catch (err) {
        if (painting === job) show(node('bdi', href), ' · ' + err.message);
        return;
      }
      if (painting !== job) return;
      file.owner = item.turn ? item.id : item.owner;
      if (file.download) {
        const save = node('button', file.title + ' 다운로드');
        save.type = 'button';
        save.onclick = () => download(file, save);
        show(save);
        return save.click();
      }
      location.top = top;
      visit(file, place(file), [...trail, {item, position:location}]);
      if (inViewer()) focusDocument();
    }
    back.onclick = goBack;
    inbox.onclick = () => start('choices');
    tabs.forEach((tab, i) => {
      tab.onclick = () => start(tab.dataset.view);
      tab.onkeydown = event => {
        if (event.ctrlKey || event.metaKey || event.altKey) return;
        const index = {ArrowRight:(i+1)%tabs.length, ArrowLeft:(i+tabs.length-1)%tabs.length,
                       Home:0, End:tabs.length-1}[event.key];
        if (index === undefined) return;
        event.preventDefault();
        tabs[index].focus();
        tabs[index].click();
      };
    });
    function bind(next, item, hit) {
      const allowed = next && /^(?:claude|codex)_/.test(next) && !(item && item.shell);
      toggle.hidden = !allowed;
      const switching = name !== next;
      if (switching && name && activeView === 'questions') {
        const place = reading.questionPosition();
        if (place) {
          place.focus = document.activeElement !== workspace.querySelector('.con-input');
          parked.set(name, {place, library, origin:questionOrigin});
        }
      }
      const resume = !hit && switching && allowed && control.token({silent:true}) && (parked.get(next) || takeBookmark(next));
      if (switching) parked.delete(next);
      reading.bind(allowed ? next : null, resume?.place, hit);
      tools.bind(allowed ? next : null, item);
      const nextScope = allowed && next.replace(/^[^_]+_/, '');
      // A newly started peer can be opened before the first board update.
      // Retain the choice, then revalidate it against the server's item IDs.
      const nextPath = (item && item.path) || (nextScope && nextScope === scope ? path : undefined);
      if (next === name && nextPath === path && (allowed || !open)) return;
      const same = allowed && scope === nextScope && path === nextPath;
      name = next;
      path = nextPath;
      scope = nextScope;
      opener = null;
      reset();
      if (!same) {
        search.value = '';
        kind = 'all';
        count = BATCH;
        selected = partner = null;
        revision = '';
        track(true);
        comparing = false;
      }
      big = false;
      if (resume) {
        library = resume.library;
        questionOrigin = {...resume.origin, player:false};
        start('questions', false);
        if (resume.place.focus && !consoleView.blocked()) back.focus({preventScroll:true});
        return resume.place.focus;
      }
      if (!switching && allowed && activeView === 'questions') return;
      // Never prompt on landing. Only auto-dock on a wide, authenticated
      // console. An explicit desktop choice wins on subsequent visits.
      const auto = path && innerWidth >= 1240 && control.token({silent:true});
      const keepOpen = open && (activeView !== 'questions' || !!questionOrigin?.view);
      if (allowed && !small.matches && (keepOpen || stored(OPEN) === '1' || (stored(OPEN) === null && auto))) {
        start(open && mode === 'choices' && !autoChoices ? mode : library, false);
      }
      else { open = false; layout(); }
    }
    function togglePanel(shortcut = false) {
      if (toggle.hidden || workspace.parentNode.querySelector('dialog[open]')) return false;
      const typing = shortcut && document.activeElement === workspace.querySelector('.con-input');
      if (typing) opener = document.activeElement;
      if (open) close();
      else {
        if (!small.matches) save(OPEN, '1');
        start(library, !typing || small.matches);
      }
      return true;
    }
    toggle.onclick = () => togglePanel();
    dismiss.onclick = () => close();
    expand.onclick = toggleExpanded;
    find('[data-unlock]').onclick = () => { if (control.token()) { refresh(); reading.refresh(true); } };
    window.addEventListener('ctb-token-entered', () => {
      if (!name) return;
      refresh();
      reading.refresh();
      tools.refresh();
    });
    find('[data-refresh]').onclick = () => {
      signature = '';
      if (preview.querySelector('[data-error]')) clearPreview();
      refresh();
    };
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) clearTimeout(timer);
      else if (open) refresh();
    });

    function locked() {
      parked.clear();
      try { sessionStorage.removeItem(bookmarkKey); } catch (_) {}
      reset();
      selected = partner = null;
      revision = '';
      track(true);
      big = false;
      layout();
      blank('제어 토큰이 필요합니다', '프로젝트 파일과 이전 대화를 보려면 이 기기에서 한 번 인증하세요.', true);
    }

    async function request(suffix, controller) {
      const token = control.token({silent:true});
      const url = control.api('/api/sessions/' + encodeURIComponent(name) + '/artifacts' + suffix);
      const res = await fetch(url, { signal:controller.signal, cache:'no-store', headers:{'X-CTB-Secret':token} });
      if (res.ok) return res;
      if (!controller.signal.aborted && res.status === 403 && control.token({silent:true}) === token) {
        control.clear();
        tools.lock();
        reading.lock();
        locked();
      }
      const err = await res.json().catch(() => ({}));
      throw Object.assign(new Error(err.detail || '결과를 불러오지 못했습니다.'), {status:res.status});
    }

    function offerReload(box, item, err) {
      if (!item?.turn || ![404, 409].includes(err.status)) return;
      const retry = node('button', '답변 링크 새로고침');
      retry.type = 'button';
      retry.dataset.reloadAnswerFiles = '';
      retry.onclick = async () => {
        retry.disabled = true;
        try { await reading.reloadAnswerFiles(item, retry); }
        catch (error) { box.replaceChildren(error.message, ' ', retry); }
        finally { retry.disabled = false; }
      };
      box.append(' ', retry);
    }

    function saveBlob(blob, filename) {
      const save = node('a');
      save.href = URL.createObjectURL(blob);
      save.download = filename;
      document.body.appendChild(save);
      save.click();
      save.remove();
      setTimeout(() => URL.revokeObjectURL(save.href), 30000);
    }

    async function download(item, source, version = '') {
      if (!name || !source.isConnected || source.hasAttribute('aria-busy')) return;
      const job = new AbortController();
      job.item = item;
      downloads.add(job);
      source.setAttribute('aria-busy', 'true');
      if (source.nextElementSibling?.classList.contains('rd-download-error')) source.nextElementSibling.remove();
      const query = new URLSearchParams();
      if (item.turn) query.set('turn', item.turn);
      if (version) query.set('revision', version);
      try {
        const res = await request('/' + item.id + '/download' + (query.toString() ? '?' + query : ''), job);
        const blob = await res.blob();
        if (job.signal.aborted) return;
        // Keep the control token out of URLs, browser history and saved filenames.
        saveBlob(blob, item.path ? item.path.split('/').pop() : item.title);
      } catch (err) {
        if (job.signal.aborted) return;
        if (source === saveOriginal) {
          if (selected?.id !== item.id) return;
          note(err.message);
          offerReload(notice, item, err);
        } else {
          const reason = node('span', err.message, 'rd-download-error');
          reason.setAttribute('role', 'alert');
          offerReload(reason, item, err);
          source.after(reason);
        }
      } finally {
        downloads.delete(job);
        source.removeAttribute('aria-busy');
      }
    }
    saveOriginal.onclick = () => download(selected, saveOriginal, revision);

    async function refresh() {
      if (!open || mode !== 'artifacts' || fetching || document.hidden) return;
      if (!control.token({silent:true})) return locked();
      clearTimeout(timer);
      const job = fetching = new AbortController();
      const deadline = setTimeout(() => job.abort(), 15000);
      let delay = 4000;
      try {
        const res = await request(signature ? '?since=' + encodeURIComponent(signature) : '', job);
        const data = await res.json();
        if (fetching !== job) return;
        if (data.unchanged) return;
        if (!Array.isArray(data.items)) throw new Error('그림·표 목록을 읽지 못했습니다.');
        signature = data.fingerprint;
        const newer = items.length && data.items.length && items[0].version !== data.items[0].version;
        items = data.items;
        if (!tracking && newer) follow.setAttribute('data-new', '');
        find('[data-workspace]').textContent = data.workspace;
        note(data.indexing ? '이전 기록을 더 읽는 중…' : data.limited ? '일부 큰 파일 또는 오래된 기록이 제외되었습니다.' : '');
        if (data.indexing) delay = 650;
        applyFilters();
      } catch (err) {
        if (fetching !== job) return;
        signature = '';
        const msg = job.signal.aborted ? '응답 지연 · 다시 시도 중' : err.message;
        if (!items.length && !linked && !attachments.length) blank('목록을 불러오지 못했습니다', msg);
        else note('갱신 지연 · ' + msg);
        delay = 9500;
      } finally {
        clearTimeout(deadline);
        if (fetching === job) {
          fetching = null;
          if (open && mode === 'artifacts' && !document.hidden) timer = setTimeout(refresh, delay);
        }
      }
    }

    function track(on) {
      tracking = on;
      follow.setAttribute('aria-pressed', String(on));
      follow.title = on ? '최신 결과 자동 표시 중 · 눌러서 고정' : '가장 최근 결과로 이동하고 계속 따라가기';
      if (on) follow.removeAttribute('data-new');
    }

    function rows() {
      const previous = list.scrollTop;
      const focus = list.contains(document.activeElement) && document.activeElement.dataset;
      let restore;
      const contents = document.createDocumentFragment();
      for (const item of shown.slice(0, count)) {
        const row = find('[data-row]').content.firstElementChild.cloneNode(true);
        row.dataset.item = item.id;
        if (focus && focus.item === item.id) restore = row;
        row.setAttribute('aria-current', String(!!selected && selected.id === item.id));
        row.title = item.title + '\n' + origin(item) + '\n' + date(item.modified);
        row.querySelectorAll('svg').forEach(icon => {
          if (!icon.classList.contains('ar-' + item.kind)) icon.remove();
        });
        row.querySelector('strong').textContent = item.title;
        row.querySelector('small').textContent = origin(item);
        row.querySelector('time').textContent = date(item.modified, true);
        const li = node('div');
        li.setAttribute('role', 'listitem');
        li.appendChild(row);
        if (selected && selected.id !== item.id && selected.kind === item.kind) {
          const pair = node('button', '비교');
          pair.dataset.pair = item.id;
          if (focus && focus.pair === item.id) restore = pair;
          pair.setAttribute('aria-pressed', String(!!partner && partner.id === item.id));
          pair.title = item.title + ' · 선택한 ' + ({table:'표와', figure:'그림과', document:'문서와'})[item.kind] + ' 비교';
          pair.setAttribute('aria-label', pair.title);
          li.appendChild(pair);
        }
        contents.appendChild(li);
      }
      if (count < shown.length) {
        const more = node('button', '이전 결과 더 보기 · ' + (shown.length - count) + '개 남음');
        more.dataset.more = '';
        more.onclick = () => { count += BATCH; rows(); };
        contents.appendChild(more);
      }
      list.replaceChildren(contents);
      list.scrollTop = tracking ? 0 : previous;
      if (restore && restore.getClientRects().length) restore.focus({preventScroll:true});
      else if (focus) (comparing ? compare : follow).focus({preventScroll:true});
    }

    function applyFilters() {
      const query = search.value.trim().toLowerCase();
      // A linked document may predate the first batch or still be indexing.
      let catalogue = attachments.length
        ? [...items, ...attachments].sort((a,b) => b.modified - a.modified) : items;
      if (linked) {
        const index = catalogue.findIndex(x => x.id === linked.id);
        if (index < 0 || index >= count) {
          catalogue = [catalogue[index] || linked, ...catalogue.filter(x => x.id !== linked.id)];
        }
      }
      const matching = catalogue.filter(x => !query || [x.title, origin(x), x.format, date(x.modified)]
        .join(' ').toLowerCase().includes(query));
      shown = matching.filter(x => kind === 'all' || x.kind === kind);
      lib.hidden = !catalogue.length;
      filters.forEach(b => {
        const k = b.dataset.kind;
        const total = k === 'all' ? matching.length : matching.filter(x => x.kind === k).length;
        b.setAttribute('aria-pressed', String(kind === k));
        b.textContent = ({all:'전체', figure:'그림', table:'표', document:'문서'})[k] + ' ' + total;
      });
      const kept = selected && shown.find(x => x.id === selected.id);
      const next = !tracking && kept ? kept : shown[0];
      const other = partner && shown.find(x => x.id === partner.id);
      const pairChanged = partner && (!other || other.version !== partner.version);
      if (partner && !other) comparing = false;
      partner = other;
      if (!next) {
        if (versions) versions.abort();
        clearPreview();
        selected = null;
        if (big) { big = false; layout(); }
        if (catalogue.length) blank('일치하는 결과가 없습니다', '검색어나 종류를 바꿔 보세요.');
        else blank('아직 표시할 자료가 없습니다', '대화에 나온 표와 프로젝트의 그림·표·PDF가 여기에 표시됩니다.');
      } else if (pairChanged || !kept || next.id !== selected.id ||
                 next.version !== selected.version || !preview.childElementCount) {
        choose(next, tracking, !!kept && !tracking);
      }
      rows();
    }

    function filter() {
      linked = null;
      count = BATCH;
      track(true);
      revision = '';
      comparing = false;
      selected = partner = null;
      applyFilters();
    }
    filters.forEach(b => { b.onclick = () => { kind = b.dataset.kind; filter(); }; });
    search.oninput = filter;
    list.onclick = e => {
      const pair = e.target.closest('[data-pair]');
      if (pair) {
        const other = shown.find(x => x.id === pair.dataset.pair);
        if (!other || !selected || selected.kind !== other.kind) return;
        track(false);
        partner = partner && partner.id === other.id ? null : other;
        otherLocation = {};
        revision = select.value = '';
        comparing = !!partner;
        draw();
        rows();
        return;
      }
      const hit = e.target.closest('[data-item]');
      if (!hit) return;
      const next = shown.find(x => x.id === hit.dataset.item);
      if (!next) return;
      choose(next, false);
      rows();
    };
    follow.onclick = () => {
      if (tracking) track(false);
      else filter();
    };
    select.onchange = () => {
      partner = null;
      revision = select.value;
      comparing = false;
      track(false);
      draw();
      rows();
    };
    compare.onclick = () => {
      partner = null;
      comparing = !comparing;
      otherLocation = {...location};
      draw();
      rows();
    };

    function choose(item, auto, keep, position = {}, from = []) {
      track(auto);
      selected = item;
      if (linked && linked.id !== item.id) linked = null;
      if (!keep) { trail = from; revision = ''; comparing = false; partner = null; location = position; otherLocation = {}; }
      empty.hidden = true;
      detail.hidden = false;
      expand.disabled = false;
      saveOriginal.hidden = !item.path;
      find('[data-title]').textContent = item.title;
      find('[data-title]').title = item.title;
      find('[data-origin]').textContent = origin(item);
      find('[data-origin]').title = origin(item);
      find('[data-format]').textContent = item.format === 'visualize' ? 'Codex' : item.format.toUpperCase();
      const stamp = date(item.modified);
      find('[data-date]').textContent = stamp;
      find('[data-date]').hidden = false;
      select.hidden = true;
      select.replaceChildren(new Option('현재 · ' + stamp, ''));
      draw();
      loadHistory(item);
    }

    // History follows the file. A page or sheet change may finish while
    // Git is still reading older revisions of that same file.
    async function loadHistory(item) {
      if (versions) versions.abort();
      if (!item.path || item.turn || item.followed) return;
      const job = versions = new AbortController();
      const deadline = setTimeout(() => job.abort(), 16000);
      let data;
      try {
        const res = await request('/' + item.id + '/history', job);
        data = await res.json();
        if (job.signal.aborted || versions !== job) return;
        if (!Array.isArray(data.versions)) throw new Error();
      } catch (_) {
        if (versions === job && selected === item && open && mode === 'artifacts') {
          note('이전 버전 목록을 읽지 못했습니다.');
        }
        return;
      } finally {
        clearTimeout(deadline);
        if (versions === job) versions = null;
      }
      for (const v of data.versions) {
        const what = v.source === 'git' ? 'Git ' + v.id.slice(4, 11) : '저장본';
        select.add(new Option(what + ' · ' + date(v.modified), v.id));
      }
      if (revision && !data.versions.some(v => v.id === revision)) {
        select.add(new Option('선택한 기록', revision));
      }
      if (data.versions.length) {
        select.options[0].text = '현재 · ' + date(item.modified, true) + ' · 이전 기록 ' + data.versions.length + '개';
        select.options[0].title = date(item.modified);
      }
      select.value = revision;
      select.hidden = select.options.length <= 1;
      find('[data-date]').hidden = !select.hidden;
    }

    function documentFrame(title, sandbox) {
      const frame = node('iframe');
      frame.setAttribute('sandbox', sandbox);
      frame.referrerPolicy = 'no-referrer';
      frame.title = title;
      return frame;
    }

    // The frame's load event only says the empty shell finished loading.
    // Wait for that specific frame to acknowledge parsing the document.
    function loadFrame(job, box, item, html, position) {
      return new Promise(resolve => {
        const frame = documentFrame(item.title, 'allow-scripts');
        const {port1, port2} = new MessageChannel();
        const deadline = setTimeout(dispose, 5000);
        function dispose() {
          clearTimeout(deadline);
          job.signal.removeEventListener('abort', dispose);
          port1.close();
          frame.remove();
          resolve(false);
        }
        job.signal.addEventListener('abort', dispose, {once:true});
        port1.onmessage = event => {
          if (painting !== job || !frame.isConnected) return;
          if (event.data === 'rendered') {
            clearTimeout(deadline);
            if (position.fragment || position.top) {
              // Returning restores where the link was, not the first anchor.
              port1.postMessage({type:'place', top:position.top, fragment:position.top ? '' : position.fragment});
            }
            if (!comparing) {
              viewer = window.ctbDocumentView.html(box, frame, port1);
              syncViewer();
            }
            resolve(true);
            return;
          }
          if (!open || mode !== 'artifacts') return;
          if (event.data === 'release') return consoleView.hideHints();
          if (inViewer() && event.data?.type === 'pages') return viewer.update(event.data);
          if (document.activeElement !== frame) return;
          if (inViewer() && event.data === 'exit-viewer') return toggleExpanded();
          if (inViewer() && event.data?.type === 'zoom') return viewer.zoom(event.data.key);
          if (event.data?.type === 'link') return followLink(job, box, item, event.data);
          if (event.data?.type === 'navigate') consoleView.sessionKey(event.data);
        };
        frame.addEventListener('load', () => {
          if (painting !== job || !frame.contentWindow) return;
          frame.contentWindow.postMessage(html, '*', [port2]);
        }, {once:true});
        // Older cached shells cannot acknowledge the document.
        frame.src = control.api('/static/artifact-frame.html?v=4');
        box.appendChild(frame);
      });
    }

    async function htmlView(job, box, item, html, position) {
      const status = node('div', '미리보기를 여는 중…', 'ar-note');
      status.setAttribute('role', 'status');
      box.classList.add('ar-html');
      box.appendChild(status);
      for (let attempt = 0; attempt < 2; attempt++) {
        if (attempt) status.textContent = '미리보기를 다시 여는 중…';
        if (await loadFrame(job, box, item, html, position)) {
          status.remove();
          return;
        }
        if (job.signal.aborted) throw job.signal.reason;
        if (!box.isConnected) return;
      }
      status.dataset.error = '';
      if (item.format === 'html') {
        // Self-contained reports can still be read without a message
        // channel. Keep the document's CSP and disable scripts entirely.
        const frame = documentFrame(item.title, '');
        // A srcdoc otherwise resolves the report's #links against the dashboard.
        frame.srcdoc = '<!doctype html><base href="about:srcdoc">' + html;
        box.before(status);
        box.appendChild(frame);
        status.textContent = '응답 없음 · 스크립트 없이 표시 중';
      } else {
        status.textContent = '시각화 미리보기를 열지 못했습니다.';
      }
      const retry = node('button', '다시 시도');
      retry.type = 'button';
      retry.onclick = () => draw();
      status.append(' ', retry);
    }

    // One page at a time: the server renders two documents at once for everyone.
    async function warmPages(item, query, page, total) {
      const pages = pdfPages;
      warming?.abort();
      const turn = warming = new AbortController();
      for (const key of pages.keys()) if (Math.abs(key - page) > 2) pages.delete(key);
      for (const next of [page+1, page-1, page+2]) {
        if (next < 1 || next > total) continue;
        // A page already on its way keeps loading, even if the reader moves on.
        if (!pages.has(next)) {
          const params = new URLSearchParams(query);
          if (next > 1) params.set('page', next);
          else params.delete('page');
          const job = new AbortController();
          const deadline = setTimeout(() => job.abort(), 16000);
          const loading = request('/' + item.id + (params.toString() ? '?' + params : ''), job)
            .then(async r => ({blob:await r.blob(), headers:r.headers}))
            // The page itself reports the failure when it is opened.
            .catch(() => { if (pages.get(next) === loading) pages.delete(next); })
            .finally(() => clearTimeout(deadline));
          pages.set(next, loading);
        }
        await pages.get(next);
        if (turn.signal.aborted) return;
      }
    }
    async function heldPage(page, job) {
      const loading = pdfPages.get(page);
      const held = loading && await Promise.race([loading, new Promise((_, reject) => {
        job.signal.addEventListener('abort', () => reject(job.signal.reason), {once:true});
      })]);
      return held && new Response(held.blob, {headers:held.headers});
    }

    async function view(job, item, version, position, turning = false) {
      const area = node('div', undefined, 'ar-view');
      if (comparing) {
        const text = partner ? item.title + ' · ' + date(item.modified, true) : version ? '이전 값' : '현재 파일';
        const caption = node('div', text, 'ar-caption');
        caption.title = item.title + '\n' + origin(item);
        area.appendChild(caption);
      }
      const box = node('div', undefined, 'ar-scroll');
      box.tabIndex = 0;
      area.appendChild(box);
      if (trail.length && !comparing) {
        const previous = trail[trail.length-1];
        const crumb = node('button', '‹ ' + previous.item.title, 'ar-return');
        crumb.type = 'button';
        crumb.title = previous.item.title + '(으)로 돌아가기';
        crumb.setAttribute('aria-label', crumb.title);
        crumb.onclick = () => {
          visit(previous.item, previous.position, trail.slice(0, -1));
          focusDocument();
        };
        area.prepend(crumb);
      }
      if (!turning) preview.appendChild(area);
      const query = new URLSearchParams();
      if (item.turn) query.set('turn', item.turn);
      if (version) query.set('revision', version);
      const fetchView = () => request('/' + item.id + (query.toString() ? '?' + query : ''), job);
      if (position.sheet) query.set('sheet', position.sheet);
      if (position.page > 1) query.set('page', position.page);
      let response;
      try {
        response = turning && await heldPage(position.page || 1, job) || await fetchView();
      } catch (err) {
        if (painting !== job || err.status !== 404 || !(position.sheet || position.page > 1)) throw err;
        query.delete('page');
        query.delete('sheet');
        position.page = 1;
        response = await fetchView();
        area.append(node('div', '선택한 페이지나 시트가 없어 첫 항목을 표시합니다.', 'ar-note'));
      }
      if (painting !== job) return;
      const navigate = (values, focus) => {
        if (painting !== job) return;
        track(false);
        Object.assign(position, values);
        draw({position, focus});
      };
      if (item.kind === 'table') {
        const data = await response.json();
        if (painting !== job) return;
        if (data.sheet) {
          position.sheet = data.sheet;
          window.ctbDocumentView.worksheet(box, data, navigate);
        }
        if (data.rows.length) box.appendChild(tableView(data));
        else box.appendChild(node('div', '빈 표입니다.', 'ar-note'));
        if (data.truncated) area.appendChild(node('div', '미리보기에 일부 행·열 또는 긴 셀만 표시됩니다.', 'ar-note'));
      } else if (item.format === 'markdown') {
        const data = await response.json();
        if (painting !== job) return;
        box.classList.add('ar-markdown');
        box.appendChild(reading.renderProse(data));
        if (position.fragment) {
          const slug = text => text.normalize('NFC').trim().toLowerCase()
            .replace(/[^\p{L}\p{M}\p{N}\s_-]/gu, '').replace(/\s+/g, '-');
          const target = slug(position.fragment);
          const section = [...box.querySelectorAll('h1,h2,h3,h4,h5,h6')].find(h => slug(h.textContent) === target);
          if (section) box.scrollTop = section.getBoundingClientRect().top - box.getBoundingClientRect().top - 12;
          else area.append(node('div', '링크의 소제목을 찾지 못해 처음부터 표시합니다.', 'ar-note'));
        }
      } else if (item.format === 'visualize' || item.format === 'html') {
        const html = await response.text();
        if (painting !== job) return;
        await htmlView(job, box, item, html, position);
      } else {
        const blob = await response.blob();
        if (painting !== job) return;
        const total = Number(response.headers.get('X-CTB-Pages'));
        const image = node('img');
        image.alt = item.title;
        image.draggable = false;
        image.onerror = () => {
          box.dataset.error = '';
          box.replaceChildren(node('div', '그림을 읽지 못했습니다.', 'ar-note'));
        };
        // An SVG opened in its own tab must not inherit the dashboard's
        // origin. A data URL stays opaque even outside this image element.
        if (item.format === 'svg') {
          const src = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result);
            reader.onerror = () => reject(new Error('SVG 파일을 읽지 못했습니다.'));
            reader.readAsDataURL(blob);
          });
          if (painting !== job) return;
          image.src = src;
        } else {
          image.src = URL.createObjectURL(blob);
          if (turning) {
            // Only a page turn within the same PDF may keep the old image
            // visible. Switching files, sessions or tokens clears it at once.
            try {
              await image.decode();
              if (job.signal.aborted || painting !== job) throw job.signal.reason;
            } catch (_) {
              URL.revokeObjectURL(image.src);
              throw new Error('PDF 페이지를 읽지 못했습니다.');
            }
            releaseContent();
            preview.appendChild(area);
          }
          urls.push(image.src);
        }
        let links = [];
        try { links = JSON.parse(response.headers.get('X-CTB-Links') || '[]'); } catch (_) { /* The page is still readable. */ }
        const controls = window.ctbDocumentView.image(box, image, {
          links, openLink:target => typeof target === 'number' ? navigate({page:target}, 'viewport')
            : followLink(job, box, item, {href:target}),
          signal:job.signal, pin:() => track(false), navigate,
          total, position,
        });
        if (!comparing && item.format === 'pdf') {
          viewer = controls;
          syncViewer();
          if (total > 1) {
            const page = position.page || 1;
            pdfPages.set(page, Promise.resolve({blob, headers:response.headers}));
            warmPages(item, query, page, total);
          }
        }
      }
      if (response.headers.get('X-CTB-Snapshot') === 'failed') {
        area.appendChild(node('div', '이 버전을 보관하지 못했습니다.', 'ar-note'));
      }
    }

    async function draw(refocus) {
      const turning = !!refocus && !!viewer && !comparing && selected.format === 'pdf';
      if (turning) painting.abort();
      else clearPreview();
      syncViewer();
      const downloadLabel = revision ? '선택한 버전 다운로드' : '원본 다운로드';
      saveOriginal.setAttribute('aria-label', downloadLabel);
      saveOriginal.title = downloadLabel + ' · ' + selected.path;
      compare.hidden = !revision && !partner;
      compare.setAttribute('aria-pressed', String(comparing));
      compare.textContent = comparing ? '비교 닫기' : '현재와 비교';
      const job = painting = new AbortController();
      const deadline = setTimeout(() => job.abort(), 16000);
      preview.setAttribute('aria-busy', 'true');
      const left = partner ? otherLocation : location;
      const jobs = [view(job, partner || selected, revision, left, turning)];
      if (comparing) jobs.push(view(job, selected, '', partner ? location : otherLocation));
      try {
        await Promise.all(jobs);
        if (painting === job && comparing && selected.kind === 'table') compareTables(preview, !!partner);
        if (painting === job && refocus && document.activeElement === document.body) {
          const area = preview.children[refocus.position === left ? 0 : 1];
          const target = (viewer?.bar || area).querySelector('[data-' + refocus.focus + ']:enabled') ||
            area.querySelector('.ar-scroll');
          if (target) target.focus({preventScroll:true});
        } else if (painting === job && inViewer() && document.activeElement === expand) {
          focusDocument();
        }
      } catch (e) {
        if (painting === job) {
          dropPages();
          releaseContent();
          const failure = node('div', job.signal.aborted
            ? '미리보기 응답이 늦습니다. 다시 시도하세요.' : e.message, 'ar-note');
          failure.dataset.error = '';
          offerReload(failure, selected, e);
          preview.replaceChildren(failure);
        }
      } finally {
        clearTimeout(deadline);
        if (painting === job) preview.removeAttribute('aria-busy');
      }
    }

    function escape() {
      if (reading.closeHandoff()) return true;
      if (tools.escape()) return true;
      if (!open) return reading.escape();
      if (mode === 'requests' && (covers() || panel.contains(document.activeElement)) && reading.clearSelection()) return true;
      if (big) toggleExpanded();
      else if (!covers() && mode !== library && panel.contains(document.activeElement)) goBack();
      else if (covers() || panel.contains(document.activeElement)) close();
      else return reading.escape();
      return true;
    }
    function beginPrompt(session, text) {
      const command = text.trim();
      const claudeModel = session.startsWith('claude_') && command === '/model';
      if (!claudeModel && !(session.startsWith('codex_') && /^\/[a-z][\w-]*$/i.test(command))) {
        return reading.beginPrompt(session, text);
      }
      // Native menus have no assistant receipt. Keep tracking a skill until
      // its own delivery is followed by a real terminal menu.
      const receipt = /^(?:\/model|\/permissions|\/usage)$/.test(command) ? null : reading.beginPrompt(session, text);
      return (status, body) => {
        receipt?.(status, body);
        if (name === session && status === 200 && body?.submitted !== false && !body?.answer_field && !body?.queued) {
          tools.watchMenu(command);
        }
      };
    }
    function ownsKeys(readerNavigation) {
      // The view toggle keeps focus so a second press can restore the view.
      // Previous request and jump to end still work from the reader itself.
      return covers() || tools.ownsKeys() || (!readerNavigation && reading.ownsKeys()) ||
        (open && (panel.contains(document.activeElement) || grip === document.activeElement));
    }
    return { bind, ownsKeys, escape, togglePanel, toggleSection, toggleQuestions, visibleAnswer:reading.visibleAnswer,
      findQuestions:reading.findQuestions, toggleReader:reading.toggleReader,
      listen:reading.listen, pauseSpeech:reading.pauseSpeech, questionPending:reading.questionPending,
      choiceSubmitted:tools.choiceSubmitted, choiceRefused:() => tools.refresh(true), beginPrompt,
      mapLines:reading.mapLines, stepAnswer:reading.stepAnswer, showLog:reading.showLog };
  };
  window.ctbArtifacts.questionSession = () => {
    try {
      if (control.token({silent:true})) return JSON.parse(sessionStorage.getItem(bookmarkKey))?.name;
    } catch (_) {}
  };
})();
