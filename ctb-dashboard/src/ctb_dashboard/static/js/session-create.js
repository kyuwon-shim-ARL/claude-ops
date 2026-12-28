/* "새 세션" — start an agent session from the dashboard.
 *
 * Three things the phone could not do before: open a session for a project
 * that has none, make a new project, and branch off a worktree. All of it goes
 * through POST /api/sessions/create, which is control-token gated like every
 * other write.
 *
 * The naming rules are duplicated from session_create.py on purpose: the
 * server is the authority and rejects anything invalid, but a name that will
 * be refused should be visible as refused before a round trip, next to the
 * field you would fix. The server's answer still wins -- nothing here decides
 * whether a create happens.
 *
 * Requires control-token.js (window.ctbControl). No inline handlers: the page
 * runs under a CSP with a nonce.
 */
(function () {
  'use strict';

  /* The VSCode webview is a different origin: the extension hands it this
   * page's markup as a string, so a relative '/api/...' resolves against
   * vscode-webview:// and never reaches the server. The extension sets
   * CTB_API_BASE; in a browser it is unset and nothing changes. */
  function api(path) { return (window.CTB_API_BASE || '') + path; }


  /* --- pure logic (tested through node; see test_session_create_js.py) ---- */

  var PROJECT_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
  var WORKTREE_RE = /^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$/;
  var AGENT_KEY = 'ctb.preferredAgent';

  function preferredAgent() {
    try {
      var stored = localStorage.getItem(AGENT_KEY);
      if (stored === 'codex' || stored === 'claude') return stored;
    } catch (e) { /* use the open console */ }
    return window.ctbConsole && window.ctbConsole.currentAgent &&
      window.ctbConsole.currentAgent() === 'codex' ? 'codex' : 'claude';
  }

  function rememberAgent(agent) {
    try { localStorage.setItem(AGENT_KEY, agent); } catch (e) { /* private browsing */ }
  }

  function sessionNameFor(project, worktree, shell, agent) {
    var prefix = agent === 'codex' && !shell ? 'codex_' : 'claude_';
    var base = worktree ? prefix + project + '_wt_' + worktree
                        : prefix + project;
    return shell ? base + '_sh' : base;
  }

  /* Turn the form state into a request body, or an error to show.
   * Returns {payload, session, worktree} or {error}. */
  function buildRequest(s) {
    s = s || {};
    var isNew = s.mode === 'new';
    var project = ((isNew ? s.newProject : s.project) || '').trim();

    if (!project) {
      return { error: isNew ? '새 프로젝트 이름을 입력하세요'
                            : '프로젝트를 선택하세요' };
    }
    if (!PROJECT_RE.test(project)) {
      return { error: "프로젝트 이름은 영문자/숫자로 시작하고 영문자, 숫자, '.', '_', '-'만 쓸 수 있습니다" };
    }

    var worktree = null;
    if (s.wtMode === 'existing') {
      worktree = (s.wtExisting || '').trim();
      if (!worktree) return { error: '워크트리를 선택하세요' };
    } else if (s.wtMode === 'new') {
      worktree = (s.wtNew || '').trim();
      if (!worktree) return { error: '새 워크트리 이름을 입력하세요' };
      if (!WORKTREE_RE.test(worktree)) {
        return { error: "워크트리 이름은 '-'로 시작할 수 없고 영문자, 숫자, '_', '-'만 쓸 수 있습니다" };
      }
    }

    /* A worktree needs a repo to branch from. Caught here so the reason is
     * visible while the checkbox that causes it is still on screen. */
    if (worktree && isNew && !s.gitInit) {
      return { error: 'git 저장소로 초기화해야 워크트리를 만들 수 있습니다' };
    }
    if (worktree && !isNew && s.projectIsGit === false) {
      return { error: '이 프로젝트는 git 저장소가 아니라 워크트리를 만들 수 없습니다' };
    }

    var payload = {};
    if (isNew) {
      payload.new_project = project;
      payload.git_init = s.gitInit !== false;
    } else {
      payload.project = project;
    }
    if (worktree) payload.worktree = worktree;
    if (s.shell) payload.shell = true;
    /* Claude is the default and is left off the wire; a bash-only session has
     * no agent to choose. */
    var codex = s.agent === 'codex' && !s.shell;
    if (codex) payload.agent = 'codex';

    return {
      payload: payload,
      session: sessionNameFor(project, worktree, s.shell, codex ? 'codex' : 'claude'),
      worktree: worktree,
    };
  }

  /* Where the session will run -- shown before creating so a wrong pick is
   * obvious. Mirrors the path convention in session_create.py. */
  function previewPath(root, project, worktree) {
    var base = (root || '~/projects').replace(/\/$/, '') + '/' + project;
    return worktree ? base + '/.claude/worktrees/' + worktree : base;
  }

  function filterProjects(projects, query) {
    var q = (query || '').trim().toLowerCase();
    if (!q) return projects.slice();
    return projects.filter(function (p) {
      return p.name.toLowerCase().indexOf(q) !== -1;
    });
  }

  /* --- state ------------------------------------------------------------- */

  var state = {
    mode: 'existing',
    project: '',
    projectIsGit: null,
    newProject: '',
    gitInit: true,
    wtMode: 'none',
    wtExisting: '',
    wtNew: '',
    /* "Claude 없이 bash만" -- a session with no Claude in it at all, for
     * passwords and API keys. Independent of the worktree picker: either
     * kind of session can be a plain shell. */
    shell: false,
    /* Loaded from the last successful non-shell choice on open. */
    agent: 'claude',
    root: '',
    projects: [],
    worktrees: [],
    busy: false,
    /* Which row the arrow keys are on. Indexes the *filtered* list, which is
     * what is on screen -- see renderProjectList. */
    cursor: 0,
    filtered: [],
  };

  var el = {};

  /* --- markup ------------------------------------------------------------ */

  function btnCss(bg) {
    return [
      'border:1px solid rgba(255,255,255,0.12)', 'border-radius:10px',
      'background:' + bg, 'color:inherit', 'cursor:pointer',
      'font-size:13px', 'padding:7px 14px',
    ].join(';') + ';';
  }

  function inputCss() {
    return [
      /* 16px: anything smaller makes iOS zoom in on focus and stay there. */
      'width:100%', 'box-sizing:border-box', 'font-size:16px', 'padding:8px 11px',
      'border-radius:10px', 'background:rgba(255,255,255,0.06)',
      'border:1px solid rgba(255,255,255,0.12)', 'color:inherit', 'outline:none',
    ].join(';') + ';';
  }

  function labelCss() {
    return 'font-size:11px;color:#9b95b0;margin:12px 0 6px;display:block;';
  }

  function build() {
    if (el.root) return;

    var root = document.createElement('div');
    root.id = 'new-session-modal';
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-modal', 'true');
    root.setAttribute('aria-label', '새 세션');
    root.style.cssText = 'display:none;position:fixed;inset:0;z-index:1000;' +
      'background:rgba(0,0,0,0.55);backdrop-filter:blur(2px);' +
      'align-items:center;justify-content:center;padding:16px;';

    var box = document.createElement('div');
    box.style.cssText = 'max-width:460px;width:100%;max-height:88vh;overflow:auto;' +
      'border-radius:18px;padding:20px;background:#1c1628;' +
      'border:1px solid rgba(255,255,255,0.1);box-shadow:0 20px 60px rgba(0,0,0,0.5);' +
      'color:#e2dff0;font-family:ui-sans-serif,system-ui,sans-serif;';

    var title = document.createElement('div');
    title.textContent = '새 세션';
    title.style.cssText = 'font-size:15px;font-weight:700;margin-bottom:14px;';

    /* mode switch */
    var modes = document.createElement('div');
    modes.style.cssText = 'display:flex;gap:6px;margin-bottom:4px;';
    el.modeBtns = {};
    [['existing', '기존 프로젝트'], ['new', '새 프로젝트']].forEach(function (m) {
      var b = document.createElement('button');
      b.type = 'button';
      b.textContent = m[1];
      b.style.cssText = btnCss('rgba(255,255,255,0.06)') + 'flex:1;';
      b.addEventListener('click', function () { setMode(m[0], true); });
      el.modeBtns[m[0]] = b;
      modes.appendChild(b);
    });

    /* existing-project pane */
    el.existingPane = document.createElement('div');
    el.search = document.createElement('input');
    el.search.type = 'text';
    el.search.placeholder = '🔎 프로젝트 검색';
    el.search.setAttribute('aria-label', '프로젝트 검색');
    el.search.autocomplete = 'off';
    el.search.style.cssText = inputCss() + 'margin-top:12px;';
    el.search.addEventListener('input', function () {
      /* A new filter means a new list; the old row number would point at a
       * different project. */
      state.cursor = 0;
      renderProjectList();
    });
    el.search.addEventListener('keydown', onSearchKey);
    el.search.setAttribute('role', 'combobox');
    el.search.setAttribute('aria-expanded', 'true');
    el.search.setAttribute('aria-controls', 'new-session-projects');
    el.search.setAttribute('aria-autocomplete', 'list');

    el.list = document.createElement('div');
    el.list.id = 'new-session-projects';
    el.list.setAttribute('role', 'listbox');
    el.list.style.cssText = 'margin-top:8px;max-height:190px;overflow:auto;' +
      'border:1px solid rgba(255,255,255,0.08);border-radius:12px;';
    /* What Enter will do next, in words: picking and starting are two
     * presses of the same key, and without this the second one was a guess. */
    el.hint = document.createElement('div');
    el.hint.id = 'new-session-hint';
    el.hint.style.cssText = 'margin-top:6px;font-size:11px;color:#8b85a0;';
    el.existingPane.appendChild(el.search);
    el.existingPane.appendChild(el.list);
    el.existingPane.appendChild(el.hint);

    /* new-project pane */
    el.newPane = document.createElement('div');
    el.newPane.style.display = 'none';
    var nameLabel = document.createElement('label');
    nameLabel.textContent = '프로젝트 이름';
    nameLabel.style.cssText = labelCss();
    el.newName = document.createElement('input');
    el.newName.type = 'text';
    el.newName.placeholder = 'my-project';
    el.newName.autocomplete = 'off';
    el.newName.style.cssText = inputCss();
    el.newName.addEventListener('input', function () {
      state.newProject = el.newName.value;
      renderPreview();
    });
    el.newName.addEventListener('keydown', onFieldEnter);
    nameLabel.setAttribute('for', 'new-session-name');
    el.newName.id = 'new-session-name';

    var gitRow = document.createElement('label');
    gitRow.style.cssText = 'display:flex;align-items:center;gap:8px;margin-top:10px;font-size:12px;color:#c9c4dc;cursor:pointer;';
    el.gitInit = document.createElement('input');
    el.gitInit.type = 'checkbox';
    el.gitInit.checked = true;
    el.gitInit.addEventListener('change', function () {
      state.gitInit = el.gitInit.checked;
      renderPreview();
    });
    gitRow.appendChild(el.gitInit);
    gitRow.appendChild(document.createTextNode('git 저장소로 초기화 (.gitignore + 최초 커밋)'));

    el.newPane.appendChild(nameLabel);
    el.newPane.appendChild(el.newName);
    el.newPane.appendChild(gitRow);

    /* worktree — hidden until a git project (or new-project) is active */
    el.wtSection = document.createElement('div');
    el.wtSection.style.display = 'none';

    var wtLabel = document.createElement('div');
    wtLabel.textContent = '워크트리';
    wtLabel.style.cssText = labelCss();

    var wtModes = document.createElement('div');
    wtModes.style.cssText = 'display:flex;gap:6px;';
    el.wtBtns = {};
    [['none', '없음'], ['existing', '기존 선택'], ['new', '새로 만들기']].forEach(function (m) {
      var b = document.createElement('button');
      b.type = 'button';
      b.textContent = m[1];
      b.style.cssText = btnCss('rgba(255,255,255,0.06)') + 'flex:1;font-size:12px;padding:6px 8px;';
      b.addEventListener('click', function () { setWtMode(m[0], true); });
      el.wtBtns[m[0]] = b;
      wtModes.appendChild(b);
    });
    el.wtSection.appendChild(wtLabel);
    el.wtSection.appendChild(wtModes);

    el.wtSelect = document.createElement('select');
    el.wtSelect.setAttribute('aria-label', '기존 워크트리');
    el.wtSelect.style.cssText = inputCss() + 'margin-top:8px;display:none;';
    el.wtSelect.addEventListener('change', function () {
      state.wtExisting = el.wtSelect.value;
      renderPreview();
    });
    el.wtSelect.addEventListener('keydown', onFieldEnter);

    el.wtInput = document.createElement('input');
    el.wtInput.type = 'text';
    el.wtInput.placeholder = '워크트리 이름 (예: refactor)';
    el.wtInput.setAttribute('aria-label', '새 워크트리 이름');
    el.wtInput.autocomplete = 'off';
    el.wtInput.style.cssText = inputCss() + 'margin-top:8px;display:none;';
    el.wtInput.addEventListener('input', function () {
      state.wtNew = el.wtInput.value;
      renderPreview();
    });
    el.wtInput.addEventListener('keydown', onFieldEnter);

    /* bash-only toggle -- works for an existing project or a new one, with
     * or without a worktree, so it sits below all of that rather than
     * inside any one pane. */
    var shellRow = document.createElement('label');
    shellRow.style.cssText = 'display:flex;align-items:center;gap:8px;margin-top:14px;' +
      'font-size:12px;color:#c9c4dc;cursor:pointer;';
    el.shell = document.createElement('input');
    el.shell.type = 'checkbox';
    el.shell.id = 'new-session-shell';
    el.shell.addEventListener('change', function () {
      state.shell = el.shell.checked;
      renderAgent();
      renderProjectList();
      renderPreview();
    });
    shellRow.appendChild(el.shell);
    shellRow.appendChild(document.createTextNode('에이전트 없이 bash만 (비밀값 작업용)'));

    /* agent toggle -- same two-button control as the mode switch above. */
    var agentLabel = document.createElement('div');
    agentLabel.textContent = '에이전트 · 마지막으로 연 선택을 기억합니다';
    agentLabel.style.cssText = labelCss();
    var agents = document.createElement('div');
    agents.style.cssText = 'display:flex;gap:6px;';
    el.agentBtns = {};
    [['codex', 'Codex'], ['claude', 'Claude']].forEach(function (m) {
      var b = document.createElement('button');
      b.type = 'button';
      b.textContent = m[1];
      b.setAttribute('data-agent', m[0]);
      b.style.cssText = btnCss('rgba(255,255,255,0.06)') + 'flex:1;font-size:12px;padding:6px 8px;';
      b.addEventListener('click', function () { setAgent(m[0]); });
      el.agentBtns[m[0]] = b;
      agents.appendChild(b);
    });
    el.agentSection = document.createElement('div');
    el.agentSection.appendChild(agentLabel);
    el.agentSection.appendChild(agents);

    /* preview + error */
    el.preview = document.createElement('div');
    el.preview.style.cssText = "margin-top:14px;padding:10px 12px;border-radius:10px;" +
      'background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.07);' +
      "font-family:'JetBrains Mono',monospace;font-size:11px;line-height:1.6;color:#c9c4dc;" +
      'word-break:break-all;';

    el.error = document.createElement('div');
    el.error.setAttribute('role', 'alert');
    el.error.style.cssText = 'margin-top:10px;font-size:12px;color:#f87171;display:none;';

    var actions = document.createElement('div');
    actions.style.cssText = 'display:flex;justify-content:flex-end;gap:8px;margin-top:18px;';
    el.cancel = document.createElement('button');
    el.cancel.type = 'button';
    el.cancel.textContent = '취소';
    el.cancel.style.cssText = btnCss('rgba(255,255,255,0.07)');
    el.cancel.addEventListener('click', hide);

    el.submit = document.createElement('button');
    el.submit.type = 'button';
    el.submit.textContent = '세션 시작';
    el.submit.style.cssText = btnCss('rgba(129,140,248,0.22)') +
      'font-weight:600;border-color:rgba(129,140,248,0.5);';
    el.submit.addEventListener('click', submit);

    actions.appendChild(el.cancel);
    actions.appendChild(el.submit);

    box.appendChild(title);
    box.appendChild(modes);
    box.appendChild(el.existingPane);
    box.appendChild(el.newPane);
    box.appendChild(el.wtSection);
    box.appendChild(el.wtSelect);
    box.appendChild(el.wtInput);
    box.appendChild(el.agentSection);
    box.appendChild(shellRow);
    box.appendChild(el.preview);
    box.appendChild(el.error);
    box.appendChild(actions);
    root.appendChild(box);

    /* Backdrop click closes; a click inside must not. */
    root.addEventListener('click', function (e) {
      if (e.target === root) hide();
    });
    document.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape' || root.style.display !== 'flex') return;
      /* The console has an Escape listener on the document too, and it stands
       * down while this sheet is open -- but only if it runs second. Which
       * one runs first is decided by which was built first, and this one is
       * built first whenever the sheet was opened from the board before a
       * console was. So it also stops the rest of the chain: otherwise one
       * press closed the sheet and the console underneath it. */
      e.stopImmediatePropagation();
      hide();
    });

    /* Ctrl/Cmd+Enter starts the session from wherever the caret is -- the
     * worktree name box, the search box mid-pick, a button. */
    root.addEventListener('keydown', function (e) {
      if (e.key !== 'Enter' || !(e.ctrlKey || e.metaKey)) return;
      if (e.isComposing || e.keyCode === 229) return;
      e.preventDefault();
      submit();
    });

    /* Tab must not walk out of a modal. Under it sits either the board or an
     * open console, and focus landing there is worse than useless: the
     * console's prompt box takes Enter as "send to the session". */
    root.addEventListener('keydown', function (e) {
      if (e.key !== 'Tab') return;
      var items = root.querySelectorAll(
        'button:not([disabled]),input:not([disabled]),select,textarea,[tabindex]:not([tabindex="-1"])');
      var live = [];
      for (var i = 0; i < items.length; i++) {
        if (items[i].offsetParent !== null) live.push(items[i]);
      }
      if (!live.length) return;
      var first = live[0], last = live[live.length - 1];
      var at = document.activeElement;
      if (e.shiftKey && (at === first || !root.contains(at))) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && (at === last || !root.contains(at))) {
        e.preventDefault();
        first.focus();
      }
    });

    document.body.appendChild(root);
    el.root = root;
  }

  /* --- rendering --------------------------------------------------------- */

  /* Show the worktree row only when there is a git context to branch from. */
  function renderWtSection() {
    var visible = state.mode === 'new'
      || (state.mode === 'existing' && !!state.project && state.projectIsGit !== false);
    el.wtSection.style.display = visible ? '' : 'none';
    /* Disable "기존 선택" when no worktrees have loaded yet. */
    if (el.wtBtns['existing']) {
      el.wtBtns['existing'].disabled = state.worktrees.length === 0;
      el.wtBtns['existing'].style.opacity = state.worktrees.length ? '1' : '0.4';
    }
  }

  /* `chosen` marks a press of the mode button, as opposed to the reset that
   * happens on every open. Only a press moves the caret: what the button
   * reveals is the one thing left to fill in, and leaving focus on the button
   * meant the next keystroke went nowhere. */
  function setMode(mode, chosen) {
    state.mode = mode;
    el.existingPane.style.display = mode === 'existing' ? '' : 'none';
    el.newPane.style.display = mode === 'new' ? '' : 'none';
    Object.keys(el.modeBtns).forEach(function (k) {
      var on = k === mode;
      el.modeBtns[k].style.background = on ? 'rgba(129,140,248,0.22)' : 'rgba(255,255,255,0.06)';
      el.modeBtns[k].style.borderColor = on ? 'rgba(129,140,248,0.5)' : 'rgba(255,255,255,0.12)';
    });
    /* A new project has no worktrees to pick from. */
    if (mode === 'new' && state.wtMode === 'existing') setWtMode('none');
    renderWtSection();
    renderPreview();
    if (chosen) {
      var into = mode === 'new' ? el.newName : el.search;
      if (into && into.focus) into.focus();
    }
  }

  function setWtMode(mode, chosen) {
    state.wtMode = mode;
    el.wtSelect.style.display = mode === 'existing' ? '' : 'none';
    el.wtInput.style.display = mode === 'new' ? '' : 'none';
    Object.keys(el.wtBtns).forEach(function (k) {
      var on = k === mode;
      el.wtBtns[k].style.background = on ? 'rgba(129,140,248,0.22)' : 'rgba(255,255,255,0.06)';
      el.wtBtns[k].style.borderColor = on ? 'rgba(129,140,248,0.5)' : 'rgba(255,255,255,0.12)';
    });
    renderPreview();
    if (chosen) {
      var into = mode === 'new' ? el.wtInput : (mode === 'existing' ? el.wtSelect : null);
      if (into && into.focus) into.focus();
    }
  }

  /* There is no bash-only Codex, so the toggle stands down while bash-only is on. */
  function setAgent(agent) {
    state.agent = agent;
    renderAgent();
    renderProjectList();
    renderPreview();
  }

  function renderAgent() {
    state.worktrees.forEach(function (w, i) {
      var option = el.wtSelect.options[i];
      if (option) option.textContent = worktreeLabel(w);
    });
    Object.keys(el.agentBtns).forEach(function (k) {
      var on = k === state.agent && !state.shell;
      el.agentBtns[k].disabled = state.shell;
      el.agentBtns[k].setAttribute('aria-pressed', on ? 'true' : 'false');
      el.agentBtns[k].style.opacity = state.shell ? '0.4' : '1';
      el.agentBtns[k].style.background = on ? 'rgba(129,140,248,0.22)' : 'rgba(255,255,255,0.06)';
      el.agentBtns[k].style.borderColor = on ? 'rgba(129,140,248,0.5)' : 'rgba(255,255,255,0.12)';
    });
  }

  /* Whether the session of the chosen agent already exists for a listed
   * project or worktree: the server reports both names, and the other agent's
   * session says nothing about this one. */
  function liveFor(item) {
    return !state.shell && (state.agent === 'codex' ? !!item.codex_session_exists : !!item.session_exists);
  }

  function worktreeLabel(w) {
    return w.name + (liveFor(w) ? '  (세션 있음)' : '');
  }

  /* The box holding exactly the pick is a display, not a search: the whole
   * list stays up so the arrows can still reach another project. */
  function query() {
    var v = el.search ? el.search.value : '';
    return state.project && v === state.project ? '' : v;
  }

  function renderHint() {
    if (!el.hint) return;
    var at = state.filtered[state.cursor];
    if (at && at.name !== state.project) {
      el.hint.textContent = 'Enter: ' + at.name + ' \uc120\ud0dd \u00b7 \u2191\u2193 \uc774\ub3d9'
        + (state.project ? ' \u00b7 \ud604\uc7ac \u2713 ' + state.project : '');
    } else if (state.project) {
      el.hint.textContent = '\u2713 ' + state.project
        + ' \u2014 Enter: \uc2dc\uc791 \u00b7 \u2191\u2193: \ub2e4\ub978 \ud504\ub85c\uc81d\ud2b8 \u00b7 \uc785\ub825: \ub2e4\uc2dc \uac80\uc0c9';
    } else {
      el.hint.textContent = '\u2191\u2193 \uc774\ub3d9 \u00b7 Enter \uc120\ud0dd \u00b7 \ud55c \ubc88 \ub354 Enter \uc2dc\uc791';
    }
  }

  function renderProjectList() {
    var items = filterProjects(state.projects, query());
    state.filtered = items;
    if (state.cursor >= items.length) state.cursor = 0;
    renderHint();
    el.list.textContent = '';
    if (!items.length) {
      var empty = document.createElement('div');
      empty.textContent = state.projects.length ? '검색 결과 없음' : '프로젝트를 불러오는 중…';
      empty.style.cssText = 'padding:14px;font-size:12px;color:#8b85a0;text-align:center;';
      el.list.appendChild(empty);
      el.search.removeAttribute('aria-activedescendant');
      return;
    }
    items.forEach(function (p, i) {
      /* Two different marks, because they mean different things: the cursor
       * is where the arrow keys are, the selection is what will be created.
       * Collapsing them into one highlight made Enter feel like a no-op. */
      var chosen = p.name === state.project;
      var at = i === state.cursor;
      var row = document.createElement('button');
      row.type = 'button';
      row.id = 'new-session-project-' + i;
      row.setAttribute('role', 'option');
      row.setAttribute('data-project', p.name);
      row.setAttribute('aria-selected', chosen ? 'true' : 'false');
      row.style.cssText = 'display:flex;align-items:center;gap:8px;width:100%;' +
        'text-align:left;padding:8px 11px;border:0;' +
        'border-bottom:1px solid rgba(255,255,255,0.05);color:inherit;cursor:pointer;' +
        "font-family:'JetBrains Mono',monospace;font-size:12px;" +
        'background:' + (chosen ? 'rgba(129,140,248,0.34)'
                                : (at ? 'rgba(255,255,255,0.10)' : 'transparent')) + ';' +
        (chosen ? 'font-weight:600;color:#e0e7ff;' : '') +
        (at ? 'box-shadow:inset 3px 0 0 #a5b4fc;' : '');

      /* The pick carries a check, not just a tint: a tint next to the
       * cursor's tint was the "which one is selected?" report. */
      var mark = document.createElement('span');
      mark.textContent = chosen ? '\u2713' : '';
      mark.style.cssText = 'flex-shrink:0;width:12px;color:#a5b4fc;';
      row.appendChild(mark);

      var nm = document.createElement('span');
      nm.textContent = p.name;
      nm.style.cssText = 'flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;';
      row.appendChild(nm);

      if (!p.is_git) row.appendChild(tag('no-git', '#8b85a0'));
      if (liveFor(p)) row.appendChild(tag('세션 있음', '#34d399'));

      /* The caret goes back to the box, so the next Enter starts the
       * session instead of clicking this row again. */
      row.addEventListener('mousedown', function (e) { e.preventDefault(); });
      row.addEventListener('click', function () {
        state.cursor = i;
        selectProject(p);
        el.search.focus();
        el.search.select();
      });
      el.list.appendChild(row);
      if (at) {
        el.search.setAttribute('aria-activedescendant', row.id);
        if (row.scrollIntoView) row.scrollIntoView({ block: 'nearest' });
      }
    });
  }

  /* --- keyboard ----------------------------------------------------------- */

  /* The project list is driven from the search box, the way the console's
   * session palette is: arrows move a cursor over the rows on screen, Enter
   * takes the one under it. Nothing here moves focus -- the caret stays in
   * the box so typing keeps filtering. */
  function onSearchKey(e) {
    if (e.isComposing || e.keyCode === 229) return;  /* IME owns the key */
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      var n = state.filtered.length;
      if (!n) return;
      var step = e.key === 'ArrowDown' ? 1 : -1;
      state.cursor = (state.cursor + step + n) % n;
      renderProjectList();
      return;
    }
    if (e.key !== 'Enter') return;
    e.preventDefault();
    var p = state.filtered[state.cursor];
    /* Enter on a row that is already the selection means "and go" -- the
     * second press of the pick-then-start pair, with no reach for the mouse
     * in between. */
    if (p && p.name !== state.project) {
      selectProject(p);
      return;
    }
    submit();
  }

  /* Enter in a plain field is "start it". Ctrl/Cmd+Enter does the same from
   * anywhere in the sheet, including the search box mid-pick. */
  function onFieldEnter(e) {
    if (e.key !== 'Enter') return;
    if (e.isComposing || e.keyCode === 229) return;
    e.preventDefault();
    submit();
  }

  function tag(text, color) {
    var s = document.createElement('span');
    s.textContent = text;
    s.style.cssText = 'flex-shrink:0;font-size:10px;padding:1px 6px;border-radius:6px;' +
      'border:1px solid ' + color + '55;color:' + color + ';';
    return s;
  }

  function selectProject(p) {
    state.project = p.name;
    state.projectIsGit = !!p.is_git;
    state.worktrees = [];
    state.wtExisting = '';
    /* Reset any worktree mode — section may be hidden for non-git projects and
     * a stale 'new'/'existing' would produce a payload the UI isn't showing. */
    if (state.wtMode !== 'none') setWtMode('none');
    /* The box shows the pick, selected so the next keystroke searches again.
     * The list is re-filtered to it; the cursor follows the pick. */
    el.search.value = p.name;
    var hit = state.projects
      .map(function (q) { return q.name; }).indexOf(p.name);
    state.cursor = hit >= 0 ? hit : 0;
    try { el.search.setSelectionRange(0, p.name.length); } catch (e) { /* hidden */ }
    renderProjectList();
    renderWtSection();
    renderPreview();
    if (p.is_git) loadWorktrees(p.name);
  }

  function renderPreview() {
    var r = buildRequest(state);
    var project = (state.mode === 'new' ? state.newProject : state.project).trim();
    if (r.error) {
      el.preview.textContent = project
        ? '→ ' + previewPath(state.root, project, null)
        : '프로젝트를 고르거나 새로 만드세요.';
      showError(null);
      el.submit.disabled = false;
      return;
    }
    el.preview.textContent = '';
    var line1 = document.createElement('div');
    line1.textContent = r.session;
    line1.style.cssText = 'color:#a5b4fc;font-weight:600;';
    var line2 = document.createElement('div');
    line2.textContent = previewPath(state.root, project, r.worktree);
    el.preview.appendChild(line1);
    el.preview.appendChild(line2);
    if (state.mode === 'existing') {
      var exists = state.projects.some(function (p) {
        return (p.session === r.session && p.session_exists)
          || (p.codex_session === r.session && p.codex_session_exists);
      }) || state.worktrees.some(function (w) {
        return (w.session === r.session && w.session_exists)
          || (w.codex_session === r.session && w.codex_session_exists);
      });
      if (exists) {
        var note = document.createElement('div');
        note.textContent = '이미 있는 세션입니다 — 새로 만들지 않고 콘솔만 엽니다.';
        note.style.cssText = 'color:#fbbf24;margin-top:4px;';
        el.preview.appendChild(note);
      }
    }
    showError(null);
  }

  function showError(msg) {
    el.error.textContent = msg || '';
    el.error.style.display = msg ? '' : 'none';
  }

  /* --- data -------------------------------------------------------------- */

  function loadProjects() {
    return fetch(api('/api/projects'))
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) throw new Error('projects');
        state.root = d.root || '';
        state.projects = d.projects || [];
        if (state.project) {
          var hit = filterProjects(state.projects, query())
            .map(function (p) { return p.name; }).indexOf(state.project);
          if (hit >= 0) state.cursor = hit;
        }
        renderProjectList();
        renderPreview();
      })
      .catch(function () {
        state.projects = [];
        renderProjectList();
        showError('프로젝트 목록을 불러오지 못했습니다.');
      });
  }

  function _clearWorktreeState() {
    state.worktrees = [];
    state.wtExisting = '';
    if (state.wtMode === 'existing') setWtMode('none');
  }

  function loadWorktrees(project) {
    return fetch(api('/api/projects/' + encodeURIComponent(project) + '/worktrees'))
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) {
          /* Network or server error — wipe stale state so payload stays honest. */
          _clearWorktreeState();
          renderWtSection();
          return;
        }
        /* Ignore a response for a project the user has since moved off. */
        if (d.project !== state.project) return;
        el.wtSelect.textContent = '';
        state.worktrees = d.worktrees || [];
        state.projectIsGit = !!d.is_git;
        state.worktrees.forEach(function (w) {
          var o = document.createElement('option');
          o.value = w.name;
          o.textContent = worktreeLabel(w);
          el.wtSelect.appendChild(o);
        });
        if (state.worktrees.length && !state.wtExisting) {
          state.wtExisting = state.worktrees[0].name;
          el.wtSelect.value = state.wtExisting;
        }
        if (!state.worktrees.length && state.wtMode === 'existing') setWtMode('none');
        renderWtSection();
        renderPreview();
      })
      .catch(function () { /* the create call reports the real problem */ });
  }

  /* --- submit ------------------------------------------------------------ */

  var _submitGen = 0;  /* incremented on each open; callbacks check they belong to current gen */

  function submit() {
    if (state.busy) return;
    var r = buildRequest(state);
    if (r.error) {
      showError(r.error);
      return;
    }
    var gen = _submitGen;
    setBusy(true);
    showError(null);
    window.ctbControl.send('/api/sessions/create', {
      method: 'POST',
      body: JSON.stringify(r.payload),
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (body) {
        return { ok: res.ok, status: res.status, body: body };
      });
    }).then(function (res) {
      if (gen !== _submitGen) return;  /* dialog was closed/reopened — abandon */
      setBusy(false);
      if (!res.ok) {
        showError(res.body && res.body.detail
          ? String(res.body.detail)
          : '세션 생성에 실패했습니다 (' + res.status + ').');
        return;
      }
      if (!r.payload.shell) rememberAgent(r.payload.agent || 'claude');
      hide();
      if (window.ctbConsole && res.body.session) {
        if (r.payload.shell) window.ctbConsole.openShell(res.body.session);
        else window.ctbConsole.open(res.body.session);
      }
    }).catch(function (e) {
      if (gen !== _submitGen) return;
      setBusy(false);
      showError('요청 실패: ' + e);
    });
  }

  function setBusy(busy) {
    state.busy = busy;
    el.submit.disabled = busy;
    el.submit.textContent = busy ? '시작 중…' : '세션 시작';
    el.submit.style.opacity = busy ? '0.6' : '1';
  }

  /* --- open / close ------------------------------------------------------ */

  function show() {
    build();
    _submitGen++;          /* invalidate any in-flight request from a prior open */
    el.root.style.display = 'flex';
    setMode(state.mode);
    setWtMode(state.wtMode);
    // Not remembered across opens, unlike mode/wtMode: a checkbox that means
    // "about to type a password" should never still be on from last time.
    state.shell = false;
    el.shell.checked = false;
    setAgent(preferredAgent());
    setBusy(false);
    /* Arrows start from whatever is selected, not from the top of the list. */
    state.cursor = 0;
    loadProjects();
    /* Re-fetch worktrees for the persisted project so stale data doesn't linger. */
    if (state.project && state.mode === 'existing' && state.projectIsGit) {
      loadWorktrees(state.project);
    }
    /* Focus has to land inside the sheet, every time. Under it is either the
     * board or an open console, and a caret left in the console's prompt box
     * means Tab sends a key to that session and Enter sends the draft -- the
     * sheet is on screen, the typing is going somewhere else. The Tab trap
     * cannot help: it only sees keys that start inside.
     *
     * Which control depends on what is showing. The project search on a
     * pointer device, the name field when the new-project pane is up, and on
     * touch the mode button instead of either -- focusing a text field there
     * pops the keyboard over the list the user came here to read. */
    var coarse = !!(window.matchMedia
      && window.matchMedia('(pointer: coarse)').matches);
    var target = coarse
      ? el.modeBtns[state.mode] || el.modeBtns.existing
      : (state.mode === 'new' ? el.newName : el.search);
    if (target && target.focus) target.focus();
    /* A pick from last time is still in the box: selected, so typing
     * starts a new search and Enter takes the pick again. */
    if (target === el.search && el.search.select) el.search.select();
  }

  function hide() {
    if (el.root) el.root.style.display = 'none';
  }

  /* Same shape the board's search box uses: the chord, plus the bare letter
   * when nothing is being typed into. The bare "n" carries the weight on the
   * desktop -- Chrome and Firefox keep Ctrl+N for "new window" and a page
   * never sees it, so the chord only lands in an installed (standalone) PWA
   * window and in the VSCode webview. */
  function isTypingTarget(node) {
    if (!node) return false;
    var tag = node.tagName;
    return tag === 'INPUT' || tag === 'TEXTAREA' || node.isContentEditable;
  }

  function shortcutBlocked(e, chord) {
    /* Already open: show() rebuilds the form and refetches, so a stray press
     * would throw away a half-filled one. */
    if (el.root && el.root.style.display !== 'none') return true;
    /* Over an open console the chord still works, and deliberately so: the
     * point of the console is to keep working without going back to the
     * board, and "start another session" is part of that. The sheet draws
     * above it (z-index 1000 over 60) and hands the console the new session
     * when it is created.
     *
     * The bare letter does not, though. The console is a terminal surface
     * with the caret parked in its prompt box; a letter there is a letter.
     *
     * An overlay of the console's own -- the session palette, the importance
     * menu -- already owns the keyboard, and stacking a third thing on top
     * of that is not a shortcut, it is a mess. */
    var con = window.ctbConsole;
    if (con && con.isOpen && con.isOpen()) {
      if (!chord) return true;
      if (con.busy && con.busy()) return true;
    }
    /* The delete dialog is a decision waiting on an answer. */
    var del = document.getElementById('delete-modal');
    if (del && del.style.display !== 'none' && del.style.display !== '') return true;
    /* Composing Hangul: the IME owns the keystroke until it commits. */
    if (e.isComposing || e.keyCode === 229) return true;
    /* A card is being dragged, or held for the drag. The modal would cover the
     * drop target while the drag stayed live, and the move would land on the
     * sheet instead of the quadrant. */
    if (window.ctbBoardBusy && window.ctbBoardBusy()) return true;
    return false;
  }

  function wire() {
    var btn = document.getElementById('btn-new-session');
    if (btn) btn.addEventListener('click', show);

    document.addEventListener('keydown', function (e) {
      if (e.key !== 'n' && e.key !== 'N') return;
      if (e.altKey) return;
      var chord = e.ctrlKey || e.metaKey;
      if (!chord && isTypingTarget(e.target)) return;
      if (chord && e.shiftKey) return;   /* Ctrl+Shift+N is the browser's */
      if (shortcutBlocked(e, chord)) return;
      e.preventDefault();
      show();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', wire);
  } else {
    wire();
  }

  window.ctbNewSession = {
    open: show,
    close: hide,
    /* The console asks: while this sheet is up, its own shortcuts stand down
     * so one Escape does not close both. */
    isOpen: function () { return !!(el.root && el.root.style.display !== 'none'); },
    /* exposed for tests */
    buildRequest: buildRequest,
    sessionNameFor: sessionNameFor,
    setAgent: setAgent,
    rememberAgent: rememberAgent,
    previewPath: previewPath,
    filterProjects: filterProjects,
    _shortcutBlocked: shortcutBlocked,
    _state: state,
  };
})();
