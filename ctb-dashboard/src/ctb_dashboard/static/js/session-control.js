/* Session console: read the pane and drive it, from one place.
 *
 * A bottom sheet for a single session rather than an input box on every card.
 * That is not only about clutter -- the tail poll costs a tmux capture-pane per
 * tick, and there are ~70 sessions. One open console means one poll, whatever
 * the grid looks like.
 *
 * Requires control-token.js (window.ctbControl) for the auth header.
 * No inline handlers: the page runs under a CSP with a nonce, and Alpine's CSP
 * build, so everything here is addEventListener + data- attributes.
 */
(function () {
  'use strict';

  /* How long a request landed on by the walk glows (see paintLanded). */
  var LANDED_MS = 1800;

  /* The VSCode webview is a different origin: the extension hands it this
   * page's markup as a string, so a relative '/api/...' resolves against
   * vscode-webview:// and never reaches the server. The extension sets
   * CTB_API_BASE; in a browser it is unset and nothing changes. */
  function api(path) { return (window.CTB_API_BASE || '') + path; }


  var TAIL_LINES = 40;
  /* Scrollback grows on demand: 40 lines is the right live window, but a long
   * answer runs past it and used to be simply unreachable. Reaching the top
   * asks for more. tmux keeps 50k lines per pane, so the ceiling here is about
   * what is worth shipping and re-rendering, not what exists. */
  var TAIL_STEP = 400;
  var PREV_LABEL = '\uc774\uc804 \uc694\uccad';
  var PREV_LABEL_BUSY = '\uc774\uc804 \ub300\ud654 \ubd88\ub7ec\uc624\ub294 \uc911\u2026';
  var PREV_LANDED = '\uc774\uc804 \uc694\uccad\uc73c\ub85c \uc774\ub3d9\ud588\uc2b5\ub2c8\ub2e4 \u00b7 \ub2e4\uc2dc \ub204\ub974\uba74 \uadf8 \uc804 \uc694\uccad';
  var MAX_TAIL_LINES = 5000;
  var POLL_MS = 2000;

  var state = { session: null, prev: null, timer: null, busy: false,
                lines: null, held: false, walk: null, order: null,
                fitted: false, fails: 0, warned: false, cols: 0,
                pending: null, sent: null,
                depth: TAIL_LINES, growing: false, exhausted: false,
                drafts: {}, boxTouched: null, ghost: false, hash: '', cache: {},
                pinned: true, skipped: 0 };
  var el = {};

  /* --- shortcut inventory -------------------------------------------------
   *
   * One table, purely for display (tooltips, the hint `<kbd>`s, the "?"
   * help panel) and for a future remapping feature. It does NOT drive the
   * handlers below -- every one of them still owns its own exact keydown
   * check, unchanged. Keeping the two apart means this table can be wrong
   * about a label without ever breaking what a key actually does.
   *
   * `keys` is normal data for keysLabel() to compose (mod/shift/alt + key,
   * Mac-aware). A few shortcuts do not fit that shape -- a held modifier, a
   * digit range, a chord that is always literally "Ctrl" even on a Mac, or
   * two different ways to reach the same thing -- and those carry `display`
   * instead, a function of IS_MAC that still builds its string instead of
   * hardcoding one, so every label lives in exactly one place. */
  var SHORTCUTS = [
    { id: 'session-hint', group: '세션 이동',
      desc: '누르고 있으면 세션 번호 힌트 표시',
      display: function (mac) { return (mac ? 'Cmd/Option' : 'Ctrl/Alt') + ' 길게'; } },
    { id: 'session-digit', group: '세션 이동',
      desc: '표시된 번호로 세션 전환',
      display: function (mac) { return mac ? 'Cmd+1~9 / Option+1~9' : 'Ctrl+1~9 / Alt+1~9'; } },
    { id: 'rail-prev', group: '세션 이동',
      desc: '레일의 이전 세션으로 이동',
      keys: { mod: true, key: '[' } },
    { id: 'rail-next', group: '세션 이동',
      desc: '레일의 다음 세션으로 이동',
      keys: { mod: true, key: ']' } },
    { id: 'rail-idle', group: '세션 이동',
      desc: '가장 왼쪽의 유휴 세션으로 이동',
      keys: { mod: true, key: '\\' } },
    { id: 'switch-agent', group: '세션 이동',
      desc: '같은 폴더에서 Codex ↔ Claude 전환 (없으면 시작) · 브라우저 탭이 바뀌면 두 번째 키 조합 사용',
      display: function (mac) {
        return 'Ctrl+Shift+Tab / ' + (mac ? 'Option' : 'Alt') + '+Shift+\\';
      } },
    { id: 'queue-first', group: '세션 이동', desc: '현재 세션을 처리 순서 맨 앞으로',
      aria: 'Alt+Shift+ArrowUp',
      display: function (mac) {
        return this.aria.replace('Alt', mac ? 'Option' : 'Alt').replace('ArrowUp', '↑');
      } },
    { id: 'queue-step', group: '세션 이동', desc: '처리 순서에서 한 칸 앞·뒤로',
      display: function (mac) { return (mac ? 'Option' : 'Alt') + '+Shift+←/→'; } },
    { id: 'session-switch-back', group: '세션 이동',
      desc: '직전 세션으로 전환 (PWA/VSCode)',
      /* A browser tab keeps Ctrl/Cmd+Tab for its own tab switching and the
       * page never sees it -- see the handler's own comment. The label says
       * so instead of promising a chord that does nothing in a plain tab. */
      keys: { mod: true, key: 'Tab' } },
    { id: 'session-search', group: '세션 이동',
      desc: '세션 검색 팔레트 열기',
      keys: { mod: true, key: 'F' } },
    { id: 'session-close', group: '세션 이동',
      desc: '현재 세션 닫기',
      /* Not Cmd/Ctrl+Q: that quits the browser on a Mac, and Ctrl+Q / Ctrl+Shift+Q
       * quit Firefox / Chrome on Linux before the page sees them -- the
       * handler's own comment is why Alt is bound alongside the accelerator.
       * The label shows only the chord that is actually safe to press. */
      display: function (mac) { return (mac ? 'Option' : 'Alt') + '+Q'; } },
    { id: 'session-restore', group: '세션 이동',
      desc: '마지막으로 닫은 세션 복원',
      display: function (mac) { return (mac ? 'Option' : 'Alt') + '+Shift+Q'; } },
    { id: 'page-up', group: '출력 탐색',
      desc: '출력을 한 화면 위로',
      keys: { mod: true, shift: true, key: '↑' } },
    { id: 'page-down', group: '출력 탐색',
      desc: '출력을 한 화면 아래로',
      keys: { mod: true, shift: true, key: '↓' } },
    { id: 'prev-prompt', group: '출력 탐색',
      desc: '이전 요청으로 이동',
      keys: { mod: true, key: ';' } },
    { id: 'reader-toggle', group: '출력 탐색', desc: '전체 보기와 결과만 보기 전환',
      display: function () { return 'Ctrl+Shift+,'; } },
    { id: 'answer-prev', group: '출력 탐색', desc: '결과만 보기에서 이전 기록으로 이동 (진행 중·중단·미완료 포함)',
      display: function () { return 'Ctrl+Shift+['; } },
    { id: 'answer-next', group: '출력 탐색', desc: '결과만 보기에서 다음 기록으로 이동 (진행 중·중단·미완료 포함)',
      display: function () { return 'Ctrl+Shift+]'; } },
    { id: 'artifact-list', group: '출력 탐색', desc: '그림·표 열기/닫기',
      display: function () { return 'Ctrl+.'; } },
    { id: 'request-list', group: '출력 탐색', desc: '요청 목록 열기/닫기',
      display: function () { return 'Ctrl+Shift+.'; } },
    { id: 'answer-choices', group: '출력 탐색', desc: '답할 질문 열기/닫기',
      display: function () { return 'Ctrl+Shift+/'; } },
    { id: 'result-question', group: '출력 탐색', desc: '이 결과에 질문 열기/닫기',
      display: function () { return 'Ctrl+/'; } },
    { id: 'find-questions', group: '출력 탐색', desc: '내 추가 질문과 답변 찾기',
      display: function (mac) { return mac ? 'Option+/' : 'Alt+/'; } },
    { id: 'copy-requests', group: '출력 탐색', desc: '요청 목록에서 Shift·Ctrl로 선택한 요청과 답변 복사',
      keys: { mod: true, key: 'C' } },
    { id: 'goto-end', group: '출력 탐색',
      desc: '끝으로 이동 (실시간 추적 재개)',
      keys: { mod: true, key: '\'' } },
    { id: 'find-in-output', group: '출력 탐색',
      desc: '출력 내용 검색',
      keys: { mod: true, shift: true, key: 'F' } },
    { id: 'send-tab', group: '입력',
      desc: '세션에 Tab 전송',
      keys: { shift: true, key: 'Tab' } },
    { id: 'send-escape', group: '입력',
      desc: '세션에 Escape 전송',
      keys: { shift: true, key: 'Escape' } },
    { id: 'arm-send', group: '입력',
      desc: '키 하나 보내기 모드 (y/n/숫자/화살표/Tab/Enter/Esc/Backspace/Space)',
      display: function () { return 'Ctrl+,'; } },
    { id: 'kill-line', group: '입력',
      desc: '입력창 또는 세션의 현재 줄 지우기',
      display: function () { return 'Ctrl+U'; } },
    { id: 'resume-focus', group: '입력',
      desc: '출력 영역에서 Enter → 입력창으로 포커스 이동',
      keys: { key: 'Enter' } },
    { id: 'new-session', group: '기타',
      desc: '새 세션 만들기',
      /* Bare N only works from the board -- typing it into the console's own
       * prompt box is just a letter, and shortcutBlocked() in
       * session-create.js refuses it while any console is open. The chord
       * still works over an open console, but only in a PWA/VSCode webview;
       * Chrome and Firefox keep Ctrl+N for their own "new window". */
      display: function (mac) {
        return 'N (보드에서) / ' + (mac ? 'Cmd' : 'Ctrl') + '+N (PWA/VSCode)';
      } },
    { id: 'queue-toggle', group: '기타',
      desc: '처리 순서 펼치기/접기',
      /* Cmd+` cycles a Mac's windows before the page sees it, so the Mac
       * label names Option, which the handler accepts too. */
      display: function (mac) { return (mac ? 'Option' : 'Ctrl') + '+`'; } },
    { id: 'panel-toggle', group: '기타',
      desc: '오른쪽 자료 패널 펼치기/접기',
      display: function (mac) { return (mac ? 'Option' : 'Ctrl') + '+Shift+`'; } },
    { id: 'help-panel', group: '기타',
      desc: '단축키 도움말 열기/닫기',
      keys: { key: '?' } },
  ];

  var SHORTCUT_BY_ID = {};
  SHORTCUTS.forEach(function (s) { SHORTCUT_BY_ID[s.id] = s; });

  /* Mac-aware label for one entry's `keys` (or its own `display`, for the
   * handful that do not fit the mod/shift/alt+key shape). Plain words, not
   * glyphs -- the file's own status-line chords already use plain text
   * (see armSend below), so tooltips and the help panel match that. */
  function keysLabel(entry) {
    if (!entry) return '';
    if (entry.display) return entry.display(IS_MAC);
    var k = entry.keys || {};
    var parts = [];
    if (k.mod) parts.push(IS_MAC ? 'Cmd' : 'Ctrl');
    if (k.shift) parts.push('Shift');
    if (k.alt) parts.push(IS_MAC ? 'Option' : 'Alt');
    if (k.key) parts.push(k.key);
    return parts.join('+');
  }

  /* --- markup ------------------------------------------------------------ */

  /* --- theme ------------------------------------------------------------- */

  /* The sheet used to be dark whatever the board was: a terminal is dark, and
   * a light pane next to a dark board looked like a hole. It now follows the
   * board's toggle instead -- the board's key in localStorage, else the
   * system -- so a light board gets a light console, cool and near-monochrome like it.
   * Everything here paints through these variables; nothing carries a colour
   * of its own. They sit on <html> so the sheet, the search palette and the
   * floating chips all inherit one set, and switching is one write. */
  var THEME_KEY = 'ctb_theme';
  var THEMES = {
    dark: {
      scheme: 'dark',
      codex: '#72b7ff', claude: '#ff996a',
      sheet: '#0b1220', well: '#020617', text: '#e5e7eb', muted: '#9ca3af',
      dim: '#6b7280', line: '#1f2937', 'tail-weight': '400',
      btn: '#1a2333', 'btn-hover': '#243044', active: '#1e3a8a', tray: '#070c18',
      stop: '#3f1d1d', 'stop-text': '#fca5a5', copybar: '#173a2a',
      accent: '#3b82f6', 'accent-hover': '#4f8ff7', 'accent-soft': 'rgba(59,130,246,0.18)', 'well-edge': 'inset 0 0 0 1px rgba(255,255,255,0.05)',
      ok: '#34d399', warn: '#fbbf24', err: '#ef4444', link: '#7dd3fc', info: '#60a5fa',
      overlay: 'rgba(2,6,23,0.72)', 'hint-bg': 'rgba(15,13,20,0.92)',
      shadow: '0 18px 48px rgba(0,0,0,0.55)',
      'scroll-track': 'rgba(255,255,255,0.05)',
      'scroll-thumb': 'rgba(148,163,184,0.32)',
      'scroll-thumb-hover': 'rgba(148,163,184,0.5)',
      /* The four importance hues, as foregrounds. The wash and the ring are
       * mixed from these, so a theme states each hue once. On black they can
       * be the light tints the grid uses; on paper the same tints fall to
       * about 2:1 against a white key, which is why every theme names its
       * own. */
      q1: '#fb7185', q2: '#f0a500', q3: '#60a5fa', q4: '#a8a2bd',
      /* The agents' own text colours, reduced to hue names by the server and
       * re-inked here: both agents paint for a dark terminal, so raw colours
       * are unreadable on paper. Each is held to 4.5:1 on the well and on the
       * code wash (tests/test_ansi_style.py computes it from these values). */
      'ansi-red': '#f87171', 'ansi-amber': '#fbbf24', 'ansi-green': '#4ade80',
      'ansi-cyan': '#2dd4bf', 'ansi-blue': '#6ea8fe', 'ansi-purple': '#c4a5ff',
      'ansi-code': '#141c2e', 'ansi-rev': '#334155',
    },
    light: {
      scheme: 'light',
      codex: '#165eba', claude: '#b44618',
      /* Monospace that reads fine on black goes pale on paper: light-on-dark
       * bleeds and looks heavier than it is. So the light tail is ink on
       * off-white -- not pure white, which glares on an OLED at full
       * brightness outdoors -- at semibold, and the sheet around the well is
       * a shade darker so the pane has an edge to sit in. */
      sheet: '#eceef2', well: '#fbfbfc', text: '#0b0f14', muted: '#4b5563',
      dim: '#6b7280', line: '#d3d7de', 'tail-weight': '600',
      /* Controls are white shapes on the grey sheet, the way a grouped iOS
       * list sits: the sheet is the ground, everything on it is lighter. */
      btn: '#ffffff', 'btn-hover': '#f5f6f8', active: '#dbe6ff', tray: '#e2e5eb',
      stop: '#fbe1e1', 'stop-text': '#991b1b', copybar: '#d7f1e3',
      accent: '#2563eb', 'accent-hover': '#1d4ed8', 'accent-soft': 'rgba(37,99,235,0.14)', 'well-edge': 'inset 0 1px 2px rgba(16,24,40,0.06)',
      ok: '#047857', warn: '#b45309', err: '#dc2626', link: '#0b63a8', info: '#1d4ed8',
      overlay: 'rgba(17,24,39,0.40)', 'hint-bg': 'rgba(255,255,255,0.95)',
      shadow: '0 18px 48px rgba(16,24,40,0.18)',
      'scroll-track': 'rgba(0,0,0,0.04)',
      'scroll-thumb': 'rgba(17,24,39,0.22)',
      'scroll-thumb-hover': 'rgba(17,24,39,0.38)',
      /* Ink weights, in the same family as this theme's status colours. */
      q1: '#be123c', q2: '#92400e', q3: '#1d4ed8', q4: '#57534e',
      'ansi-red': '#b91c1c', 'ansi-amber': '#92400e', 'ansi-green': '#166534',
      'ansi-cyan': '#0e7490', 'ansi-blue': '#1d4ed8', 'ansi-purple': '#7e22ce',
      'ansi-code': '#eceff4', 'ansi-rev': '#cbd5e1',
    },
    /* 양피지: the board's vellum tile is the sheet itself; the well is a
     * lighter sheet laid on it, ink for text, keys are small vellum cards
     * with a sepia edge, and the seal red is the one accent. Status colours
     * are the muted pigments of an old map so they still mean the same. */
    parchment: {
      scheme: 'light',
      codex: '#1d5799', claude: '#ac4319',
      sheet: '#efe6d3', well: '#fbf6ea', text: '#2a1f14', muted: '#6b5a45',
      dim: '#7d6a52', line: '#cdbfa5', 'tail-weight': '600',
      btn: '#fbf6ea', 'btn-hover': '#fffbf1', active: '#e6d3c0', tray: '#e3d7c0',
      stop: '#efd5cf', 'stop-text': '#7b2d26', copybar: '#d9e6dc',
      accent: '#7b2d26', 'accent-hover': '#6a251f', 'accent-soft': 'rgba(123,45,38,0.14)',
      'well-edge': 'inset 0 0 0 1px rgba(90,60,30,0.18)',
      ok: '#2f6f50', warn: '#9a5a12', err: '#a2332b', link: '#2f5648', info: '#5b4636',
      overlay: 'rgba(60,40,20,0.42)', 'hint-bg': 'rgba(251,246,234,0.95)',
      shadow: '0 18px 48px rgba(70,45,20,0.22)',
      'scroll-track': 'rgba(90,60,30,0.06)',
      'scroll-thumb': 'rgba(90,60,30,0.28)',
      'scroll-thumb-hover': 'rgba(90,60,30,0.45)',
      /* Map pigments, like the status colours above: seal red, ochre, ink
       * green, and the sheet's own brown for the quiet one. */
      q1: '#a2332b', q2: '#7c4408', q3: '#2f5648', q4: '#6b5a45',
      'ansi-red': '#a2332b', 'ansi-amber': '#7c4408', 'ansi-green': '#2f6f50',
      'ansi-cyan': '#1d6a73', 'ansi-blue': '#2c4a7c', 'ansi-purple': '#6b3f7c',
      'ansi-code': '#efe6d3', 'ansi-rev': '#d8c9a8',
    },
  };

  function themeName() {
    try {
      var stored = localStorage.getItem(THEME_KEY);
      if (stored === 'parchment') return 'parchment';
      if (stored) return stored === 'dark' ? 'dark' : 'light';
    } catch (e) { /* private mode: fall through to the system */ }
    return window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches
      ? 'dark' : 'light';
  }

  function applyTheme() {
    var t = THEMES[themeName()] || THEMES.light;
    if (!document.documentElement) return;   /* the test harness has no <html> */
    var st = document.documentElement.style;
    Object.keys(t).forEach(function (k) { st.setProperty('--con-' + k, t[k]); });
    st.setProperty('--con-sheet-img', themeName() === 'parchment' ? 'url(/static/img/parchment.jpg)' : 'none');
  }

  applyTheme();
  /* The board's toggle announces itself; the system can flip on its own. */
  document.addEventListener('ctb-theme', applyTheme);
  if (window.matchMedia) {
    var mq = window.matchMedia('(prefers-color-scheme: dark)');
    if (mq.addEventListener) mq.addEventListener('change', applyTheme);
  }

  /* One small icon set, drawn here at one stroke weight so every control
   * reads as the same family. Emoji and text arrows came from three fonts
   * at three weights and were most of what made the sheet look assembled.
   * 24-unit grid, 1.75 stroke, round joins; sized by the CSS around it. */
  var ICONS = {
    codex: 'M6 3.5h12q3 0 3 3v11q0 3-3 3H6q-3 0-3-3v-11q0-3 3-3zM7 8.5l3.5 3.5L7 15.5M13 15.5h4',
    claude: 'M12 2v20M2 12h20M7 3.34l10 17.32M3.34 7l17.32 10M3.34 17 20.66 7M7 20.66 17 3.34',
    bash: 'M8.5 2v20M13 6.5C11 4.4 4 4.4 4 8.5c0 4.6 9.5 2.4 9.5 7 0 4.1-7.5 4.1-10 1.6M15.5 20H22',
    search: 'M10.5 4a6.5 6.5 0 1 1 0 13 6.5 6.5 0 0 1 0-13zM20 20l-4.4-4.4',
    copy: 'M9 9h10v11H9zM5 15V4h10',
    trash: 'M3 6h18M9 6V3h6v3M5 6l1 14q0 1 1 1h10q1 0 1-1l1-14M10 10v7M14 10v7',
    close: 'M6 6l12 12M18 6L6 18',
    up: 'M12 19V5M5 12l7-7 7 7',
    down: 'M12 5v14M5 12l7 7 7-7',
    left: 'M19 12H5M12 5l-7 7 7 7',
    /* Shaftless, like `next`: a walk between sessions, not an arrow key. */
    prevSession: 'M14.5 6l-6 6 6 6',
    nextSession: 'M9.5 6l6 6-6 6',
    right: 'M5 12h14M12 5l7 7-7 7',
    first: 'M5 5v14M20 12H9M14 7l-5 5 5 5',
    backspace: 'M8 5h12v14H8L3 12zM11 9l5 6M16 9l-5 6',
    tab: 'M4 12h13M12 7l5 5-5 5M20 6v12',
    enter: 'M20 5v7a2 2 0 0 1-2 2H5M9 10l-4 4 4 4',
    clear: 'M3 12h4M17 12h4M12 3v4M12 17v4M8 8l8 8M16 8l-8 8',
    pause: 'M8 5v14M16 5v14',
    check: 'M5 12.5l4.5 4.5L19 7',
    alert: 'M12 4l9 16H3zM12 10v4M12 17.5v.5',
    dot: 'M12 12m-2.5 0a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0-5 0',
    pin: 'M9 3h6M12 3v7M12 10l-4 5h8l-4-5zM12 15v6',
    textSearch: 'M4 6h10M4 10h6M4 14h4M14.5 12.5a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM21 22l-3.2-3.2',
    clip: 'M15 7l-6.5 6.5a2.5 2.5 0 0 0 3.5 3.5L19 10a4.5 4.5 0 0 0-6.4-6.4L5.5 10.7a6.5 6.5 0 0 0 9.2 9.2L20 14.6',
    mic: 'M12 3a3 3 0 0 1 3 3v6a3 3 0 0 1-6 0V6a3 3 0 0 1 3-3zM6 11a6 6 0 0 0 12 0M12 17v4M9 21h6',
    volume: 'M4 9.5v5h4l5 4v-13l-5 4zM16.5 8.5a5 5 0 0 1 0 7M19 6a8.5 8.5 0 0 1 0 12',
    queue: 'M10 6h10M10 12h10M10 18h10M4 4.5l1.5-.5v4M3.6 14.6a1.4 1.4 0 0 1 2.6.6c0 1-2.6 1.8-2.6 2.8h2.8',
    /* "Skip ahead to the next one": two chevrons with no shaft, then a ring
     * for the session it lands on. Shaftless on purpose -- the tray's arrow
     * keys all have shafts, and this must not read as one of them. */
    next: 'M3 7.5l4.5 4.5L3 16.5M9.5 7.5l4.5 4.5-4.5 4.5M18.5 12m-3.25 0a3.25 3.25 0 1 0 6.5 0a3.25 3.25 0 1 0-6.5 0',
  };
  function icon(name, size) {
    var svgNS = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(svgNS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('width', String(size || 18));
    svg.setAttribute('height', String(size || 18));
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    svg.style.cssText = 'display:block;flex-shrink:0;';
    var path = document.createElementNS(svgNS, 'path');
    path.setAttribute('d', ICONS[name]);
    path.setAttribute('fill', 'none');
    path.setAttribute('stroke', 'currentColor');
    path.setAttribute('stroke-width', '1.75');
    path.setAttribute('stroke-linecap', 'round');
    path.setAttribute('stroke-linejoin', 'round');
    svg.appendChild(path);
    return svg;
  }

  /* The sheet's own stylesheet. Inline cssText cannot express :active,
   * :hover, :focus-visible or reduced-motion, and those are where a control
   * stops looking like a painted rectangle and starts feeling like a button.
   * The visual vocabulary is small on purpose -- every control is a tonal
   * shape on the sheet, no 1px borders, one accent, one radius rule: 12px for every control, 16px for the well. */
  function injectStyle() {
    if (document.getElementById('ctb-console-style')) return;
    var css = [
      '#ctb-console .con-btn{display:inline-flex;align-items:center;justify-content:center;',
      'gap:6px;border:0;border-radius:12px;background:var(--con-btn);color:var(--con-text);',
      'font:600 13px/1 ui-sans-serif,system-ui,sans-serif;min-height:44px;padding:0 14px;',
      'cursor:pointer;touch-action:manipulation;flex-shrink:0;-webkit-tap-highlight-color:transparent;',
      'transition:transform .12s ease,background-color .15s ease;user-select:none;-webkit-user-select:none}',
      '#ctb-console .con-btn:active{transform:scale(.95)}',
      '#ctb-console .con-btn:focus-visible{outline:2px solid var(--con-accent);outline-offset:2px}',
      '@media(hover:hover){#ctb-console .con-btn:hover{background:var(--con-btn-hover)}}',
      '#ctb-console .con-btn--icon{width:44px;padding:0}',
      '#ctb-console [data-end-session]{color:var(--con-err)}',
      '#ctb-console [data-end-session][data-armed]{box-shadow:inset 0 0 0 2px currentColor;',
      'background:color-mix(in srgb,var(--con-err) 18%,var(--con-well))}',
      '#ctb-console :is([data-end-session],[data-copy-answer]):disabled{opacity:.55;cursor:default}',
      '.con-agents{display:flex;align-items:center;gap:2px;padding:3px;border-radius:12px;background:var(--con-tray)}',
      '.con-agents button{font:600 13px system-ui;cursor:pointer;padding:0 7px;min-width:42px;height:38px;',
      'display:inline-flex;align-items:center;justify-content:center;color:var(--con-muted);background:none;border:0;border-radius:9px}',
      '.con-agents button:not(:disabled):hover{background:var(--con-btn-hover);color:var(--agent-ink)}',
      '.con-agents button[aria-pressed="true"]{color:var(--agent-ink);background:var(--con-btn);',
      'box-shadow:inset 0 0 0 1.5px currentColor;cursor:default}',
      '.con-agents button:focus-visible{outline:2px solid var(--con-accent)}',
      '[data-agent-tag=codex],[data-switch-agent=codex],[data-active-agent=codex]{--agent-ink:var(--con-codex)}',
      '[data-agent-tag=claude],[data-switch-agent=claude],[data-active-agent=claude]{--agent-ink:var(--con-claude)}',
      '[data-agent-tag=bash],[data-active-agent=bash]{--agent-ink:var(--con-ok)}',
      '.con-agent-tag,[data-active-agent]{font:650 11px system-ui;color:var(--agent-ink,var(--con-muted));flex-shrink:0}',
      '#ctb-search-list .con-agent-tag{display:inline-flex;justify-content:center;width:26px}',
      ':is(.con-agent-tag,[data-switch-agent],[data-active-agent]) svg path{stroke-width:2.25}',
      '#ctb-console [data-agent-label]{position:relative}',
      '#ctb-console [data-agent-label]:focus-visible::after{content:attr(data-agent-label);position:absolute;top:100%;',
      'left:0;z-index:5;background:var(--con-text);color:var(--con-sheet);font:600 12px system-ui;',
      'padding:4px 8px;border-radius:6px;white-space:nowrap;pointer-events:none}',
      '#ctb-console [data-peer-answer]{padding:3px 8px;border:none;border-radius:6px;background:var(--con-accent-soft);',
      'white-space:nowrap;cursor:pointer;font:600 12px system-ui;color:var(--con-text)}',
      /* Keys are rounded squares, not pills: a pill row reads as a calculator,
       * a row of soft squares reads as keys. One radius for every control. */
      "#ctb-console .con-btn--key{min-width:44px;padding:0 13px;",
      "font:600 14px/1 ui-monospace,'SF Mono',Menlo,monospace}",
      /* The tinted variants restate their ground under :hover: the neutral
       * hover rule above outranks a bare variant class, and 중단 going grey
       * under the pointer is the kind of thing that gets noticed. */
      '#ctb-console .con-btn--primary,#ctb-console .con-btn--primary:hover{background:var(--con-accent);color:#fff;padding:0 18px}',
      '@media(hover:hover){#ctb-console .con-btn--primary:hover{background:var(--con-accent-hover)}}',
      '#ctb-console .con-btn--danger,#ctb-console .con-btn--danger:hover{background:var(--con-stop);color:var(--con-stop-text)}',
      '#ctb-console .con-btn--ok,#ctb-console .con-btn--ok:hover{background:var(--con-copybar);color:var(--con-ok)}',
      '#ctb-console .con-chip{display:flex;align-items:center;gap:6px;flex:0 0 auto;max-width:45%;',
      'scroll-snap-align:start;border:0;border-radius:999px;padding:7px 12px;cursor:pointer;',
      'text-align:left;overflow:hidden;touch-action:manipulation;-webkit-tap-highlight-color:transparent;',
      'background:transparent;color:var(--con-muted);font:500 12px/1 ui-sans-serif,system-ui,sans-serif;',
      'user-select:none;-webkit-user-select:none;min-height:34px;',
      'transition:background-color .15s ease,color .15s ease}',
      /* The active chip is the raised one on the rail -- a white key on the
       * tray -- rather than a tinted one; tint is kept for the accent. */
      '#ctb-console .con-chip[aria-current="true"]{background:var(--con-btn);color:var(--con-text);font-weight:700;',
      'box-shadow:0 1px 2px rgba(16,24,40,0.10)}',
      /* A pinned session wears its quadrant's hue -- the same hue the grid
       * tints its card with -- as a ring and a wash, so importance can be
       * read on the rail. The active chip keeps its raised white key and
       * only the ring stays. Hues match getQuadConfig() in index.html. */
      '#ctb-console .con-chip[data-quad="Q1"]{box-shadow:inset 0 0 0 1px rgba(251,113,133,0.35);background:rgba(220,100,90,0.06)}',
      '#ctb-console .con-chip[data-quad="Q2"]{box-shadow:inset 0 0 0 1px rgba(240,165,0,0.35);background:rgba(217,119,6,0.06)}',
      '#ctb-console .con-chip[data-quad="Q3"]{box-shadow:inset 0 0 0 1px rgba(96,165,250,0.35);background:rgba(37,99,235,0.05)}',
      '#ctb-console .con-chip[data-quad="Q4"]{box-shadow:inset 0 0 0 1px rgba(139,133,160,0.3);background:rgba(107,114,128,0.05)}',
      '#ctb-console .con-chip[aria-current="true"][data-quad="Q1"]{background:var(--con-btn);box-shadow:inset 0 0 0 1.5px rgba(251,113,133,0.5),0 1px 2px rgba(16,24,40,0.10)}',
      '#ctb-console .con-chip[aria-current="true"][data-quad="Q2"]{background:var(--con-btn);box-shadow:inset 0 0 0 1.5px rgba(240,165,0,0.5),0 1px 2px rgba(16,24,40,0.10)}',
      '#ctb-console .con-chip[aria-current="true"][data-quad="Q3"]{background:var(--con-btn);box-shadow:inset 0 0 0 1.5px rgba(96,165,250,0.5),0 1px 2px rgba(16,24,40,0.10)}',
      '#ctb-console .con-chip[aria-current="true"][data-quad="Q4"]{background:var(--con-btn);box-shadow:inset 0 0 0 1.5px rgba(139,133,160,0.45),0 1px 2px rgba(16,24,40,0.10)}',
      /* A session that is working needs nothing from you, so it recedes --
       * the rail's loudness now tracks what you have to act on, not what the
       * machine is doing. The chip you are actually looking at stays full
       * strength even while its own session is working. */
      '#ctb-console .con-chip[data-busy]{opacity:.45}',
      '#ctb-console .con-chip>*{flex-shrink:0}',
      '#ctb-console .con-keys,#ctb-console .con-keys-tools,#ctb-console .con-keys-nav{display:contents}',
      '#ctb-console .con-chip>.con-chip-name{flex-shrink:1;min-width:3.5em}',
      '#ctb-console .con-chip[data-busy][aria-current="true"]{opacity:1}',
      /* Marks where the rail switches between busy and not: a thin rule, with
       * a chip count on the side that needs a look. Decoration only -- it
       * carries no session and nothing binds a shortcut to it. */
      '#ctb-console .con-run-divider{display:flex;align-items:center;gap:4px;flex:0 0 auto;',
      'pointer-events:none;padding:0 2px}',
      '#ctb-console .con-run-divider-line{width:1.5px;height:20px;background:var(--con-muted);',
      'opacity:.4;display:inline-block}',
      '#ctb-console .con-run-divider-label{font-size:9px;font-weight:600;color:var(--con-muted);',
      'white-space:nowrap;letter-spacing:-.01em}',
      '#ctb-console .ctb-sctx{font-family:\'JetBrains Mono\',monospace;font-size:10px;' +
      'font-variant-numeric:tabular-nums;min-width:4ch;text-align:right;flex-shrink:0}',
      /* The importance key wears the same four hues, but louder than a chip
       * does: this one has to answer "which quadrant is this session in"
       * before it is pressed, so the glyph itself takes the colour and the
       * ring closes around it. No quadrant -- which is also "no completion
       * alert" -- stays grey and quiet.
       *
       * Foreground, wash and ring are all mixed from one per-theme variable:
       * the tints that carry on black are pale enough on paper to leave 13px
       * text at about 2:1. The hover wash has to be restated here, because
       * these rules tie .con-btn:hover on specificity and come later -- a
       * pinned key that did not answer the pointer read as disabled. */
      "#ctb-console .con-quad[data-quad='Q1'],#ctb-console .con-quad[data-quad='Q2'],"
        + "#ctb-console .con-quad[data-quad='Q3'],#ctb-console .con-quad[data-quad='Q4']"
        + '{color:var(--q);background:color-mix(in srgb,var(--q) 12%,var(--con-btn));'
        + 'box-shadow:inset 0 0 0 1.5px color-mix(in srgb,var(--q) 55%,transparent)}',
      "#ctb-console .con-quad[data-quad='Q1']{--q:var(--con-q1)}",
      "#ctb-console .con-quad[data-quad='Q2']{--q:var(--con-q2)}",
      "#ctb-console .con-quad[data-quad='Q3']{--q:var(--con-q3)}",
      "#ctb-console .con-quad[data-quad='Q4']{--q:var(--con-q4)}",
      '@media(hover:hover){#ctb-console .con-quad[data-quad]:not([data-quad=""]):hover'
        + '{background:color-mix(in srgb,var(--q) 24%,var(--con-btn))}}',
      '#ctb-console .con-quad[data-quad=""]{color:var(--con-muted);opacity:0.6}',
      /* The number is the second channel: which quadrant must not be a
       * question only colour can answer. Blank when there is no quadrant --
       * the bell-off badge beside it says why. */
      '#ctb-console .con-quad-num{font:700 10px/1 ui-sans-serif,system-ui,sans-serif;'
        + 'margin-left:1px;align-self:flex-start;margin-top:11px}',
      '#ctb-console .con-rail{background:var(--con-tray);border-radius:14px;padding:4px}',
      /* 처리 순서: the toggle sits at the rail's end as a tray of its own, and
       * the panel under the rail is the same tray, so the two read as one
       * strip that can open downwards. Rows are chips with a number in
       * front; the quadrant is a hollow ring in its hue, so it cannot be
       * mistaken for the state dot beside the name. */
      '#ctb-console .con-qtoggle{display:inline-flex;align-items:center;justify-content:center;gap:4px;',
      'flex-shrink:0;min-width:46px;padding:0 10px;border:0;border-radius:14px;cursor:pointer;',
      'background:var(--con-tray);color:var(--con-muted);touch-action:manipulation;',
      '-webkit-tap-highlight-color:transparent;transition:background-color .15s ease,color .15s ease}',
      '#ctb-console .con-qtoggle[aria-expanded="true"]{background:var(--con-btn);color:var(--con-text);',
      'box-shadow:0 1px 2px rgba(16,24,40,0.10)}',
      '@media(hover:hover){#ctb-console .con-qtoggle:hover{color:var(--con-text)}}',
      '#ctb-console .con-qtoggle:focus-visible{outline:2px solid var(--con-accent);outline-offset:2px}',
      "#ctb-console .con-qcount{font:700 11px/1 'JetBrains Mono',monospace;font-variant-numeric:tabular-nums}",
      '#ctb-console .con-queue{display:none;flex-wrap:wrap;align-items:center;gap:4px;flex-shrink:0;',
      'margin-bottom:10px;padding:4px;border-radius:14px;background:var(--con-tray);',
      'max-height:124px;overflow-y:auto;overscroll-behavior:contain}',
      '#ctb-console .con-qrow{display:flex;align-items:center;gap:6px;flex:0 1 auto;max-width:100%;',
      'min-height:34px;padding:0 2px 0 10px;border-radius:999px;cursor:pointer;color:var(--con-text);',
      'background:var(--con-btn);font:500 12px/1 ui-sans-serif,system-ui,sans-serif;',
      /* pan-y: a swipe over the rows scrolls the panel. A finger drags only
       * from the grip (con-qgrip); a mouse can take the row anywhere. */
      'touch-action:pan-y;user-select:none;-webkit-user-select:none;-webkit-touch-callout:none;',
      '-webkit-tap-highlight-color:transparent}',
      '#ctb-console .con-qrow[aria-current="true"]{font-weight:700;box-shadow:inset 0 0 0 1.5px var(--con-accent)}',
      '#ctb-console .con-qrow:focus-visible{outline:2px solid var(--con-accent);outline-offset:1px}',
      "#ctb-console .con-qnum{font:700 11px/1 'JetBrains Mono',monospace;font-variant-numeric:tabular-nums;color:var(--con-accent)}",
      '#ctb-console .con-qquad{width:8px;height:8px;border-radius:50%;flex-shrink:0;',
      'box-shadow:inset 0 0 0 2px var(--q,transparent)}',
      "#ctb-console .con-qquad[data-quad='Q1']{--q:var(--con-q1)}",
      "#ctb-console .con-qquad[data-quad='Q2']{--q:var(--con-q2)}",
      "#ctb-console .con-qquad[data-quad='Q3']{--q:var(--con-q3)}",
      "#ctb-console .con-qquad[data-quad='Q4']{--q:var(--con-q4)}",
      /* The grip is the touch drag's one handle: touch-action:none there,
       * so a long press holds even if the finger drifts, while the rest of
       * the row keeps pan-y and a swipe scrolls the panel. */
      '#ctb-console .con-qgrip{display:inline-flex;align-items:center;justify-content:center;',
      'width:22px;align-self:stretch;margin-left:-6px;flex-shrink:0;color:var(--con-muted);',
      'touch-action:none;cursor:grab;font-size:12px;letter-spacing:-2px}',
      '#ctb-console .con-qname{min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;line-height:1.3}',
      '#ctb-console .con-qx{display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;',
      'flex-shrink:0;border:0;border-radius:999px;background:transparent;color:var(--con-muted);cursor:pointer;',
      'touch-action:manipulation}',
      '@media(hover:hover){#ctb-console .con-qx:hover{color:var(--con-err);background:var(--con-btn-hover)}}',
      '#ctb-console .con-qx:focus-visible{outline:2px solid var(--con-accent);outline-offset:-2px}',
      '#ctb-console .con-qadd{min-height:34px;padding:0 12px;border:0;border-radius:999px;cursor:pointer;',
      'background:var(--con-accent-soft);color:var(--con-accent);font:600 12px/1 ui-sans-serif,system-ui,sans-serif;',
      'touch-action:manipulation}',
      '#ctb-console .con-qadd:disabled{opacity:.4;cursor:default}',
      '#ctb-console .con-qadd:focus-visible{outline:2px solid var(--con-accent);outline-offset:1px}',
      '#ctb-console .con-qprune{min-height:34px;padding:0 12px;border:0;border-radius:999px;cursor:pointer;',
      'background:transparent;color:var(--con-muted);font:500 12px/1 ui-sans-serif,system-ui,sans-serif;',
      'box-shadow:inset 0 0 0 1px var(--con-line);touch-action:manipulation}',
      '@media(hover:hover){#ctb-console .con-qprune:hover{color:var(--con-text)}}',
      '#ctb-console .con-qprune:focus-visible{outline:2px solid var(--con-accent);outline-offset:1px}',
      '#ctb-console .con-qhint{font-size:11px;color:var(--con-muted);padding:0 8px}',
      "#ctb-console .con-chip-q{font:700 9px/1 'JetBrains Mono',monospace;font-variant-numeric:tabular-nums;",
      'color:var(--con-accent);flex-shrink:0}',
      '@media(max-width:480px){#ctb-console .con-queue{max-height:84px}}',
      /* The mic while it listens: a red key, pulsing, so a held finger can
       * see the recording is on without reading the status line. */
      '@keyframes con-listen{0%,100%{box-shadow:0 0 0 0 rgba(239,68,68,0.45)}50%{box-shadow:0 0 0 6px rgba(239,68,68,0)}}',
      '#ctb-console .con-mic[data-listening]{background:#ef4444!important;color:#fff!important;animation:con-listen 1.2s ease-out infinite}',
      '@media(prefers-reduced-motion:reduce){#ctb-console .con-mic[data-listening]{animation:none}}',
      '#ctb-console .con-mic[data-level]{animation:none}',
      /* While the clip is out for transcription the key turns amber and its
       * icon spins slowly; the key is the only indicator, by request. */
      '@keyframes con-spin{to{transform:rotate(360deg)}}',
      '#ctb-console .con-mic[data-transcribing]{background:#f59e0b!important;color:#fff!important}',
      '#ctb-console .con-mic[data-transcribing] svg{animation:con-spin 1.4s linear infinite}',
      '#ctb-console .con-listen[data-busy]{background:#f59e0b!important;color:#fff!important}',
      '#ctb-console .con-listen[data-busy] svg{animation:con-spin 1.4s linear infinite}',
      '#ctb-console .con-listen[data-speaking]{background:#3b82f6!important;color:#fff!important}',
      '@media(prefers-reduced-motion:reduce){#ctb-console .con-listen[data-busy] svg{animation:none}}',
      '#ctb-console .con-pill[data-seeking] svg{animation:con-spin 1.4s linear infinite}',
      '@media(prefers-reduced-motion:reduce){#ctb-console .con-mic[data-transcribing] svg{animation:none}}',
      '#ctb-console .con-tray{background:var(--con-tray);border-radius:16px;padding:8px}',
      /* A phone screen is short, and the pane is what it is for. On narrow
       * screens the keys shrink to the size of the system keyboard's own
       * (38px) and pack nine to a row, so the pad is two rows -- about half
       * the height of the desktop layout -- and the pane keeps the rest. */
      '@media(max-width:480px){',
      '#ctb-console .con-tray{padding:6px;gap:5px!important;border-radius:14px}',
      "#ctb-console .con-btn--key{min-width:36px;min-height:38px;padding:0 9px;font-size:13px;border-radius:10px}",
      '#ctb-console .con-tray .con-btn{min-height:38px;border-radius:10px}',
      '#ctb-console .con-tray .con-btn svg{width:16px;height:16px}',
      /* Icon only on a phone: with the word it was a third row by itself. */
      '#ctb-console .con-key-label{display:none}',
      /* The input row: 40px keys, the rest is the box. */
      '#ctb-console .con-mic,#ctb-console .con-listen,#ctb-console .con-clip,#ctb-console .con-send,#ctb-console .con-next{min-width:40px!important;width:40px;padding:0!important;justify-content:center}',
      /* Six keys beside the box would leave it under 130px on a 390px phone;
       * the three small ones give a little, and the gaps close up. */
      '#ctb-console .con-inrow{gap:4px!important}',
      /* Rail chips: the dot already says the state, so the word goes; the
       * open session's chip may grow, so the one you are on reads in full. */
      '#ctb-console .con-chip .ctb-slabel{display:none}',
      '#ctb-console .con-chip{max-width:62%}',
      '#ctb-console .con-chip[aria-current="true"]{max-width:78%}',
      /* Phone: the keys stack in two rows (tools over navigation) -- one row
       * of seven left the box under 100px. */
      '#ctb-console .con-keys{display:flex;flex-direction:column;gap:4px;flex-shrink:0}',
      '#ctb-console .con-keys-tools,#ctb-console .con-keys-nav{display:flex;gap:4px;justify-content:flex-end}',
      /* The tools row takes the width the nav row sets and wraps within it,
       * instead of widening the column and squeezing the box: with the 10초만
       * key beside the gauge it no longer fits in one line. */
      '#ctb-console .con-keys-tools{flex-wrap:wrap;width:0;min-width:100%}',
      '#ctb-console .con-walk{min-width:40px!important;width:40px;padding:0!important;justify-content:center}',
      '#ctb-console .con-has-listen .con-mic,#ctb-console .con-has-listen .con-listen,#ctb-console .con-has-listen .con-clip{min-width:34px!important;width:34px}',
      '}',
      /* A key that changed the input box: the box line pulses once so the
       * eye lands on what the key did, not only on the status text. */
      '@keyframes con-flash{0%{background:rgba(16,185,129,0.35)}100%{background:transparent}}',
      '#ctb-console .con-flash{animation:con-flash 1.2s ease-out}',
      '@media(prefers-reduced-motion:reduce){#ctb-console .con-flash{animation:none}}',
      /* The 이전 요청 / 끝으로 pills float over the output, and at full strength
       * they pulled the eye off the text they sit on. Faint until a pointer
       * or a keyboard reaches them; full while pressed. */
      '#ctb-console .con-pill{opacity:.35;transition:opacity .15s ease}',
      '#ctb-console .con-pill:hover,#ctb-console .con-pill:active,#ctb-console .con-pill:focus-visible{opacity:1}',
      /* The request a walk landed on glows in the pill's own colour and fades,
       * so the eye finds it among the rows the jump just brought in. */
      '@keyframes con-landed{0%,35%{background:rgba(129,140,248,0.38);box-shadow:inset 3px 0 0 var(--con-accent,rgb(129,140,248))}'
        + '100%{background:transparent;box-shadow:inset 3px 0 0 transparent}}',
      /* The agents' own styling (see paintParts). Dim first so a colour
       * that comes with it wins; reverse last so its text stays legible. */
      '#ctb-console .ca-d{color:var(--con-muted)}',
      '#ctb-console .ca-b{font-weight:700}',
      '#ctb-console .ca-i{font-style:italic}',
      '#ctb-console .ca-u{text-decoration:underline}',
      '#ctb-console .ca-s{text-decoration:line-through}',
      '#ctb-console .ca-u.ca-s{text-decoration:underline line-through}',
      '#ctb-console .ca-red{color:var(--con-ansi-red)}',
      '#ctb-console .ca-amber{color:var(--con-ansi-amber)}',
      '#ctb-console .ca-green{color:var(--con-ansi-green)}',
      '#ctb-console .ca-cyan{color:var(--con-ansi-cyan)}',
      '#ctb-console .ca-blue{color:var(--con-ansi-blue)}',
      '#ctb-console .ca-purple{color:var(--con-ansi-purple)}',
      '#ctb-console .ca-muted{color:var(--con-muted)}',
      '#ctb-console .ca-code{background:var(--con-ansi-code);border-radius:2px}',
      '#ctb-console .ca-rev{background:var(--con-ansi-rev);color:var(--con-text);border-radius:2px}',
      '#ctb-console .con-landed{animation:con-landed ' + LANDED_MS + 'ms ease-out both}',
      '@media(prefers-reduced-motion:reduce){#ctb-console .con-landed{animation:none;background:rgba(129,140,248,0.25)}}',
      /* State, told the same way on both surfaces -- the rail at the top of
       * the console and the search palette over it. The board says a session
       * is alive by breathing its dot; these do the same, and both say it in
       * words beside the dot, because colour alone is not a state anyone can
       * read out loud. The dot is decoration to a screen reader: the words
       * are in the row's accessible name. */
      '@keyframes ctb-breathe{0%,100%{transform:scale(1);opacity:.55}50%{transform:scale(1.35);opacity:1}}',
      '.ctb-sdot{width:7px;height:7px;border-radius:50%;flex-shrink:0;background:#6b7280}',
      '.ctb-sdot[data-live]{animation:ctb-breathe 2.8s cubic-bezier(.45,0,.55,1) infinite}',
      '@media(prefers-reduced-motion:reduce){.ctb-sdot[data-live]{animation:none}}',
      /* A lane of its own, wide enough for the longest word (응답없음,
       * 입력대기, 상태미상 -- four characters). Without the reserved width a
       * session going from 유휴 to 응답없음 widens its chip and slides every
       * chip after it sideways, which under a finger already on its way
       * down means pressing the wrong session. */
      /* The one-shot cue. The breathing dot says a session is alive; this
       * says it just became something you have to do something about -- the
       * gap the steady signals leave, which is that you have to be looking
       * to notice a change. An inset ring rather than a background wash: the
       * palette paints its selection with the background, and a cue that
       * fights the selection is a cue that hides where you are. */
      '@keyframes ctb-notice{0%{box-shadow:inset 0 0 0 2px var(--ctb-notice)}'
        + '70%{box-shadow:inset 0 0 0 2px var(--ctb-notice)}'
        + '100%{box-shadow:inset 0 0 0 2px transparent}}',
      '.ctb-notice{animation:ctb-notice 1.2s ease-out}',
      '@media(prefers-reduced-motion:reduce){.ctb-notice{animation:none}}',
      '.ctb-slabel{font-size:10px;font-weight:600;flex-shrink:0;letter-spacing:-.01em;'
        + 'min-width:4em;text-align:right;white-space:nowrap}',
      '#ctb-console .con-chip:active{transform:scale(.97)}',
      '#ctb-console .con-chip:focus-visible{outline:2px solid var(--con-accent);outline-offset:1px}',
      '#ctb-console .con-well{border:0;border-radius:16px;box-shadow:var(--con-well-edge)}',
      '#ctb-console .con-input{border:0;border-radius:14px;background:var(--con-well);color:var(--con-text);',
      'box-shadow:var(--con-well-edge);transition:box-shadow .15s ease;outline:none}',
      '#ctb-console .con-input:focus{box-shadow:var(--con-well-edge),0 0 0 2px var(--con-accent)}',
      '#ctb-console .con-input::placeholder{color:var(--con-dim)}',
      '@media(prefers-reduced-motion:reduce){#ctb-console .con-btn,#ctb-console .con-chip,#ctb-console .con-input{transition:none}',
      '#ctb-console .con-btn:active,#ctb-console .con-chip:active{transform:none}}',
      /* Hidden by default -- a phone has no key to show -- and revealed only
       * where the device actually has a hovering, precise pointer: the same
       * test a mouse/trackpad passes and a touch screen fails, regardless of
       * how wide the viewport happens to be. The plain rule has to come
       * BEFORE the @media override: same specificity, so whichever is later
       * in the sheet wins, and reversing the order would hide the hint on
       * every device, media query included. */
      '#ctb-console .con-hint-kbd{display:none}',
      '@media (hover: hover) and (pointer: fine){#ctb-console .con-hint-kbd{',
      'display:inline-block;margin-left:6px;padding:1px 6px;border-radius:5px;',
      'font:600 10px/1.6 ui-monospace,"SF Mono",Menlo,monospace;',
      'color:rgba(255,255,255,0.85);background:rgba(255,255,255,0.18);}}',
    ].join('');
    var style = document.createElement('style');
    style.id = 'ctb-console-style';
    style.textContent = css;
    document.head.appendChild(style);
  }

  function build() {
    if (el.root) return;
    injectStyle();

    var root = document.createElement('div');
    root.id = 'ctb-console';
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-modal', 'true');
    root.setAttribute('aria-label', '세션 콘솔');
    root.style.cssText = [
      /* Full-bleed, not a peeking bottom sheet: the band of dashboard that
       * used to show above it served nothing -- no backdrop, no tap-to-close --
       * and a tap there hit the card underneath and opened a second console.
       * Session switching now lives in the strip inside the sheet instead. */
      'position:fixed', 'left:0', 'right:0', 'top:0', 'bottom:0', 'z-index:60',
      'display:none', 'flex-direction:column',
      /* Standalone PWA: top:0 is under the status bar / notch, so inset. */
      'padding:calc(10px + env(safe-area-inset-top)) 12px' +
        ' calc(14px + env(safe-area-inset-bottom))',
      'background:var(--con-sheet-img,none) center/768px repeat, var(--con-sheet)', 'color:var(--con-text)',
      'font-family:ui-sans-serif,system-ui,sans-serif',
      /* The sheet carries its own scrollbar colours, from its own palette:
       * the page's variables are tuned to the board. Custom properties
       * cascade, so this covers the tail and anything else here that scrolls. */
      '--scroll-track:var(--con-scroll-track)',
      '--scroll-thumb:var(--con-scroll-thumb)',
      '--scroll-thumb-hover:var(--con-scroll-thumb-hover)',
      'color-scheme:var(--con-scheme)',
    ].join(';');

    /* Switcher strip: the sheet used to open with dead space above it, and
     * changing session meant closing, finding the card, tapping again. Chips
     * are sized to their names and the rail scrolls horizontally, in the grid's
     * own order (recency/state), flat — worktrees are not grouped here.
     * makePannable() adds the wheel and drag affordances a mouse needs. */
    var strip = document.createElement('div');
    strip.className = 'con-rail';
    strip.style.cssText = [
      'display:flex', 'gap:4px', 'flex:1', 'min-width:0',
      'overflow-x:auto', 'overflow-y:hidden', 'overscroll-behavior:contain',
      'scroll-snap-type:x proximity', '-webkit-overflow-scrolling:touch',
      'scrollbar-width:none',
    ].join(';');
    makePannable(strip);
    strip.addEventListener('pointerdown', function () { stripPressed = true; });
    document.addEventListener('pointerup', function () { stripPressed = false; }, true);
    document.addEventListener('pointercancel', function () { stripPressed = false; }, true);
    /* A release outside the window never reaches the document. */
    window.addEventListener('blur', function () { stripPressed = false; });

    /* Back to the first chip, pinned to the rail's right edge.
     *
     * The rail holds every session -- ninety of them on this machine -- in
     * the grid's order, and opening one scrolls it to the middle. Getting
     * back to the top of that order meant flinging the rail for as long as it
     * took, on a phone with a finger. Sticky rather than a sibling of the
     * rail: the chips scroll underneath it, so the button holds its place
     * without a wrapper element that every display:none on the rail would
     * then have to know about. */
    var railHome = document.createElement('button');
    railHome.type = 'button';
    railHome.appendChild(icon('first', 15));
    railHome.title = '맨 처음 세션으로';
    railHome.setAttribute('aria-label', '세션 목록 맨 처음으로');
    railHome.className = 'con-rail-home';
    railHome.style.cssText = [
      'position:sticky', 'right:0', 'flex-shrink:0', 'z-index:2',
      'display:none', 'align-items:center', 'justify-content:center',
      /* 44px: the chips pass under it and a shorter fade cut their names off
       * mid-word against a hard edge, and it is also the smallest a thumb
       * should be asked to find. */
      'width:46px', 'align-self:stretch', 'cursor:pointer',
      'border:none', 'border-radius:7px',
      /* The chips pass under it, so it needs its own ground: opaque under the
       * icon, with the fade confined to a narrow strip at the leading edge so
       * a chip's name dissolves rather than ending at a line -- and never
       * shows THROUGH the icon, which a fade spread across the whole button
       * let it do. The padding keeps the icon centred in the opaque part. */
      'background:linear-gradient(to right,transparent 0,var(--con-sheet) 14px)',
      'padding:0 0 0 14px',
      'color:var(--con-muted)', 'transition:color 0.15s ease',
    ].join(';');
    railHome.addEventListener('mouseenter', function () {
      railHome.style.color = 'var(--con-text)';
    });
    railHome.addEventListener('mouseleave', function () {
      railHome.style.color = 'var(--con-muted)';
    });
    railHome.addEventListener('click', function () {
      try {
        strip.scrollTo({ left: 0, behavior: 'smooth' });
      } catch (e) {
        strip.scrollLeft = 0;     /* older WebKit: no options object */
      }
    });
    strip.addEventListener('scroll', function () { paintRailHome(false); });

    /* To the leftmost session worth looking at, pinned to the rail's LEFT
     * edge -- the mirror of railHome above, and the button form of Ctrl/Cmd+
     * Backslash (see jumpToFirstIdle) for a finger with no keyboard to press
     * it on.
     *
     * Unlike railHome this one is useful with five sessions or fifty: it does
     * not depend on the rail overflowing, only on there being somewhere to
     * jump to, so it stays visible whenever the rail does and dims instead
     * when no candidate exists. Sticky to the rail's own left edge, first
     * child rather than last, with its opaque ground and fade mirrored to
     * its right side so a chip's name dissolves under it on its way past. */
    var railSkip = makeJumpKey(15);
    railSkip.className = 'con-rail-skip';
    railSkip.style.cssText = [
      'position:sticky', 'left:0', 'flex-shrink:0', 'z-index:2',
      'display:none', 'align-items:center', 'justify-content:center',
      /* Its own snap point: without it, chip 0 is the first thing the rail's
       * x-proximity snap will settle on, and chip 0's start now sits 46px in
       * (behind this button), which pulled railHome's "back to the start"
       * scroll away from 0. Snapping to THIS button's start keeps 0 valid. */
      'scroll-snap-align:start',
      'width:46px', 'align-self:stretch', 'cursor:pointer',
      'border:none', 'border-radius:7px',
      'background:linear-gradient(to left,transparent 0,var(--con-sheet) 14px)',
      'padding:0 14px 0 0',
      'color:var(--con-muted)', 'transition:color 0.15s ease',
    ].join(';');
    railSkip.addEventListener('mouseenter', function () {
      railSkip.style.color = 'var(--con-text)';
    });
    railSkip.addEventListener('mouseleave', function () {
      railSkip.style.color = 'var(--con-muted)';
    });

    var header = document.createElement('div');
    header.style.cssText =
      'display:flex;align-items:center;gap:clamp(2px,4vw - 14px,8px);margin-bottom:10px;flex-shrink:0;';

    var title = document.createElement('div');
    var activeAgent = document.createElement('span');
    activeAgent.setAttribute('role', 'img');
    activeAgent.tabIndex = 0;
    title.style.cssText =
      'flex:1;min-width:0;font-size:16px;font-weight:700;letter-spacing:-0.01em;' +
      'white-space:nowrap;overflow:hidden;text-overflow:ellipsis;';

    /* The status line lives between the pane and the key pad, not in the
     * header: the eyes are on the box and the keys when a key is pressed,
     * and a line at the top of the sheet was out of view on a phone and out
     * of focus on a desk. It leads with a glyph so the outcome reads before
     * the words do. */
    var status = document.createElement('div');
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    /* Always laid out, shown or not: when this line appeared it took its
     * height from the pane above, the pane's scrollTop stayed put, and the
     * poll's "is the reader at the bottom" check said no from then on -- the
     * console froze on the first status message. Reserving the space keeps
     * the pane's geometry constant. */
    var feedback = document.createElement('div');
    feedback.style.cssText = 'display:flex;align-items:center;gap:6px;flex-shrink:0;margin:-4px 2px 8px;';
    status.style.cssText = 'display:flex;visibility:hidden;align-items:center;gap:6px;min-height:22px;' +
      'font-size:12px;font-weight:600;color:var(--con-muted);flex:1;min-width:0;';
    var peerSlot = document.createElement('span');
    feedback.appendChild(status);
    feedback.appendChild(peerSlot);

    /* The palette had one entrance and it was a chord. On a phone there is no
     * Ctrl and no Cmd unless a keyboard is attached, so with seventy sessions
     * the only way to reach one was to scroll the rail until it appeared. */
    var find = document.createElement('button');
    find.type = 'button';
    find.appendChild(icon('search'));
    find.title = '\uc138\uc158 \uac80\uc0c9 (Ctrl/Cmd+F)';
    find.setAttribute('aria-label', '\uc138\uc158 \uac80\uc0c9 \uc5f4\uae30');
    styleBtn(find, 'icon');
    find.addEventListener('click', function () {
      if (searchOpen()) return;
      hideHints();
      fetchOrder();
      openSearch();
    });

    /* Importance, where the session is being watched. The quadrant is set by
     * dragging a card on the board, which the sheet covers. */
    var quad = document.createElement('button');
    quad.type = 'button';
    quad.appendChild(icon('pin'));
    quad.setAttribute('aria-haspopup', 'menu');
    quad.setAttribute('aria-expanded', 'false');
    styleBtn(quad, 'icon');
    quad.className += ' con-quad';
    var quadNum = document.createElement('span');
    quadNum.className = 'con-quad-num';
    quadNum.setAttribute('aria-hidden', 'true');
    quad.appendChild(quadNum);
    /* Grey until the first paint says otherwise: an attribute-less button
     * would take the plain key colour, which is Q4's. */
    quad.setAttribute('data-quad', '');
    quad.addEventListener('click', function (e) {
      e.stopPropagation();
      toggleQuadMenu();
    });

    var findText = document.createElement('button');
    findText.type = 'button';
    findText.appendChild(icon('textSearch'));
    findText.title = '\ucd9c\ub825 \ub0b4\uc6a9 \uac80\uc0c9 (' + keysLabel(SHORTCUT_BY_ID['find-in-output']) + ')';
    findText.setAttribute('aria-label', '\ucd9c\ub825 \ub0b4\uc6a9 \uac80\uc0c9');
    styleBtn(findText, 'icon');
    findText.addEventListener('click', function () { openFind(); });

    /* The selected result in the reader, the latest answer in the terminal. */
    var answerBtn = document.createElement('button');
    answerBtn.type = 'button';
    answerBtn.setAttribute('data-copy-answer', '');
    answerBtn.appendChild(icon('copy'));
    answerBtn.title = '마지막 답변 복사';
    answerBtn.setAttribute('aria-label', answerBtn.title);
    styleBtn(answerBtn, 'icon');
    answerBtn.addEventListener('click', copyAnswer);

    /* No glyph of its own in ICONS -- the mark that means "help" everywhere
     * already is the character itself, so a plain "?" is drawn rather than
     * adding an SVG path just for this one button. */
    var helpBtn = document.createElement('button');
    helpBtn.type = 'button';
    helpBtn.textContent = '?';
    helpBtn.title = '단축키 도움말 (' + keysLabel(SHORTCUT_BY_ID['help-panel']) + ')';
    helpBtn.setAttribute('aria-label', '단축키 도움말');
    styleBtn(helpBtn, 'icon');
    helpBtn.style.fontWeight = '700';
    helpBtn.addEventListener('click', function () {
      if (helpOpen()) closeHelp(); else openHelp();
    });

    /* The board's own 새 세션 is behind this sheet, and its N key does not
     * reach a page in Chrome or Firefox. The sheet it opens draws above the
     * console and hands the new session back to it. */
    var newBtn = document.createElement('button');
    newBtn.type = 'button';
    newBtn.textContent = '+ 새 세션';
    newBtn.title = '새 세션 시작';
    newBtn.setAttribute('data-new-session', '');
    styleBtn(newBtn, 'key');
    newBtn.style.whiteSpace = 'nowrap';
    newBtn.addEventListener('click', function () {
      if (window.ctbNewSession) window.ctbNewSession.open();
    });

    var close = document.createElement('button');
    close.type = 'button';
    close.appendChild(icon('close'));
    close.setAttribute('aria-label', '콘솔 닫기');
    close.title = '콘솔만 닫기 · 세션은 계속 실행됩니다';
    styleBtn(close, 'icon');
    close.addEventListener('click', hide);

    var trash = document.createElement('button');
    trash.type = 'button';
    trash.setAttribute('data-end-session', '');
    trash.appendChild(icon('trash'));
    styleBtn(trash, 'icon');
    trash.addEventListener('keydown', function (e) {
      if (e.repeat && (e.key === 'Enter' || e.key === ' ')) e.preventDefault();
    });
    trash.addEventListener('click', function () { closeSession(true); });

    /* On a phone the row of tools left the session's own name a few pixels
     * -- "u…" on an iPhone 12. When the name would be cut, everything but
     * session search and close folds behind one key (fitHead), and a tap
     * there lays them out on a row of their own under the name -- in line
     * they would squeeze it to nothing. Two groups, so a wide screen keeps
     * the order it always had. */
    var headTools = document.createElement('span');
    headTools.style.cssText = 'display:flex;align-items:center;gap:8px;flex-shrink:0;';
    var agents = document.createElement('span');
    agents.className = 'con-agents';
    agents.setAttribute('role', 'group');
    agents.setAttribute('aria-label', '같은 작업 폴더에서 에이전트 전환');
    ['codex', 'claude'].forEach(function (agent) {
      var b = document.createElement('button');
      b.type = 'button';
      b.setAttribute('data-switch-agent', agent);
      b.appendChild(document.createElement('span'));
      b.appendChild(icon(agent, 21));
      b.addEventListener('click', function () { switchAgent(agent); });
      agents.appendChild(b);
    });
    headTools.appendChild(agents);
    headTools.appendChild(quad);
    var headTools2 = document.createElement('span');
    headTools2.style.cssText = headTools.style.cssText;
    headTools2.appendChild(newBtn);
    headTools2.appendChild(findText);
    headTools2.appendChild(answerBtn);
    headTools2.appendChild(helpBtn);
    headTools2.appendChild(trash);

    var headMore = document.createElement('button');
    headMore.type = 'button';
    headMore.textContent = '\u22ef';
    headMore.setAttribute('aria-expanded', 'false');
    styleBtn(headMore, 'icon');
    headMore.className += ' con-head-more';
    headMore.style.cssText = 'display:none;font-weight:700;font-size:18px;';
    headMore.addEventListener('click', function () {
      state.headOpen = !state.headOpen;
      fitHead();
    });

    var headBreak = document.createElement('span');
    headBreak.style.cssText = 'display:none;flex-basis:100%;height:0;';

    header.appendChild(activeAgent);
    header.appendChild(title);
    header.appendChild(headBreak);
    header.appendChild(headTools);
    header.appendChild(headMore);
    header.appendChild(find);
    header.appendChild(headTools2);
    header.appendChild(close);

    var tail = document.createElement('pre');
    tail.setAttribute('aria-live', 'polite');
    tail.className = 'con-well';
    tail.style.cssText = [
      'flex:1', 'min-height:120px', 'overflow:auto', 'margin:0 0 10px',
      /* Without this, a scroll that reaches either end of the tail carries on
       * into the dashboard behind the sheet: the pane stops moving and the
       * grid underneath starts, which reads as the console having died. The
       * page behind is fixed while the console is open (lockPage) and this
       * stops the chain before it gets there. */
      'overscroll-behavior:contain',
      'padding:12px 12px', 'background:var(--con-well)',
      /* The system's own monospace first: SF Mono on an iPhone is cut for
       * that screen and reads at 12px where a web font at 11px went thin
       * and pale, and if the web font never arrives the fallback was Courier,
       * the thinnest face on the device. JetBrains Mono stays for platforms
       * whose ui-monospace is poor. */
      "font-family:ui-monospace,'SF Mono',Menlo,'JetBrains Mono',Consolas,monospace",
      /* A phone is read at arm's length with a thumb on the glass; 12px on a
       * desk is 13px there. Touch is the tell, not the width. */
      'font-size:' + (window.matchMedia && window.matchMedia('(pointer: coarse)').matches ? '13px' : '12px'),
      'font-weight:var(--con-tail-weight)',
      'line-height:1.5', 'white-space:pre-wrap', 'word-break:break-word',
      '-webkit-overflow-scrolling:touch',
      '-webkit-user-select:text', 'user-select:text',
    ].join(';');
    /* The gesture is not guessable from a pane that looks like plain text, and
     * it is the whole copy story now. */
    tail.title = '\ud0ed\ud558\uba74 \uac31\uc2e0\uc774 \uba48\ucda5\ub2c8\ub2e4 \u2014 \uadf8 \uc0c1\ud0dc\ub85c \ub4dc\ub798\uadf8\ud574 \ubcf5\uc0ac\ud558\uc138\uc694. \ub2e4\uc2dc \ud0ed\ud558\uba74 \uc7ac\uac1c';

    /* Keys first: answering a permission prompt is the thing you most often
     * need in a hurry, and send_prompt refuses while one is pending. */
    var keys = document.createElement('div');
    keys.className = 'con-tray';
    keys.style.cssText =
      'display:flex;flex-wrap:wrap;gap:8px;margin-bottom:10px;flex-shrink:0;';
    [
      /* Answering, then moving, then editing. The keys are grouped by what you
       * are doing with them rather than by how the pane reads them, and the
       * destructive end of the row is the far end: ⌫ ⇥ ↵ esc sit past the
       * arrows, and 입력 지우기 past those. */
      /* The fourth field is what survives a narrow screen: answering a prompt
       * and stopping the work outrank moving a cursor, which outranks the
       * editing keys the on-screen keyboard can do anyway. */
      ['y', 'y', '예', 9], ['n', 'n', '아니오', 9],
      ['1', '1', '1번', 8], ['2', '2', '2번', 8], ['3', '3', '3번', 7],
      ['4', '4', '4번', 3], ['5', '5', '5번', 2],
      [icon('up'), 'Up', '위', 6], [icon('down'), 'Down', '아래', 6],
      [icon('left'), 'Left', '왼쪽', 4], [icon('right'), 'Right', '오른쪽', 4],
      [icon('backspace'), 'BSpace', '한 글자 지우기', 3], [icon('tab'), 'Tab', 'Tab', 5],
      [icon('enter'), 'Enter', 'Enter', 8], ['esc', 'Escape', 'Escape — 진행 중인 작업 중단 · 메뉴 닫기', 9],
    ].forEach(function (spec) {
      var b = document.createElement('button');
      b.type = 'button';
      if (typeof spec[0] === 'string') b.textContent = spec[0];
      else b.appendChild(spec[0]);
      b.title = spec[2];
      b.setAttribute('aria-label', spec[2] + ' 키 전송');
      styleBtn(b, 'key');
      b.addEventListener('click', function () { sendKey(spec[1], null, 'pad'); });
      b.setAttribute('data-prio', String(spec[3]));
      keys.appendChild(b);
    });

    /* Clearing what is half-typed in the PANE -- not in the box above, whose
     * own draft is cleared by sending it. Ctrl+U is a kill-line, so it takes
     * the whole input and leaves anything already running alone; Escape-Escape
     * rewinds the conversation and Escape interrupts the work, and neither of those
     * is what "I mistyped, start the line again" should cost. Ctrl+Y in the
     * session pastes it back if the finger was wrong. */
    var clearLine = document.createElement('button');
    clearLine.type = 'button';
    clearLine.appendChild(icon('clear', 16));
    var clearLabel = document.createElement('span');
    clearLabel.className = 'con-key-label';
    clearLabel.textContent = '입력 지우기';
    clearLine.appendChild(clearLabel);
    /* Names the key, not an outcome: Ctrl+U clears the input line in Claude
     * Code and in a readline shell, which is every pane this pad is aimed
     * at, but a pane running vim or less does its own thing with it. What
     * holds everywhere is the half worth promising -- it is an edit, not an
     * interrupt, so nothing that is running stops. */
    clearLine.title = 'Ctrl+U 전송 — 입력 줄 지우기 (진행 중 작업은 중단되지 않음) · 단축키 Ctrl+U';
    clearLine.setAttribute('aria-label', '세션 입력 지우기 키 전송');
    styleBtn(clearLine, '');
    clearLine.addEventListener('click', function () { sendKey('C-u'); });
    clearLine.setAttribute('data-prio', '4');
    keys.appendChild(clearLine);

    /* Escape stops the work but leaves the prompt behind in the transcript,
     * where it cannot be edited. This brings it back down into the box --
     * from the session's own input line when something is sitting there
     * unsent (and clears that line, so the text lives in one place), else
     * from the last request that was actually submitted. */
    var recall = document.createElement('button');
    recall.type = 'button';
    recall.appendChild(icon('copy', 16));
    var recallLabel = document.createElement('span');
    recallLabel.className = 'con-key-label';
    recallLabel.textContent = '\uac00\uc838\uc624\uae30';
    recall.appendChild(recallLabel);
    recall.title = '\ub9c8\uc9c0\ub9c9 \uc694\uccad\uc744 \uc544\ub798 \uc785\ub825\ucc3d\uc73c\ub85c \ubcf5\uc0ac \u2014 \uc138\uc158 \uc785\ub825\ucc3d\uc5d0 \uc548 \ubcf4\ub0b8 \uae00\uc774 \uc788\uc73c\uba74 \uadf8\uac83\uc744 \uc637\uae30\uace0 \ube44\uc6c1\ub2c8\ub2e4';
    recall.setAttribute('aria-label', '\ub9c8\uc9c0\ub9c9 \uc694\uccad \uac00\uc838\uc624\uae30');
    styleBtn(recall, '');
    recall.addEventListener('click', recallLast);
    recall.setAttribute('data-prio', '5');
    keys.appendChild(recall);

    /* Unfolds whatever did not fit. Never folded itself, and only shown when
     * something is behind it. */
    var more = document.createElement('button');
    more.type = 'button';
    more.textContent = '\u22ef';
    more.title = '\uac00\ub824\uc9c4 \ud0a4 \ubcf4\uae30';
    more.setAttribute('aria-label', '\uac00\ub824\uc9c4 \ud0a4 \ubcf4\uae30');
    more.setAttribute('aria-expanded', 'false');
    styleBtn(more, 'key');
    more.style.display = 'none';
    more.addEventListener('click', function () {
      keys.setAttribute('data-expanded', keys.hasAttribute('data-expanded') ? '' : '1');
      if (!keys.getAttribute('data-expanded')) keys.removeAttribute('data-expanded');
      fitKeys();
    });
    keys.appendChild(more);

    var row = document.createElement('div');
    row.style.cssText = 'display:flex;gap:8px;align-items:flex-end;flex-shrink:0;';
    row.classList.add('con-inrow');

    var input = document.createElement('textarea');
    input.rows = 2;
    input.placeholder = '지시 입력 (Enter 전송 · Shift+Enter 줄바꿈)';
    input.setAttribute('aria-label', '프롬프트 입력');
    input.className = 'con-input';
    input.style.cssText = [
      'flex:1', 'resize:none', 'padding:11px 13px', 'box-sizing:border-box',
      /* 16px, and not a pixel less. Below that, iOS zooms the page in when the
       * field takes focus -- and it does not zoom back out when focus leaves,
       * so every tap on the box left the user pinching to get the screen back.
       * The comment this replaces assumed a no-zoom viewport meta; there is
       * none (index.html sends width=device-width, initial-scale=1 only), and
       * Safari ignores user-scalable=no anyway. */
      'font-size:16px',
      'line-height:1.4', 'font-family:inherit',
    ].join(';');
    /* Sending is decided on the line break, not on the key.
     *
     * A soft-keyboard IME (Hangul, Kana, Pinyin) does not report the return
     * that commits a composition as Enter: it arrives with isComposing set, or
     * as keyCode 229, or under no name at all. A handler watching for
     * key === 'Enter' misses it, the browser inserts a newline instead, and the
     * prompt sits in the box until the user presses return again -- which is
     * exactly what a phone reported. Whatever the keyboard called it, the
     * browser still tells us it is about to break the line, and a line break
     * without Shift is the send gesture.
     *
     * beforeinput carries no modifier state, so the keydown records it. */
    /* Armed by an Enter keydown ONLY -- never by an ordinary keystroke.
     *
     * It used to record e.shiftKey on every keydown, cleared by the following
     * beforeinput or keyup. When either was missed (iOS coalesces them; an IME
     * swallows them) the stale 'true' survived to the next line break, which
     * then read as Shift+Enter: a newline appeared and nothing was sent. Korean
     * made that routine rather than rare -- ㄲㄸㅃㅆㅉ and ㅒㅖ are all Shift
     * combinations, so typing "했어" arms the flag mid-word.
     *
     * Narrowed this way, an ordinary keystroke cannot arm it at all. A soft
     * keyboard that reports no Enter keydown leaves it false, so the line break
     * sends -- which is the intent: Shift+Enter is a hardware-keyboard gesture. */
    var shiftHeld = false;
    input.addEventListener('keydown', function (e) {
      var imeIsHandlingIt = e.isComposing || e.keyCode === 229;
      /* Tab goes to the session, not to the next widget.
       *
       * Accepting a completion and pressing Enter is one gesture, and it was
       * two trips to the ⇥ button with a click in between -- which also cost
       * the caret.
       *
       * Not while an IME is composing: a Hangul or Japanese keyboard uses Tab
       * to commit or cycle a candidate, so taking it there would leave the
       * half-typed word uncommitted in the box AND drop a stray Tab into a
       * live pane. Shift+Tab is not taken here: the document-level handler
       * sends it as a Tab too, from the box or anywhere else in the sheet. */
      if (e.key === 'Tab' && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey
          && !imeIsHandlingIt) {
        e.preventDefault();
        sendKey('Tab');
        return;
      }
      /* Not `|| keyCode === 229`: during Hangul composition every key reports
       * 229, so arming on it would bring the stale flag straight back. */
      if (e.key === 'Enter') shiftHeld = e.shiftKey;
      if (e.key === 'Enter' && !e.shiftKey && !imeIsHandlingIt) {
        e.preventDefault();
        /* The press that recovered the console put the caret in this box.
         * Held down, the OS repeats it here -- and the second repeat would
         * send whatever draft was sitting in the box, on a key the reader
         * pressed to get their bearings. The physical press ends at keyup;
         * until then this box has not been typed into. */
        if (recoveredEnter) return;
        submit('keydown');
      }
    });
    input.addEventListener('keyup', function (e) {
      if (e.key === 'Enter' || e.key === 'Shift') shiftHeld = e.shiftKey;
      if (e.key === 'Enter') recoveredEnter = false;
    });
    input.addEventListener('beforeinput', function (e) {
      var breaksLine = e.inputType === 'insertLineBreak'
        || (e.inputType === 'insertText' && e.data === '\n');
      /* Consume the flag: shift state from an earlier key must not bleed into
       * later events when iOS skips the intervening keydown events. */
      var held = shiftHeld;
      shiftHeld = false;
      if (!breaksLine || held) return;
      e.preventDefault();
      submit('beforeinput:' + e.inputType);
    });
    /* A copied image (a screenshot) pasted into the box goes up like a
     * dropped file, and its path lands in the box. Text on the clipboard
     * wins: copying cells or a web page puts an image there beside the text,
     * and the text is what was meant. Browsers name every clipboard image
     * "image.png", so it is renamed with the time -- two screenshots must not
     * share a name. A copied file keeps its own. */
    input.addEventListener('paste', function (e) {
      var cd = e.clipboardData;
      if (!cd || !state.session) return;
      if ((cd.getData('text/plain') || '').length) return;
      var files = Array.prototype.slice.call(cd.files || []);
      if (!files.length) return;
      e.preventDefault();
      var d = new Date();
      var p = function (n) { return (n < 10 ? '0' : '') + n; };
      var stamp = d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + '-'
        + p(d.getHours()) + p(d.getMinutes()) + p(d.getSeconds());
      var n = 0;
      files = files.map(function (f) {
        if (!/^image\//.test(f.type) || !/^image\.\w+$/i.test(f.name || 'image.png')) return f;
        var ext = (f.type.split('/')[1] || 'png').replace('jpeg', 'jpg').replace(/\W.*$/, '');
        n++;
        return new File([f], 'paste-' + stamp + (n > 1 ? '-' + n : '') + '.' + ext, { type: f.type });
      });
      uploadFiles(state.session, files);
    });
    input.addEventListener('input', function () {
      if (!state.session) return;
      noteDraft();
      state.drafts[state.session] = input.value;
      saveDrafts();
    });
    // Keep the input visible when the on-screen keyboard opens.
    input.addEventListener('focus', function () {
      setTimeout(function () {
        input.scrollIntoView({ block: 'nearest' });
      }, 250);
    });

    var send = document.createElement('button');
    send.type = 'button';
    /* The word on a desktop, the arrow alone on a phone: with the mic beside
     * it the row was three controls wide and the box had shrunk to a slot.
     * Both keys are 40px on a phone, so the box keeps most of its width. */
    /* Icon only, everywhere (2026-11-26): the words took the room the
     * session walk keys below needed. */
    send.appendChild(icon('enter', 16));
    send.setAttribute('aria-label', '프롬프트 전송');
    send.title = '전송 (Enter)';
    styleBtn(send, 'primary');
    /* After styleBtn, which rewrites className: set before it, the class was
     * wiped and the phone's 40px rule never reached this key. */
    send.classList.add('con-send');
    send.style.display = 'inline-flex';
    send.style.alignItems = 'center';
    send.style.gap = '6px';
    send.addEventListener('click', function () { submit('button'); });

    /* railSkip again, where the thumb already is. On a phone the gesture is
     * type, 전송, move on -- and the rail's left edge is the far end of the
     * screen from the input row. Right of 전송, at the edge: the filled key
     * stays the one the eye finds first, and this plain one is the step after
     * it. Hidden in the VSCode webview with the clip, whose console is read-
     * only; railSkip stays there, since walking the rail still works. */
    var next = makeJumpKey(16);
    styleBtn(next, '');
    next.classList.add('con-next');   /* after styleBtn -- it rewrites className */
    next.style.display = IS_VSCODE ? 'none' : 'inline-flex';
    next.style.alignItems = 'center';
    next.style.gap = '6px';

    /* Push-to-talk. Hidden until /api/stt/config says there is a key, and
     * never in the VSCode webview, whose proxy forwards only GET. What comes
     * back is put into the box as a draft; Enter is still the user's. */
    var mic = document.createElement('button');
    mic.type = 'button';
    mic.appendChild(icon('mic', 18));
    mic.title = '누르고 말하기 · 짧게 탭하면 녹음 시작/정지 · 결과는 입력창에 초안으로만';
    mic.setAttribute('aria-label', '음성 입력');
    styleBtn(mic, '');
    mic.classList.add('con-mic');   /* after styleBtn -- it rewrites className */
    mic.style.display = 'none';
    mic.style.minWidth = '44px';
    mic.style.touchAction = 'manipulation';
    bindMic(mic);

    /* The ear to the mic's mouth: a spoken briefing of the session. Hidden
     * where the browser cannot speak, and in the VSCode webview, whose proxy
     * forwards only GET. */
    var listen = document.createElement('button');
    listen.type = 'button';
    listen.appendChild(icon('volume', 18));
    listen.title = '듣기 · 세션이 한 일과 내 답이 필요한지 음성으로 요약';
    listen.setAttribute('aria-label', '세션 요약 듣기');
    styleBtn(listen, '');
    listen.classList.add('con-listen');   /* after styleBtn -- it rewrites className */
    listen.style.minWidth = '44px';
    listen.style.touchAction = 'manipulation';
    if (IS_VSCODE || !window.speechSynthesis || typeof SpeechSynthesisUtterance === 'undefined') {
      listen.style.display = 'none';
    } else {
      row.classList.add('con-has-listen');   /* the phone CSS makes room for it */
    }
    bindListen(listen);

    /* Files. On a phone this is the whole feature -- there is no drag there --
     * and on a desktop it is the fallback for people who would rather pick
     * than throw. Hidden in the VSCode webview, whose proxy forwards GET only. */
    var picker = buildFilePicker();
    var clip = document.createElement('button');
    clip.type = 'button';
    clip.appendChild(icon('clip', 18));
    clip.title = '파일 올리기 — 프로젝트의 .ctb-uploads 폴더로, 경로는 입력창에 초안으로만';
    clip.setAttribute('aria-label', '파일 올리기');
    styleBtn(clip, '');
    clip.classList.add('con-clip');   /* after styleBtn -- it rewrites className */
    clip.style.minWidth = '44px';
    clip.style.touchAction = 'manipulation';
    /* The webview's proxy forwards GET only, so an upload there would fail
     * with a network error rather than a message. */
    if (IS_VSCODE) clip.style.display = 'none';
    clip.addEventListener('click', function () {
      if (!state.session) return;
      /* Remembered on the element: the sheet can take seconds on a phone, and
       * the change event must upload to the session that was open when the
       * finger tapped, not whatever is open when it closes. */
      picker.setAttribute('data-for', state.session);
      picker.click();
    });

    row.appendChild(input);
    row.appendChild(picker);
    /* The keys beside the box, in two groups: tools (files, mic, listen) and
     * navigation (‹ › ⏎ >>o). One line on a desktop -- the groups are
     * display:contents there -- and two stacked rows on a phone, so the walk
     * keys fit without squeezing the box (2026-11-26). */
    var keyCol = document.createElement('div');
    keyCol.className = 'con-keys';
    var tools = document.createElement('div');
    tools.className = 'con-keys-tools';
    var nav = document.createElement('div');
    nav.className = 'con-keys-nav';
    keyCol.appendChild(tools);
    keyCol.appendChild(nav);
    tools.appendChild(clip);
    tools.appendChild(mic);
    tools.appendChild(listen);
    /* 멍 gauge: time since the last send, so it lives in the composer rather
     * than taking the session name's width in the header. On a phone it rides
     * the tools row, right above 전송; the nav row below is already as wide as
     * the keys column gets, and a gauge there would shrink the box. */
    var gazeHead = document.createElement('span');
    gazeHead.className = 'ctb-gaze';
    gazeHead.style.display = 'none';
    /* 10초만: pressed by the reader, never offered. Hidden in the VSCode
     * webview with the clip, whose proxy forwards GET only -- the record is a POST. */
    var tenBtn = document.createElement('button');
    tenBtn.type = 'button';
    tenBtn.textContent = '10초만';
    tenBtn.title = '10초만 해보기 — 멈춰도 괜찮아요';
    tenBtn.setAttribute('data-ten-start', '');
    styleBtn(tenBtn, '');
    tenBtn.style.padding = '0 8px';
    tenBtn.style.fontSize = '12px';
    tenBtn.style.whiteSpace = 'nowrap';
    tenBtn.style.touchAction = 'manipulation';
    if (IS_VSCODE) tenBtn.style.display = 'none';
    tenBtn.addEventListener('click', tenStart);
    tools.appendChild(tenBtn);
    tools.appendChild(gazeHead);
    /* ‹ › walk the rail one session at a time -- Ctrl/Cmd+[ and ] on a key.
     * 다음 (next) jumps to the most important idle one; these just step. */
    [[-1, 'prevSession', '이전 세션', '['], [1, 'nextSession', '다음 세션', ']']]
      .forEach(function (d) {
        var b = document.createElement('button');
        b.type = 'button';
        b.appendChild(icon(d[1], 16));
        b.title = d[2] + ' (' + (IS_MAC ? '⌘' : 'Ctrl') + '+' + d[3] + ')';
        b.setAttribute('aria-label', d[2]);
        styleBtn(b, '');
        b.classList.add('con-walk', d[0] < 0 ? 'con-walk-prev' : 'con-walk-next');
        b.style.display = 'inline-flex';
        b.style.alignItems = 'center';
        b.addEventListener('click', function () { walkSession(d[0]); });
        nav.appendChild(b);
      });
    /* Order ‹ › ⏎ >>o (2026-11-26): the usual loop is 다음 then Enter, so
     * Enter sits right beside 다음. */
    nav.appendChild(send);
    nav.appendChild(next);
    row.appendChild(keyCol);


    /* The pause a selection causes was invisible: the tail simply stopped
     * growing, which reads as a dead console rather than a held one. The badge
     * sits over the tail, where the eye already is -- the bar's own
     * "(갱신 일시정지)" text is below the fold of attention. */
    var tailWrap = document.createElement('div');
    tailWrap.style.cssText =
      'position:relative;display:flex;flex-direction:column;flex:1;min-height:0;';

    var frozen = document.createElement('div');
    frozen.appendChild(icon('pause', 12));
    frozen.appendChild(document.createTextNode('\uac31\uc2e0 \uc815\uc9c0\ub428'));
    frozen.style.cssText = [
      'display:none', 'position:absolute', 'top:6px', 'right:10px',
      'align-items:center', 'gap:4px',
      'padding:3px 9px', 'border-radius:99px', 'pointer-events:none',
      'font-size:10px', 'font-weight:700', 'letter-spacing:0.02em',
      'background:rgba(245,158,11,0.16)', 'color:var(--con-warn)',
      'border:1px solid rgba(245,158,11,0.5)',
      'backdrop-filter:blur(4px)', '-webkit-backdrop-filter:blur(4px)',
    ].join(';');

    /* Both overlay the pane rather than sitting above it: a row that appears
     * and disappears changes the pane's height, and the poll reads that height
     * to decide whether the reader is at the bottom -- the console froze on
     * its own status line once already for exactly that reason. */
    var endPill = document.createElement('button');
    endPill.type = 'button';
    endPill.className = 'con-pill';
    endPill.appendChild(icon('down', 14));
    endPill.appendChild(document.createTextNode('\ub05d\uc73c\ub85c'));
    endPill.setAttribute('aria-label', '\ub9e8 \uc544\ub798\ub85c \uac00\uae30');
    endPill.title = '\ub05d\uc73c\ub85c (' + keysLabel(SHORTCUT_BY_ID['goto-end']) + ')';
    endPill.appendChild(hintKbd(SHORTCUT_BY_ID['goto-end']));
    endPill.style.cssText = [
      'display:none', 'position:absolute', 'left:50%', 'bottom:14px',
      'transform:translateX(-50%)', 'z-index:3',
      'align-items:center', 'gap:5px', 'min-height:34px', 'padding:0 14px',
      'border:0', 'border-radius:99px', 'cursor:pointer',
      'font:600 12px/1 ui-sans-serif,system-ui,sans-serif',
      'background:var(--con-accent,rgba(129,140,248,0.92))', 'color:#fff',
      'box-shadow:0 6px 18px rgba(16,24,40,0.35)',
    ].join(';');
    endPill.addEventListener('click', function (e) {
      e.stopPropagation();
      resumeLive();
    });

    /* The other direction. Going back means going back to a REQUEST: the turn
     * boundary is where the information is -- a conclusion, and the ask that
     * was built on it -- and it is the only landmark in a pane of output that
     * a reader can name. Scrolling by pages to find one is what this replaces.
     *
     * Right, not centre: the frozen badge is top-right and the find bar takes
     * the full width of the top, so centre would have collided with both. */
    var prevPill = document.createElement('button');
    prevPill.type = 'button';
    prevPill.className = 'con-pill';
    prevPill.appendChild(icon('up', 14));
    var prevLabel = document.createTextNode(PREV_LABEL);
    prevPill.appendChild(prevLabel);
    prevPill.setAttribute('aria-label', '\uc774\uc804 \uc694\uccad\uc73c\ub85c \uac00\uae30');
    prevPill.title = '\uc774\uc804 \uc694\uccad (' + keysLabel(SHORTCUT_BY_ID['prev-prompt']) + ')';
    prevPill.appendChild(hintKbd(SHORTCUT_BY_ID['prev-prompt']));
    prevPill.style.cssText = [
      'display:none', 'position:absolute', 'left:50%', 'top:14px',
      'transform:translateX(-50%)', 'z-index:3',
      'align-items:center', 'gap:5px', 'min-height:34px', 'padding:0 14px',
      'border:0', 'border-radius:99px', 'cursor:pointer',
      'font:600 12px/1 ui-sans-serif,system-ui,sans-serif',
      'background:var(--con-accent,rgba(129,140,248,0.92))', 'color:#fff',
      'box-shadow:0 6px 18px rgba(16,24,40,0.35)',
    ].join(';');
    prevPill.addEventListener('click', function (e) {
      e.stopPropagation();
      gotoPrevPrompt();
    });

    tailWrap.appendChild(tail);
    tailWrap.appendChild(buildFindBar());
    tailWrap.appendChild(endPill);
    tailWrap.appendChild(prevPill);
    tailWrap.appendChild(frozen);

    /* The rail and the 처리 순서 toggle share a row; the queue panel opens
     * under them. The row carries the spacing the rail used to, so the rail
     * going dark (no sessions) still leaves the toggle where it was. */
    var stripRow = document.createElement('div');
    stripRow.style.cssText = 'display:flex;gap:6px;align-items:stretch;flex-shrink:0;margin-bottom:10px;';
    var qToggle = document.createElement('button');
    qToggle.type = 'button';
    qToggle.className = 'con-qtoggle';
    qToggle.setAttribute('aria-controls', 'ctb-console-queue');
    qToggle.setAttribute('aria-label', '처리 순서 열기/닫기');
    qToggle.appendChild(icon('queue', 16));
    var qCount = document.createElement('span');
    qCount.className = 'con-qcount';
    qToggle.appendChild(qCount);
    qToggle.addEventListener('click', toggleQueue);
    stripRow.appendChild(strip);
    stripRow.appendChild(qToggle);
    var queuePanel = document.createElement('div');
    queuePanel.id = 'ctb-console-queue';
    queuePanel.className = 'con-queue';
    queuePanel.setAttribute('role', 'list');
    queuePanel.setAttribute('aria-label', '처리 순서');
    bindQueuePanel(queuePanel);

    /* The prompt box's height is the reader's to set, up to 80% of the console.
     *
     * A grip bar above the row, dragged with pointer events (mouse and touch
     * alike; touch-action:none keeps the page from scrolling under the finger)
     * and captured so the drag survives leaving the bar. preventDefault on the
     * press keeps focus where it was -- a drag must not raise the iOS keyboard.
     *
     * The choice is kept as a FRACTION of the console's height, so a height
     * picked on a tall screen becomes a proportionate one on a short screen
     * instead of overflowing it. The box's default (rows=2) is the floor;
     * with no saved choice no inline height is set at all. The log above is
     * flex:1, so it gives the room back; a reader pinned to its bottom stays
     * pinned through the change. */
    var GRIP_MAX = 0.8;
    var GRIP_DOUBLE_MS = 350;   /* two lifts this close, on the bar, are a double tap */
    var gripFrac = null;
    try {
      var savedFrac = parseFloat(localStorage.getItem(INPUT_FRAC_KEY));
      if (savedFrac > 0) gripFrac = savedFrac;
    } catch (e) { /* default height */ }

    /* The ceiling: 80% of the console, and never more than the box can take
     * without the console outgrowing itself. The log is the only thing that
     * gives way, so the room the box may add is what the log can give up with
     * the box at its default -- its height above its own min-height floor,
     * read from the layout rather than summed from the header, strip, keys
     * and grip. Past that floor the pane overflows its wrapper upward and
     * paints over the status line and the keys. While the box is taller than
     * its default the floor is GRIP_LOG_FLOOR rather than the pane's own
     * 120px, so a short screen (the keyboard up) still leaves the box room.
     * Call with the inline height cleared; `min` is the box's default height
     * then. */
    var GRIP_LOG_FLOOR = '2.9em';   /* two lines of the log stay in view */
    function gripCap(min) {
      var prev = tail.style.minHeight;
      tail.style.minHeight = GRIP_LOG_FLOOR;
      var cs = window.getComputedStyle(tail);
      var floor = parseFloat(cs.minHeight) || 0;
      if (cs.boxSizing !== 'border-box') {
        floor += (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0) +
                 (parseFloat(cs.borderTopWidth) || 0) + (parseFloat(cs.borderBottomWidth) || 0);
      }
      var log = tailWrap.offsetHeight - (parseFloat(cs.marginTop) || 0) - (parseFloat(cs.marginBottom) || 0);
      tail.style.minHeight = prev;
      return Math.max(min, Math.min(Math.floor(root.clientHeight * GRIP_MAX),
                                    min + Math.max(0, log - floor)));
    }
    function setGripHeight(h, min) {
      input.style.height = h > min ? h + 'px' : '';
      tail.style.minHeight = h > min ? GRIP_LOG_FLOOR : '';
    }
    function applyGrip() {
      if (!root.clientHeight) return;   /* hidden: nothing to measure */
      var follow = state.pinned;
      setGripHeight(0, 0);
      var min = input.offsetHeight;
      if (gripFrac !== null && min) {
        setGripHeight(Math.max(min, Math.min(gripCap(min), Math.round(gripFrac * root.clientHeight))), min);
      }
      if (follow) keepTailFollowing(true);
    }
    function saveGrip() {
      try {
        if (gripFrac === null) localStorage.removeItem(INPUT_FRAC_KEY);
        else localStorage.setItem(INPUT_FRAC_KEY, String(gripFrac));
      } catch (e) { /* this visit only */ }
    }

    var grip = document.createElement('div');
    grip.className = 'con-grip';
    grip.setAttribute('role', 'separator');
    grip.setAttribute('aria-orientation', 'horizontal');
    grip.setAttribute('aria-label', '입력창 높이 조절 (더블탭: 기본값)');
    grip.style.cssText =
      'flex-shrink:0;height:18px;display:flex;align-items:center;justify-content:center;' +
      'cursor:ns-resize;touch-action:none;-webkit-user-select:none;user-select:none;';
    var gripPill = document.createElement('div');
    gripPill.style.cssText =
      'width:36px;height:4px;border-radius:99px;background:var(--con-dim);opacity:0.6;';
    grip.appendChild(gripPill);

    var gripDrag = null;
    var gripLastUp = 0;
    grip.addEventListener('pointerdown', function (e) {
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      e.preventDefault();
      try { grip.setPointerCapture(e.pointerId); } catch (err) { /* no capture */ }
      setGripHeight(0, 0);
      gripDrag = { id: e.pointerId, y: e.clientY, h0: input.offsetHeight,
                   min: input.offsetHeight, moved: false };
      gripDrag.cap = gripCap(gripDrag.min);
      if (gripFrac !== null) {
        gripDrag.h0 = Math.max(gripDrag.min, Math.min(gripDrag.cap,
                               Math.round(gripFrac * root.clientHeight)));
        setGripHeight(gripDrag.h0, gripDrag.min);
      }
    });
    grip.addEventListener('pointermove', function (e) {
      if (!gripDrag || e.pointerId !== gripDrag.id) return;
      var dy = gripDrag.y - e.clientY;
      if (Math.abs(dy) > 3) gripDrag.moved = true;
      if (!gripDrag.moved) return;
      var follow = state.pinned;
      var h = Math.max(gripDrag.min, Math.min(gripDrag.cap, gripDrag.h0 + dy));
      setGripHeight(h, gripDrag.min);
      gripFrac = h > gripDrag.min ? h / root.clientHeight : null;
      if (follow) keepTailFollowing(true);
    });
    function endGrip(e) {
      if (!gripDrag || e.pointerId !== gripDrag.id) return;
      var d = gripDrag;
      gripDrag = null;
      if (d.moved) { saveGrip(); gripLastUp = 0; return; }
      var now = Date.now();
      if (e.type === 'pointerup' && now - gripLastUp < GRIP_DOUBLE_MS) {
        gripLastUp = 0;
        gripFrac = null;
        saveGrip();
        applyGrip();
      } else {
        gripLastUp = now;
      }
    }
    grip.addEventListener('pointerup', endGrip);
    grip.addEventListener('pointercancel', endGrip);
    /* Opening, rotating, the keyboard and a split view all change the console's
     * height; the saved fraction is re-read against the new one each time
     * (and never rewritten by it, so the keyboard closing restores the choice). */
    function sizeConsole() {
      if (!root.clientHeight) return;
      /* The keyboard can shorten a sheet without resizing the page. */
      var compact = root.clientHeight <= 540;
      // Below this height the session strip can leave less than two lines
      // of terminal text above the native question and acknowledgement.
      root.toggleAttribute('data-shallow', root.clientHeight <= 420);
      if (compact !== root.hasAttribute('data-short')) {
        root.toggleAttribute('data-short', compact);
        fitKeys();
      }
      applyGrip();
    }
    if (window.ResizeObserver) new ResizeObserver(sizeConsole).observe(root);
    else window.addEventListener('resize', sizeConsole);

    root.appendChild(stripRow);
    root.appendChild(queuePanel);
    sttInit();
    var headerSlot = document.createElement('div');
    headerSlot.className = 'con-header-slot';
    headerSlot.appendChild(header);
    root.appendChild(headerSlot);
    var workspace = document.createElement('div');
    workspace.className = 'con-workspace';
    var main = document.createElement('div');
    main.className = 'con-main';
    root.appendChild(workspace);
    workspace.appendChild(main);
    main.appendChild(tailWrap);
    var notices = document.createElement('div');
    notices.className = 'con-notices';
    main.appendChild(notices);
    notices.appendChild(feedback);
    /* Codex's queued questions: contextual keys, empty (and hidden) otherwise. */
    var qbar = document.createElement('div');
    qbar.className = 'con-qbar';
    qbar.style.cssText = 'display:none;flex-wrap:wrap;gap:8px;margin-bottom:10px;flex-shrink:0;';
    notices.appendChild(qbar);
    main.appendChild(keys);
    main.appendChild(grip);
    main.appendChild(row);
    var results = window.ctbArtifacts && window.ctbArtifacts(workspace, close, function (settled) {
      if (!state.session || !el.tail) return;
      if (settled) {
        state.fitted = false;   /* fit the tmux pane once, after dragging */
        fitKeys();
        applyGrip();
      }
      keepTailFollowing(state.pinned);
    }, {
      tail: tail, answerBtn: answerBtn, copyAnswer: copyAnswer, writePlain: writePlain, promptHead: PROMPT_HEAD,
      listen: listen, koreanVoices: koreanVoices, koVoice: koVoice, cancelBrief: cancelBrief,
      recording: function () { return !!stt.rec || stt.busy; },
      noteDraft: noteDraft, noteSend: noteSend,
      sessionCatalog: sessionCatalog, icon: icon,
      openExchange: function (hit) { show(hit.session, false, hit); },
      afterHandoff: function (name) {
        noteSend();
        markJustSent(name);
        if (name !== state.session) show(name, false);
        setStatus('문답을 전달했습니다', 'var(--con-ok)');
      },
      cancelQuestionMic: function () { if (stt.target && stt.target.question) sttAbort(); },
      panelShortcut: keysLabel(SHORTCUT_BY_ID['panel-toggle']),
      prevAnswerShortcut: keysLabel(SHORTCUT_BY_ID['answer-prev']),
      nextAnswerShortcut: keysLabel(SHORTCUT_BY_ID['answer-next']),
      artifactShortcut: keysLabel(SHORTCUT_BY_ID['artifact-list']),
      requestShortcut: keysLabel(SHORTCUT_BY_ID['request-list']),
      choiceShortcut: keysLabel(SHORTCUT_BY_ID['answer-choices']),
      questionShortcut: keysLabel(SHORTCUT_BY_ID['result-question']),
      sessionKey: sessionKey, hideHints: hideHints, blocked: navigationBlocked,
      resumeLive: resumeLive,
      reflow: function () { paintQBar(); fitKeys(); applyGrip(); fitViewport(); },
      beforeRead: function () { if (findOpen()) closeFind(true); },
      submitted: function () {
        var lines = state.lines || [];
        return submittedLines(lines).map(function (i) {
          return {line:i, text:lines[i].slice(1).trim()};
        });
      }
    });
    if (results) {
      workspace.querySelectorAll('#ctb-questions [data-provider]').forEach(function (button) {
        button.replaceChildren(icon(button.dataset.provider));
      });
    }
    var questionMic = workspace.querySelector('[data-question-mic]');
    if (questionMic) {
      questionMic.appendChild(icon('mic'));
      bindMic(questionMic);
    }
    keepCaret(root, input);
    bindDrop(root);
    document.body.appendChild(root);

    el = { results: results, agents: agents, activeAgent: activeAgent, peerSlot: peerSlot, qbar: qbar, keys: keys, keysMore: more, clip: clip, picker: picker, endPill: endPill, prevPill: prevPill, prevLabel: prevLabel,
           root: root, strip: strip, railHome: railHome, railSkip: railSkip, title: title, status: status, tail: tail, mic: mic,
           frozen: frozen, input: input, listen: listen, questionMic: questionMic,
           send: send, next: next, quad: quad, quadNum: quadNum,
           headTools: headTools, headTools2: headTools2, answerBtn: answerBtn, trash: trash, headMore: headMore, headBreak: headBreak,
           queue: queuePanel, qToggle: qToggle, qCount: qCount };

    /* The keyboard shrinks the visual viewport, and iOS does not always fire a
     * resize that brings it back when the keyboard closes without an edit --
     * the sheet then stays squeezed. Re-measure after the blur settles. */
    input.addEventListener('blur', function () {
      setTimeout(fitViewport, 300);
    });

    // The keyboard shrinks the visual viewport; sit on top of it, not under.
    if (window.visualViewport) {
      window.visualViewport.addEventListener('resize', fitViewport);
      window.visualViewport.addEventListener('scroll', fitViewport);
    }
    /* Rotation and a split view change the number of keys a row holds. */
    var fitPending = 0;
    window.addEventListener('resize', function () {
      if (!state.session || fitPending) return;
      fitPending = requestAnimationFrame(function () {
        fitPending = 0;
        fitKeys();
        updateEndPill();
        paintRailHome(true);   /* a narrower window can start the rail scrolling */
        fitHead();
      });
    });
    window.addEventListener('orientationchange', function () {
      if (state.session) setTimeout(fitKeys, 200);
    });
    /* Scrolling up is the request for more history -- no button to find, and it
     * matches how every chat scrollback behaves.
     *
     * A screenful early, not at the very top. Waiting for the top meant the
     * reader hit the wall first, and on a phone that is what the jump was: the
     * fling is pinned dead at scrollTop 0, then 400 lines land underneath it
     * and the leftover momentum, no longer clamped, carries the view hundreds
     * of lines up in one throw. Loading before the wall arrives means there is
     * never a wall to hit -- the content is simply already there.
     *
     * Only on the way up. The scroll to the bottom that opening a session
     * performs would otherwise trip this on a pane barely taller than the box,
     * and that is not a scroll the reader made. */
    var lastTop = 0;
    tail.addEventListener('scroll', function () {
      var top = tail.scrollTop;
      var goingUp = top < lastTop;
      lastTop = top;
      noteScrolling();
      /* Pinned to the bottom is a reader's intent, recorded when they scroll,
       * not a geometry the poll re-measures: the keyboard, a status line or
       * a rotation can move the numbers without the reader moving at all. */
      state.pinned = top + tail.clientHeight >= tail.scrollHeight - 48;
      updateEndPill();
      if (!goingUp || top > tail.clientHeight) return;
      /* Opening a session empties the tail to show '불러오는 중…', which drops
       * scrollTop to 0 and fires this -- a scroll the user never made, which
       * used to deepen the window before the first line had even arrived.
       * A tail with nothing to scroll cannot have been scrolled. */
      if (!state.lines || tail.scrollHeight <= tail.clientHeight + 8) return;
      growTail();
    });
    /* A finger on the glass counts as scrolling even between events: the
     * fling that follows a lift has not started firing yet. */
    /* touchend cannot be trusted to arrive: it is dispatched to the element
     * the touch STARTED on, and when a poll has since replaced that line the
     * event lands on a detached node and never reaches this listener. A
     * flag set on touchstart and cleared on touchend therefore stuck at
     * "finger down" forever, every poll skipped its repaint, and the console
     * froze until a session switch forced one. So the finger is a lease,
     * renewed by touchstart and every touchmove, expiring on its own. */
    tail.addEventListener('touchstart', function () { touchLease(); noteScrolling(); }, { passive: true });
    tail.addEventListener('touchmove', function () { touchLease(); noteScrolling(); }, { passive: true });
    tail.addEventListener('touchend', function () { touchUntil = 0; noteScrolling(); }, { passive: true });
    tail.addEventListener('touchcancel', function () { touchUntil = 0; noteScrolling(); }, { passive: true });
    /* Delegated: 'click' (not touchstart) so a scroll gesture never toggles. */
    tail.addEventListener('click', function (e) {
      /* A link click is a navigation, not a request to hold the pane: without
       * this the tap opened the page AND froze the tail behind it. */
      if (e.target.closest && e.target.closest('[data-tail-link]')) return;
      /* A drag that selected text is the copy itself, not a second tap: the
       * click that ends it must not thaw the pane the selection was made on.
       * The tap that follows -- which collapses that selection -- is the one
       * that lets go. */
      var sel = window.getSelection && window.getSelection();
      if (sel && !sel.isCollapsed) return;
      toggleHold();
    });

    /* Reading the pane should not cost you the caret. A click in the tail blurs
     * the prompt box, so picking a line to copy meant clicking back into the
     * box before the next word -- and mid-sentence that is the whole gesture
     * again.
     *
     * Focus is handed BACK on the way out rather than never let go: swallowing
     * the mousedown would keep the caret but kill the drag-select the tail is
     * made of. So the tap runs its course, and only then, if it left nothing
     * selected, does the box take focus again -- with its own caret intact,
     * since a textarea remembers where it was.
     *
     *   - a drag that selected text keeps the selection; focusing a textarea
     *     would collapse it, which is the opposite of what the drag asked for
     *   - a pointer that was not already in the box is not pulled into it
     *   - coarse pointers opt out entirely: there, focus means the on-screen
     *     keyboard, and a tap on the tail is how you get it out of the way to
     *     read. Restoring it would fight the reason for the tap. */
    var FINE_POINTER = !!(window.matchMedia
      && window.matchMedia('(pointer: fine)').matches);
    var hadCaret = false;
    tail.addEventListener('pointerdown', function () {
      hadCaret = document.activeElement === input;
    });
    tail.addEventListener('click', function () {
      if (!FINE_POINTER || !hadCaret) return;
      var sel = window.getSelection && window.getSelection();
      if (sel && !sel.isCollapsed) return;
      input.focus();
    });

    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && state.session && !e.shiftKey) {
        var ns = window.ctbNewSession;
        if (ns && ns.isOpen && ns.isOpen()) return;   /* the sheet's Escape */
        if (visOpen()) closeVisual();
        else if (findOpen()) closeFind(true);
        else if (searchOpen()) closeSearch();
        else if (el.results && el.results.escape()) return;
        else if (state.held) unhold();
        else hide();
      }
    });
  }

  /* A button in the sheet never needs the caret: it does its work on click and
   * has nothing to type into. Letting it take focus meant that answering a
   * prompt with 'y', or sending, or copying a selection, dropped you out of the
   * box you were writing in -- the same cost the tail click used to have, on
   * the controls you press most. Delegated on the root so every button here is
   * covered, and inert unless the box actually has focus to lose. */
  function keepCaret(root, input) {
    root.addEventListener('mousedown', function (e) {
      if (document.activeElement !== input) return;
      if (e.target.closest && e.target.closest('#ctb-artifacts')) return;
      var btn = e.target.closest && e.target.closest('button');
      if (btn) e.preventDefault();
    });
  }

  /* Every button is a .con-btn (see injectStyle); `kind` picks the variant,
   * `extra` is the inline layout the spot needs (margins, flex). */
  function styleBtn(b, kind, extra) {
    b.className = 'con-btn' + (kind ? ' con-btn--' + kind : '');
    if (extra) b.style.cssText = extra;
  }

  function fitViewport() {
    if (!el.root || !state.session) return;
    var vv = window.visualViewport;
    /* Only text inputs can raise a keyboard. With them unfocused there is no
     * overlap by definition, so ignore a visual viewport that iOS left short
     * after dismissing the keyboard -- otherwise the sheet stays squeezed. */
    var typing = document.activeElement === el.input
      || !!document.querySelector('#ctb-artifacts :is(textarea,input):focus')
      || (findOpen() && document.activeElement === fnd.input);
    var overlap = typing && vv
      ? Math.max(0, window.innerHeight - (vv.height + vv.offsetTop))
      : 0;
    /* A hardware keyboard raises no soft keyboard but still takes a strip at
     * the foot -- iOS shows its own ↑ ↓ / 완료 accessory bar -- and to keep the
     * focused box clear of it Safari scrolls the *visual* viewport down inside
     * an unchanged layout viewport. position:fixed follows the layout
     * viewport, so the sheet did not come along: its head, the session strip,
     * slid off the top of the screen and the user lost the navigation.
     *
     * Following offsetTop pins the head to the top of what is actually
     * on screen; with the foot already lifted by the overlap the sheet is
     * exactly the visible rectangle. */
    var offsetTop = typing && vv ? Math.max(0, vv.offsetTop) : 0;
    /* Moving the foot up by the keyboard overlap is what shrinks the box, and
     * the tail (flex:1) gives back the space. */
    el.root.style.top = offsetTop + 'px';
    el.root.style.bottom = overlap + 'px';
    /* The pane just changed height without anyone scrolling, and the pill is
     * a statement about the distance to the bottom. */
    updateEndPill();
  }

  /* --- panning the switcher rail ----------------------------------------- */

  /* A mouse has no horizontal wheel and the rail has no visible scrollbar, so
   * on a desktop the sessions past the edge were unreachable without a
   * trackpad. Vertical wheel pans the rail, and dragging it works like grabbing
   * the row itself. Both are desktop affordances: touch already pans natively,
   * so pointer dragging is bound for mouse input only -- claiming touch here
   * would fight the native scroll it is imitating.
   */
  var DRAG_SLOP = 5;  /* px before a press counts as a drag rather than a tap */

  function makePannable(rail) {
    rail.addEventListener('wheel', function (e) {
      /* A trackpad's horizontal gesture already works; only translate when the
       * vertical axis dominates, and only while there is somewhere to go --
       * otherwise the sheet below can no longer be scrolled over the rail. */
      if (e.deltaX !== 0 || Math.abs(e.deltaY) <= Math.abs(e.deltaX)) return;
      var max = rail.scrollWidth - rail.clientWidth;
      if (max <= 0) return;
      var next = Math.min(max, Math.max(0, rail.scrollLeft + e.deltaY));
      if (next === rail.scrollLeft) return;
      rail.scrollLeft = next;
      e.preventDefault();
    }, { passive: false });

    var origin = null;

    rail.addEventListener('pointerdown', function (e) {
      if (e.pointerType !== 'mouse' || e.button !== 0) return;
      if (rail.scrollWidth <= rail.clientWidth) return;
      origin = { x: e.clientX, scroll: rail.scrollLeft, dragging: false };
    });

    rail.addEventListener('pointermove', function (e) {
      if (!origin) return;
      var moved = e.clientX - origin.x;
      if (!origin.dragging) {
        if (Math.abs(moved) < DRAG_SLOP) return;
        origin.dragging = true;
        /* Snap fights a drag: the rail jumps to the nearest chip mid-gesture. */
        rail.style.scrollSnapType = 'none';
        rail.style.cursor = 'grabbing';
        rail.style.userSelect = 'none';
        /* Keep receiving moves when the cursor leaves the rail. */
        if (rail.setPointerCapture) rail.setPointerCapture(e.pointerId);
      }
      rail.scrollLeft = origin.scroll - moved;
      e.preventDefault();
    });

    function endDrag(e) {
      if (!origin) return;
      var dragged = origin.dragging;
      origin = null;
      rail.style.scrollSnapType = 'x proximity';
      rail.style.cursor = '';
      rail.style.userSelect = '';
      if (e && e.pointerId != null && rail.releasePointerCapture) {
        try { rail.releasePointerCapture(e.pointerId); } catch (err) { /* already gone */ }
      }
      /* A drag that ends over a chip must not also switch session. The click
       * fires after pointerup, so swallow exactly that one in the capture
       * phase, before the document-level switch handler sees it. */
      if (dragged) {
        var swallow = function (ev) {
          ev.stopPropagation();
          ev.preventDefault();
          done();
        };
        var done = function () {
          window.removeEventListener('click', swallow, true);
          clearTimeout(timer);
        };
        /* A drag that ends off a clickable target produces no click at all.
         * Without the timer that listener would survive to eat an unrelated
         * click somewhere else in the sheet. */
        var timer = setTimeout(done, 300);
        window.addEventListener('click', swallow, true);
      }
    }

    rail.addEventListener('pointerup', endDrag);
    rail.addEventListener('pointercancel', endDrag);
  }

  /* --- switcher strip ---------------------------------------------------- */

  /* Mirrors QUAD_LABELS in index.html. */
  var QUAD_LABELS = { Q1: '긴급+중요', Q2: '중요', Q3: '긴급', Q4: '일반' };

  /* idle is the state you have to catch and roll -- the sky blue gives it a
   * colour worth noticing, where grey used to make the sessions needing
   * nothing (working) and the ones needing you (idle) look the same kind of
   * quiet. A dead session (markChipGone) is painted grey directly, not
   * through this table, so it does not borrow idle's blue. */
  var STATE_DOT = {
    working: '#34d399', stuck_after_agent: '#f97316', waiting: '#fbbf24',
    error: '#ef4444', context_limit: '#f43f5e', idle: '#38bdf8',
  };

  /* The word for each state. "대기" was doing double duty for idle and for
   * waiting-on-you, which are opposite things to do next, so they are named
   * apart here: 입력대기 is waiting for you, 유휴 is waiting for nothing. */
  var STATE_TEXT = {
    working: '작업중', stuck_after_agent: '응답없음', waiting: '입력대기',
    error: '오류', context_limit: '한도', idle: '유휴', unknown: '상태미상',
  };

  /* Which states are worth breathing for. working used to be in this set,
   * but breathing means "look here", and a working session is the one thing
   * on the rail that does not need a look -- it also mutes the chip via
   * data-busy (see makeChip/syncStrip), so leaving it out here just stops
   * the dot animating. The 작업중 word keeps full strength anyway (see
   * paintStateLabel): the rail's quiet comes from the chip's opacity. */
  var STATE_LIVE = {
    waiting: true, stuck_after_agent: true,
    error: true, context_limit: true,
  };

  function stateText(st) { return STATE_TEXT[st] || STATE_TEXT.unknown; }

  /* The states that need nothing from the user: the session is getting on
   * with it (working), retrying on its own (overloaded) or will be woken by a
   * cron job (scheduled). Everything else -- waiting, error, stuck, idle,
   * unknown -- is something to look at. One predicate for every place that
   * asks: the rail's front block (index.html's _railOrder reads it through
   * window.ctbIsBusyState), the chips' dimming and Ctrl+\. Not the digits
   * or ] and [: those visit every chip, busy ones included, because a
   * session read as working may be stuck or misread and only a look tells. */
  var BUSY_STATES = { working: true, overloaded: true, scheduled: true };
  function isBusyState(st) { return BUSY_STATES[st] === true; }
  window.ctbIsBusyState = isBusyState;

  /* A Codex session that has queued questions for you is working AND waiting
   * on you. For every question of "does this need me", the questions win; the
   * state word and dot still say 작업중, because that is true too. One
   * predicate on items (catalogue entries or raw /api/sessions rows). */
  function isBusyItem(item) {
    return isBusyState(item && item.state) && !(item && item.questions > 0);
  }
  window.ctbIsBusyItem = isBusyItem;

  /* Transitions worth interrupting for: the ones that end with the session
   * wanting something from you, plus work finishing. Everything else --
   * 유휴 → 작업중 most of all, which is just the machine getting on with it --
   * changes its word and says nothing. With seventy sessions on the rail, a
   * cue that fires for every change is a rail that is always flickering, and
   * a flicker that means nothing in particular is one you stop reading. */
  var STATE_WANTS_YOU = {
    waiting: true, stuck_after_agent: true, error: true, context_limit: true,
  };

  function worthNoticing(from, to) {
    if (STATE_WANTS_YOU[to]) return true;
    return from === 'working' && to === 'idle';   /* it finished */
  }

  /* What each session was doing when the surfaces were last painted. Seeded
   * by the first publication -- which arrives from the board before any
   * console exists -- so opening the console does not set the whole rail
   * flashing at states that have been true for an hour. */
  var lastSeen = {};

  function noticedTransitions() {
    var flash = {};
    var live = sessionCatalog();
    for (var i = 0; i < live.length; i++) {
      var name = live[i].name, now = live[i].state;
      var was = lastSeen[name];
      if (was !== undefined && was !== now && worthNoticing(was, now)) flash[name] = true;
      lastSeen[name] = now;
    }
    return flash;
  }

  /* Removed on a timer rather than on animationend: with reduced motion, or
   * anywhere else the animation does not run, that event never arrives and
   * the class would stay on -- so the NEXT transition would have nothing to
   * re-trigger. */
  function flashElement(node, st) {
    if (!node) return;
    node.style.setProperty('--ctb-notice', STATE_DOT[st] || 'var(--con-accent)');
    node.classList.remove('ctb-notice');
    /* Reading offsetWidth restarts an animation that is already running --
     * two alerts in a row have to be two flashes, not one that never blinks. */
    void node.offsetWidth;
    node.classList.add('ctb-notice');
    window.setTimeout(function () { node.classList.remove('ctb-notice'); }, 1300);
  }

  /* --- 처리 순서 1~5 ------------------------------------------------------
   *
   * A person holds only a few threads at once, so the first five places in
   * the queue wear a token that reads at a glance, graded from a solid #1 down
   * to an outlined #5. Two moments get motion on top of that:
   *
   *   - a top-five session coming back from work (it is your turn again) --
   *     three blinks on whatever it sits on, then still;
   *   - the most important session that is waiting on you going on waiting --
   *     a ring that pulses faster and turns warmer the longer it sits, and
   *     the tab title names it.
   *
   * Only that one session nags. Five rings pulsing at once is the rail always
   * flickering, which is the same as no signal; and the session open in the
   * console does not nag at the person already looking at it.
   *
   * Every surface (board card, board queue row, console chip, console queue
   * row) marks its number with class ctb-rank + data-rank-name, and the thing
   * the number sits on with data-rank-host. paintRanks() does the rest, so
   * the surfaces cannot disagree about what is loud. */
  var RANK_TOP = 5;
  /* Seconds the head has waited on you: nag levels 1, 2, 3. */
  var RANK_NAG_AFTER = [180, 600, 1800];
  var RANK_ARRIVE_MS = 2400;
  var rankBusy = {};      /* name -> busy at the last publication */
  var rankArrived = {};   /* name -> Date.now() when it came back */
  var rankTitle = null;   /* the page title without the nag prefix */
  var rankTicking = false;

  function injectRankStyle() {
    if (!document.head || document.getElementById('ctb-rank-style')) return;
    /* :is(#ctb-console, body) lends the token an id's weight, so it wins over
     * the console's own #ctb-console .con-qnum / .con-chip-q colours on every
     * surface without !important. */
    var R = ':is(#ctb-console,body) .ctb-rank';
    var css = [
      R + '[data-rank]{display:inline-flex;align-items:center;justify-content:center;',
      'box-sizing:border-box;min-width:1.8em;height:18px;padding:0 6px;border-radius:999px;',
      "font:800 11px/1 'JetBrains Mono',monospace;font-variant-numeric:tabular-nums;",
      'letter-spacing:-.02em;white-space:nowrap;flex-shrink:0;vertical-align:1px;border:0;',
      'background:rgba(129,140,248,.14);color:#6366f1;box-shadow:inset 0 0 0 1.5px rgba(99,102,241,.55)}',
      R + '[data-rank="1"]{height:20px;font-size:12px;background:#4f46e5;color:#fff;',
      'box-shadow:0 0 0 2px rgba(79,70,229,.28)}',
      R + '[data-rank="2"]{background:#6366f1;color:#fff;box-shadow:none}',
      R + '[data-rank="3"]{background:#a5b4fc;color:#1e1b4b;box-shadow:none}',
      R + '[data-rank][data-rank-wait]::after{content:"· " attr(data-rank-wait);',
      'font-weight:600;font-size:.88em;padding-left:4px;opacity:.92}',
      /* The nag: an inset ring (inside, so a scrolling rail or a clipped
       * panel cannot cut it off), slow and cool first, fast and red last. */
      '@keyframes ctb-rank-nag{0%,100%{outline-color:transparent}50%{outline-color:var(--ctb-nag)}}',
      '@keyframes ctb-rank-throb{0%,100%{transform:scale(1)}50%{transform:scale(1.18)}}',
      '[data-rank-host][data-rank-nag]{outline:2px solid transparent;outline-offset:-2px;',
      'animation:ctb-rank-nag var(--ctb-nag-t) ease-in-out infinite}',
      '[data-rank-host][data-rank-nag="1"]{--ctb-nag:rgba(99,102,241,.9);--ctb-nag-t:3s}',
      '[data-rank-host][data-rank-nag="2"]{--ctb-nag:#f97316;--ctb-nag-t:1.6s}',
      '[data-rank-host][data-rank-nag="3"]{--ctb-nag:#ef4444;--ctb-nag-t:.9s;outline-width:3px;outline-offset:-3px}',
      '[data-rank-nag="2"] .ctb-rank[data-rank],[data-rank-nag="3"] .ctb-rank[data-rank]{',
      'animation:ctb-rank-throb var(--ctb-nag-t) ease-in-out infinite}',
      /* Coming back: three blinks, the token popping with them. After the nag
       * rules, so for those 2.4s it wins over a nag on the same host. */
      '@keyframes ctb-rank-arrive{0%,30%,60%{outline-color:#818cf8}15%,45%,75%,100%{outline-color:transparent}}',
      '@keyframes ctb-rank-pop{0%,30%,60%,100%{transform:scale(1)}15%,45%{transform:scale(1.45)}75%{transform:scale(1.2)}}',
      '[data-rank-host][data-rank-arrive]{outline:3px solid transparent;outline-offset:-3px;',
      'animation:ctb-rank-arrive 2.4s linear both;animation-delay:var(--ctb-rank-delay,0s)}',
      '[data-rank-arrive] .ctb-rank[data-rank]{animation:ctb-rank-pop 2.4s ease-in-out both;',
      'animation-delay:var(--ctb-rank-delay,0s)}',
      /* 👀 N: opened and left without a word. Grey once, amber twice, red
       * and filled from the third time on. */
      '.ctb-skip{display:inline-flex;align-items:center;gap:2px;flex-shrink:0;box-sizing:border-box;',
      'height:18px;padding:0 6px;border-radius:999px;vertical-align:1px;margin-right:6px;',
      "font:700 11px/1 'JetBrains Mono',monospace;font-variant-numeric:tabular-nums;white-space:nowrap}",
      '.ctb-skip[data-skip="1"]{background:rgba(107,114,128,.14);color:#6b7280}',
      '.ctb-skip[data-skip="2"]{background:rgba(245,158,11,.18);color:#b45309;box-shadow:inset 0 0 0 1.5px rgba(245,158,11,.6)}',
      '.ctb-skip[data-skip="3"]{background:#dc2626;color:#fff;box-shadow:0 0 0 2px rgba(220,38,38,.25)}',
      '#ctb-console .con-chip .ctb-skip,#ctb-console .con-chip .ctb-plan{margin-right:0}',
      /* A plan being written is quiet; one waiting for the go-ahead is not. */
      '.ctb-plan:not([hidden]){display:inline-flex;align-items:center;flex-shrink:0;box-sizing:border-box;height:18px;',
      'padding:0 7px;border-radius:999px;vertical-align:1px;margin-right:6px;font:700 11px/1 system-ui;',
      'font-variant-numeric:tabular-nums;white-space:nowrap;box-shadow:inset 0 0 0 1.5px currentColor}',
      '.ctb-plan[data-plan-state="ready"]{background:#0f766e;color:#fff;box-shadow:none}',
      /* ❓ N: Codex has questions queued for you. Amber, solid: it is the one
       * badge that means "this working session is waiting on you". */
      '.ctb-q{display:inline-flex;align-items:center;gap:2px;flex-shrink:0;box-sizing:border-box;',
      'height:18px;padding:0 6px;border-radius:999px;vertical-align:1px;margin-right:6px;',
      "font:700 11px/1 'JetBrains Mono',monospace;font-variant-numeric:tabular-nums;white-space:nowrap;",
      'background:#d97706;color:#fff;box-shadow:0 0 0 2px rgba(217,119,6,.25)}',
      '#ctb-console .con-chip .ctb-q{margin-right:0}',
      '@media(prefers-reduced-motion:reduce){',
      '[data-rank-host][data-rank-nag],[data-rank-host][data-rank-arrive]{animation:none;outline-color:var(--ctb-nag,#818cf8)}',
      '.ctb-rank[data-rank]{animation:none!important}}',
    ].join('');
    var style = document.createElement('style');
    style.id = 'ctb-rank-style';
    style.textContent = css;
    document.head.appendChild(style);
  }

  /* name -> when its questions were first seen (epoch s). A session that has
   * been working for an hour and only now asked has not "waited" an hour:
   * its state clock (since) says when it began working, not when it asked. */
  var questionsSeen = {};
  function waitSince(item) {
    return item.questions > 0 && item.name in questionsSeen ? questionsSeen[item.name] : item.since;
  }

  function topRank(name) {
    var n = (window.ctbQueueOf || {})[name];
    return n && n <= RANK_TOP ? n : 0;
  }

  function waitWord(secs) {
    var m = Math.floor(secs / 60);
    return m < 60 ? m + '분' : Math.floor(m / 60) + '시간';
  }

  /* Busy -> not busy, for a top-five session: it has come back to you. The
   * first publication only seeds, so opening the page does not set every
   * idle top-five session blinking. */
  function noteRankArrivals() {
    var live = sessionCatalog();
    var now = Date.now();
    var any = false;
    for (var i = 0; i < live.length; i++) {
      if (live[i].questions > 0) {
        if (!(live[i].name in questionsSeen)) questionsSeen[live[i].name] = now / 1000;
      } else {
        delete questionsSeen[live[i].name];
      }
      var busy = isBusyItem(live[i]);
      if (rankBusy[live[i].name] === true && !busy && topRank(live[i].name)) {
        rankArrived[live[i].name] = now;
        any = true;
      }
      rankBusy[live[i].name] = busy;
    }
    /* The blink is a moment, not a state: take it off when it is over. */
    if (any) window.setTimeout(paintRanks, RANK_ARRIVE_MS + 50);
  }

  function paintRanks() {
    /* Started by the first paint rather than at load: the style needs a
     * head, and the scripted tests load this file into a stub document
     * that has neither a head nor querySelectorAll. */
    if (typeof document.querySelectorAll !== 'function') return;
    injectRankStyle();
    paintSkips();
    paintQuestions();
    paintPlans();
    paintGaze();
    if (!rankTicking && typeof window.setInterval === 'function') {
      rankTicking = true;
      /* Waits grow with nothing published: a session sitting idle changes
       * no state, so the clock on its token is moved along here. */
      window.setInterval(paintRanks, 15000);
    }
    var queued = window.ctbQueueOf || {};
    var map = catalogMap();
    var nowMs = Date.now();
    var viewing = el.root && el.root.style.display === 'flex' ? state.session : null;

    /* The head: the most important top-five session that is waiting on you. */
    var head = null;
    for (var q in queued) {
      if (!Object.prototype.hasOwnProperty.call(queued, q) || queued[q] > RANK_TOP) continue;
      if (!map[q] || isBusyItem(map[q])) continue;
      if (head === null || queued[q] < queued[head]) head = q;
    }
    var level = 0, headWait = 0;
    if (head !== null && head !== viewing && typeof waitSince(map[head]) === 'number') {
      headWait = Math.max(0, nowMs / 1000 - waitSince(map[head]));
      for (var k = 0; k < RANK_NAG_AFTER.length; k++) {
        if (headWait >= RANK_NAG_AFTER[k]) level = k + 1;
      }
    }

    var nodes = document.querySelectorAll('.ctb-rank[data-rank-name]');
    for (var i = 0; i < nodes.length; i++) {
      var node = nodes[i];
      var name = node.getAttribute('data-rank-name');
      var r = topRank(name);
      var item = map[name];
      if (r) node.setAttribute('data-rank', String(r));
      else node.removeAttribute('data-rank');
      var waited = r && item && !isBusyItem(item) && typeof waitSince(item) === 'number'
        ? nowMs / 1000 - waitSince(item) : -1;
      if (waited >= 60) node.setAttribute('data-rank-wait', waitWord(waited));
      else node.removeAttribute('data-rank-wait');

      var host = node.closest('[data-rank-host]');
      if (!host) continue;
      if (name === head && level) host.setAttribute('data-rank-nag', String(level));
      else host.removeAttribute('data-rank-nag');
      var ago = rankArrived[name] ? nowMs - rankArrived[name] : Infinity;
      if (r && ago < RANK_ARRIVE_MS) {
        /* A surface that rebuilt its node mid-blink (the board re-renders
         * every card) picks the blink up where it was, not from the start. */
        if (!host.hasAttribute('data-rank-arrive')) {
          host.style.setProperty('--ctb-rank-delay', '-' + Math.round(ago) + 'ms');
          host.setAttribute('data-rank-arrive', '');
        }
      } else if (host.hasAttribute('data-rank-arrive')) {
        host.removeAttribute('data-rank-arrive');
        host.style.removeProperty('--ctb-rank-delay');
      }
    }

    if (rankTitle === null) rankTitle = document.title;
    var title = rankTitle;
    if (head !== null && level >= 2) {
      title = '⏳ #' + queued[head] + ' ' + (map[head].label || head) + ' '
        + waitWord(headWait) + ' · ' + rankTitle;
    }
    if (document.title !== title) document.title = title;
  }
  window.ctbPaintRanks = paintRanks;

  function makeDot(st) {
    var dot = document.createElement('span');
    dot.className = 'ctb-sdot';
    /* Decoration: the same fact is in the row's text and its accessible
     * name, and a screen reader reading "bullet" adds nothing. */
    dot.setAttribute('aria-hidden', 'true');
    paintDot(dot, st);
    return dot;
  }

  function paintDot(dot, st) {
    dot.style.background = STATE_DOT[st] || '#6b7280';
    if (STATE_LIVE[st]) dot.setAttribute('data-live', '');
    else dot.removeAttribute('data-live');
  }

  function makeStateLabel(st) {
    var lab = document.createElement('span');
    lab.className = 'ctb-slabel';
    lab.setAttribute('aria-hidden', 'true');
    paintStateLabel(lab, st);
    return lab;
  }

  /* Context-window usage slot on the rail chip: a fixed-width number so the
   * chip's width never moves when a value appears, disappears or changes
   * digit count. Colour steps mirror the grid card's gauge (60 amber-ish
   * warn, 80 red-ish err); unknown is the same muted grey as an idle word. */
  function ctxWord(pct) {
    return (typeof pct === 'number' && isFinite(pct)) ? ('컨텍스트 ' + pct + '%') : '';
  }

  function paintCtxSlot(slot, pct) {
    var known = typeof pct === 'number' && isFinite(pct);
    slot.textContent = known ? (pct + '%') : '—';
    slot.style.color = !known ? 'var(--con-muted)'
      : pct >= 80 ? 'var(--con-err)'
      : pct >= 60 ? 'var(--con-warn)'
      : 'var(--con-muted)';
    slot.style.fontWeight = (known && pct >= 80) ? '700' : '';
  }

  function makeCtxSlot(pct) {
    var slot = document.createElement('span');
    slot.className = 'ctb-sctx';
    slot.setAttribute('aria-hidden', 'true');
    paintCtxSlot(slot, pct);
    return slot;
  }

  /* The word is text, and text has to be readable: the dot's colours are
   * picked to glow against a dark pane and measure about 1.5:1 against the
   * light one, which is unreadable at 10px -- and painting the word in the
   * state's colour would have made it a second colour channel anyway. The
   * colour is the dot's job. The word's job is to be read, so it takes the
   * theme's own foreground: full strength when something is going on, dimmed
   * when nothing is. */
  function paintStateLabel(lab, st) {
    lab.textContent = stateText(st);
    /* Both of these are foreground colours the theme picks to be read at
     * small sizes. The quiet one is --con-muted, not --con-dim: dim is the
     * placeholder grey, which measures 3.8:1 on the light sheet and 2.1:1 on
     * a selected row -- a word nobody can read is not a state signal, it is
     * decoration with a font. */
    /* working dropped out of STATE_LIVE (it no longer breathes -- see that
     * table), but its word still takes full strength here rather than
     * falling into the muted branch with it: var(--con-muted) measures
     * under 4.5:1 against a selected palette row in the dark theme, and the
     * palette has no chip-level dimming to lean on the way the rail's
     * data-busy opacity does. The rail's recede-while-working comes from
     * that opacity, not from this colour. */
    lab.style.color = (STATE_LIVE[st] || st === 'working') ? 'var(--con-text)' : 'var(--con-muted)';
    lab.style.opacity = '1';
  }

  /* The dashboard publishes the order it renders; without it (a console opened
   * before the first paint, or from a deep link) fall back to the raw snapshot,
   * which is at least a list of live sessions. */
  function sessionOrder() {
    var list = window.ctbSessionOrder;
    /* Same rule as sessionCatalog: published-and-empty means there is
     * nothing, and only nothing-published falls back to the snapshot this
     * console fetched for itself. They have to agree -- with the catalogue
     * saying "no sessions" and the order still naming yesterday's, the rail
     * removed its dead chips and then immediately rebuilt them from the
     * stale list, one repaint later. */
    if (Array.isArray(list)) return list;
    return state.order || [];
  }

  /* A successful bash create can arrive before the first snapshot containing
   * that pane. Carry the explicit choice through the first render and send,
   * including the no-drafts rule. A project name ending in _sh proves nothing. */
  var startingShells = new Map();
  function openShell(name, focusInput) {
    var item = fallbackItem(name, 'idle');
    item.shell = true;
    startingShells.set(name, item);
    show(name, focusInput);
  }

  /* Every session, not just the ones the grid's filter left showing. The strip
   * and the number shortcuts mirror the grid on purpose -- they are the grid's
   * own shortcuts -- but a search that inherits a filter set behind a
   * full-bleed sheet, where it can be neither seen nor cleared, is a search
   * that lies about what exists. */
  function sessionCatalog() {
    var all = window.ctbSessionAll;
    /* An empty array is an answer -- the board has data and there are no
     * sessions. Treating it as "no answer yet" and falling back to the last
     * order left the palette offering sessions that had all ended, and Enter
     * on one of those opened a console onto nothing. Only a missing array
     * (nothing published yet) falls back. */
    if (!Array.isArray(all)) all = sessionOrder();
    if (!startingShells.size) return all;
    all.forEach(function (item) { startingShells.delete(item.name); });
    return all.concat(Array.from(startingShells.values()));
  }

  /* The board tells us it has new session data; both surfaces take it from
   * the globals it has just republished. Kept passive: the console asks for
   * nothing here and repaints nothing that is not already on screen. */
  window.addEventListener('ctb:sessions', function () {
    syncSurfaces();
    noteRankArrivals();
    paintRanks();
    /* The board's own 다음 key is on screen with the console closed, when
     * nothing else repaints the jump keys. */
    paintJumpKeys();
  });

  function fetchOrder() {
    if (Array.isArray(window.ctbSessionOrder) && window.ctbSessionOrder.length) return;
    fetch(api('/api/sessions'), { headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data || !data.sessions) return;
        state.order = data.sessions.map(function (s) {
          return Object.assign(fallbackItem(s.name, s.state), {
            path: s.path || '',
            context_percent: (typeof s.context_percent === 'number') ? s.context_percent : null,
            questions: s.questions > 0 ? s.questions : 0,
            cxa: s.cxa,
            plan: s.plan || null,
            since: (typeof s.updated_at === 'number') ? s.updated_at : null,
            // Carried over so isShellSession works from this fallback too --
            // it is consulted (via sessionCatalog -> sessionOrder) before the
            // board has published anything, e.g. right after a fresh load.
            shell: s.shell === true,
          });
        });
        renderStrip();
      })
      .catch(function () { /* the strip just stays empty */ });
  }

  /* Measured with every tool laid out: if the name still fits, nothing folds.
   * Synchronous, so the trial layout is never painted. The badge and the pin
   * key come and go on their own (paintQuadBtn), which is
   * why renderStrip runs this right after them. */
  function fitHead() {
    if (!el.title || !el.headMore) return;
    el.headTools.style.display = 'flex';
    el.headTools2.style.display = 'flex';
    el.headMore.style.display = 'none';
    el.headBreak.style.display = 'none';
    el.headBreak.parentNode.style.flexWrap = 'nowrap';
    var cut = el.title.scrollWidth > el.title.clientWidth + 1;
    if (!cut) state.headOpen = false;
    var fold = cut && !state.headOpen;
    if (fold) {
      /* A menu anchored to the pin key, or focus on a tool, must not be left
       * on something that is about to fold away. */
      if (quadMenuOpen()) closeQuadMenu();
      var f = document.activeElement;
      if (f && (el.headTools.contains(f) || el.headTools2.contains(f))) el.headMore.focus();
    }
    el.headTools.style.display = fold ? 'none' : 'flex';
    el.headTools2.style.display = fold ? 'none' : 'flex';
    el.headMore.style.display = cut ? '' : 'none';
    /* Open on a narrow screen: name, ⋯, search and close stay on the first
     * row; the break and both tool groups are ordered after them. */
    var row = cut && state.headOpen;
    el.headTools.style.flexWrap = row ? 'wrap' : '';
    el.headTools.style.maxWidth = row ? '100%' : '';
    el.headBreak.style.display = row ? 'block' : 'none';
    el.headBreak.parentNode.style.flexWrap = row ? 'wrap' : 'nowrap';
    el.headBreak.parentNode.style.rowGap = row ? '6px' : '';
    el.headBreak.style.order = row ? '1' : '';
    el.headTools.style.order = row ? '2' : '';
    el.headTools2.style.order = row ? '2' : '';
    el.headMore.setAttribute('aria-expanded', state.headOpen ? 'true' : 'false');
    el.headMore.title = state.headOpen ? '\ub3c4\uad6c \uc811\uae30' : '\ub3c4\uad6c \ub354 \ubcf4\uae30';
    el.headMore.setAttribute('aria-label', el.headMore.title);
  }

  /* The pin button says which quadrant the open session is in, or that it is
   * in none. Alerts go out either way. */
  function paintQuadBtn() {
    if (!el.quad) return;
    if (!state.session) { el.quad.style.display = 'none'; return; }
    el.quad.style.display = '';
    var qid = (window.ctbQuadOf || {})[state.session] || null;
    var label = qid ? QUAD_LABELS[qid] || qid : '핀 없음';
    el.quad.setAttribute('data-quad', qid || '');
    if (el.quadNum) el.quadNum.textContent = qid ? qid.slice(1) : '';
    el.quad.title = '중요도 — 현재: ' + label;
    el.quad.setAttribute('aria-label', '중요도 설정, 현재 ' + label);
  }

  function quadMenuOpen() {
    return !!(el.root && el.root.querySelector('[data-quad-menu]'));
  }

  function closeQuadMenu() {
    if (!el.root) return;
    var menu = el.root.querySelector('[data-quad-menu]');
    if (menu) {
      var hadFocus = menu.contains(document.activeElement);
      menu.parentNode.removeChild(menu);
      /* Removing the focused node drops focus on <body>, and the console's
       * key handling has nothing to work with from there. */
      if (hadFocus && el.quad && el.root && el.root.style.display !== 'none') el.quad.focus();
    }
    if (el.quad) el.quad.setAttribute('aria-expanded', 'false');
    document.removeEventListener('click', quadMenuAway, true);
  }

  function quadMenuAway(e) {
    if (!el.root) return;
    var menu = el.root.querySelector('[data-quad-menu]');
    if (menu && (menu.contains(e.target) || (el.quad && el.quad.contains(e.target)))) return;
    closeQuadMenu();
  }

  function setQuadrant(qid) {
    var name = state.session;
    closeQuadMenu();
    if (!name) return;
    var setter = window.ctbSetQuadrant;
    if (typeof setter !== 'function') {
      /* The board's pin machinery lives in the page, not here. In a context
       * that never loaded it (a bare console page) say so rather than
       * pretending the tap landed. */
      setStatus('이 화면에서는 중요도를 바꿀 수 없습니다', 'var(--con-err)');
      return;
    }
    var label = qid ? (QUAD_LABELS[qid] || qid) : '핀 없음';
    /* The write is a queued read-modify-write behind an optimistic paint, so
     * the answer can arrive seconds later -- by which time the console may be
     * showing a different session. A result belongs to the session it was
     * asked for, and to nothing else. */
    return Promise.resolve(setter(name, qid)).then(function (ok) {
      /* Repaint regardless of which session is open now: a rejected write is
       * rolled back on the board, and the rail showing the console's *other*
       * session was painted from the optimistic set. Only the spoken result
       * belongs to the session that asked for it. */
      renderStrip();
      if (state.session !== name) return ok;
      if (ok === false) {
        setStatus('중요도를 바꾸지 못했습니다', 'var(--con-err)');
      } else {
        setStatus('중요도: ' + label, 'var(--con-ok)');
      }
      return ok;
    }, function () {
      if (state.session === name) setStatus('중요도를 바꾸지 못했습니다', 'var(--con-err)');
      return false;
    });
  }

  function toggleQuadMenu() {
    if (quadMenuOpen()) { closeQuadMenu(); return; }
    if (!state.session || !el.root) return;
    hideHints();
    var current = (window.ctbQuadOf || {})[state.session] || null;

    var menu = document.createElement('div');
    menu.setAttribute('data-quad-menu', '');
    menu.setAttribute('role', 'menu');
    /* Under the button it belongs to, measured rather than guessed: a fixed
     * offset sat on top of the button on some layouts, and a menu covering
     * its own toggle cannot be dismissed by tapping that toggle. */
    var anchor = el.quad.getBoundingClientRect();
    var rootBox = el.root.getBoundingClientRect();
    var top = Math.round(anchor.bottom - rootBox.top + 6);
    menu.style.cssText = [
      'position:absolute', 'top:' + top + 'px', 'right:10px', 'z-index:5',
      'display:flex', 'flex-direction:column', 'gap:4px', 'padding:6px',
      'border-radius:12px', 'background:var(--con-well)',
      'border:1px solid var(--con-edge)',
      'box-shadow:0 8px 24px rgba(16,24,40,0.28)', 'min-width:168px',
    ].join(';');

    /* No colour dot on the quadrant rows: the row itself is that colour now,
     * and the same hue twice reads as decoration. The off switch keeps its
     * glyph, because "no quadrant" has no hue to speak with. */
    var rows = [
      { qid: 'Q1', text: QUAD_LABELS.Q1 },
      { qid: 'Q2', text: QUAD_LABELS.Q2 },
      { qid: 'Q3', text: QUAD_LABELS.Q3 },
      { qid: 'Q4', text: QUAD_LABELS.Q4 },
      { qid: null, text: '핀 해제' },
    ];
    rows.forEach(function (r) {
      var b = document.createElement('button');
      b.type = 'button';
      b.setAttribute('role', 'menuitemradio');
      b.setAttribute('data-quad-set', r.qid === null ? 'none' : r.qid);
      var on = r.qid === current;
      b.setAttribute('aria-checked', on ? 'true' : 'false');
      b.textContent = (on ? '✓ ' : '') + r.text;
      styleBtn(b);
      b.className += ' con-quad';
      b.setAttribute('data-quad', r.qid || '');
      /* .con-btn centres its content; a menu is a list, so it reads left. */
      b.style.cssText = 'justify-content:flex-start;text-align:left;padding:8px 10px;font-size:13px;white-space:nowrap;'
        + (on ? 'font-weight:700;' : '');
      b.addEventListener('click', function (e) {
        e.stopPropagation();
        setQuadrant(r.qid);
      });
      menu.appendChild(b);
    });

    /* Focus moves into the menu, and the menu answers its own keys.
     * Without this the caret stayed in the prompt box (keepCaret keeps it
     * there through a header tap): Enter would send the draft to the session
     * and Tab would send a tab keystroke to tmux, both while a menu was open
     * on top. Escape here closes the menu only -- the document handler that
     * closes the whole console never sees it. */
    menu.addEventListener('keydown', function (e) {
      var items = Array.prototype.slice.call(menu.querySelectorAll('[data-quad-set]'));
      var at = items.indexOf(document.activeElement);
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        closeQuadMenu();
        if (el.quad) el.quad.focus();
        return;
      }
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        e.stopPropagation();
        var step = e.key === 'ArrowDown' ? 1 : -1;
        var next = items[(at + step + items.length) % items.length];
        if (next) next.focus();
        return;
      }
      if (e.key === 'Tab') {
        e.preventDefault();
        e.stopPropagation();
        closeQuadMenu();
        if (el.quad) el.quad.focus();
      }
    });

    el.root.appendChild(menu);
    var first = menu.querySelector('[aria-checked="true"]') || menu.querySelector('[data-quad-set]');
    if (first) first.focus();
    el.quad.setAttribute('aria-expanded', 'true');
    /* Capture phase: the sheet stops clicks of its own, and without this a tap
     * on the tail would leave the menu hanging over the terminal. */
    setTimeout(function () {
      document.addEventListener('click', quadMenuAway, true);
    }, 0);
  }

  /* Something else is holding the keyboard. The palette is ours; the
   * new-session sheet is the board's, opened with Ctrl+N from in here, and
   * while it is up every shortcut below stands down -- otherwise Escape
   * closed the sheet and the console under it in one press, and Ctrl+Tab
   * walked to another session behind a dialog naming this one. */
  function sheetOpen() {
    var ns = window.ctbNewSession;
    return !!(ns && ns.isOpen && ns.isOpen());
  }

  function keysTaken(readerNavigation) {
    return searchOpen() || sheetOpen() || findOpen() || helpOpen() || !!(el.results && el.results.ownsKeys(readerNavigation));
  }

  /* --- shortcut hints and the "?" help panel ------------------------------
   *
   * A small muted <kbd> next to a button that already has a chord -- visible
   * only where a mouse/trackpad is the input (see the CSS guard below), since
   * a touch screen has no key to show. Deliberately NOT added to the key pad
   * (el.keys): fitKeys()/planKeys() measure those buttons' own widths to
   * decide what folds into the overflow menu, and a hint would change a
   * measured width without either function knowing about it. Everywhere
   * else -- the prev/end pills here, the header buttons -- sits outside that
   * measured row, so a hint there is free. */
  function hintKbd(entry) {
    var k = document.createElement('kbd');
    k.className = 'con-hint-kbd';
    k.setAttribute('aria-hidden', 'true');
    k.textContent = keysLabel(entry);
    return k;
  }

  /* Built once, on first use, the way the find bar and the search palette
   * are: most sessions never open it, so there is no reason to pay for the
   * DOM before the first press of "?". */
  var help = { open: false, root: null, panel: null, closeBtn: null, lastFocus: null };

  function buildHelpPanel() {
    if (help.root) return;
    injectStyle();
    var overlay = document.createElement('div');
    overlay.id = 'con-help-overlay';
    overlay.style.cssText = [
      'position:fixed', 'inset:0', 'z-index:100000', 'display:none',
      'align-items:center', 'justify-content:center',
      'background:var(--con-overlay,rgba(0,0,0,0.4))', 'padding:16px',
    ].join(';');
    overlay.addEventListener('mousedown', function (e) {
      if (e.target === overlay) closeHelp();
    });

    var panel = document.createElement('div');
    panel.id = 'con-help-panel';
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-modal', 'true');
    panel.setAttribute('aria-label', '단축키 도움말');
    panel.style.cssText = [
      'background:var(--con-sheet)', 'color:var(--con-text)',
      'border-radius:16px', 'max-width:504px', 'width:100%', 'max-height:80vh',
      'box-sizing:border-box', 'overflow:auto', 'padding:0 22px 18px',
      'box-shadow:var(--con-shadow,0 18px 48px rgba(0,0,0,0.4))',
    ].join(';');
    panel.addEventListener('click', function (e) { e.stopPropagation(); });
    /* A minimal focus trap: the close button is the panel's only focusable
     * element, so Tab (forward or back) just stays on it instead of
     * escaping to whatever is underneath -- the help panel is meant to own
     * the keyboard the whole time it is up, the same as the find bar and the
     * search palette already do. */
    panel.addEventListener('keydown', function (e) {
      if (e.key !== 'Tab') return;
      e.preventDefault();
      help.closeBtn.focus();
    });

    var header = document.createElement('div');
    header.style.cssText = 'display:flex;justify-content:space-between;align-items:center;'
      + 'position:sticky;top:0;background:var(--con-sheet);padding:16px 0 10px;';
    var h = document.createElement('h2');
    h.textContent = '단축키 도움말';
    h.style.cssText = 'margin:0;font-size:16px;font-weight:700;';
    header.appendChild(h);
    var closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.textContent = '닫기';
    closeBtn.style.cssText = 'border:0;border-radius:10px;'
      + 'background:var(--con-accent);color:#fff;padding:8px 16px;cursor:pointer;'
      + 'font:600 13px/1 ui-sans-serif,system-ui,sans-serif;';
    closeBtn.addEventListener('click', closeHelp);
    header.appendChild(closeBtn);
    panel.appendChild(header);

    var groups = ['세션 이동', '출력 탐색', '입력', '기타'];
    groups.forEach(function (g) {
      var items = SHORTCUTS.filter(function (s) { return s.group === g; });
      if (!items.length) return;
      var gh = document.createElement('div');
      gh.textContent = g;
      gh.style.cssText = 'margin:16px 0 6px;font-size:11px;font-weight:700;'
        + 'color:var(--con-muted);text-transform:uppercase;letter-spacing:0.04em;';
      panel.appendChild(gh);
      items.forEach(function (s) {
        var row = document.createElement('div');
        row.style.cssText = 'display:flex;justify-content:space-between;align-items:center;'
          + 'flex-wrap:wrap;gap:5px 14px;padding:6px 0;font-size:13px;border-bottom:1px solid var(--con-line);';
        var desc = document.createElement('span');
        desc.textContent = s.desc;
        desc.style.cssText = 'flex:1 1 165px;word-break:keep-all;overflow-wrap:anywhere;';
        var keys = document.createElement('kbd');
        keys.textContent = keysLabel(s);
        keys.style.cssText = 'flex-shrink:0;color:var(--con-muted);background:var(--con-well);'
          + 'border-radius:6px;padding:2px 8px;font:600 12px/1.4 ui-monospace,"SF Mono",Menlo,monospace;'
          + 'box-sizing:border-box;max-width:100%;white-space:normal;overflow-wrap:anywhere;';
        row.appendChild(desc);
        row.appendChild(keys);
        panel.appendChild(row);
      });
    });

    overlay.appendChild(panel);
    document.body.appendChild(overlay);
    help.root = overlay;
    help.panel = panel;
    help.closeBtn = closeBtn;
  }

  function helpOpen() { return help.open; }

  function openHelp() {
    buildHelpPanel();
    /* The armed Ctrl+, listener captures on window and does not check
     * keysTaken() -- it means to win against every other handler, the help
     * panel included. Left armed, the very next key the reader presses to
     * read the panel (y, n, a digit, an arrow, Escape...) would instead fire
     * off to the tmux pane behind it. */
    disarmSend(true);
    help.lastFocus = document.activeElement;
    help.root.style.display = 'flex';
    help.open = true;
    help.panel.scrollTop = 0;
    help.closeBtn.focus();
  }

  function closeHelp() {
    if (!help.open) return;
    help.open = false;
    if (help.root) help.root.style.display = 'none';
    if (help.lastFocus && typeof help.lastFocus.focus === 'function') {
      try { help.lastFocus.focus(); } catch (e) { /* detached since */ }
    }
    help.lastFocus = null;
  }

  /* "?" opens it from anywhere that is not a place the reader is typing --
   * Shift+/ is how a US layout actually produces "?", so both the character
   * and the physical chord are checked the way the rest of this file checks
   * `key` with a `code` fallback. Not inside keysTaken(): this IS one of the
   * things that gate, and gating on itself would mean the second press, which
   * is meant to close it, never arrives. */
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') {
      if (!helpOpen()) return;
      e.preventDefault();
      /* stopImmediatePropagation, not stopPropagation: the console's own
       * Escape listener is also bound on `document`, and only Immediate
       * stops a later listener on the SAME node from running too -- without
       * it this Escape would close the help panel AND the console under it. */
      e.stopImmediatePropagation();
      closeHelp();
      return;
    }
    if (e.key !== '?' && !(e.key === '/' && e.shiftKey)) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.isComposing || e.keyCode === 229) return;
    /* While the panel is open, '?' always closes it, even with the caret on
     * its own close BUTTON -- which interactiveTarget() would otherwise read
     * as "typing" and let the key through as nothing. There is nothing to
     * type into inside this panel, so there is no competing meaning to
     * protect the way there is for the prompt box below. */
    if (helpOpen()) { e.preventDefault(); closeHelp(); return; }
    if (interactiveTarget(e.target)) return;
    e.preventDefault();
    openHelp();
  });

  /* The name a screen reader reads: who, which branch, and what it is doing.
   * The chip's visible text can be clipped to an ellipsis and its dot is
   * hidden from assistive tech, so this is the only place the whole answer
   * exists. */
  function paintChipName(chip, item) {
    var who = item.branch ? item.label + ' 워크트리 ' + item.branch : item.label;
    var restart = paintCxaBadge(chip, item);
    if (restart) who += ', ' + restart;
    var plan = planLabel(item);
    if (plan) who += ', ' + plan;
    chip.setAttribute('data-who', who + ' ' + agentLabel(item));
    var known = typeof item.context_percent === 'number' && isFinite(item.context_percent);
    if (known) chip.setAttribute('data-ctx', String(item.context_percent));
    else chip.removeAttribute('data-ctx');
    paintChipState(chip, stateText(item.state));
  }

  function paintChipState(chip, word) {
    var ctxAttr = chip.getAttribute('data-ctx');
    var ctx = (ctxAttr !== undefined && ctxAttr !== null) ? Number(ctxAttr) : null;
    var ctxW = (ctx !== null && isFinite(ctx)) ? ctxWord(ctx) : '';
    chip.setAttribute('aria-label',
      (chip.getAttribute('data-who') || '') + ', ' + word + (ctxW ? ', ' + ctxW : '') + ' — 전환');
  }

  /* --- keeping the two surfaces current ---------------------------------
   *
   * The rail used to be drawn when the console opened and then left alone:
   * it was repainted on a switch, on the number-hint hold, on a quadrant
   * write and when a session ended, but NOT when the board got new data. A
   * session could finish, or stall, and its dot would still say 작업중 for as
   * long as the console stayed open -- the surface meant to tell you what is
   * going on was the one surface that had stopped asking.
   *
   * It is fixed by patching, not by redrawing. A full renderStrip() re-sorts
   * the rail by state, and a rail that reorders under the hand costs the
   * thing it is for: the chip you were reaching for moves, the frozen number
   * shortcuts stop matching, and the scroll position jumps. So a data update
   * only ever rewrites the dot and the word on the chips that are already
   * there, adds chips for sessions that appeared, and drops the ones that
   * went away. The ORDER is settled when the rail is built and left alone
   * until something else rebuilds it. */
  /* Codex 0.176 queued questions (2026-12-14). With questions waiting, one
   * button opens the answer view (Shift+Left). Once it is open the footer
   * says so, and the keys that matter there are offered: submit, skip, next
   * question, back to the main prompt (Shift+Right). The choices themselves
   * are the tray's 1-4. Escape is deliberately not among them: it does not
   * close this view, and with a turn running it interrupts the work. */
  var ANSWER_VIEW_RE = /^\s*enter\s+submit\s+\^\]\s+skip\s+shift\+\u2192\s+(?:main prompt|prev question)(?:\s+shift\+\u2190\s+next question)?\s*$/i;
  function answerFooter(lines) {
    var end = lines ? lines.length : 0;
    while (end && !String(lines[end-1]).trim()) end--;
    for (var i = end-1; i >= Math.max(0, end-3); i--) {
      var text = lines.slice(i, end).join(' ');
      if (ANSWER_VIEW_RE.test(text)) return text;
    }
    return '';
  }
  function answerViewOpen(lines) {
    return !!answerFooter(lines);
  }

  function paintQBar() {
    if (!el || !el.qbar) return;
    var item = state.session ? catalogMap()[state.session] : null;
    var n = item && item.questions > 0 ? item.questions : 0;
    var footer = answerFooter(state.lines);
    var open = !!footer;
    var mode = open ? (el.tail.inert ? 'reveal' : 'answer') : (n ? 'ask:' + n : '');
    if (el.qbar.getAttribute('data-mode') === mode && el.qbar._footer === footer) return;
    el.qbar._footer = footer;
    el.qbar.setAttribute('data-mode', mode);
    el.qbar.textContent = '';
    el.qbar.style.display = mode ? 'flex' : 'none';
    // A picker may already be open under the reader. Reveal its choices
    // before offering Submit or Skip. Opening it again would advance it.
    if (mode === 'reveal') {
      var reveal = document.createElement('button');
      reveal.type = 'button';
      reveal.textContent = '질문 보기';
      styleBtn(reveal, 'primary');
      reveal.onclick = el.results.showLog;
      el.qbar.appendChild(reveal);
      return;
    }
    var specs = [];
    if (open) {
      specs.push(['제출', 'Enter', '답을 제출'], ['건너뛰기', 'C-]', '이 질문 건너뛰기 (Ctrl+])']);
      if (/next question/i.test(footer)) specs.push(['다음 질문', 'S-Left', '다음 질문 (Shift+←)']);
      specs.push(/prev question/i.test(footer) ? ['이전 질문', 'S-Right', '이전 질문 (Shift+→)']
        : ['본 입력창으로', 'S-Right', '질문 보기를 닫고 본 입력창으로 (Shift+→)']);
    } else if (n) {
      specs.push(['질문 답하기 (' + n + ')', 'S-Left', 'Codex가 답을 기다리는 질문 ' + n + '개 열기 (Shift+←)']);
    }
    specs.forEach(function (spec, i) {
      var b = document.createElement('button');
      b.type = 'button';
      b.textContent = spec[0];
      b.title = spec[2];
      b.setAttribute('aria-label', spec[2] + ' 키 전송');
      b.setAttribute('data-qkey', spec[1]);
      styleBtn(b, !open || i === 0 ? 'primary' : '');
      b.addEventListener('click', function () {
        if (el.results) el.results.showLog();
        sendKey(spec[1], spec[0], 'qbar');
      });
      el.qbar.appendChild(b);
    });
  }

  function syncSurfaces() {
    paintAgents();
    if (el.results && state.session) el.results.bind(state.session, catalogMap()[state.session]);
    paintQBar();
    /* Worked out once, before either surface is touched: both have to flash
     * the same sessions, and the reckoning also records what was seen, so it
     * can only happen once per publication. */
    var flash = noticedTransitions();
    settleJustSent();
    syncStrip(flash);
    syncPalette(flash);
    renderQueue();
  }

  function catalogMap() {
    var map = {};
    var all = sessionCatalog();
    for (var i = 0; i < all.length; i++) map[all[i].name] = all[i];
    return map;
  }

  function syncStrip(flash) {
    if (!el.strip) return;
    /* A hidden rail is the empty rail, and it must still be able to come
     * back: the last session ending hides it, and the next one starting has
     * to be able to put it back on screen. */
    if (el.strip.style.display === 'none') {
      if (sessionOrder().length) renderStrip();
      return;
    }
    /* While the accelerator is held the rail is showing a frozen order with
     * numbers on it; the digits fire on that same snapshot. Adding or
     * removing chips under the hold would renumber what the badges promise. */
    if (accelDown) return;
    var map = catalogMap();
    var chips = el.strip.querySelectorAll('[data-switch-session]');
    var seen = {};
    for (var i = 0; i < chips.length; i++) {
      var chip = chips[i];
      var name = chip.getAttribute('data-switch-session');
      var item = map[name];
      if (!item) {
        /* Gone. Keep the one the console is actually showing -- losing it
         * from the rail is how you end up unable to switch away from a
         * session whose pane is still on screen -- but say that it ended.
         * Keeping it AND leaving it saying 작업중 is the worst of both. */
        if (name === state.session) { seen[name] = true; markChipGone(chip); continue; }
        chip.parentNode.removeChild(chip);
        continue;
      }
      seen[name] = true;
      chip.removeAttribute('data-gone');
      chip.style.opacity = '';
      var dot = chip.querySelector('.ctb-sdot');
      var lab = chip.querySelector('.ctb-slabel');
      var ctxSlot = chip.querySelector('.ctb-sctx');
      if (dot) paintDot(dot, item.state);
      if (lab) paintStateLabel(lab, item.state);
      if (ctxSlot) paintCtxSlot(ctxSlot, item.context_percent);
      syncAgentTag(chip, item);
      paintChipName(chip, item);
      paintChipQueue(chip);
      chip.setAttribute('data-chip-state', item.state);
      if (isBusyItem(item)) chip.setAttribute('data-busy', '');
      else chip.removeAttribute('data-busy');
      var quad = chip.getAttribute('data-quad');
      var ctxW = ctxWord(item.context_percent);
      chip.title = quad ? name + ' · ' + (QUAD_LABELS[quad] || quad) : name;
      if (ctxW) chip.title += ' · ' + ctxW;
      if (flash && flash[name]) flashElement(chip, item.state);
    }
    /* A session that appeared gets a chip on the end. Not a rebuild: a
     * rebuild replaces every chip with a new node in the newly sorted order
     * and recentres the rail, which between a finger going down and coming
     * up throws away the chip that was being pressed, and mid-drag fights
     * the gesture for the scroll position. The end is the one place a chip
     * can be added without moving anything that is already there; the next
     * open sorts it in.
     *
     * Measured against what the rail is BUILT from (the board's visible
     * order), not the whole catalogue: the catalogue also holds sessions the
     * board's age filter is hiding, which were never on the rail. */
    var railList = sessionOrder();
    for (var j = 0; j < railList.length; j++) {
      if (!seen[railList[j].name]) appendChip(railList[j], j);
    }
    resortStrip(railList);
    /* resortStrip holds off while the rail is in use, so until it catches up
     * a busy/idle boundary can sit anywhere in the middle -- recomputed from
     * the actual DOM order every time, rather than only at build time. */
    paintRunDividers();
  }

  /* The board's order is working sessions first, so a session finishing or
   * starting work moves -- and a rail that kept its build-time order drifted:
   * an idle chip stranded inside the working block, a second divider. The
   * chips are moved, not rebuilt (a moved node is still the node under the
   * hand), and only while nobody is using the rail: not while the digit
   * numbers are frozen on it, not while a finger or button is down on it or
   * the mouse rests over it (a chip moving between aim and click opens the
   * wrong session), not mid-drag in the queue panel. The next update after that catches up.
   * A chip the board's list does not hold (the open session, filtered away)
   * stays at the end. */
  var stripPressed = false;

  function resortStrip(railList) {
    if (accelDown || stripPressed || cq.drag || !el.strip) return;
    /* A mouse resting on the rail, not a finger: a phone leaves :hover on the
     * last thing tapped, and that would hold the sort off until the next tap
     * elsewhere. Touch is covered by stripPressed. */
    if (window.matchMedia && window.matchMedia('(hover: hover)').matches
        && el.strip.matches(':hover')) return;
    var chips = el.strip.querySelectorAll('[data-switch-session]');
    var byName = {};
    var have = [];
    for (var i = 0; i < chips.length; i++) {
      var n = chips[i].getAttribute('data-switch-session');
      byName[n] = chips[i];
      have.push(n);
    }
    var want = [];
    var inList = {};
    for (var j = 0; j < railList.length; j++) {
      inList[railList[j].name] = true;
      if (byName[railList[j].name]) want.push(railList[j].name);
    }
    for (var k = 0; k < have.length; k++) if (!inList[have[k]]) want.push(have[k]);
    if (want.join('\n') === have.join('\n')) return;
    for (var m = 0; m < want.length; m++) el.strip.insertBefore(byName[want[m]], el.railHome || null);
    paintRunDividers();
  }

  /* The rail's version of 종료됨. The open session keeps its chip when it
   * ends, and this is what stops that chip from going on claiming the state
   * it had at the moment it died. Which of the two signals arrives first --
   * the board dropping it from the list, or its own pane answering 404 --
   * decides nothing: both paths end here. */
  function markChipGone(chip) {
    paintCxaBadge(chip, null);
    chip.setAttribute('data-gone', '');
    chip.style.opacity = '0.55';
    chip.removeAttribute('data-busy');
    chip.setAttribute('data-chip-state', 'gone');
    var dot = chip.querySelector('.ctb-sdot');
    var lab = chip.querySelector('.ctb-slabel');
    var ctxSlot = chip.querySelector('.ctb-sctx');
    /* Painted directly, not through STATE_DOT.idle -- idle is sky blue now,
     * and a dead session is not idle, it is gone. */
    if (dot) { dot.style.background = '#6b7280'; dot.removeAttribute('data-live'); }
    if (lab) {
      lab.textContent = '\uc885\ub8cc\ub428';
      lab.style.color = 'var(--con-muted)';
      lab.style.opacity = '1';
    }
    if (ctxSlot) paintCtxSlot(ctxSlot, null);
    chip.removeAttribute('data-ctx');
    /* The title's ' \u00b7 \ucee8\ud14d\uc2a4\ud2b8 NN%' suffix is stale the moment the slot goes
     * to unknown -- strip it, keep whatever the title said before that. */
    chip.title = chip.title.replace(/ \u00b7 \ucee8\ud14d\uc2a4\ud2b8 \d+%$/, '');
    paintChipState(chip, '\uc885\ub8cc\ub428');
  }

  /* Keep the board's project and worktree labels before the first snapshot
   * and when an open session is no longer in the catalogue. */
  function fallbackItem(name, st) {
    var stripped = String(name).replace(/^(?:claude|codex)[_-]/, '');
    var wt = stripped.indexOf('_wt_');
    return { name: name, state: st, label: wt === -1 ? stripped : stripped.slice(0, wt),
             branch: wt === -1 ? null : stripped.slice(wt + 4) };
  }

  function makeChip(item, index) {
    var chip = document.createElement('button');
    chip.type = 'button';
    chip.setAttribute('data-switch-session', item.name);
    if (item.name === state.session) chip.setAttribute('aria-current', 'true');
    /* Content-sized, not one-third of the sheet: three fixed slots wasted the
     * row on short names and forced a scroll to reach the fourth session.
     * Capped so one long name cannot take the whole bar. */
    chip.className = 'con-chip';
    chip.setAttribute('data-rank-host', '');
    chip.setAttribute('data-chip-state', item.state);
    /* Recedes the chip via CSS (see .con-chip[data-busy]) -- working needs no
     * attention, so it is the one state the rail now dims instead of lights. */
    if (isBusyItem(item)) chip.setAttribute('data-busy', '');
    var quad = window.ctbQuadOf && window.ctbQuadOf[item.name];
    if (quad) chip.setAttribute('data-quad', quad);
    chip.title = quad ? item.name + ' · ' + (QUAD_LABELS[quad] || quad) : item.name;
    var ctxTitleWord = ctxWord(item.context_percent);
    if (ctxTitleWord) chip.title += ' · ' + ctxTitleWord;

    var text = document.createElement('span');
    /* The name is the last thing on the chip to give way: every other part
     * keeps its size (flex-shrink:0 below) and the name keeps at least a few
     * letters. On a phone it was the part squeezed to nothing (2026-11-26). */
    text.className = 'con-chip-name';
    text.style.cssText = 'min-width:0;white-space:nowrap;overflow:hidden;' +
      'text-overflow:ellipsis;';
    text.textContent = item.branch ? item.label + ' ⎇' + item.branch : item.label;

    chip.appendChild(makeDot(item.state));
    /* While the numbers are frozen the chip carries the number that will
     * actually fire, not its position in a rail that may have re-sorted
     * since. Unfrozen, the two are the same thing. */
    var numbered = accelDown ? slotOfName(item.name) : index;
    if (numbered > -1 && numbered < HINT_MAX) {
      var num = document.createElement('b');
      num.setAttribute('data-numhint', '');
      num.textContent = String(numbered + 1);
      num.style.cssText = "font-family:'JetBrains Mono',monospace;" +
        'font-size:9px;font-weight:700;color:var(--con-warn);flex-shrink:0;' +
        'padding:0 3px;border-radius:4px;background:rgba(245,158,11,0.16);' +
        'border:1px solid rgba(245,158,11,0.4);' +
        'display:' + (accelDown ? 'inline-block' : 'none') + ';';
      chip.appendChild(num);
    }
    /* Its place in 처리 순서, as the board's card shows it. */
    var qb = document.createElement('b');
    qb.className = 'con-chip-q ctb-rank';
    qb.setAttribute('data-queue-num', '');
    qb.setAttribute('data-rank-name', item.name);
    qb.setAttribute('aria-hidden', 'true');
    chip.appendChild(qb);
    paintChipQueue(chip);
    chip.appendChild(agentTag(item));
    chip.appendChild(text);
    /* How many times it was opened and left without a word (읽고 도망). */
    var skip = document.createElement('b');
    skip.className = 'ctb-skip';
    skip.setAttribute('data-skip-name', item.name);
    skip.setAttribute('aria-hidden', 'true');
    skip.style.display = 'none';
    chip.appendChild(skip);
    var qBadge = document.createElement('b');
    qBadge.className = 'ctb-q';
    qBadge.setAttribute('data-q-name', item.name);
    qBadge.setAttribute('aria-hidden', 'true');
    qBadge.style.display = 'none';
    chip.appendChild(qBadge);
    var planBadge = document.createElement('b');
    planBadge.className = 'ctb-plan';
    planBadge.setAttribute('data-plan-name', item.name);
    planBadge.setAttribute('aria-hidden', 'true');
    planBadge.hidden = true;
    chip.appendChild(planBadge);
    chip.appendChild(makeStateLabel(item.state));
    chip.appendChild(makeCtxSlot(item.context_percent));
    paintChipName(chip, item);
    return chip;
  }

  function paintChipQueue(chip) {
    var qb = chip.querySelector('[data-queue-num]');
    if (!qb) return;
    var n = (window.ctbQueueOf || {})[chip.getAttribute('data-switch-session')];
    qb.textContent = n ? '#' + n : '';
    qb.style.display = n ? '' : 'none';
    if (n && n <= RANK_TOP) qb.setAttribute('data-rank', String(n));
    else qb.removeAttribute('data-rank');
  }

  /* Shown only when the rail has somewhere to go back to: with a handful of
   * sessions everything is already on screen and the button would be a
   * control that does nothing. Dimmed rather than removed once the rail IS at
   * the start, so it does not appear and disappear under the finger that is
   * scrolling. */
  var railOverflows = false;

  function paintRailHome(measure) {
    var btn = el.railHome;
    if (!btn || !el.strip) return;
    /* scrollWidth forces a layout, and this is called from a scroll handler
     * that fires the length of a fling. Whether the rail overflows can only
     * change when its contents or its width do, so it is measured there and
     * only scrollLeft -- which the scroll event already made current -- is
     * read on the way past. */
    if (measure) railOverflows = el.strip.scrollWidth - el.strip.clientWidth > 8;
    if (!railOverflows) { btn.style.display = 'none'; return; }
    btn.style.display = 'flex';
    var home = el.strip.scrollLeft <= 8;
    btn.style.opacity = home ? '0.3' : '1';
    btn.style.pointerEvents = home ? 'none' : 'auto';
  }

  function appendChip(item, index) {
    el.strip.style.display = 'flex';
    /* Before the button, which is always the rail's last child. */
    el.strip.insertBefore(makeChip(item, index), el.railHome || null);
    paintRailHome(true);
    paintRunDividers();
  }

  /* The paint for both jump keys, railSkip and the input row's 다음: dimmed
   * rather than removed when the jump they fire (jumpToFirstIdle) has
   * nowhere to go -- no idle chip at all, or the console already on it.
   * Asks firstIdle the same question rather than keeping a second copy of
   * "is anything idle", so the two keys cannot disagree. railSkip shows
   * whenever the rail does; 다음 belongs to the input row, which is there
   * whether or not the rail is (and never in the VSCode webview). */
  function paintJumpKeys() {
    var skip = el.railSkip;
    var next = el.next;
    var board = document.getElementById('btn-next-idle');
    if (!skip && !next && !board) return;
    var first = firstIdle();
    var candidate = !!first && first.name !== state.session;
    var dim = function (btn) {
      btn.style.opacity = candidate ? '1' : '.3';
      btn.style.pointerEvents = candidate ? 'auto' : 'none';
    };
    if (board) dim(board);
    if (skip && el.strip) {
      if (el.strip.style.display === 'none') {
        skip.style.display = 'none';
      } else {
        skip.style.display = 'flex';
        dim(skip);
      }
    }
    if (next) {
      next.style.display = IS_VSCODE ? 'none' : 'inline-flex';
      dim(next);
    }
  }

  /* Marks every place on the rail where a busy (working) chip sits next to a
   * non-busy one. Walked fresh from the DOM every time rather than tracked
   * incrementally: resortStrip skips its turn while the rail is in use, so
   * a busy/idle boundary can appear or drift anywhere in the middle of it,
   * not just at the build-time edges. Cheapest correct
   * approach is to throw the old dividers away and re-walk.
   *
   * Called from the same three spots syncStrip/renderStrip/appendChip always
   * called it from, so the jump keys' dimmed state rides along and tracks
   * live state without a fourth call site to remember. */
  function paintRunDividers() {
    paintJumpKeys();
    if (!el.strip) return;
    var olds = el.strip.querySelectorAll('[data-ctb-divider]');
    for (var i = 0; i < olds.length; i++) {
      if (olds[i].parentNode) olds[i].parentNode.removeChild(olds[i]);
    }
    var chips = el.strip.querySelectorAll('[data-switch-session]');
    for (var j = 1; j < chips.length; j++) {
      var prevBusy = chips[j - 1].hasAttribute('data-busy');
      var curBusy = chips[j].hasAttribute('data-busy');
      if (prevBusy === curBusy) continue;
      var label = null;
      if (!curBusy) {
        /* The run this divider opens: how many chips before the next busy
         * one (or the end), and whether every one of them is idle -- 유휴 --
         * or a mix with something that still wants you -- 대기. */
        var runLen = 0, allIdle = true;
        for (var k = j; k < chips.length; k++) {
          if (chips[k].hasAttribute('data-busy')) break;
          runLen++;
          if (chips[k].getAttribute('data-chip-state') !== 'idle') allIdle = false;
        }
        label = (allIdle ? '유휴' : '대기') + ' ' + runLen;
      }
      el.strip.insertBefore(makeRunDivider(label), chips[j]);
    }
  }

  function makeRunDivider(label) {
    var wrap = document.createElement('span');
    wrap.setAttribute('data-ctb-divider', '');
    /* No session, so no shortcut, no focus stop, no accessible row --
     * numbering (slotOfName), keyboard switching and every
     * querySelectorAll('[data-switch-session]') all pass straight over it. */
    wrap.setAttribute('aria-hidden', 'true');
    wrap.className = 'con-run-divider';
    var line = document.createElement('span');
    line.className = 'con-run-divider-line';
    wrap.appendChild(line);
    if (label) {
      var lab = document.createElement('span');
      lab.className = 'con-run-divider-label';
      lab.textContent = label;
      wrap.appendChild(lab);
    }
    return wrap;
  }

  function renderStrip() {
    paintAgents();
    paintQuadBtn();
    fitHead();
    renderQueue();
    if (!el.strip) return;
    var list = sessionOrder();
    el.strip.textContent = '';
    /* Empty is not necessarily empty: the board's age filter can hide every
     * session while one of them is open on this very screen, and the rail
     * going dark then takes the only marker of where the user is. The chip
     * for the open session is added below whatever the list says; the rail
     * is hidden only if that leaves nothing either. */
    if (!list.length && !state.session) {
      el.strip.style.display = 'none';
      return;
    }
    el.strip.style.display = 'flex';
    /* textContent = '' above took the button with the chips; the rail is
     * empty right here, so appending it now makes it the first child. */
    if (el.railSkip) el.strip.appendChild(el.railSkip);

    var current = null;
    list.forEach(function (item, index) {
      var chip = makeChip(item, index);
      el.strip.appendChild(chip);
      if (item.name === state.session) current = chip;
    });

    /* The open session, when it is not in the list the rail is built from.
     * sessionGone() rebuilds from that list, so without this the chip for the
     * pane still on screen vanished -- and which signal landed first (the
     * board's update, or this session's own 404) decided whether the user
     * could still see where they were.
     *
     * Whether it ENDED is a different question, and the list cannot answer
     * it: that list is the board's VISIBLE order, which its age filter
     * shortens. Search reaches sessions the filter is hiding and opens them,
     * so a perfectly live session arrives here routinely. The catalogue is
     * what knows, and only the catalogue may write the headstone. */
    if (state.session && !current) {
      var live = null;
      var all = sessionCatalog();
      for (var k = 0; k < all.length; k++) {
        if (all[k].name === state.session) { live = all[k]; break; }
      }
      var chip = makeChip(live || fallbackItem(state.session, 'idle'), -1);
      if (!live) markChipGone(chip);
      el.strip.appendChild(chip);
      current = chip;
    }

    if (!el.strip.children.length) {
      el.strip.style.display = 'none';
      return;
    }

    paintRunDividers();
    /* textContent = '' above took the button with the chips. */
    if (el.railHome) el.strip.appendChild(el.railHome);

    if (current) {
      /* Keep the open session in view without yanking the page around it. */
      el.strip.scrollLeft = Math.max(0,
        current.offsetLeft - el.strip.clientWidth / 2 + current.offsetWidth / 2);
    }
    paintRailHome(true);
    paintRanks();
  }

  /* --- 처리 순서 (the work queue) ------------------------------------------
   *
   * The board owns the queue: it is part of the pin set, written through the
   * board's one pin queue (window.ctbQueueInsert / ctbQueueRemove) and
   * published back as window.ctbQueue (the live names, in order) and
   * window.ctbQueueOf (name -> number). This panel only shows that and asks
   * for changes, so there is one source of truth and the board's optimistic
   * paint brings the answer back here on the ctb:sessions that follows.
   *
   * Hidden by default, and whether it is open is this viewer's choice, kept
   * in this browser. */
  var QUEUE_OPEN_KEY = 'ctb_console_queue_open';
  var INPUT_FRAC_KEY = 'ctb_console_input_frac';
  var cq = { open: false, drag: null, marker: null, ghost: null, painted: null, scrollRaf: 0 };
  try { cq.open = localStorage.getItem(QUEUE_OPEN_KEY) === '1'; } catch (e) { /* closed */ }

  function queueNames() {
    return Array.isArray(window.ctbQueue) ? window.ctbQueue : [];
  }

  function toggleQueue() {
    cq.open = !cq.open;
    try { localStorage.setItem(QUEUE_OPEN_KEY, cq.open ? '1' : '0'); } catch (e) { /* this visit only */ }
    renderQueue();
  }

  // Use the same live rows and insertion anchors as drag-and-drop. Closed
  // sessions stay in the stored queue so they can be restored later.
  function moveQueue(dir) {
    if (!state.session || cq.drag) return;
    var names = queueNames(), at = names.indexOf(state.session);
    if (dir && at === -1) {
      setStatus('처리 순서에 없습니다 · ' + keysLabel(SHORTCUT_BY_ID['queue-first']) + '로 맨 앞에 추가',
                'var(--con-muted)');
      return;
    }
    var to = dir ? at + dir : 0;
    if (to === at || to < 0 || (dir && to >= names.length)) {
      setStatus(to <= 0 ? '이미 맨 앞입니다' : '이미 맨 뒤입니다', 'var(--con-muted)');
      return;
    }
    var before = names[dir > 0 ? to + 1 : to] || null;
    setStatus('처리 순서 #' + (to + 1), 'var(--con-muted)');
    queueWrite(window.ctbQueueInsert, [state.session, before]);
  }

  /* Opening the panel takes height from the pane, and the pane reads its
   * own height to decide whether the reader is at the bottom. A reader who
   * was following must still be following afterwards, so the pane is put
   * back at the bottom and the end pill re-measured (fitViewport). */
  function keepTailFollowing(follow) {
    if (follow && el.tail) el.tail.scrollTop = el.tail.scrollHeight;
    fitViewport();
  }

  function renderQueue() {
    if (!el.queue) return;
    var names = queueNames();
    el.qCount.textContent = names.length ? String(names.length) : '';
    el.qToggle.setAttribute('aria-expanded', cq.open ? 'true' : 'false');
    el.qToggle.title = '처리 순서 ' + names.length + '개 — ' + (cq.open ? '접기' : '펼치기')
      + ' (' + keysLabel(SHORTCUT_BY_ID['queue-toggle']) + ')'
      + ' · 최우선 ' + keysLabel(SHORTCUT_BY_ID['queue-first'])
      + ' · 한 칸 이동 ' + keysLabel(SHORTCUT_BY_ID['queue-step']);
    var follow = state.pinned;
    var wasOpen = el.queue.style.display === 'flex';
    if (!cq.open) {
      el.queue.style.display = 'none';
      cq.painted = null;
      if (wasOpen) keepTailFollowing(follow);
      return;
    }
    /* Nothing rebuilt under a finger: a row replaced between pointerdown and
     * click loses the tap, and one replaced mid-drag loses the drag. */
    if (cq.drag) return;
    var map = catalogMap();
    var quadOf = window.ctbQuadOf || {};
    var queued = window.ctbQueueOf || {};
    var canWrite = typeof window.ctbQueueInsert === 'function';
    var dead = typeof window.ctbQueuePrune === 'function' ? (window.ctbQueueDead || 0) : 0;
    /* The board republishes on every update; rebuilding rows that did not
     * change would churn the DOM several times a second for nothing. */
    var key = JSON.stringify([names, names.map(function (n) {
      return [map[n] ? map[n].state : '', !!(map[n] && map[n].shell), quadOf[n] || ''];
    }), state.session, !!queued[state.session], canWrite, dead]);
    if (key === cq.painted && wasOpen) return;
    cq.painted = key;

    el.queue.textContent = '';
    names.forEach(function (name, i) {
      var item = map[name] || fallbackItem(name, 'unknown');
      var row = document.createElement('div');
      row.className = 'con-qrow';
      row.setAttribute('role', 'listitem');
      row.setAttribute('tabindex', '0');
      row.setAttribute('data-queue-open', name);
      row.setAttribute('data-rank-host', '');
      if (name === state.session) row.setAttribute('aria-current', 'true');
      row.title = name + ' · ' + stateText(item.state)
        + (quadOf[name] ? ' · ' + (QUAD_LABELS[quadOf[name]] || quadOf[name]) : '');
      var num = document.createElement('span');
      num.className = 'con-qnum ctb-rank';
      num.setAttribute('data-rank-name', name);
      if (i < RANK_TOP) num.setAttribute('data-rank', String(i + 1));
      num.textContent = String(i + 1);
      var ring = document.createElement('span');
      ring.className = 'con-qquad';
      ring.setAttribute('aria-hidden', 'true');
      ring.setAttribute('data-quad', quadOf[name] || '');
      var text = document.createElement('span');
      text.className = 'con-qname';
      text.textContent = item.branch ? item.label + ' ⎇' + item.branch : item.label;
      var x = document.createElement('button');
      x.type = 'button';
      x.className = 'con-qx';
      x.setAttribute('data-queue-x', name);
      x.setAttribute('aria-label', (item.label || name) + ' 처리 순서에서 빼기');
      x.title = '처리 순서에서 빼기';
      x.appendChild(icon('close', 14));
      var grip = document.createElement('span');
      grip.className = 'con-qgrip';
      grip.setAttribute('data-queue-grip', '');
      grip.setAttribute('aria-hidden', 'true');
      grip.textContent = '\u22ee\u22ee';
      grip.title = '길게 눌러 순서 바꾸기';
      row.appendChild(grip);
      row.appendChild(num);
      row.appendChild(ring);
      row.appendChild(agentTag(item));
      row.appendChild(text);
      row.appendChild(makeDot(item.state));
      row.appendChild(x);
      el.queue.appendChild(row);
    });
    if (!names.length) {
      var hint = document.createElement('span');
      hint.className = 'con-qhint';
      hint.textContent = '비어 있음 — 보드에서 카드를 끌어오거나 여기서 추가';
      el.queue.appendChild(hint);
    }
    var add = document.createElement('button');
    add.type = 'button';
    add.className = 'con-qadd';
    add.setAttribute('data-queue-add', '');
    add.textContent = '+ 현재 세션';
    var already = !!(state.session && queued[state.session]);
    add.disabled = !state.session || already || !canWrite;
    add.title = already ? '이미 처리 순서에 있습니다' : '지금 보고 있는 세션을 맨 뒤에 추가';
    el.queue.appendChild(add);
    /* A session just made is usually the one to deal with next, so it can go
     * straight to the front -- and one already queued further down is lifted
     * there. Only the one already first has nowhere to go. */
    var first = document.createElement('button');
    first.type = 'button';
    first.className = 'con-qadd';
    first.setAttribute('data-queue-add-first', '');
    first.textContent = '+ \ucd5c\uc6b0\uc120';
    var isFirst = !!(state.session && names[0] === state.session);
    first.disabled = !state.session || isFirst || !canWrite;
    first.title = isFirst ? '\uc774\ubbf8 \ub9e8 \uc55e\uc785\ub2c8\ub2e4'
      : (already ? '\uc9c0\uae08 \ubcf4\uace0 \uc788\ub294 \uc138\uc158\uc744 \ub9e8 \uc55e\uc73c\ub85c \uc62c\ub9ac\uae30'
                 : '\uc9c0\uae08 \ubcf4\uace0 \uc788\ub294 \uc138\uc158\uc744 \ub9e8 \uc55e\uc5d0 \ucd94\uac00');
    var queueFirst = SHORTCUT_BY_ID['queue-first'];
    first.title += ' (' + keysLabel(queueFirst) + ')';
    first.setAttribute('aria-keyshortcuts', queueFirst.aria);
    el.queue.appendChild(first);
    /* Closed sessions keep their place so a restore puts them back, which
     * also means nothing ever clears them; this does, on request. */
    if (dead) {
      var prune = document.createElement('button');
      prune.type = 'button';
      prune.className = 'con-qprune';
      prune.setAttribute('data-queue-prune', '');
      prune.textContent = '종료된 세션 ' + dead + '개 정리';
      prune.title = '닫힌 세션의 자리를 처리 순서에서 지웁니다';
      el.queue.appendChild(prune);
    }
    el.queue.style.display = 'flex';
    paintRanks();
    keepTailFollowing(follow);
  }

  /* A change asked from here: the board paints it at once and reconciles
   * behind it. The rail is rebuilt afterwards because its order starts with
   * the queue, and syncStrip deliberately never re-sorts. */
  function queueWrite(fn, args) {
    if (typeof fn !== 'function') {
      setStatus('이 화면에서는 처리 순서를 바꿀 수 없습니다', 'var(--con-err)');
      return;
    }
    var pending = fn.apply(null, args);
    renderStrip();
    Promise.resolve(pending).then(function (ok) {
      renderStrip();
      if (ok === false) setStatus('처리 순서를 바꾸지 못했습니다', 'var(--con-err)');
    }, function () {
      setStatus('처리 순서를 바꾸지 못했습니다', 'var(--con-err)');
    });
  }

  function openQueued(name) {
    if (name && name !== state.session) show(name, false);
  }

  /* Where a drop at (x, y) lands among the rows: the session it goes before
   * (null for the end), whether that is where the row already is, and where
   * the insertion line goes. Same geometry the board's panel uses
   * (ctbQueueSlotAt), read off the rows as drawn. */
  function queueDropTarget(x, y, dragged) {
    var rows = Array.prototype.slice.call(el.queue.querySelectorAll('[data-queue-open]'));
    var rects = rows.map(function (r) { return r.getBoundingClientRect(); });
    var own = -1;
    for (var k = 0; k < rows.length; k++) {
      if (rows[k].getAttribute('data-queue-open') === dragged) own = k;
    }
    var i = window.ctbQueueSlotAt(rects, x, y);
    if (i === own) i++;
    var at = i < rows.length ? i : rows.length - 1;
    var r = rects[at];
    var alone = !rects.some(function (o, j) { return j !== at && o.top < r.bottom && o.bottom > r.top; });
    return {
      before: i < rows.length ? rows[i].getAttribute('data-queue-open') : null,
      unchanged: own !== -1 && i === own + 1,
      rect: r, alone: alone, edge: i < rows.length ? 'start' : 'end',
    };
  }

  function paintQueueMarker(t) {
    if (!cq.marker) {
      cq.marker = document.createElement('div');
      cq.marker.setAttribute('data-con-queue-marker', '');
      cq.marker.style.cssText = 'position:fixed;pointer-events:none;z-index:72;border-radius:2px;'
        + 'background:var(--con-accent);';
      document.body.appendChild(cq.marker);
    }
    var m = cq.marker.style;
    if (!t || !t.rect) { m.display = 'none'; return; }
    var r = t.rect;
    /* Fixed to the page, so the panel's scroll does not clip it: a slot on
     * a row scrolled out of view is not drawn over what lies outside. */
    var pb = el.queue.getBoundingClientRect();
    if (r.bottom <= pb.top || r.top >= pb.bottom) { m.display = 'none'; return; }
    if (t.alone) {
      m.left = r.left + 'px'; m.width = r.width + 'px'; m.height = '3px';
      m.top = (t.edge === 'start' ? r.top - 3 : r.bottom) + 'px';
    } else {
      m.top = r.top + 'px'; m.height = r.height + 'px'; m.width = '3px';
      m.left = (t.edge === 'start' ? r.left - 3 : r.right) + 'px';
    }
    m.display = 'block';
  }

  /* The panel is a few rows tall on a phone (84px), so a row could only be
   * dragged as far as the rows already in view. Held near the panel's top or
   * bottom edge -- or past it -- the drag scrolls the panel that way, slowly
   * at the inner edge of the band and at full speed at or beyond the panel's
   * own edge, and keeps scrolling while the finger rests there.
   *
   * The band is thin: the panel is two lines of chips, and a wide band
   * would scroll the lower line out from under a finger aiming at it. A
   * finger well past the edge has left to abandon the drag (a drop outside
   * does nothing), so that stops scrolling too. */
  var QUEUE_SCROLL_MAX = 8;     /* px per frame, about 480px/s */
  var QUEUE_PAST = 48;          /* px beyond the edge that still scroll */

  function queueScrollStep(box, x, y) {
    if (x < box.left || x > box.right) return 0;
    var edge = Math.min(14, box.height * 0.15);
    if (y < box.top - QUEUE_PAST || y > box.bottom + QUEUE_PAST) return 0;
    var top = box.top + edge;
    var bottom = box.bottom - edge;
    var depth = y < top ? y - top : y > bottom ? y - bottom : 0;
    if (!depth) return 0;
    var f = Math.min(1, Math.abs(depth) / edge);
    return (depth < 0 ? -1 : 1) * Math.max(1, Math.round(QUEUE_SCROLL_MAX * f));
  }

  function stepQueueScroll() {
    cq.scrollRaf = 0;
    var d = cq.drag;
    if (!d || !d.active || !el.queue) return;
    var box = el.queue.getBoundingClientRect();
    var v = queueScrollStep(box, d.x, d.y);
    if (!v) return;
    var before = el.queue.scrollTop;
    el.queue.scrollTop = before + v;
    if (el.queue.scrollTop === before) return;     /* at the end: stop */
    /* Resting a finger at the edge is still dragging. */
    armQueueDragTimeout();
    var inside = d.x >= box.left && d.x <= box.right
      && d.y >= box.top && d.y <= box.bottom;
    paintQueueMarker(inside ? queueDropTarget(d.x, d.y, d.name) : null);
    cq.scrollRaf = requestAnimationFrame(stepQueueScroll);
  }

  function kickQueueScroll() {
    if (!cq.scrollRaf) cq.scrollRaf = requestAnimationFrame(stepQueueScroll);
  }

  function endQueueDrag() {
    var d = cq.drag;
    cq.drag = null;
    if (cq.scrollRaf) { cancelAnimationFrame(cq.scrollRaf); cq.scrollRaf = 0; }
    if (d && d.timer) clearTimeout(d.timer);
    if (d && d.idle) clearTimeout(d.idle);
    if (d && d.row) d.row.style.opacity = '';
    if (cq.ghost) { cq.ghost.remove(); cq.ghost = null; }
    if (cq.marker) cq.marker.style.display = 'none';
    if (d && d.type === 'touch' && d.row.releasePointerCapture) {
      try { d.row.releasePointerCapture(d.id); } catch (e) { /* already gone */ }
    }
    return d;
  }

  function startQueueDrag() {
    var d = cq.drag;
    if (!d) return;
    d.active = true;
    d.timer = null;
    var r = d.row.getBoundingClientRect();
    d.dx = d.x - r.left;
    d.dy = d.y - r.top;
    cq.ghost = d.row.cloneNode(true);
    cq.ghost.style.cssText += ';position:fixed;z-index:71;pointer-events:none;opacity:.9;'
      + 'width:' + r.width + 'px;left:' + r.left + 'px;top:' + r.top + 'px;'
      + 'box-shadow:0 8px 24px rgba(16,24,40,0.28);';
    /* Not inside #ctb-console its rules would not reach it; the sheet is
     * the one place they apply. */
    el.root.appendChild(cq.ghost);
    d.row.style.opacity = '.35';
    if (navigator.vibrate) navigator.vibrate(30);
    armQueueDragTimeout();
  }

  /* A drag nobody finishes -- the mouse let go outside the window, a
   * pointerup that never arrives -- must not leave a ghost on screen and
   * the panel refusing to repaint. Blur, Escape and ten quiet seconds all
   * end it the way the board's card drag ends, dropping nothing. */
  function cancelQueueDrag() {
    if (!cq.drag) return false;
    endQueueDrag();
    renderQueue();
    return true;
  }

  function armQueueDragTimeout() {
    var d = cq.drag;
    if (!d) return;
    if (d.idle) clearTimeout(d.idle);
    d.idle = setTimeout(cancelQueueDrag, 10000);
  }

  window.addEventListener('blur', cancelQueueDrag);
  /* Capture phase, and only while a drag is live: Escape otherwise closes
   * the console, and here it should only put the row back. */
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape' || !cq.drag || !cq.drag.active) return;
    e.preventDefault();
    e.stopPropagation();
    cancelQueueDrag();
  }, true);

  /* Rows reorder by drag: a mouse lifts after a few pixels, anywhere on the
   * row; a finger after a long press on the row's grip, the same timing the
   * board's cards use. The grip is touch-action:none, so the press survives
   * a small drift; the rest of the row is pan-y, so a swipe there scrolls
   * the panel. The touchmove listener below is a backstop that holds the
   * page still once a drag is live. Dropped outside the panel nothing happens -- on a
   * phone that is a slip of the thumb far more often than a decision, and
   * the cross is right there for removing. */
  function bindQueuePanel(panel) {
    panel.addEventListener('touchmove', function (e) {
      if (cq.drag && cq.drag.active) e.preventDefault();
    }, { passive: false });
    panel.addEventListener('pointerdown', function (e) {
      var row = e.target.closest('[data-queue-open]');
      if (!row || e.target.closest('[data-queue-x]')) return;
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      /* Without the board there is no queue to write and no geometry to
       * share; a tap still opens the session. */
      if (typeof window.ctbQueueSlotAt !== 'function') return;
      /* A finger lifts a row by its grip only: anywhere else on the row a
       * touch is a tap or the start of a scroll. */
      if (e.pointerType === 'touch' && !e.target.closest('[data-queue-grip]')) return;
      cq.drag = { name: row.getAttribute('data-queue-open'), row: row, id: e.pointerId,
                  type: e.pointerType, x0: e.clientX, y0: e.clientY, x: e.clientX, y: e.clientY,
                  active: false, timer: null };
      if (e.pointerType === 'touch') {
        if (row.setPointerCapture) {
          try { row.setPointerCapture(e.pointerId); } catch (err) { /* fine without */ }
        }
        cq.drag.timer = setTimeout(startQueueDrag, 450);
      }
      /* From the press, not from the lift: a button held down and never
       * moved still holds the panel's repaint off, and has to let go. */
      armQueueDragTimeout();
    });

    panel.addEventListener('click', function (e) {
      var x = e.target.closest('[data-queue-x]');
      if (x) {
        e.stopPropagation();
        queueWrite(window.ctbQueueRemove, [x.getAttribute('data-queue-x')]);
        return;
      }
      if (e.target.closest('[data-queue-prune]')) {
        e.stopPropagation();
        queueWrite(window.ctbQueuePrune, []);
        return;
      }
      if (e.target.closest('[data-queue-add]')) {
        e.stopPropagation();
        if (state.session) queueWrite(window.ctbQueueInsert, [state.session, null]);
        return;
      }
      if (e.target.closest('[data-queue-add-first]')) {
        e.stopPropagation();
        moveQueue(0);
        return;
      }
      var row = e.target.closest('[data-queue-open]');
      if (row) openQueued(row.getAttribute('data-queue-open'));
    });

    panel.addEventListener('keydown', function (e) {
      var row = e.target.closest && e.target.closest('[data-queue-open]');
      if (!row || e.target !== row || e.key !== 'Enter') return;
      e.preventDefault();
      e.stopPropagation();
      openQueued(row.getAttribute('data-queue-open'));
    });
  }

  document.addEventListener('pointermove', function (e) {
    var d = cq.drag;
    if (!d || e.pointerId !== d.id) return;
    d.x = e.clientX;
    d.y = e.clientY;
    var moved = Math.hypot(e.clientX - d.x0, e.clientY - d.y0);
    if (!d.active) {
      if (d.type === 'touch') {
        if (moved > 10) endQueueDrag();
        return;
      }
      if (moved < DRAG_SLOP) return;
      startQueueDrag();
    }
    e.preventDefault();
    armQueueDragTimeout();
    cq.ghost.style.left = (e.clientX - d.dx) + 'px';
    cq.ghost.style.top = (e.clientY - d.dy) + 'px';
    var box = el.queue.getBoundingClientRect();
    var inside = e.clientX >= box.left && e.clientX <= box.right
      && e.clientY >= box.top && e.clientY <= box.bottom;
    paintQueueMarker(inside ? queueDropTarget(e.clientX, e.clientY, d.name) : null);
    kickQueueScroll();
  }, { passive: false });

  document.addEventListener('pointerup', function (e) {
    var d = cq.drag;
    if (!d || e.pointerId !== d.id) return;
    if (!d.active) { endQueueDrag(); return; }
    var box = el.queue.getBoundingClientRect();
    var inside = e.clientX >= box.left && e.clientX <= box.right
      && e.clientY >= box.top && e.clientY <= box.bottom;
    var t = inside ? queueDropTarget(e.clientX, e.clientY, d.name) : null;
    endQueueDrag();
    /* The click that follows this pointerup belongs to the drag, not to a
     * tap on whatever row it ended over. */
    var swallow = function (ev) { ev.stopPropagation(); ev.preventDefault(); done(); };
    var done = function () { window.removeEventListener('click', swallow, true); clearTimeout(timer); };
    var timer = setTimeout(done, 300);
    window.addEventListener('click', swallow, true);
    if (t && !t.unchanged) queueWrite(window.ctbQueueInsert, [d.name, t.before]);
    else renderQueue();
  });

  document.addEventListener('pointercancel', function (e) {
    if (cq.drag && e.pointerId === cq.drag.id) { endQueueDrag(); renderQueue(); }
  });

  /* --- number shortcuts -------------------------------------------------- */

  /* Hold the accelerator and the first nine sessions -- grid order, which the
   * rail also follows -- are numbered 1..9; pressing the digit opens that one.
   * Works with the console open (numbers on the chips) and closed (numbers on
   * the dashboard cards), since the grid is where the choice is usually made.
   *
   * Platform convention decides the accelerator: Cmd on a Mac, Ctrl elsewhere,
   * with Alt (Option) as a fallback when the browser reserves Ctrl/Cmd+digit
   * for switching tabs. Match both "macOS" and "MacIntel".
   */
  var IS_MAC = /Mac|iPhone|iPad|iPod/i.test(
    (navigator.userAgentData && navigator.userAgentData.platform) ||
    navigator.platform || navigator.userAgent);
  /* Nine, not ten: Ctrl/Cmd+0 resets the browser zoom, which is how you undo an
   * accidental wheel-zoom. Taking it for a tenth session would cost more than
   * it gives. */
  var HINT_MAX = 9;

  /* acquireVsCodeApi exists only inside a VSCode webview. */
  var IS_VSCODE = typeof acquireVsCodeApi === 'function';

  function accelHeld(e) {
    return (IS_MAC ? e.metaKey : e.ctrlKey) || e.altKey;
  }

  function slotOf(e) {
    // Option+digit can produce a symbol. Use the physical number row first.
    if (/^Digit[1-9]$/.test(e.code)) return Number(e.code.slice(-1)) - 1;
    if (/^[1-9]$/.test(e.key)) return Number(e.key) - 1;
    return -1;
  }

  /* The number is drawn on the chip that already carries the name -- a separate
   * panel repeated every label for no gain. renderStrip() builds the badges
   * hidden and paintHints() is what reveals them, so a refresh landing mid-hold
   * does not drop them. */
  var accelDown = false;

  /* The list the numbers refer to, frozen while the accelerator is held.
   *
   * The grid re-sorts on every poll -- pinned first, then state, then how
   * recently the session moved -- so a session finishing its work is enough to
   * renumber everything below it. Read live, the map moved between seeing "3"
   * and pressing it, and the digit opened whatever had since taken the slot:
   * the numbers were unreliable exactly when the board was busy, which is when
   * they are wanted. Frozen at the moment the accelerator goes down, what is
   * on screen and what the digit does cannot disagree, and the badges stop
   * shuffling under a held finger. Released with the key. */
  var hintOrder = null;

  function hintsVisible() {
    return accelDown;
  }

  function inCatalog(name) {
    var list = sessionCatalog();
    for (var i = 0; i < list.length; i++) {
      if (list[i].name === name) return true;
    }
    return false;
  }

  function slotOfName(name) {
    if (!hintOrder) return -1;
    for (var i = 0; i < hintOrder.length; i++) {
      if (hintOrder[i].name === name) return i;
    }
    return -1;
  }

  function paintHints() {
    if (el.strip) {
      var badges = el.strip.querySelectorAll('[data-numhint]');
      for (var i = 0; i < badges.length; i++) {
        badges[i].style.display = accelDown ? 'inline-block' : 'none';
      }
    }
    paintGridHints();
  }

  /* The same numbers, on the dashboard's own cards, so the chord does not need
   * a console open first -- the grid is where you are when you decide which
   * session to go to. The badges are drawn onto the cards rather than built
   * into them: the grid re-renders its whole markup on every poll, and a badge
   * baked into that string would have to be threaded through a template that
   * knows nothing about a key being held. Drawn here they cost nothing when no
   * one is holding anything. */
  function clearGridHints() {
    var old = document.querySelectorAll('[data-ctb-gridhint]');
    for (var i = 0; i < old.length; i++) old[i].remove();
  }

  function paintGridHints() {
    clearGridHints();
    /* With the console open the strip carries the numbers, and the grid behind
     * it is not on screen anyway. */
    if (!accelDown || state.session) return;
    var list = hintOrder || sessionOrder();
    for (var i = 0; i < list.length && i < HINT_MAX; i++) {
      var card = cardFor(list[i].name);
      if (!card) continue;
      var b = document.createElement('b');
      b.setAttribute('data-ctb-gridhint', '');
      b.textContent = String(i + 1);
      /* Bottom-left, not beside the pin: up there it sat on the first letters
       * of the session name, which is the one thing you are reading when you
       * pick a number. Down here it covers a corner of the idle timer. */
      b.style.cssText = "position:absolute;bottom:6px;left:6px;z-index:7;" +
        "font-family:'JetBrains Mono',monospace;font-size:11px;font-weight:700;" +
        'color:var(--con-warn);padding:2px 7px;border-radius:7px;pointer-events:none;' +
        'background:var(--con-hint-bg);border:1px solid rgba(245,158,11,0.55);';
      card.appendChild(b);
    }
  }

  function cardFor(name) {
    var cards = document.querySelectorAll('[data-session-name]');
    for (var i = 0; i < cards.length; i++) {
      if (cards[i].getAttribute('data-session-name') === name) return cards[i];
    }
    return null;
  }

  /* A poll landing mid-hold rewrites the grid and takes the badges with it.
   * Repainting while the key is down is cheaper than watching the DOM. */
  var hintTimer = null;

  function showHints() {
    if (accelDown) return;
    accelDown = true;
    hintOrder = sessionOrder().slice();
    /* The rail is drawn when the console opens and not again on every poll,
     * so its badges carried the numbers of THAT moment's order while the
     * digits fired on the order frozen here. After a re-sort the "1" on the
     * chip and the session Ctrl+1 opened were different sessions. Redraw the
     * rail from the frozen order so the two cannot disagree. */
    renderStrip();
    paintHints();
    if (!hintTimer) hintTimer = setInterval(paintHints, 400);
  }

  function hideHints() {
    if (!accelDown) return;
    accelDown = false;
    hintOrder = null;
    if (hintTimer) { clearInterval(hintTimer); hintTimer = null; }
    /* Back to the live order, with the badges hidden. */
    renderStrip();
    paintHints();
  }

  function navigationBlocked() {
    return searchOpen() || sheetOpen() || findOpen() || helpOpen() || visOpen() ||
      quadMenuOpen() || !!document.querySelector('dialog[open]');
  }

  /* Session navigation is safe from a focused result, dock, or side panel.
   * Keep keysTaken() for actions that could send input to the terminal. */
  function sessionKey(e) {
    if (!e.ctrlKey && !e.metaKey && !e.altKey) return false;
    if (e.defaultPrevented || e.isComposing || e.keyCode === 229) return false;
    if (e.altKey && (e.ctrlKey || e.metaKey)) return false;
    if (navigationBlocked()) return false;
    if (state.session && el.results && e.altKey && !e.shiftKey && (e.code === 'Slash' || e.key === '/')) {
      hideHints();
      return e.repeat || el.results.findQuestions();
    }
    if (state.session && e.ctrlKey && !e.metaKey && el.results) {
      if (e.shiftKey && (e.code === 'Comma' || e.key === ',' || e.key === '<')) {
        hideHints();
        return e.repeat || el.results.toggleReader();
      }
      var period = e.code === 'Period' || e.key === '.' || (e.shiftKey && e.key === '>');
      var slash = e.code === 'Slash' || e.key === '/' || (e.shiftKey && e.key === '?');
      if (period || slash) {
        hideHints();
        if (e.repeat) return true;
        if (period) return el.results.toggleSection(e.shiftKey ? 'requests' : 'artifacts');
        if (e.shiftKey) return el.results.toggleSection('choices');
        return el.results.toggleQuestions();
      }
    }
    if (state.session && e.altKey && e.shiftKey && /^Arrow(Up|Left|Right)$/.test(e.key)) {
      hideHints();
      if (!e.repeat) moveQueue(e.key === 'ArrowUp' ? 0 : e.key === 'ArrowLeft' ? -1 : 1);
      return true;
    }
    // Option+digit can itself produce a bracket on some layouts.
    var accel = accelHeld(e);
    var slot = accel && !e.shiftKey ? slotOf(e) : -1;
    if (slot !== -1) return jumpToSlot(slot);
    if (panelKey(e)) return true;
    // Browsers may reserve Ctrl+Shift+Tab. Keep Alt+Shift+Backslash (₩) available.
    var backslash = e.code === 'Backslash' || e.key === '\\' || e.key === '|' || e.key === '₩';
    if (e.shiftKey && ((e.ctrlKey && !e.metaKey && e.key === 'Tab') || (e.altKey && backslash))) {
      if (!/^(codex|claude)_/.test(state.session) || isShellSession(state.session)) return false;
      if (!e.repeat) switchAgent(currentAgent() === 'codex' ? 'claude' : 'codex');
      return true;
    }
    if (e.key === 'Tab' && state.session && !e.shiftKey && !e.altKey) {
      bounceSession();
      return true;
    }
    var dir = e.code === 'BracketLeft' || e.key === '[' || e.key === '{' ? -1
            : e.code === 'BracketRight' || e.key === ']' || e.key === '}' ? 1 : 0;
    // Literal Control also on macOS. With Shift the brackets only ever step
    // through answers. While those load, or in the full terminal, they do nothing.
    if (dir && e.shiftKey) {
      if (!e.ctrlKey || e.metaKey) return false;
      if (state.session && el.results) el.results.stepAnswer(dir);
      hideHints();
      return true;
    }
    if (!accel) return false;
    if (e.key === 'Control' || e.key === 'Meta' || e.key === 'Alt') {
      showHints();
      return false;
    }
    if (dir) {
      walkSession(dir);
      return true;
    }
    if (backslash && !e.shiftKey) {
      jumpToFirstIdle();
      return true;
    }
    return false;
  }

  function jumpToSlot(slot) {
    var item = (hintOrder || sessionOrder())[slot];
    /* The snapshot is a moment old, and in that moment a session can end. Open
     * one that is gone and the console sits on a pane that will never answer,
     * which is a worse answer than none: the badge was pointing at something
     * that no longer exists. Checked against the full catalog, not the visible
     * list, so a filter typed mid-hold does not read as a disappearance. */
    if (item && hintOrder && !inCatalog(item.name)) item = null;
    hideHints();
    if (!item) return false;          /* fewer sessions than the digit pressed */
    /* In the VSCode webview, switching means bringing that session's terminal
     * up -- the page's own card click already does that, and the console is
     * read-only there because the webview's port proxy forwards only GET.
     * With a console already open the digit switches the console, as
     * everywhere else: that is the surface the user is looking at. */
    if (!state.session && IS_VSCODE && window.ctbFocusSession
        && window.ctbFocusSession(item.name)) return true;
    if (item.name !== state.session) show(item.name, true);
    return true;
  }

  document.addEventListener('keydown', function (e) {
    if (sessionKey(e)) e.preventDefault();
  });

  /* Ctrl/Cmd+[ walks UP the rail one session at a time and Ctrl/Cmd+] walks
   * DOWN, from wherever the open one sits, wrapping at either end.
   *
   * The digits are for jumping to a session you can see; this is for working
   * through them. The board sorts what needs attention to the top, so with
   * nothing open the up-walk starts at the end of the rail and the down-walk
   * at its head.
   *
   * The order is the same frozen snapshot the digits use, and this handler
   * deliberately does NOT release it: holding the accelerator and pressing
   * the bracket repeatedly walks one list, instead of re-deriving the
   * numbering from a board that re-sorts under every step.
   *
   * Alt is bound as well: Cmd+[ and Cmd+] are history back/forward on a Mac
   * and a browser may take them before the page does. */
  function stepSession(dir) {
    var list = hintOrder || sessionOrder();
    var n = list.length;
    if (!n) return null;
    var here = -1;
    for (var i = 0; i < n; i++) {
      if (list[i].name === state.session) { here = i; break; }
    }
    /* Nothing open: the walk begins at the far end of its direction. */
    var idx = here === -1 ? (dir < 0 ? n : -1) : here;
    var next = (idx + dir + n) % n;
    return next === here ? null : list[next];
  }

  /* Page the tail by a screenful, for a keyboard on an iPad or a phone where
   * scrolling otherwise means putting a hand on the glass.
   *
   * The step is measured, not assumed: clientHeight is what this device is
   * actually showing, and dividing it by the computed line height gives the
   * lines on screen. One of them is kept as overlap -- the line you finish on
   * is the line you start the next screen with -- which is what a terminal's
   * own PgUp does and what stops a reader losing their place. A pane too
   * short to hold two lines still moves by one rather than not at all.
   *
   * Nothing here touches focus: the caret stays in the box, so a page-up
   * mid-sentence costs nothing to come back from. -> did it move. */
  function pageTail(dir) {
    var tail = el.tail;
    if (!tail) return false;
    var cs = window.getComputedStyle(tail);
    var lh = parseFloat(cs.lineHeight);
    if (!(lh > 0)) lh = (parseFloat(cs.fontSize) || 12) * 1.5;
    var visible = Math.floor(tail.clientHeight / lh);
    var step = Math.max(1, visible - 1) * lh;
    var max = Math.max(0, tail.scrollHeight - tail.clientHeight);
    var from = tail.scrollTop;
    var to = Math.max(0, Math.min(max, from + dir * step));
    if (Math.abs(to - from) < 1) return false;
    tail.scrollTop = to;
    return true;
  }

  /* Cmd/Ctrl+Shift+Up / Down page the terminal output. */
  document.addEventListener('keydown', function (e) {
    if (!state.session || e.defaultPrevented || keysTaken()) return;
    if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
    if (e.isComposing || e.keyCode === 229) return;
    if (!accelHeld(e) || !e.shiftKey) return;
    e.preventDefault();
    var dir = e.key === 'ArrowUp' ? -1 : 1;
    if (pageTail(dir)) {
      /* The tail's own scroll handler has already recorded whether this
       * landed at the bottom, so following resumes by itself down there. */
      setStatus(dir < 0 ? '\u2191 \ud55c \ud654\uba74' : '\u2193 \ud55c \ud654\uba74', 'var(--con-muted)');
    } else {
      setStatus(dir < 0 ? '\ub9e8 \uc704' : '\ub9e8 \uc544\ub798 \u00b7 \uc790\ub3d9 \ub530\ub77c\uac00\uae30', 'var(--con-muted)');
    }
  });

  /* One step along the rail: the bracket keys and the input row's ‹ ›. */
  function walkSession(dir) {
    var item = stepSession(dir);
    if (!item || (hintOrder && !inCatalog(item.name))) return;
    if (item.name === state.session) return;
    /* Closed console in the VSCode webview: the same rule the digits follow --
     * bring that session's terminal up, since the console there is read-only. */
    if (!state.session && IS_VSCODE && window.ctbFocusSession
        && window.ctbFocusSession(item.name)) return;
    show(item.name, true);
  }

  /* Sessions this console has just sent something to, by name, each holding
   * the timer that lets it go.
   *
   * A send makes a session busy, but the board does not hear of it until its
   * next poll (two seconds on the server, longer through the board), and
   * until then the session still reads idle. Send, then 다음, was landing
   * straight back on the session just sent to -- or saying it was already
   * there. Marked locally, the jump counts it as busy at once.
   *
   * Private to this file: not written into the board's state or its order.
   * The chip must not move under the thumb that just pressed 전송; it stays
   * where it is until the board itself says busy, which is a few seconds.
   *
   * Let go on the first of: the send refused (nothing went in), the board
   * reporting the session busy (the real signal has arrived, and the next
   * idle it reports means the work is done), or the timeout -- a slash
   * command can finish without the session ever reading working. */
  var JUST_SENT_MS = 8000;
  var justSent = {};

  /* Set when the send starts, not when it is answered: the next tap often
   * comes while the request is still in flight. */
  var ANSWER_KEY_RE = /^(?:[yYnN1-9]|Enter)$/;   /* not Space: in a multi-select menu it only toggles */

  function markJustSent(name) {
    if (!name) return;
    if (justSent[name]) clearTimeout(justSent[name]);
    justSent[name] = setTimeout(function () { clearJustSent(name); }, JUST_SENT_MS);
    /* Nothing on the board changed, so no board event will repaint. */
    paintJumpKeys();
  }

  function clearJustSent(name) {
    if (!justSent[name]) return;
    clearTimeout(justSent[name]);
    delete justSent[name];
    paintJumpKeys();
  }

  /* Run on every board publication. A session that has gone is let go too:
   * nothing is left to skip. */
  function settleJustSent() {
    var map = catalogMap();
    for (var name in justSent) {
      var live = map[name];
      if (!live || isBusyItem(live)) clearJustSent(name);
    }
  }

  /* Reads live state from the catalogue rather than trusting the item the
   * walk list is carrying, so a session that just went busy drops out of
   * the candidates immediately, not a poll later. */
  function notBusyPredicate() {
    var map = catalogMap();
    return function (it) {
      if (justSent[it.name]) return false;
      var live = map[it.name];
      return !isBusyItem(live || it);
    };
  }

  /* The leftmost chip on the rail that is not `working` -- the one state the
   * user does not have to act on. Not a walk: stepping on through the idle
   * ones is what [ and ] already do, so this always lands on the same chip
   * until its state changes. Same list [ and ] walk, so "leftmost" is the
   * rail's own order. */
  function firstIdle() {
    /* While the accelerator is held the frozen list is the truth, states
     * and all: judged by live state instead, a chip in the frozen working
     * block that went idle mid-hold would win over queue #1 behind it. */
    if (hintOrder) {
      for (var k = 0; k < hintOrder.length; k++) {
        var it = hintOrder[k];
        if (!isBusyItem(it) && !justSent[it.name] && inCatalog(it.name)) return it;
      }
      return null;
    }
    var list = sessionOrder();
    var ok = notBusyPredicate();
    for (var i = 0; i < list.length; i++) {
      if (ok(list[i])) return list[i];
    }
    return null;
  }

  /* Behind Ctrl/Cmd+Backslash and its two button mirrors: con-rail-skip,
   * built alongside railHome, and con-next beside 전송. */
  function jumpToFirstIdle() {
    var item = firstIdle();
    if (!item) {
      setStatus('유휴 세션 없음', 'var(--con-muted)');
      return;
    }
    if (item.name === state.session) {
      setStatus('이미 가장 앞 유휴 세션', 'var(--con-muted)');
      return;
    }
    if (!state.session && IS_VSCODE && window.ctbFocusSession
        && window.ctbFocusSession(item.name)) return;
    /* show() parks what is in the box as the left session's draft. Said out
     * loud: 다음 sits right beside 전송, and a thumb that meant one and hit
     * the other would otherwise leave a prompt unsent with no sign of it. */
    var left = state.session;
    var parked = left && el.input && el.input.value.trim() ? left : null;
    show(item.name, true);
    if (parked) setStatus('초안 보관됨 · ' + parked.replace(/^(?:claude|codex)[_-]/, '') +
      ' · ' + agentLabel({name:parked}), 'var(--con-warn)');
  }

  /* The jump as a button. One factory for railSkip and 다음 so the two say
   * and do exactly the same thing; each caller styles its own. */
  function makeJumpKey(size) {
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.appendChild(icon('next', size));
    btn.title = '가장 앞 유휴 세션으로 (' + (IS_MAC ? '⌘' : 'Ctrl') + '+\\)';
    btn.setAttribute('aria-label', '작업중이 아닌 가장 앞 세션으로 이동');
    btn.addEventListener('click', jumpToFirstIdle);
    return btn;
  }

  /* The board's copy, beside 세션 검색: the same jump from the board itself,
   * for a phone with no Ctrl to press. Opens the console on that session.
   * Delegated: this file loads in <head>, before the button exists. */
  document.addEventListener('click', function (e) {
    if (e.target && e.target.closest && e.target.closest('#btn-next-idle')) jumpToFirstIdle();
  });

  /* Ctrl+` -- the 처리 순서 panel, open and shut, which is toggled often
   * enough to want a key. On `code`: Option+` on a Mac is a dead key whose
   * `key` is 'Dead', and a Korean layout may report something else. */
  function panelKey(e) {
    if (!state.session || (e.code !== 'Backquote' && e.key !== '`' && e.key !== '~')) return false;
    // Shift controls the side panel, including when focus is inside it.
    if (e.shiftKey) {
      if (e.metaKey || e.ctrlKey === e.altKey || !el.results) return false;
      return e.repeat || el.results.togglePanel(true);
    }
    if (!accelHeld(e)) return false;
    if (!e.repeat) toggleQueue();
    return true;
  }

  /* Ctrl/Cmd+; and Ctrl/Cmd+' -- the "이전 요청" and "끝으로" pills, from the
   * keyboard. Neighbours on the home row: back on the left, end on the right.
   * Bound on `code` like Backslash, `key` as the fallback. */
  document.addEventListener('keydown', function (e) {
    if (!state.session || keysTaken(true)) return;
    var back = e.code === 'Semicolon' || e.key === ';' || e.key === ':';
    var end = e.code === 'Quote' || e.key === "'" || e.key === '"';
    if (!back && !end) return;
    if (e.isComposing || e.keyCode === 229) return;
    if (!accelHeld(e)) return;
    e.preventDefault();
    if (back) gotoPrevPrompt();
    else resumeLive();
  });

  /* Ctrl/Cmd+Q closes the open session the way the trash does, and as fast as
   * a browser closes a tab: when the same git checks the trash runs say it is
   * safe (clean tree, pushed, and a worktree merged), the session is gone
   * with no dialog and the console moves to the neighbour on the rail. When
   * they do not, see closeStep: a plain session closes anyway, a worktree
   * needs a second press.
   *
   * Ctrl/Cmd+Shift+Q brings back the last closed session, one per press,
   * newest first, the way a browser reopens closed tabs. The server kept its
   * directory when it was closed and starts Claude there again; with a
   * transcript in that directory it resumes the conversation.
   *
   * Alt is bound too: Cmd+Q on a Mac and Ctrl+Q in Firefox on Linux quit the
   * browser before the page sees them. */
  var closing = false;

  function neighbourAfterClose(list, name) {
    for (var i = 0; i < list.length; i++) {
      if (list[i].name === name) return list[i + 1] || list[i - 1] || null;
    }
    return null;
  }

  function dropFromOrders(name) {
    startingShells.delete(name);
    var keep = function (it) { return it.name !== name; };
    if (Array.isArray(window.ctbSessionOrder)) window.ctbSessionOrder = window.ctbSessionOrder.filter(keep);
    if (Array.isArray(window.ctbSessionAll)) window.ctbSessionAll = window.ctbSessionAll.filter(keep);
    if (Array.isArray(state.order)) state.order = state.order.filter(keep);
  }

  /* What a delete answer means for the close. A blocked plain session is
   * closed anyway: deleting it only ends tmux, its files and commits stay on
   * disk, and Shift+Q brings it back -- the reasons ride along on the status
   * line instead of stopping the close. A blocked worktree is different, a
   * force moves its directory and branch to the repo's trash -- restorable,
   * but gone from where it was and purged after 7 days -- so the first press
   * only arms and a second press within FORCE_ARM_MS forces it. A forced
   * request that is still refused is an error, never another retry. */
  var FORCE_ARM_MS = 3000;
  var forceArm = null;
  var ignoreTrashUntil = 0;

  function paintTrash() {
    if (!el.trash) return;
    var ready = forceArm && forceArm.button && forceArm.name === state.session;
    var label = ready ? (forceArm.worktree ? '워크트리를 휴지통으로 이동' : '현재 세션 강제 종료')
                      : '현재 세션 종료';
    el.trash.disabled = closing;
    el.trash.toggleAttribute('data-armed', !!ready);
    el.trash.setAttribute('aria-label', label);
    el.trash.title = label + (ready ? ' · 3초 안에 다시 누르세요' : ' · 종료가 보류되면 한 번 더 눌러 강제 종료');
  }

  function clearCloseArm() {
    if (forceArm) {
      clearTimeout(forceArm.timer);
      if (el.status && el.status.textContent === forceArm.message) setStatus('');
      forceArm = null;
    }
    paintTrash();
  }

  function closeStep(r, forced, fromButton) {
    if (r.status === 200 && r.body.status === 'deleted') return 'deleted';
    var check = r.body.check;
    if (r.status !== 409 || r.body.status !== 'blocked' || !check ||
        typeof check.is_worktree !== 'boolean') return 'error';
    if (fromButton) return forced ? 'error' : 'arm';
    if (check.is_worktree) return 'arm';
    return forced ? 'error' : 'force';
  }

  /* allowWorktree=false on the automatic retry: it forces because the first
   * answer said "not a worktree", and the server checks again -- if that check
   * finds a worktree after all, the force does not apply to it. */
  function postDelete(name, force, allowWorktree) {
    return window.ctbControl.send('/api/sessions/' + encodeURIComponent(name) + '/delete', {
      method: 'POST',
      body: JSON.stringify({ force: force, allow_worktree: allowWorktree }),
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (body) {
        return { status: res.status, body: body };
      });
    });
  }

  function closeSession(fromButton) {
    if (!state.session || closing || state.busy) return;
    // A double click on a clean session must not also delete its neighbour.
    if (fromButton && Date.now() < ignoreTrashUntil) return;
    var name = state.session, origin = visit;
    var forced = !!(forceArm && forceArm.button === !!fromButton &&
      forceArm.name === name && Date.now() < forceArm.until);
    var allowWorktree = !forced || forceArm.worktree;
    var reasons = [];
    closing = true;
    clearCloseArm();
    setStatus('닫는 중…', 'var(--con-muted)');
    function settle(r, wasForced) {
      // Keyboard users retain the single-key close for a plain session.
      // A button click must never escalate to force by itself.
      var step = closeStep(r, wasForced, fromButton);
      if (step === 'force') {
        reasons = (r.body.check && r.body.check.reasons) || [];
        return postDelete(name, true, false).then(function (r2) { return settle(r2, true); });
      }
      closing = false;
      paintTrash();
      if (step === 'deleted') {
        if (fromButton) ignoreTrashUntil = Date.now() + 650;
        var next = neighbourAfterClose(sessionOrder(), name);
        dropFromOrders(name);
        delete state.drafts[name];
        saveDrafts();
        if (state.session !== name) return;
        if (next) show(next.name, true); else hide();
        if (state.prev === name) state.prev = null;
        if (reasons.length) {
          setStatus('닫음 · ' + name + ' · ' + reasons.join(' · ') + ' · 복원은 '
            + (IS_MAC ? 'Option' : 'Alt') + '+Shift+Q', 'var(--con-warn)');
        }
        return;
      }
      if (state.session !== name || visit !== origin) return;
      if (step === 'arm') {
        var why = (r.body.check && r.body.check.reasons) || [];
        var worktree = !!r.body.check.is_worktree;
        var action = worktree ? '워크트리를 휴지통으로 이동 (7일간 '
          + (IS_MAC ? 'Option' : 'Alt') + '+Shift+Q로 복원)' : '세션 강제 종료';
        var message = '종료 보류 · ' + (why.join(' · ') || name) + ' · 3초 안에 '
          + (fromButton ? '휴지통을 ' : '') + '다시 누르면 ' + action;
        forceArm = { name: name, button: !!fromButton, worktree: worktree, message: message,
          until: Date.now() + FORCE_ARM_MS, timer: setTimeout(clearCloseArm, FORCE_ARM_MS) };
        paintTrash();
        setStatus(message, 'var(--con-warn)');
      } else if (r.status === 200) {
        setStatus('닫기 실패 · ' + (r.body.error || r.body.status || ''), 'var(--con-err)');
      } else {
        setStatus('닫기 실패 (' + r.status + ')', 'var(--con-err)');
      }
    }
    postDelete(name, forced, allowWorktree).then(function (r) { return settle(r, forced); }).catch(function () {
      closing = false;
      paintTrash();
      if (state.session === name) setStatus('닫기 실패 · 네트워크', 'var(--con-err)');
    });
  }

  function restoreSession() {
    if (closing) return;
    closing = true;
    setStatus('복원 중…', 'var(--con-muted)');
    window.ctbControl.send('/api/sessions/restore', { method: 'POST', body: '{}' })
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (body) {
          return { status: res.status, body: body };
        });
      }).then(function (r) {
        closing = false;
        if (r.status === 200 && r.body.session) {
          if (r.body.shell) openShell(r.body.session, true);
          else show(r.body.session, true);
          setStatus('복원됨 · ' + r.body.session, 'var(--con-ok)');
        } else if (r.status === 404) {
          setStatus('복원할 세션이 없습니다', 'var(--con-warn)');
        } else {
          setStatus('복원 실패 (' + r.status + ')' + (r.body.detail ? ' · ' + r.body.detail : ''), 'var(--con-err)');
        }
      }).catch(function () {
        closing = false;
        setStatus('복원 실패 · 네트워크', 'var(--con-err)');
      });
  }

  document.addEventListener('keydown', function (e) {
    if (keysTaken()) return;
    if (e.code !== 'KeyQ' && String(e.key).toLowerCase() !== 'q') return;
    if (!accelHeld(e)) return;
    /* Restore works with the console closed as well; closing needs one open. */
    if (!e.shiftKey && !state.session) return;
    e.preventDefault();
    if (e.repeat || e.isComposing || e.keyCode === 229) return;
    if (e.shiftKey) restoreSession(); else closeSession();
  });

  /* Ctrl/Cmd+Tab bounces between the last two sessions. Browser tabs usually
   * reserve this chord, so it mainly reaches the installed app and VSCode. */
  function bounceSession() {
    if (state.prev && state.prev !== state.session) show(state.prev, true);
  }

  /* Shift+Tab sends a Tab to the pane from anywhere in the sheet, the prompt
   * box included -- one key that means the same thing wherever the caret is.
   * It used to be left alone in the box as the way to reach the sheet's own
   * buttons by keyboard; that path is given up on purpose. The keys those
   * buttons send are all on the pad or on a chord already, and the number
   * shortcuts and the search land in the box, which is where typing goes. */
  document.addEventListener('keydown', function (e) {
    if (!state.session || keysTaken() || e.key !== 'Tab' || !e.shiftKey) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.isComposing || e.keyCode === 229) return;   /* the IME's key, not ours */
    e.preventDefault();
    sendKey('Tab', 'Shift+Tab');
  });

  /* Shift+Escape sends Escape to the session, for the same reason Shift+Tab
   * sends Tab: plain Escape over the console is the sheet's own (close the
   * find bar, drop a selection, close the console), and Escape is the key
   * that interrupts Claude Code. The shifted one is unambiguous everywhere --
   * the box included -- so it needs no rule about where the caret is. */
  document.addEventListener('keydown', function (e) {
    if (!state.session || keysTaken() || e.key !== 'Escape' || !e.shiftKey) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.isComposing || e.keyCode === 229) return;
    /* Held down the OS repeats this, and every repeat is an interrupt sent to
     * a live session. One press, one Escape. */
    if (e.repeat) return;
    e.preventDefault();
    sendKey('Escape', 'Shift+Esc');
  });

  /* --- one-shot key send ------------------------------------------------- */

  /* The key pad answers a prompt with a tap. From a keyboard there was no way
   * to do the same without reaching for it, and every obvious chord family is
   * spoken for: Ctrl+Alt IS AltGr on most European layouts (it is how @ and €
   * are typed), it is VoiceOver's modifier on a Mac, and the desktop takes
   * Ctrl+Alt+Tab, Ctrl+Alt+arrows and Ctrl+Alt+Escape before a page sees them.
   *
   * So the modifier goes on the FIRST key only. Ctrl+, arms, the next
   * plain key is sent to the session, and the arming ends there. The second
   * keystroke carries no modifier at all, which is why the whole set works --
   * y n 1-9, the arrows, Tab, Enter, Escape, Backspace -- with nothing at the
   * OS or browser layer wanting any of it.
   *
   * An armed console that says nothing would be a trap: the next key leaves
   * for a live session. It is on the status line the whole time, it gives up
   * after ten seconds, and it gives up if the window loses focus. */
  var SEND_KEYS = {
    y: 'y', Y: 'Y', n: 'n', N: 'N',
    ArrowUp: 'Up', ArrowDown: 'Down', ArrowLeft: 'Left', ArrowRight: 'Right',
    Backspace: 'BSpace', Tab: 'Tab', Enter: 'Enter', Escape: 'Escape',
    ' ': 'Space', Spacebar: 'Space',
  };

  function sendKeyName(key) {
    if (key >= '1' && key <= '9') return key;
    return SEND_KEYS[key] || null;
  }

  var armed = false;
  var armTimer = null;
  var ARM_MS = 10000;

  function armSend() {
    disarmSend(true);
    armed = true;
    armTimer = setTimeout(function () { disarmSend(false, '\ud0a4 \uc804\uc1a1 \ucde8\uc18c\ub428'); }, ARM_MS);
    setStatus('\ub2e4\uc74c \ud55c \ud0a4\ub97c \uc138\uc158\uc73c\ub85c \ubcf4\ub0c5\ub2c8\ub2e4 \u00b7 \ucde8\uc18c\ub294 \ub2e4\uc2dc '
      + keysLabel(SHORTCUT_BY_ID['arm-send']), 'var(--con-warn)');
  }

  function disarmSend(quiet, why) {
    if (armTimer) clearTimeout(armTimer);
    armTimer = null;
    if (!armed) return;
    armed = false;
    if (!quiet) setStatus(why || '', why ? 'var(--con-muted)' : '');
  }

  function sendArmed() { return armed; }

  function isArmChord(e) {
    return (e.key === ',' || e.code === 'Comma') && e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey;
  }

  document.addEventListener('keydown', function (e) {
    if (!state.session || !isArmChord(e) || e.defaultPrevented || keysTaken() || navigationBlocked()) return;
    if (e.isComposing || e.keyCode === 229 || e.repeat) return;
    e.preventDefault();
    /* A toggle: the same chord is how you change your mind, since Escape is
     * one of the keys the mode exists to send. */
    if (armed) { disarmSend(false, '\ud0a4 \uc804\uc1a1 \ucde8\uc18c\ub428'); return; }
    armSend();
  });

  /* Capture phase, on the window, because this has to win against handlers
   * that are already bound to these exact keys and do not check whether the
   * event was cancelled -- the prompt box submits on Enter and sends a Tab of
   * its own, the digits switch session, Escape closes the sheet. Stopping the
   * event dead here is the only thing they all respect. */
  window.addEventListener('keydown', function (e) {
    if (!armed) return;
    if (e.isComposing || e.keyCode === 229) return;   /* the IME's key */
    /* The modifier of a chord arrives as its own keydown; holding Shift to
     * reach a key is not a decision to cancel. */
    if (e.key === 'Shift' || e.key === 'Control' || e.key === 'Alt'
        || e.key === 'Meta' || e.key === 'CapsLock') return;
    /* A chord is not a key to send -- the reader has moved on to something
     * else. Stand down and let it through untouched. The one exception is the
     * arming chord itself: standing down here and letting it reach the
     * handler below would re-arm on the same press, and the toggle would
     * never turn anything off. */
    if (e.ctrlKey || e.metaKey || e.altKey) {
      if (!isArmChord(e)) disarmSend(false);
      return;
    }
    if (e.repeat) { e.preventDefault(); return; }

    var name = sendKeyName(e.key);
    e.preventDefault();
    e.stopImmediatePropagation();
    disarmSend(true);
    if (!name) {
      setStatus('\ubcf4\ub0bc \uc218 \uc5c6\ub294 \ud0a4\uc785\ub2c8\ub2e4 \u2014 \ucde8\uc18c\ub428', 'var(--con-warn)');
      return;
    }
    sendKey(name, keysLabel(SHORTCUT_BY_ID['arm-send']) + ' \u2192 ' + name);
  }, true);

  /* Alt-tabbing away with the console armed would leave the next key typed on
   * the way back going to a session nobody was looking at. */
  window.addEventListener('blur', function () { disarmSend(false, ''); });

  document.addEventListener('keyup', function (e) {
    if (!hintsVisible()) return;
    if (e.key === 'Control' || e.key === 'Meta' || e.key === 'Alt') hideHints();
  });

  /* Alt-tabbing away leaves the modifier "held" forever otherwise. */
  window.addEventListener('blur', hideHints);

  /* --- session search (Ctrl/Cmd+F) --------------------------------------- */

  /* The chips and the 1..9 digits both assume you can see the session you
   * want. With ~70 of them you usually cannot: the rail is a long scroll and
   * the tenth session onward has no shortcut at all. Ctrl+F is the key every
   * hand already reaches for to find something on a screen -- here it searches
   * the session list rather than the pane text, which is the thing you
   * actually want to jump to. Only while the console is open, so the browser's
   * own find still works on the dashboard grid.
   *
   * Matching is substring-first over the label, then the branch and full name,
   * and only then a subsequence ('cops' -> 'claude-ops') so a rough guess still
   * lands. Ranked, never filtered to nothing that a substring would have found.
   */

  /* Pure, so it can be tested without a DOM. */
  function matchSessions(list, query) {
    var q = String(query || '').trim().toLowerCase();
    if (q.indexOf('cxa:') === 0) {
      list = list.filter(cxaLabel);
      q = q.slice(4).trimStart();
    }
    var agent = /^(codex|claude|bash)(?:\s+|:\s*)/.exec(q);
    if (agent) {
      list = list.filter(function (item) { return agentLabel(item).toLowerCase() === agent[1]; });
      q = q.slice(agent[0].length);
    }
    if (!q) return list.slice();
    var scored = [];
    list.forEach(function (item, index) {
      /* Only strip an agent prefix from a raw tmux name. A genuine
       * project label such as claude-ops keeps its whole name. */
      var name = String(item.name || '').toLowerCase().replace(/^(?:claude|codex)[_-]/, '');
      var label = (item.label
        ? String(item.label)
        : name).toLowerCase();
      var branch = String(item.branch || '').toLowerCase();
      /* What the session is working on -- the board's own description of it
       * and the last prompt it was given. The board's search box read these
       * too, and it is gone; a search that can only match the name cannot
       * find "the one where I was fixing the parser" the way that box could.
       * Scored below the name so a name match always wins the top row. */
      var work = String(item.hay || '').toLowerCase();
      var score = -1;
      if (label.indexOf(q) === 0) score = 0;
      else if (label.indexOf(q) !== -1) score = 1;
      else if (branch.indexOf(q) !== -1 || name.indexOf(q) !== -1) score = 2;
      else if (isSubsequence(q, label + ' ' + branch)) score = 3;
      else if (work.indexOf(q) !== -1) score = 4;
      if (score !== -1) scored.push({ item: item, score: score, index: index });
    });
    scored.sort(function (a, b) {
      return a.score - b.score || a.index - b.index;
    });
    return scored.map(function (s) { return s.item; });
  }

  function isSubsequence(needle, hay) {
    var i = 0;
    for (var j = 0; j < hay.length && i < needle.length; j++) {
      if (hay.charAt(j) === needle.charAt(i)) i++;
    }
    return i === needle.length;
  }

  /* `catalog` is a snapshot taken when the palette opens, and `sel` is a
   * session NAME rather than a row index.
   *
   * Both exist for the same reason. The list used to be rebuilt from the
   * live catalogue on every keystroke AND every arrow press, with the
   * selection kept as a number. The catalogue is sorted by pin, then state,
   * then recency -- so a session changing state re-sorts it -- and the
   * number pointed at whatever had landed in that slot by the time Enter was
   * pressed. Arrow down, a session finishes, press Enter, open a session you
   * were not looking at. Freezing membership and order for the few seconds
   * the palette is up, and naming the selection, removes the race; states
   * are still kept current in place (see syncPalette). */
  var search = { root: null, input: null, list: null, note: null, hits: [],
                 cursor: 0, catalog: null, sel: null, opener: null,
                 openerEl: null };

  function searchOpen() {
    return !!(search.root && search.root.style.display !== 'none');
  }

  function buildSearch() {
    if (search.root) return;
    /* The dots and the state words are styled by the console's stylesheet,
     * which used to be installed only when a console was built. Opened from
     * the board before any console existed, the palette's dots were empty
     * spans with no size at all -- the state signal simply was not there on
     * first use, which is the one use a new surface gets judged on. */
    injectStyle();

    var root = document.createElement('div');
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-label', '\uc138\uc158 \uac80\uc0c9');
    root.style.cssText = [
      'position:fixed', 'left:0', 'right:0', 'top:0', 'bottom:0', 'z-index:80',
      'display:none', 'flex-direction:column', 'align-items:center',
      'padding:calc(48px + env(safe-area-inset-top)) 12px 12px',
      'background:var(--con-overlay)',
      '-webkit-backdrop-filter:blur(3px)', 'backdrop-filter:blur(3px)',
    ].join(';');
    /* A click on the dimmed area closes, the way every palette does. */
    root.addEventListener('mousedown', function (e) {
      if (e.target === root) closeSearch();
    });

    var box = document.createElement('div');
    box.style.cssText = [
      'width:100%', 'max-width:520px', 'display:flex', 'flex-direction:column',
      'min-height:0', 'border-radius:12px', 'overflow:hidden',
      'background:var(--con-sheet)', 'border:1px solid var(--con-line)',
      'box-shadow:var(--con-shadow)',
    ].join(';');

    var input = document.createElement('input');
    input.type = 'text';
    input.setAttribute('aria-label', '\uc138\uc158 \uc774\ub984 \uac80\uc0c9');
    /* The highlight moves with the arrow keys but focus never leaves this
     * box, so without the combobox relationship there is nothing to announce
     * -- the selected row exists only as a colour. */
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-expanded', 'true');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-controls', 'ctb-search-list');
    input.placeholder = '세션 검색';
    input.title = '세션 검색 · codex:세션명 / claude:세션명 / bash:세션명 · 계정 전환 전 시작한 세션 cxa:';
    input.style.cssText = [
      'width:100%', 'box-sizing:border-box', 'padding:12px 14px',
      'background:var(--con-well)', 'color:var(--con-text)', 'border:0',
      'border-bottom:1px solid var(--con-line)', 'outline:none',
      /* 16px keeps iOS from zooming the page in on focus. */
      'font-size:16px', "font-family:'JetBrains Mono',monospace",
    ].join(';');
    /* A new query re-ranks the list, so the selection goes to its new top.
     * Holding the old name here left the highlight on whatever the previous
     * letter had ranked first, wherever it had sunk to. */
    input.addEventListener('input', function () {
      searchNote('');
      search.sel = null;
      renderResults();
    });
    input.addEventListener('keydown', onSearchKey);

    var list = document.createElement('div');
    list.id = 'ctb-search-list';
    list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', '\uac80\uc0c9 \uacb0\uacfc');
    list.style.cssText =
      'overflow-y:auto;overscroll-behavior:contain;' +
      'max-height:min(52vh,420px);-webkit-overflow-scrolling:touch;';
    list.addEventListener('click', function (e) {
      var row = e.target.closest && e.target.closest('[data-search-session]');
      if (row) pick(row.getAttribute('data-search-session'));
    });

    /* The palette's own voice. It used to borrow the console's status line,
     * which does not exist until a console has been built and is off screen
     * once one is closed -- so opened from the board, a refusal was silent.
     * A live region, because the thing it has to say arrives without the
     * user having moved. */
    var note = document.createElement('div');
    note.setAttribute('role', 'status');
    note.setAttribute('aria-live', 'polite');
    note.style.cssText =
      'display:none;padding:8px 14px;font-size:11px;font-weight:600;' +
      'color:var(--con-err);border-top:1px solid var(--con-line);';

    box.appendChild(input);
    box.appendChild(list);
    box.appendChild(note);
    search.note = note;
    root.appendChild(box);
    document.body.appendChild(root);
    search.root = root;
    search.input = input;
    search.list = list;
  }

  function openSearch(initial) {
    /* The palette owns the keyboard while it is up, and closing it hands
     * focus to the prompt box. A menu left open underneath would then take
     * Enter as "send the draft" rather than "choose this quadrant". */
    closeQuadMenu();
    buildSearch();
    /* Where the caret was when this opened, so closing can give it back.
     * Opened from the board there is no prompt box to fall to, and focus
     * landed on <body> -- from where the board's own keys do nothing. */
    /* Not the node: the board rebuilds its grid on every update, so the card
     * that opened this is very often detached by the time it closes, and
     * focus() on a detached node silently does nothing -- leaving the board's
     * arrow keys and Enter dead with no visible reason. Remember WHICH
     * session it was and find it again. */
    var from = document.activeElement;
    search.opener = (from && from.getAttribute
                     && from.getAttribute('data-session-name')) || null;
    search.openerEl = from;
    search.catalog = sessionCatalog().slice();
    search.sel = null;
    searchNote('');
    search.root.style.display = 'flex';
    search.input.value = typeof initial === 'string' ? initial : '';
    search.cursor = 0;
    renderResults();
    search.input.focus();
  }

  function searchNote(text) {
    if (!search.note) return;
    search.note.textContent = text || '';
    search.note.style.display = text ? 'block' : 'none';
  }

  function closeSearch() {
    if (!search.root) return;
    search.root.style.display = 'none';
    search.catalog = null;
    /* Give the caret back to the box the user was typing in -- unless the
     * find bar is up, where the caret belongs to the query. */
    var name = search.opener;
    var node = search.openerEl;
    search.opener = null;
    search.openerEl = null;
    if (findOpen()) { fnd.input.focus(); return; }
    if (el.input && state.session) {
      if (node && node.closest && node.closest('#ctb-questions') && !node.disabled && node.getClientRects().length) {
        node.focus({preventScroll:true});
      } else el.input.focus();
      return;
    }
    /* focus() on a node that is not displayed is a no-op that reports
     * nothing, and the board hides cards its age filter has aged out -- so
     * "did it land" has to be asked, not assumed. Otherwise Escape leaves the
     * caret nowhere and the board's arrows and Enter are dead. */
    if (name) {
      var card = document.querySelector('[data-session-name="' + name + '"]');
      if (card && card.focus) { card.focus(); if (document.activeElement === card) return; }
    }
    if (node && node !== document.body && document.contains(node) && node.focus) {
      node.focus();
      if (document.activeElement === node) return;
    }
    /* Nothing to go back to: the button that opens this is always there. */
    var launcher = document.getElementById('btn-find-session');
    if (launcher && launcher.focus) launcher.focus();
  }

  /* What the palette lists, and in what order.
   *
   * ORDER comes from the snapshot taken when it opened, so the list cannot
   * rearrange itself between a keystroke and the Enter that follows it.
   * MEMBERSHIP is reconciled here, not frozen: a palette opened while the
   * board was still loading would otherwise say "no sessions" forever, and a
   * session started while it is up would be permanently unfindable without
   * closing and reopening. New names go on the end, where they cannot move a
   * row that is already on screen -- the same rule the rail follows.
   * STATE is never taken from the snapshot; see stateOf(). A snapshot's idea
   * of what a session is doing is exactly as old as the snapshot, and typing
   * one more letter used to bring those stale words back. */
  function searchSource() {
    var live = sessionCatalog();
    if (!search.catalog) return live;
    var have = {};
    for (var i = 0; i < search.catalog.length; i++) have[search.catalog[i].name] = true;
    for (var j = 0; j < live.length; j++) {
      if (!have[live[j].name]) search.catalog.push(live[j]);
    }
    // Keep the frozen order but evaluate the filters against live processes.
    var latest = catalogMap();
    return search.catalog.map(function (item) {
      var now = latest[item.name];
      return Object.assign({}, item, {cxa:now && now.cxa, shell:now ? now.shell : item.shell});
    });
  }

  /* The current state of every session, by name. Built once per render
   * rather than scanned once per row: seventy sessions and a row-by-row
   * scan is a square, and this runs on every keystroke in the box. */
  function liveStates() {
    var map = {};
    var live = sessionCatalog();
    for (var i = 0; i < live.length; i++) map[live[i].name] = live[i].state;
    return map;
  }

  function makeRow(item, i, live) {
    var row = document.createElement('div');
    row.id = 'ctb-search-opt-' + i;
    row.setAttribute('data-search-session', item.name);
    row.setAttribute('role', 'option');
    row.style.cssText = [
      'display:flex', 'align-items:center', 'gap:8px',
      'padding:9px 14px', 'cursor:pointer',
      "font-family:'JetBrains Mono',monospace", 'font-size:12px',
    ].join(';');

    var now = live[item.name] || null;
    row.appendChild(makeDot(now || 'idle'));

    var text = document.createElement('span');
    text.style.cssText =
      'flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;';
    text.textContent = item.branch
      ? item.label + ' \u2387' + item.branch : item.label;
    row.appendChild(agentTag(item, 18));
    row.appendChild(text);

    if (item.name === state.session) {
      var here = document.createElement('span');
      here.textContent = '\ud604\uc7ac';
      here.setAttribute('aria-hidden', 'true');
      here.style.cssText =
        'font-size:10px;color:var(--con-info);flex-shrink:0;';
      row.appendChild(here);
    }

    /* The word, last and in a lane of its own, so the eye can run straight
     * down it: every row says what that session is doing, in the same place,
     * whatever the name in front of it is. */
    row.appendChild(makeStateLabel(now || 'idle'));

    paintRowWho(row, item);
    if (now) paintRowState(row, stateText(now));
    else markRowGone(row);
    paintRow(row, false);
    return row;
  }

  function renderResults() {
    search.hits = matchSessions(searchSource(), search.input.value);
    /* The selection is a name; the cursor is wherever that name landed after
     * the query narrowed the list. A selection the query filtered out falls
     * back to the top, which is what the eye expects while typing. */
    var idx = -1;
    if (search.sel) {
      for (var k = 0; k < search.hits.length; k++) {
        if (search.hits[k].name === search.sel) { idx = k; break; }
      }
    }
    search.cursor = idx === -1 ? 0 : idx;
    search.sel = search.hits.length ? search.hits[search.cursor].name : null;
    search.list.textContent = '';

    if (!search.hits.length) {
      search.input.removeAttribute('aria-activedescendant');
      var empty = document.createElement('div');
      empty.setAttribute('data-search-empty', '');
      empty.textContent = '\uc77c\uce58\ud558\ub294 \uc138\uc158 \uc5c6\uc74c';
      empty.style.cssText =
        'padding:14px;color:var(--con-dim);font-size:12px;text-align:center;';
      search.list.appendChild(empty);
      return;
    }

    var live = liveStates();
    search.hits.forEach(function (item, i) {
      var row = makeRow(item, i, live);
      paintRow(row, i === search.cursor);
      search.list.appendChild(row);
    });
    scrollSelectionIntoView();
  }

  /* Who the row is, kept on the row itself. The state part is rewritten
   * whenever the session changes, and reassembling the name by cutting the
   * old label at a comma loses whatever else was in it. */
  function paintRowWho(row, item) {
    var who = item.branch ? item.label + ' \uc6cc\ud06c\ud2b8\ub9ac ' + item.branch : item.label;
    who += ' ' + agentLabel(item);
    var restart = paintCxaBadge(row, item);
    if (restart) who += ', ' + restart;
    if (item.name === state.session) who += ', \ud604\uc7ac \uc5f4\ub9b0 \uc138\uc158';
    row.setAttribute('data-who', who);
  }

  /* A session that has ended is dimmed and named, not deleted: the row you
   * are pointing at must not vanish as you reach for it, and a list that
   * shortens under the cursor moves every choice below it. */
  function markRowGone(row) {
    paintCxaBadge(row, null);
    row.setAttribute('data-gone', '');
    row.style.opacity = '0.45';
    var dot = row.querySelector('.ctb-sdot');
    var lab = row.querySelector('.ctb-slabel');
    if (dot) paintDot(dot, 'idle');
    if (lab) {
      lab.textContent = '\uc885\ub8cc\ub428';
      lab.style.color = 'var(--con-dim)';
      lab.style.opacity = '1';
    }
    paintRowState(row, '\uc885\ub8cc\ub428');
  }

  function paintRowState(row, word) {
    row.setAttribute('aria-label', (row.getAttribute('data-who') || '') + ', ' + word);
  }

  function paintRow(row, active) {
    row.style.color = active ? 'var(--con-text)' : 'var(--con-muted)';
    row.style.background = active ? 'var(--con-active)' : 'transparent';
    if (active) row.setAttribute('aria-selected', 'true');
    else row.setAttribute('aria-selected', 'false');
  }

  /* Moving the highlight repaints two rows. It does NOT rebuild the list:
   * rebuilding restarts every row's animation, throws away the node under a
   * finger mid-tap, and used to re-read a catalogue that could have re-sorted
   * since the palette opened. */
  function moveSelection(step) {
    if (!search.hits.length) return;
    var rows = search.list.querySelectorAll('[data-search-session]');
    var from = search.cursor;
    search.cursor = (search.cursor + step + search.hits.length) % search.hits.length;
    search.sel = search.hits[search.cursor].name;
    if (rows[from]) paintRow(rows[from], false);
    if (rows[search.cursor]) paintRow(rows[search.cursor], true);
    scrollSelectionIntoView();
  }

  function scrollSelectionIntoView() {
    var row = search.list.querySelector('#ctb-search-opt-' + search.cursor);
    if (!row) return;
    search.input.setAttribute('aria-activedescendant', row.id);
    if (row.scrollIntoView) row.scrollIntoView({ block: 'nearest' });
  }

  /* Sessions that have appeared since the list was drawn, added to the end
   * of it. Not a redraw: replacing every row while the palette is up throws
   * away the row under a finger mid-tap and scrolls back to the keyboard
   * selection, and a newcomer that does not even match what is typed would
   * have done both for nothing. Late arrivals land at the bottom rather than
   * in the place a fresh search would have put them -- the list stays where
   * the eye left it, which is worth more here than perfect ranking. */
  function appendNewRows() {
    var rendered = {};
    for (var i = 0; i < search.hits.length; i++) rendered[search.hits[i].name] = true;
    var src = searchSource();
    var q = search.input.value;
    var live = liveStates();
    for (var j = 0; j < src.length; j++) {
      var item = src[j];
      if (rendered[item.name]) continue;
      if (!matchSessions([item], q).length) continue;
      search.list.appendChild(makeRow(item, search.hits.length, live));
      search.hits.push(item);
    }
    if (!search.hits.length) return;
    /* The empty-state line is not a row, and it has to go once there is one. */
    var empty = search.list.querySelector('[data-search-empty]');
    if (empty) {
      empty.parentNode.removeChild(empty);
      search.sel = search.hits[0].name;
      search.cursor = 0;
      paintRow(search.list.querySelector('[data-search-session]'), true);
      scrollSelectionIntoView();
    }
  }

  /* New data while the palette is up. Existing rows keep their places and
   * their identities -- only the dot, the word and the accessible name
   * change -- so a search cannot re-sort itself out from under the Enter
   * key; sessions that have appeared since are added to the end. A session
   * that ended is marked rather than removed, for the same reason: the row
   * you are pointing at must not vanish as you reach for it. */
  function syncPalette(flash) {
    if (!searchOpen() || !search.catalog) return;
    var map = catalogMap();
    if (/^\s*cxa:/i.test(search.input.value) && search.hits.some(function (s) { return !cxaLabel(map[s.name]); })) {
      renderResults();
      return;
    }
    /* Membership first. Patching rows cannot show a session that has no row,
     * so a palette opened before the board had data sat on "일치하는 세션
     * 없음" until the user typed another letter -- the arrival of the very
     * thing it was waiting for changed nothing on screen. searchSource()
     * folds new names onto the end of the frozen order; if it grew, the list
     * is redrawn, which keeps every existing row where it was and keeps the
     * selection, because the selection is a name. */
    appendNewRows();
    var rows = search.list.querySelectorAll('[data-search-session]');
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      var name = row.getAttribute('data-search-session');
      var live = map[name];
      var dot = row.querySelector('.ctb-sdot');
      var lab = row.querySelector('.ctb-slabel');
      if (!live) { markRowGone(row); continue; }
      row.removeAttribute('data-gone');
      row.style.opacity = '';
      if (dot) paintDot(dot, live.state);
      if (lab) paintStateLabel(lab, live.state);
      syncAgentTag(row, live, 18);
      paintRowWho(row, live);
      paintRowState(row, stateText(live.state));
      if (flash && flash[name]) flashElement(row, live.state);
    }
  }

  function onSearchKey(e) {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      moveSelection(e.key === 'ArrowDown' ? 1 : -1);
      return;
    }
    if (e.key === 'Enter') {
      /* Mid-Hangul the Enter belongs to the IME: it is confirming the
       * syllable being typed, not choosing a session. Taking it here opened
       * whatever was highlighted while the user was still writing the query
       * -- the same guard the console's other key handlers already carry. */
      if (e.isComposing || e.keyCode === 229) return;
      e.preventDefault();
      var hit = search.hits[search.cursor];
      if (hit) pick(hit.name);
      return;
    }
    if (e.key === 'Tab') {
      /* Modal: there is nowhere to tab to. Without this the caret left for
       * whatever sits behind the z-80 overlay, and the palette stayed up with
       * its arrows, its Enter and its typing all dead. */
      e.preventDefault();
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      /* The sheet's own Escape handler is on the document and would close the
       * console behind the palette in the same keystroke. */
      e.stopPropagation();
      closeSearch();
    }
  }

  function pick(name) {
    /* The list is a snapshot; a session in it can have ended since it was
     * taken. Opening one is a console that sits on a pane which will never
     * answer, so say so and stay put -- with the list repainted, the row now
     * reads 종료됨 and the next choice is an informed one. */
    if (name && !inCatalog(name)) {
      syncPalette();
      searchNote('\uadf8 \uc138\uc158\uc740 \uc885\ub8cc\ub418\uc5c8\uc2b5\ub2c8\ub2e4');
      /* A click lands on a row, which is not focusable, so focus fell to the
       * dialog and the arrows, the typing and Escape all stopped working --
       * on a board with no console there is no other Escape handler to get
       * out with either. Refusing has to hand the keyboard back. */
      if (search.input) search.input.focus();
      return;
    }
    closeSearch();
    if (!name || name === state.session) return;
    /* Picked from the board in the VSCode webview: bring that session's
     * terminal up instead of opening a console that is read-only there --
     * the same rule the digit shortcuts and the rail walk follow. */
    if (!state.session && IS_VSCODE && window.ctbFocusSession
        && window.ctbFocusSession(name)) return;
    show(name, true);
  }

  document.addEventListener('keydown', function (e) {
    /* The board has no search box of its own: the one search is this palette,
     * which answers "which session" and hands you its console with the caret
     * already in the prompt -- the same move as finding a session in the
     * terminal. The board's own F/Ctrl+F comes through here too. */
    /* Not keysTaken(): this handler deliberately claims the chord while its
     * own palette is up (see below), and standing down for searchOpen() here
     * handed the second press to the browser's find bar. Only the sheet in
     * front of everything makes it let go. The help panel is the one other
     * thing in front of everything, so it stands down the same way. */
    if (sheetOpen() || helpOpen()) return;
    if (e.key !== 'f' && e.key !== 'F') return;
    if (!(IS_MAC ? e.metaKey : e.ctrlKey) || e.shiftKey || e.altKey) return;
    /* Claimed before the already-open check: letting the second press through
     * opened the browser's own find bar on top of the palette, and typing then
     * went to whichever box the browser felt like. */
    e.preventDefault();
    if (searchOpen()) { search.input.focus(); search.input.select(); return; }
    hideHints();
    fetchOrder();
    openSearch();
  });

  /* --- status line ------------------------------------------------------- */

  /* The colour names the outcome and picks the glyph: ok → check, warn →
   * triangle, err → cross, anything else → a quiet dot for "in progress". */
  var STATUS_ICON = {
    'var(--con-ok)': 'check', 'var(--con-warn)': 'alert', 'var(--con-err)': 'close',
  };
  function setStatus(text, color) {
    if (!el.status) return;
    el.status.textContent = '';
    if (!text) { el.status.style.visibility = 'hidden'; return; }
    var name = STATUS_ICON[color] || 'dot';
    el.status.appendChild(icon(name, 15));
    el.status.appendChild(document.createTextNode(text));
    el.status.style.visibility = 'visible';
    el.status.style.color = color || 'var(--con-muted)';
  }

  /* Ctrl+U — the kill-line every terminal has, and the same key the ⌧ 입력
   * 지우기 button sends. The browser spends it on view-source, which is never
   * what terminal fingers meant over an open console, so it is taken here.
   *
   * Where it lands follows where the half-typed line actually is: with the
   * prompt box focused and holding text, that box IS the line, so it clears
   * the draft (the browser does nothing there natively anyway); anywhere else
   * over the console the line is in the pane, so C-u goes to tmux. Ctrl on a
   * Mac too, not Cmd: the kill-line there is Ctrl+U as well. */
  document.addEventListener('keydown', function (e) {
    if (!state.session || keysTaken()) return;
    if (e.key !== 'u' && e.key !== 'U') return;
    if (!e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    if (e.isComposing || e.keyCode === 229) return;
    /* Held down, the OS repeats this at 30 a second, and every one of them
     * is a request to tmux. One press, one kill-line. */
    if (e.repeat) return;
    e.preventDefault();
    if (el.input && e.target === el.input && el.input.value) {
      el.input.value = '';
      delete state.drafts[state.session];
      saveDrafts();
      setStatus('입력 지움', 'var(--con-muted)');
      return;
    }
    sendKey('C-u', 'Ctrl+U');
  });

  /* --- tail ------------------------------------------------------------- */

  async function writePlain(value, current) {
    // Pass a pending read to the clipboard inside the click on WebKit.
    if (typeof value !== 'string' && window.ClipboardItem && navigator.clipboard?.write) {
      var blob = value.then(function (text) { return new Blob([text], {type:'text/plain'}); });
      blob.catch(function () {}); // A denied write may never consume the blob.
      try {
        await navigator.clipboard.write([new window.ClipboardItem({'text/plain':blob})]);
        return true;
      } catch (_) { /* Retry with the same validated text below. */ }
    }
    var text = typeof value === 'string' ? value : await value;
    if (!current()) return false;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try { await navigator.clipboard.writeText(text); return true; }
      catch (_) { if (!current()) return false; }
    }
    // Plain HTTP on the tailnet has no navigator.clipboard.
    return legacyCopy(text);
  }

  function copyText(text, okLabel, current) {
    if (!text) return;
    writePlain(text, current).then(function (ok) {
      if (!current()) return;
      setStatus(ok ? okLabel : '\ubcf5\uc0ac \uc2e4\ud328 \u2014 \uae38\uac8c \ub20c\ub7ec \uc9c1\uc811 \uc120\ud0dd\ud558\uc138\uc694',
                ok ? 'var(--con-ok)' : 'var(--con-warn)');
    });
  }

  /* --- answer, with formatting ------------------------------------------- */

  /* A tap whose copy could not complete (no ClipboardItem and the copy event
   * refused without a fresh gesture) keeps what it fetched, so the next tap
   * can copy with no await in between. */
  var ANSWER_TTL_MS = 30000;
  var answerCache = null;
  var answerWrite = 0;

  function answerCached() {
    if (answerCache && answerCache.session === state.session &&
        Date.now() - answerCache.at < ANSWER_TTL_MS) return answerCache;
    answerCache = null;
    return null;
  }

  function paintAnswerBtn(name) {
    if (el.answerBtn) el.answerBtn.style.display = isShellSession(name) ? 'none' : '';
  }

  function answerDone(a) {
    answerCache = null;
    var tables = (a.html.match(/<table[\s>]/g) || []).length;
    setStatus(a.streaming
      ? '\uc791\uc131 \uc911\uc778 \ub2f5\ubcc0 \u2014 \uc9c0\uae08\uae4c\uc9c0 \ub0b4\uc6a9 \ubcf5\uc0ac\ub428'
      : '\ubcf5\uc0ac\ub428' + (tables ? ' (\ud45c ' + tables + '\uac1c)' : ''), 'var(--con-ok)');
  }

  function answerRetry(a) {
    answerCache = { session: state.session, at: Date.now(), a: a };
    setStatus('\ub2f5\ubcc0\uc744 \ubd88\ub7ec\uc654\uc2b5\ub2c8\ub2e4 \u2014 \ud55c \ubc88 \ub354 \ub20c\ub7ec \ubcf5\uc0ac\ud558\uc138\uc694', 'var(--con-warn)');
  }

  /* A one-shot copy event: the clipboard is filled from the event, so the
   * HTML is never inserted into the page. */
  function copyViaEvent(a) {
    function onCopy(e) {
      if (!e.clipboardData) return;
      e.clipboardData.setData('text/html', a.html);
      e.clipboardData.setData('text/plain', a.markdown);
      e.preventDefault();
    }
    document.addEventListener('copy', onCopy);
    var ok = false;
    try { ok = document.execCommand('copy'); } catch (err) { ok = false; }
    document.removeEventListener('copy', onCopy);
    return ok;
  }

  function fetchAnswer(session) {
    return fetch(api('/api/sessions/' + encodeURIComponent(session) + '/answer'), { cache: 'no-store' })
      .then(function (r) {
        return r.json().then(function (j) {
          if (!r.ok || j.error) throw new Error(j.error || '\ub2f5\ubcc0\uc744 \ubd88\ub7ec\uc624\uc9c0 \ubabb\ud588\uc2b5\ub2c8\ub2e4');
          return j;
        });
      });
  }

  function answerFail(err) {
    setStatus(err && err.message ? err.message : '\ub2f5\ubcc0\uc744 \ubd88\ub7ec\uc624\uc9c0 \ubabb\ud588\uc2b5\ub2c8\ub2e4', 'var(--con-warn)');
  }

  function copyAnswer() {
    var session = state.session;
    if (!session) return;
    var useItem = !!(window.ClipboardItem && navigator.clipboard && navigator.clipboard.write);
    var reading = el.results && el.tail.inert;
    var result = reading && el.results.visibleAnswer();
    // A pending or still-loading turn must never copy a different result.
    if (reading && !result) return;
    var serial = ++answerWrite, origin = visit;
    function current() {
      if (serial !== answerWrite || origin !== visit || state.session !== session) return false;
      if (!result) return !(el.results && el.tail.inert);
      var visible = el.results.visibleAnswer();
      return !!visible && visible.id === result.id && visible.version === result.version;
    }
    function done(a) { if (current()) answerDone(a); }
    function fail(err) { if (current()) answerFail(err); }
    function fallback(a) {
      if (!current()) return;
      if (copyViaEvent(a)) answerDone(a);
      else if (result) copyText(a.markdown, '보고 있는 답변 복사됨', current);
      else answerRetry(a);
    }
    var cached = !reading && answerCached();
    if (result || cached) {
      var a = result ? {markdown:result.answer, html:result.html || ''} : cached.a;
      if (useItem && a.html) {
        try {
          return navigator.clipboard.write([new window.ClipboardItem({
            'text/html': new Blob([a.html], { type: 'text/html' }),
            'text/plain': new Blob([a.markdown], { type: 'text/plain' }),
          })]).then(function () { done(a); }, function () { fallback(a); });
        } catch (_) { /* This browser may reject rich formats synchronously. */ }
      }
      return fallback(a);
    }
    var fetched = fetchAnswer(session).then(function (data) {
      if (!current()) throw new Error('복사 대상이 변경되었습니다.');
      return data;
    });
    if (useItem) {
      /* write() goes out inside the click, before the fetch has answered:
       * iOS Safari ties the clipboard to the gesture, and the blobs are
       * promises of the answer. */
      var formats = {
        'text/html': fetched.then(function (a) { return new Blob([a.html], { type: 'text/html' }); }),
        'text/plain': fetched.then(function (a) { return new Blob([a.markdown], { type: 'text/plain' }); }),
      };
      // A denied write may never consume the promises passed to ClipboardItem.
      Promise.all(Object.values(formats)).catch(fail);
      try {
        return navigator.clipboard.write([new window.ClipboardItem(formats)]).then(
          function () { return fetched.then(done, fail); },
          function () { return fetched.then(function (a) { if (current()) answerRetry(a); }, fail); }
        );
      } catch (_) { /* fall back to the copy event */ }
    }
    fetched.then(fallback, fail);
  }

  function legacyCopy(text) {
    var origin = document.activeElement;
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    /* Keep it on-screen but invisible: iOS refuses to copy from elements it
     * considers hidden (display:none / off-viewport can both fail). */
    ta.style.cssText = 'position:fixed;top:0;left:0;width:2em;height:2em;opacity:0;border:none;';
    document.body.appendChild(ta);
    var ok = false;
    try {
      ta.focus();
      ta.setSelectionRange(0, ta.value.length);
      ok = document.execCommand('copy');
    } catch (e) {
      ok = false;
    }
    document.body.removeChild(ta);
    if (origin && origin.isConnected) origin.focus({preventScroll:true});
    return ok;
  }

  /* --- line rendering + tap range ---------------------------------------- */

  /* Terminal text carries two kinds of contamination that would otherwise
   * survive into the clipboard: Claude Code indents its output by two columns,
   * and tmux pads every line out to the pane width. Pasting Python or YAML
   * with a spurious global indent actually breaks it, so strip the padding and
   * remove the common indent while keeping relative structure. */
  function cleanLines(lines) {
    var out = lines.map(function (l) { return l.replace(/\s+$/, ''); });
    while (out.length && !out[0].trim()) out.shift();
    while (out.length && !out[out.length - 1].trim()) out.pop();
    if (!out.length) return '';

    var indent = Infinity;
    out.forEach(function (l) {
      if (!l.trim()) return;
      indent = Math.min(indent, l.match(/^ */)[0].length);
    });
    if (indent > 0 && indent !== Infinity) {
      out = out.map(function (l) { return l.slice(indent); });
    }
    return out.join('\n');
  }

  /* A URL in the pane is a dead string otherwise: the terminal it came from
   * offers Ctrl+click, this box offered nothing, and the only way to follow an
   * artifact link was to select it by hand and paste it into the address bar.
   *
   * Trailing punctuation is prose, not the address -- '...see http://x/y.' --
   * so it is trimmed off. A closing bracket is kept only when the URL opened
   * one itself, which is what a wiki-style path needs. */
  /* What may appear in an address, per RFC 3986 -- a whitelist, because the
   * blacklist this replaces only excluded box drawing (U+2500-257F) and so let
   * every other glyph the terminal paints beside a link run into the href:
   * Claude Code's own gutter ▎ (U+258E) is outside that range, as are • and →.
   * A host is required, so a bare 'https://' at the end of a sentence is text.
   *
   * Unicode domains are not linked. That is the safe half of a real tradeoff:
   * they cannot be told apart from an ordinary CJK word running into a URL, and
   * a homograph that looks like a familiar host is exactly what should not be
   * one click away from a pane whose contents nobody audited.
   *
   * The apostrophe stays in, as RFC 3986 has it. In 151 URLs captured from
   * live panes every apostrophe beside a link was the closing quote of a shell
   * argument -- and trimUrl already takes a trailing quote off, which is where
   * all of them were. Excluding it here as well would change nothing. */
  var URL_CHARS = "A-Za-z0-9\\-._~:/?#\\[\\]@!$&'()*+,;=%";
  var URL_RE = new RegExp('https?://[' + URL_CHARS + ']*[A-Za-z0-9]['
                          + URL_CHARS + ']*', 'g');

  /* A continuation is Claude Code's left gutter -- ▎, which it draws down the
   * side of its output -- and then more address. The glyph is the whole
   * signal, and it is required.
   *
   * ▎ only. │ was in here too and is not a gutter: of 485 rows in a 26k-row
   * sample that start with one of the two, 465 start with │ and every one of
   * them is a box border or a table rule. 426 of those sit directly under an
   * exactly-full row, which is the entire glue setup -- and removing │ costs
   * nothing measurable, since the one real join in that sample uses ▎.
   *
   * Measured over 26k rows of live panes. Continuing at column 0, which is
   * what a bare terminal wrap looks like, fires ZERO times: Claude Code always
   * writes its gutter first, and a shell's own wrapping is rejoined by
   * capture-pane -J long before it reaches here. Every glue candidate, on the
   * other hand -- a full row ending in a URL, followed by an ordinary next
   * line -- begins either at column 0 or with plain indentation. So the loose
   * rules cost wrong links and buy nothing measurable, while the strict one
   * fires exactly once in that sample: on a genuinely wrapped artifact link. */
  var GUTTER_RE = /^ ?\u258e ?/;

  /* -> {start, text} for the part of `line` that continues an address, or null.
   * start is where the address resumes, so the gutter is not part of the href
   * and not painted as a link. */
  function continuationOf(line) {
    var gutter = GUTTER_RE.exec(line);
    if (!gutter) return null;
    var rest = new RegExp('^[' + URL_CHARS + ']+').exec(line.slice(gutter[0].length));
    if (!rest) return null;
    return { start: gutter[0].length, text: rest[0] };
  }

  /* How many columns a row occupies -- which is what "filled to the last
   * column" has to mean. JS string length counts UTF-16 units: a Korean row is
   * half its own width by that measure and an emoji is double-counted, so 998
   * genuinely full rows in a 26k-row sample were invisible to a length test.
   * Wide (W/F) is two columns, a combining mark or zero-width joiner is none,
   * and everything else is one -- the same rule tmux itself lays out with. */
  var WIDE = [
    [0x1100, 0x115f], [0x2e80, 0x303e], [0x3041, 0x33ff], [0x3400, 0x4dbf],
    [0x4e00, 0x9fff], [0xa000, 0xa4cf], [0xa960, 0xa97f], [0xac00, 0xd7a3],
    [0xf900, 0xfaff], [0xfe10, 0xfe19], [0xfe30, 0xfe6f], [0xff00, 0xff60],
    [0xffe0, 0xffe6], [0x1f300, 0x1f64f], [0x1f900, 0x1f9ff],
    [0x20000, 0x2fffd], [0x30000, 0x3fffd],
  ];
  /* Zero-width is the direction that has to be right. Under-counting a row can
   * only fail to recognise it as full, which loses a rejoin; over-counting one
   * -- a combining mark or a conjoining jamo billed as a column -- makes a row
   * that is NOT full measure as full, and that is what invents a link or drops
   * a good one. So the marks are enumerated, and the emoji presentation
   * selector's widening effect (⚠ is one column, ⚠️ is two) is knowingly left
   * out: it errs the safe way. */
  var ZERO = [
    [0x0300, 0x036f],    /* combining diacritics -- a decomposed 'á' */
    [0x0483, 0x0489], [0x0591, 0x05bd], [0x0610, 0x061a], [0x064b, 0x065f],
    [0x1160, 0x11ff],    /* conjoining Hangul jamo -- decomposed Korean */
    [0x200b, 0x200f], [0x2060, 0x2064], [0x20d0, 0x20ff],
    [0xfe00, 0xfe0f], [0xfe20, 0xfe2f],
  ];

  function inRanges(cp, ranges) {
    for (var i = 0; i < ranges.length; i++) {
      if (cp >= ranges[i][0] && cp <= ranges[i][1]) return true;
    }
    return false;
  }

  function displayWidth(text) {
    var w = 0;
    for (var i = 0; i < text.length; i++) {
      var cp = text.codePointAt(i);
      if (cp > 0xffff) i++;            /* surrogate pair: one code point */
      if (inRanges(cp, ZERO)) continue;
      w += inRanges(cp, WIDE) ? 2 : 1;
    }
    return w;
  }

  /* A character that means the match stopped short of the real end of the
   * address rather than at it. Two UTF-16 units are handed to it, not one, so
   * a letter outside the basic plane is seen whole; a combining mark counts
   * too, since a decomposed 'á' would otherwise truncate the href at the 'a'. Built at load: an engine too old for Unicode
   * property escapes gets a regex that matches nothing, which links the
   * truncated form -- the behaviour before this check, not a crash. */
  var CUT_RE;
  try {
    CUT_RE = new RegExp('^[\\p{L}\\p{N}\\p{M}]', 'u');
  } catch (e) {
    CUT_RE = /(?!)/;
  }

  function trimUrl(url) {
    var out = url.replace(/[.,;:!?'"“”‘’]+$/, '');
    while (/[)\]}]$/.test(out)) {
      var close = out.charAt(out.length - 1);
      var open = close === ')' ? '(' : (close === ']' ? '[' : '{');
      var depth = 0;
      for (var i = 0; i < out.length; i++) {
        if (out.charAt(i) === open) depth++;
        else if (out.charAt(i) === close) depth--;
      }
      if (depth >= 0) break;   /* the bracket belongs to the URL */
      out = out.slice(0, -1);
    }
    return out;
  }

  /* Rejoining what a table cell broke.
   *
   * Codex draws a markdown table as padded columns and wraps a long cell
   * inside its own column: the address stops at the cell's right edge and
   * resumes on the next row at the cell's LEFT edge -- in the middle of the
   * pane, after the blank of the column before it. None of the rejoin above
   * applies: the row is not full and there is no gutter. Measured on a live
   * Codex pane: 6 of its 13 links were cut this way, and the half that does
   * match linked a different page (…/open without its ?id=).
   *
   * The signature, all of it required:
   *   - the address is the last thing in its cell: two spaces or the end of
   *     the row follow it;
   *   - the next row has address characters starting at exactly the display
   *     column where this cell starts, and a column gap (two spaces) right
   *     before them -- so the text is the same cell, not a word that happens
   *     to sit nearby;
   *   - the first half ends where an address cannot end: a bare scheme, or
   *     ? = & #; or / - _ with an id-like rest (a digit or a separator in it).
   *     A complete address at the end of a cell, followed by an ordinary word
   *     on the next row, is the shape this has to refuse, and it ends in a
   *     letter or a plain path.
   * -> pieces [{line, start, end}] and the joined text, or null. */
  var CELL_URL_RE = new RegExp('https?://[' + URL_CHARS + ']*', 'g');
  var CELL_REST_RE = new RegExp('^[' + URL_CHARS + ']+');
  var HAS_HOST_RE = new RegExp('^https?://[' + URL_CHARS + ']*[A-Za-z0-9]');

  /* String index at display column `col`, or -1 when the row is shorter or
   * the column falls inside a wide character. */
  function indexAtCol(line, col) {
    var w = 0;
    for (var i = 0; i < line.length; i++) {
      if (w === col) return i;
      if (w > col) return -1;
      var cp = line.codePointAt(i);
      var step = cp > 0xffff ? 2 : 1;
      if (!inRanges(cp, ZERO)) w += inRanges(cp, WIDE) ? 2 : 1;
      i += step - 1;
    }
    return w === col ? line.length : -1;
  }

  /* Display column where the cell holding index `idx` starts: just after the
   * last column gap before it, or after the row's indent. -1 at column 0 --
   * a row with no gap and no indent is not a table. */
  function cellColumn(line, idx) {
    var before = line.slice(0, idx);
    var gap = /\s{2,}/g;
    var at = -1;
    var g;
    while ((g = gap.exec(before)) !== null) at = g.index + g[0].length;
    if (at === -1) at = /^\s*/.exec(before)[0].length;
    return at > 0 ? displayWidth(line.slice(0, at)) : -1;
  }

  function endsCell(line, end) {
    return /^(?:\s{2,}|\s*$)/.test(line.slice(end));
  }

  function looksCut(head, rest) {
    if (/^https?:\/\/$/.test(head)) return rest.indexOf('.') !== -1;
    var last = head.charAt(head.length - 1);
    if ('?=&#'.indexOf(last) !== -1) return true;
    if ('/-_'.indexOf(last) !== -1) return /[0-9\/=?&#%.]/.test(rest);
    return false;
  }

  /* Whether a table's column starts at display column `col` near row `row`.
   * The cell rule alone also fits ordinary indented output -- a count
   * listing ('  200 https://…' over '  === https://…'), a folded transcript
   * ('+96 lines' under a cut link) -- and on live panes every one of its
   * wrong joins was that shape. What a Codex table has and those do not is
   * its rule: a line of ─ or ━ broken into one segment per column. So the
   * nearest such rule above or below must have a segment starting at the
   * cell (or one column before it: a header is padded by one). */
  var SEG_RULE_RE = /^[\s\u2500-\u257f]+$/;
  var SEG_RUN_RE = /[\u2500-\u257f]+/g;

  function ruleStarts(line) {
    if (!SEG_RULE_RE.test(line)) return null;
    var starts = [];
    var r;
    SEG_RUN_RE.lastIndex = 0;
    while ((r = SEG_RUN_RE.exec(line)) !== null) starts.push(displayWidth(line.slice(0, r.index)));
    return starts.length >= 2 ? starts : null;
  }

  function isTableColumn(lines, row, col) {
    function near(from, step, limit) {
      for (var r = from, n = 0; r >= 0 && r < lines.length && n < limit; r += step, n++) {
        var starts = ruleStarts(lines[r]);
        if (starts) return starts.indexOf(col) !== -1 || starts.indexOf(col - 1) !== -1;
      }
      return false;
    }
    return near(row - 1, -1, 200) || near(row + 1, 1, 40);
  }

  function joinCell(lines, i, start, text) {
    var col = cellColumn(lines[i], start);
    if (col < 0) return null;
    var pieces = [{ line: i, start: start, end: start + text.length }];
    var full = text;
    var row = i;
    while (row + 1 < lines.length && endsCell(lines[row], pieces[pieces.length - 1].end)) {
      var next = lines[row + 1];
      var at = indexAtCol(next, col);
      if (at < 2 || next.slice(at - 2, at) !== '  ') break;
      var rest = CELL_REST_RE.exec(next.slice(at));
      if (!rest) break;
      if (CUT_RE.test(next.slice(at + rest[0].length, at + rest[0].length + 2))) break;
      if (!looksCut(full, rest[0])) break;
      row += 1;
      pieces.push({ line: row, start: at, end: at + rest[0].length });
      full += rest[0];
    }
    if (pieces.length < 2 || !isTableColumn(lines, i, col)) return null;
    return { pieces: pieces, full: full };
  }

  /* Trim the prose punctuation off the tail, giving back whatever rows that
   * empties -- a row holding nothing but a full stop is text. -> the url. */
  function trimPieces(pieces, full) {
    var drop = full.length - trimUrl(full).length;
    while (drop > 0 && pieces.length) {
      var last = pieces[pieces.length - 1];
      var span = last.end - last.start;
      if (drop >= span) { pieces.pop(); drop -= span; }
      else { last.end -= drop; drop = 0; }
    }
    return trimUrl(full);
  }

  /* Rejoining what tmux broke.
   *
   * A pane has no soft wrap: a line longer than the pane is stored as two
   * rows, and capture-pane hands them over with nothing marking the seam. A
   * link long enough to wrap -- which is most artifact URLs on a phone --
   * therefore arrived as two half-links, neither of them followable.
   *
   * The seam has a signature, and it has to be narrow, because the shape it
   * resembles is everywhere: a log line ending in a URL, followed by the next
   * log line. So two conditions, together. The row must be filled to its last
   * column -- the pane width, which the server reports, since capture-pane -J
   * trims the padding that would otherwise show it -- and the next row must
   * begin at column 0, no indent, with more URL characters. Claude Code
   * indents its own wrapped output by two columns and so never qualifies; only
   * a break the terminal made at the margin does.
   *
   * Without a width (an older server, a session tmux will not describe) nothing
   * is joined. A missing link is a nuisance; a link silently glued to the next
   * line's timestamp is a wrong address that looks right.
   *
   * The joined address is one link, but it is drawn as one anchor per row, so
   * the rows stay the rows: line tap-to-select, the copy range, and the
   * scroll anchoring all still count in lines and know nothing about this.
   *
   * -> one array of {text, url} segments per input line. Pure; tested. */
  function linkifyLines(lines, cols) {
    var marks = lines.map(function () { return []; });
    var width = cols > 0 ? cols : 0;   /* 0 = unknown: join nothing */

    /* Table cells first; what they claim, the pass below leaves alone. */
    for (var t = 0; t < lines.length; t++) {
      CELL_URL_RE.lastIndex = 0;
      var cm;
      while ((cm = CELL_URL_RE.exec(lines[t])) !== null) {
        var joined = joinCell(lines, t, cm.index, cm[0]);
        if (!joined) continue;
        var curl = trimPieces(joined.pieces, joined.full);
        if (!HAS_HOST_RE.test(curl) || !joined.pieces.length) continue;
        joined.pieces.forEach(function (pc) {
          marks[pc.line].push({ start: pc.start, end: pc.end, url: curl });
        });
      }
    }

    for (var i = 0; i < lines.length; i++) {
      var line = lines[i];
      URL_RE.lastIndex = 0;
      var m;
      while ((m = URL_RE.exec(line)) !== null) {
        var claimed = marks[i].some(function (mk) {
          return m.index >= mk.start && m.index < mk.end;
        });
        if (claimed) {
          URL_RE.lastIndex = m.index + m[0].length;
          continue;
        }
        /* A letter or digit right after the match means the address did not
         * end there -- the whitelist simply cannot spell the next character.
         * A Korean path (…/가나) would otherwise link as …/ : a different
         * page, silently, which is worse than no link at all. A symbol next
         * door is a different matter -- ▎ • → │ are what the terminal paints
         * beside a link, not part of one -- so those still link. */
        if (CUT_RE.test(line.slice(m.index + m[0].length,
                                   m.index + m[0].length + 2))) {
          URL_RE.lastIndex = m.index + m[0].length;
          continue;
        }
        var pieces = [{ line: i, start: m.index, end: m.index + m[0].length }];
        var full = m[0];
        var row = i;
        /* Judged on the address, not on what follows it: a row reaching the
         * margin only because of a shell's closing ')' has not run off the
         * edge -- trimUrl is about to drop that character anyway -- and
         * treating it as cut threw away a complete, working link. */
        var endsFlush = !!width && displayWidth(line) === width
                        && pieces[0].end === line.length
                        && trimUrl(m[0]).length === m[0].length;

        while (endsFlush && row + 1 < lines.length) {
          var cont = continuationOf(lines[row + 1]);
          if (!cont) break;
          row += 1;
          pieces.push({ line: row, start: cont.start,
                        end: cont.start + cont.text.length });
          full += cont.text;
          endsFlush = displayWidth(lines[row]) === width
                      && cont.start + cont.text.length === lines[row].length;
        }

        /* Still flush after the search means the address ran off the last row
         * we were given and the rest of it is not here: the continuation
         * scrolled out of the window, or was written at a different pane
         * width, or the pane has been widened since. Linking the half we have
         * would point at a real but different page -- the same silent
         * substitution a Korean path produced, and the same answer. */
        if (endsFlush) {
          URL_RE.lastIndex = m.index + m[0].length;
          continue;
        }

        var url = trimPieces(pieces, full);
        if (url && pieces.length) {
          pieces.forEach(function (pc) {
            marks[pc.line].push({ start: pc.start, end: pc.end, url: url });
          });
        }

        /* Resume after whatever was consumed on THIS row. A continuation row
         * is scanned again on its own turn; anything it finds inside a span
         * already claimed by the joined link is dropped by toSegments, which
         * is the one place that keeps a row's marks from overlapping. */
        if (row !== i) break;
        URL_RE.lastIndex = Math.max(m.index + 1,
                                    pieces.length ? pieces[0].end : m.index + m[0].length);
      }
    }

    return lines.map(function (line, i) { return toSegments(line, marks[i]); });
  }

  function toSegments(line, marks) {
    var out = [];
    var last = 0;
    marks.sort(function (a, b) { return a.start - b.start; });
    marks.forEach(function (mk) {
      if (mk.start < last) return;          /* overlap: first one wins */
      if (mk.start > last) out.push({ text: line.slice(last, mk.start), url: null });
      out.push({ text: line.slice(mk.start, mk.end), url: mk.url });
      last = mk.end;
    });
    if (last < line.length) out.push({ text: line.slice(last), url: null });
    if (!out.length) out.push({ text: line, url: null });
    return out;
  }

  /* One line on its own -- the shape the tests and the single-line case use. */
  function splitLinks(line) {
    return linkifyLines([line], 0)[0];
  }

  /* Which line is the box you type into, and is something sitting in it.
   *
   * Claude Code prefills its own input -- a command it is proposing, left
   * there for you to press Enter on. Seen through this console, hours later,
   * that is indistinguishable from something you typed and forgot to send,
   * and pressing Enter on the wrong one of those is not recoverable.
   *
   * The input box has a shape: a horizontal rule, the ❯ line, a horizontal
   * rule. A menu has the same ❯ -- it is the selection cursor too -- but its
   * siblings are ordinary lines and there is no rule above it. That
   * distinction is the whole test, and it is what keeps "❯ No, exit" on a
   * trust prompt from being painted as unsent input.
   *
   * A box can hold several lines: the ❯ line, then continuation lines
   * indented under it, down to the rule below. All of them are the input,
   * so all of them are marked. -> {index, end, text} or null. Pure; tested. */
  var PROMPT_RE = /^[\s\u00a0]*\u276f[\s\u00a0]*(.*)$/;
  var RULE_RE = /^[\s\u00a0]*[\u2500-\u257f]{10,}[\s\u00a0]*$/;

  function findPendingInput(lines) {
    /* From the bottom: the input box is the last thing drawn. Bounded, so a
     * deep scrollback does not get walked on every render. */
    var floor = Math.max(0, lines.length - 40);
    for (var i = lines.length - 1; i >= floor; i--) {
      var m = PROMPT_RE.exec(lines[i]);
      if (!m) continue;
      var text = m[1].replace(/[\s\u00a0]+$/, '');
      if (!text) return null;          /* an empty box is not pending input */
      /* The rule above, skipping nothing -- the box is drawn tight. */
      if (i === 0 || !RULE_RE.test(lines[i - 1])) return null;
      /* Continuation lines run to the rule below. Without one in reach the
       * box is cut off at the bottom of the capture: mark the ❯ line only. */
      var end = i;
      var parts = [text];
      for (var j = i + 1; j < lines.length && j <= i + 12; j++) {
        if (RULE_RE.test(lines[j])) {
          end = j - 1;
          for (var k = i + 1; k <= end; k++) parts.push(lines[k].replace(/^[\s\u00a0]+|[\s\u00a0]+$/g, ''));
          break;
        }
      }
      return { index: i, end: end, text: parts.join('\n') };
    }
    return null;
  }

  /* The last prompt the user actually submitted, for pulling back in after an
   * Escape. Submitted prompts are drawn flush left; the input box and the
   * menus ("\u276f No, exit") are drawn inside a frame, indented and under a
   * rule -- so column zero plus no rule above is what separates them.
   * Wrapped tails are the indented lines that follow, to the first blank.
   * Pure; tested. */
  /* One line, one question: is line `i` a prompt the user submitted? Column
   * zero, something after the \u276f, and no rule above it. findLastSubmitted
   * (recall) uses this test alone, typed prompts only -- pasting an answer
   * header into the input box would be useless. submittedLines (the
   * jump-back pill and the walk) uses this OR isAnsweredQuestion below, since
   * an answered AskUserQuestion is also a turn the reader can jump back to.
   * Pure; tested. */
  /* Codex marks a sent request with "\u203a" at column 0, not "\u276f" --
   * without this a Codex pane had no request to jump back to (2026-11-17).
   * Its live input box starts with "\u203a" too: it is the one with nothing
   * flush left below it, only its own indented rows and the footer. A menu
   * cursor ("\u203a 1. Keep current model") is not a request. Pure; tested. */
  var CODEX_MENU_RE = /^\u203a[\s\u00a0]*\d+\.[\s\u00a0]/;

  function isCodexSession(name) {
    return /^codex(?:[_-]|$)/.test(name || '');
  }

  function agentLabel(item) {
    if (item.shell || (item.shell === undefined && isShellSession(item.name))) return 'bash';
    return isCodexSession(item.name) ? 'Codex' : 'Claude';
  }

  function cxaLabel(item) {
    if (!item || item.shell || !isCodexSession(item.name)) return '';
    return item.cxa === 'stale' ? '재시작 필요' : item.cxa === 'pending' ? '재시작 대기' : '';
  }

  function paintCxaBadge(host, item) {
    var label = cxaLabel(item), badge = host.querySelector('[data-cxa-badge]');
    if (!label) {
      if (badge) badge.remove();
      return '';
    }
    if (!badge) {
      badge = document.createElement('span');
      badge.setAttribute('data-cxa-badge', '');
      badge.style.cssText = 'font:650 11px system-ui;color:var(--con-warn);flex:none';
      host.querySelector('.con-agent-tag').after(badge);
    }
    badge.textContent = host.hasAttribute('data-switch-session') ? (item.cxa === 'pending' ? '…' : '↻') : label;
    badge.title = label + ' · 계정 전환 전 시작 · !cxa status로 확인';
    return label;
  }

  function agentTag(item, size) {
    var tag = document.createElement('span');
    var label = agentLabel(item);
    tag.className = 'con-agent-tag';
    tag.setAttribute('data-agent-tag', label.toLowerCase());
    tag.title = label;
    tag.setAttribute('role', 'img');
    tag.setAttribute('aria-label', label);
    tag.appendChild(icon(label.toLowerCase(), size || 16));
    return tag;
  }

  function syncAgentTag(host, item, size) {
    var tag = host.querySelector('.con-agent-tag');
    if (tag && tag.title !== agentLabel(item)) tag.replaceWith(agentTag(item, size));
  }

  function currentAgent() { return agentLabel({name:state.session}).toLowerCase(); }

  var openingPeer = null;
  function paintAgents() {
    if (!el.agents || !state.session) return;
    var all = catalogMap(), here = all[state.session];
    var current = agentLabel(here || {name:state.session});
    if (el.activeAgent.title !== current) {
      el.activeAgent.title = current;
      el.activeAgent.setAttribute('data-active-agent', current.toLowerCase());
      el.activeAgent.setAttribute('data-agent-label', current);
      el.activeAgent.setAttribute('aria-label', '현재 ' + current + ' 세션');
      el.activeAgent.replaceChildren(icon(current.toLowerCase(), 23));
      paintAnswerBtn(state.session);
      el.input.placeholder = current === 'bash'
        ? 'bash 명령 · 에이전트 없이 실행 (Enter 전송)'
        : '지시 입력 (Enter 전송 · Shift+Enter 줄바꿈)';
    }
    var on = /^(codex|claude)_/.test(state.session) && !(here && here.shell);
    el.agents.style.display = on ? 'flex' : 'none';
    if (!on) return;
    Array.prototype.forEach.call(el.agents.children, function (b) {
      var agent = b.getAttribute('data-switch-agent');
      var name = state.session.replace(/^[^_]+/, agent);
      var active = agent === currentAgent(), target = all[name];
      var label = agentLabel({name: name});
      b.setAttribute('aria-pressed', active ? 'true' : 'false');
      b.disabled = active || !!openingPeer || !!(target && target.shell);
      b.firstChild.textContent = active ? '' : openingPeer ? '…' : target ? '' : '+';
      var action = active ? '현재 ' + label + ' 세션' : label + (target ? ' 세션으로 전환' : ' 세션 시작');
      b.setAttribute('aria-label', action);
      b.setAttribute('data-agent-label', action);
      b.title = active ? '현재 ' + label + ' 세션'
        : target && target.shell ? 'bash 전용 세션입니다'
        : label + (target ? ' 세션으로 전환 · ' + stateText(target.state) : ' 세션 시작') +
          ' (' + keysLabel(SHORTCUT_BY_ID['switch-agent']) + ')' +
          ' · 같은 작업 폴더를 사용합니다. 대화와 초안은 따로 유지됩니다.';
      if (b.disabled) b.removeAttribute('aria-keyshortcuts');
      else b.setAttribute('aria-keyshortcuts', 'Control+Shift+Tab Alt+Shift+\\');
    });
  }

  function offerPeerAnswer(from, to) {
    var label = agentLabel({name: from});
    var button = document.createElement('button');
    button.type = 'button';
    button.setAttribute('data-peer-answer', '');
    button.textContent = label + ' 답변 → 초안';
    button.title = label + '의 마지막 답변을 현재 초안 끝에 추가합니다. 전송 전에 검토하세요.';
    button.onclick = function () {
      if (state.session !== to || isShellSession(from) || isShellSession(to)) return;
      button.disabled = true;
      button.textContent = '답변 가져오는 중…';
      fetchAnswer(from).then(function (answer) {
        // Only this visit owns the offer, even after a quick round trip.
        if (!button.isConnected || state.session !== to || isShellSession(to)) return;
        if (!answer.markdown) throw new Error('가져올 답변이 없습니다.');
        var intro = '[' + label + (answer.streaming ? ' 작성 중인 답변' : ' 마지막 답변') + ']';
        el.input.value += (el.input.value ? '\n\n' : '') + intro + '\n' + answer.markdown + '\n\n';
        el.input.dispatchEvent(new Event('input', {bubbles:true}));
        button.remove();
        if (!keysTaken()) el.input.focus();
        setStatus('초안에 추가했습니다. 확인 후 전송하세요.', 'var(--con-ok)');
      }).catch(function (error) {
        if (!button.isConnected || state.session !== to) return;
        button.disabled = false;
        button.textContent = label + ' 답변 → 초안';
        answerFail(error);
      });
    };
    el.peerSlot.appendChild(button);
  }

  function switchAgent(agent) {
    var name = state.session;
    if (!name || openingPeer || agent === currentAgent() || isShellSession(name)) return;
    var all = catalogMap(), peer = name.replace(/^[^_]+/, agent);
    if (all[peer] && all[peer].shell) return;
    function go() {
      if (window.ctbNewSession) window.ctbNewSession.rememberAgent(agent);
      show(peer, true);
      offerPeerAnswer(name, peer);
      if (all[name] && all[name].state === 'working') {
        setStatus(agentLabel(all[name]) + '도 같은 폴더에서 작업 중입니다.', 'var(--con-warn)');
      }
    }
    if (all[peer] && all[name] && all[name].path &&
        all[name].path === all[peer].path) {
      go();
      return;
    }
    /* The server resolves the actual checkout and can only start its peer.
     * A later visit (even back to this session) must win a slow start. */
    var request = openingPeer = {};
    paintAgents();
    window.ctbControl.send('/api/sessions/' + encodeURIComponent(name) + '/peer',
      { method: 'POST' }).then(function (res) {
      return res.json().then(function (data) {
        if (!res.ok || data.session !== peer) throw new Error(data.detail || '세션을 열지 못했습니다');
        if (openingPeer === request) go();
      });
    }).catch(function (e) {
      if (openingPeer === request) setStatus(e.message, 'var(--con-err)');
    }).finally(function () {
      if (openingPeer === request) { openingPeer = null; paintAgents(); }
    });
  }

  function isCodexSubmitted(lines, i) {
    var line = lines[i];
    if (line.charAt(0) !== '\u203a') return false;
    if (!line.slice(1).replace(/^[\s\u00a0]+|[\s\u00a0]+$/g, '')) return false;
    if (CODEX_MENU_RE.test(line)) return false;
    for (var j = i + 1; j < lines.length; j++) {
      var c = lines[j].charAt(0);
      if (c && !/[\s\u00a0]/.test(c)) return true;
    }
    return false;                                          /* the live box */
  }

  function isSubmitted(lines, i, codex) {
    if (codex) return isCodexSubmitted(lines, i);
    if (lines[i].charAt(0) !== '\u276f') return false;
    if (!lines[i].slice(1).replace(/^[\s\u00a0]+|[\s\u00a0]+$/g, '')) return false;
    return !(i > 0 && RULE_RE.test(lines[i - 1]));        /* that is the box */
  }

  /* The header Claude Code prints once the reader has answered an
   * AskUserQuestion block, flush left like a typed prompt -- the bullet is
   * "\u25cf" on Linux terminals and "\u23fa" on macOS ones. Prose that merely
   * mentions the phrase, or the bullet used for something else (e.g.
   * "\u25cf Bash(...)"), does not match: the whole header text and column
   * zero are both required. Pure; tested. */
  var ANSWERED_RE = /^[\u25cf\u23fa]\s*User answered Claude's questions:/;

  function isAnsweredQuestion(lines, i) {
    return ANSWERED_RE.test(lines[i]);
  }

  /* Every turn boundary the reader can jump back to, top to bottom, as line
   * indices: typed prompts plus answered-question headers. Pure; tested. */
  function submittedLines(lines, codex) {
    if (codex === undefined) codex = isCodexSession(state.session);
    var out = [];
    for (var i = 0; i < lines.length; i++) {
      if (isSubmitted(lines, i, codex) || (!codex && isAnsweredQuestion(lines, i))) out.push(i);
    }
    return out;
  }

  function findLastSubmitted(lines, codex) {
    if (codex === undefined) codex = isCodexSession(state.session);
    for (var i = lines.length - 1; i >= 0; i--) {
      if (!isSubmitted(lines, i, codex)) continue;
      var text = lines[i].slice(1).replace(/^[\s\u00a0]+|[\s\u00a0]+$/g, '');
      var parts = [text];
      for (var j = i + 1; j < lines.length; j++) {
        if (!/^[\s\u00a0]{2,}\S/.test(lines[j])) break;
        parts.push(lines[j].replace(/^[\s\u00a0]+|[\s\u00a0]+$/g, ''));
      }
      return parts.join(' ');
    }
    return '';
  }

  /* Replaces the box rather than appending: this is "let me edit that one",
   * not "add to what I am writing". A draft already in the box would be lost,
   * so it is kept in front of the recalled text instead. */
  function recallLast() {
    if (!state.session || !el.input) return;
    var pending = state.pending;
    if (pending && pending.text && !state.ghost) {
      putRecalled(pending.text);
      sendKey('C-u', '\uc785\ub825 \uc625\uae30\uae30');
      setStatus('\uc138\uc158 \uc785\ub825\ucc3d\uc5d0\uc11c \uc637\uaca8\uc654\uc2b5\ub2c8\ub2e4 \u00b7 \uc218\uc815 \ud6c4 Enter', 'var(--con-ok)');
      return;
    }
    var last = findLastSubmitted(state.lines || []);
    if (!last) { setStatus('\uac00\uc838\uc62c \uc694\uccad\uc774 \uc5c6\uc2b5\ub2c8\ub2e4', 'var(--con-warn)'); return; }
    putRecalled(last);
    setStatus('\ub9c8\uc9c0\ub9c9 \uc694\uccad\uc744 \uac00\uc838\uc654\uc2b5\ub2c8\ub2e4 \u00b7 \uc218\uc815 \ud6c4 Enter', 'var(--con-ok)');
  }

  function putRecalled(text) {
    var box = el.input;
    var kept = box.value.trim();
    box.value = kept ? kept + '\n' + text : text;
    var caret = box.value.length;
    try { box.setSelectionRange(caret, caret); } catch (e) { /* not focusable yet */ }
    if (state.session) { state.drafts[state.session] = box.value; saveDrafts(); }
    box.classList.remove('con-flash');
    void box.offsetWidth;
    box.classList.add('con-flash');
    box.focus();
  }

  /* --- key pad fit ------------------------------------------------------
   *
   * The pad wraps, so its height is decided by the phone rather than by us:
   * on an iPhone 12 the seventeenth key tipped it from two rows to three,
   * and the third row comes straight out of the pane the console exists to
   * show. Rather than tuning key sizes until it happens to fit one device,
   * the rows are counted from measured widths and the lowest-priority keys
   * are folded away until it fits, with one ⋯ key left to unfold them.
   *
   * How many rows this many keys of these widths need in this much space,
   * laid out the way flex-wrap lays them out. Pure; tested. */
  function rowsNeeded(widths, gap, trayWidth) {
    if (!(trayWidth > 0)) return 1;
    var rows = 1;
    var x = 0;
    for (var i = 0; i < widths.length; i++) {
      var w = widths[i];
      if (x === 0) { x = w; continue; }
      if (x + gap + w > trayWidth + 0.5) { rows++; x = w; }
      else x += gap + w;
    }
    return rows;
  }

  /* Which keys to fold away so the pad fits maxRows. Keys are dropped from
   * the lowest priority up, and once anything is dropped the ⋯ key needs a
   * slot of its own, so its width joins the calculation. Returns the indices
   * to hide, lowest priority first. Pure; tested. */
  function planKeys(widths, prios, gap, trayWidth, maxRows, moreWidth) {
    if (rowsNeeded(widths, gap, trayWidth) <= maxRows) return [];
    /* Least important first, and among equals the later key goes first: the
     * pad reads left to right in the order things are usually needed. */
    var order = [];
    for (var i = 0; i < widths.length; i++) order.push(i);
    order.sort(function (a, b) { return prios[a] - prios[b] || b - a; });
    var hidden = [];
    for (var k = 0; k < order.length; k++) {
      hidden.push(order[k]);
      var kept = [];
      for (var j = 0; j < widths.length; j++) {
        if (hidden.indexOf(j) === -1) kept.push(widths[j]);
      }
      kept.push(moreWidth);
      if (rowsNeeded(kept, gap, trayWidth) <= maxRows) break;
    }
    return hidden;
  }

  /* Measure the pad as it actually renders on this device, then fold. Every
   * key is shown first so its own width is read rather than guessed -- an
   * icon key and 예 are not the same size -- and the plan is applied in one
   * pass. Expanded, nothing is folded and the pad may take a third row,
   * which is then the user's choice rather than ours. */
  var KEY_MAX_ROWS = 2;

  function fitKeys() {
    var tray = el.keys, more = el.keysMore;
    if (!tray || !more || !tray.clientWidth) return;
    var buttons = [];
    var kids = tray.children;
    for (var i = 0; i < kids.length; i++) {
      if (kids[i] !== more) buttons.push(kids[i]);
    }
    if (!buttons.length) return;

    /* Unfold everything to measure; offsetWidth of a display:none key is 0. */
    buttons.forEach(function (b) { b.style.display = ''; });
    more.style.display = 'none';
    if (tray.hasAttribute('data-expanded')) {
      more.style.display = '';
      more.setAttribute('aria-expanded', 'true');
      more.textContent = '\u00d7';
      more.title = '\uac00\ub824\uc9c4 \ud0a4 \uc811\uae30';
      more.setAttribute('aria-label', '\uac00\ub824\uc9c4 \ud0a4 \uc811\uae30');
      return;
    }

    var cs = window.getComputedStyle(tray);
    var gap = parseFloat(cs.gap || cs.columnGap);
    if (!(gap >= 0)) gap = 8;
    var pad = (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0);
    var trayWidth = tray.clientWidth - pad;
    var widths = buttons.map(function (b) { return b.getBoundingClientRect().width; });
    var prios = buttons.map(function (b) { return parseFloat(b.getAttribute('data-prio')) || 5; });

    more.style.display = '';
    var moreWidth = more.getBoundingClientRect().width;
    more.style.display = 'none';

    var rows = el.root.hasAttribute('data-short') ? 1 : KEY_MAX_ROWS;
    var hidden = planKeys(widths, prios, gap, trayWidth, rows, moreWidth);
    hidden.forEach(function (idx) { buttons[idx].style.display = 'none'; });
    if (hidden.length) {
      more.style.display = '';
      more.setAttribute('aria-expanded', 'false');
      more.textContent = '\u22ef';
      more.title = hidden.length + '\uac1c \ud0a4 \ub354 \ubcf4\uae30';
      more.setAttribute('aria-label', hidden.length + '\uac1c \ud0a4 \ub354 \ubcf4\uae30');
    }
  }

  /* --- display math ------------------------------------------------------ */

  /* Codex prints a display block's TeX source verbatim, so the screen can be
   * typeset. Claude Code's markdown renderer eats the backslash before ASCII
   * punctuation and prints JSON `[`/`]` lines that look like delimiters, so
   * on Claude the screen only NOMINATES candidates: the TeX comes from the
   * transcript (/math) and is used only when its `shown` form equals what the
   * screen displays. No inline math: `$` and `\(` are everywhere in shell
   * output. The typeset block is a sibling with no data-line, and it stands
   * in for its source: those lines are hidden (data-math-src), not removed,
   * so line numbers, find and copy still have them. Tapping the block shows
   * the source again; a block that fails to typeset leaves it shown. */
  var MATH_MAX_BODY = 20;
  var MATH_OPEN_RE = /^\s*(?:[•●⏺]\s+)?(\\\[|\$\$|\[)\s*$/;
  var MATH_CLOSE = { '\\[': '\\]', '$$': '$$', '[': ']' };

  function findMathBlocks(lines, codex, cols) {
    var allowed = codex ? { '\\[': 1, '$$': 1 } : { '$$': 1, '[': 1 };
    var out = [];
    for (var i = 0; i < lines.length; i++) {
      var m = MATH_OPEN_RE.exec(lines[i]);
      if (!m || !allowed[m[1]]) continue;
      var close = MATH_CLOSE[m[1]];
      var end = -1;
      for (var j = i + 2; j <= i + 1 + MATH_MAX_BODY && j < lines.length; j++) {
        if (lines[j].replace(/^\s+|\s+$/g, '') === close) { end = j; break; }
      }
      if (end < 0) continue;
      var body = lines.slice(i + 1, end);
      /* A hard-wrapped Codex line may be cut mid-token: typesetting it would
       * show wrong numbers with no sign anything was lost. */
      if (codex && cols > 0 && body.some(function (l) { return displayWidth(l) >= cols - 1; })) {
        continue;
      }
      var indent = Infinity;
      body.forEach(function (l) {
        if (!/\S/.test(l)) return;
        indent = Math.min(indent, /^\s*/.exec(l)[0].length);
      });
      if (indent === Infinity) indent = 0;
      out.push({
        start: i, end: end,
        body: body.map(function (l) { return l.slice(indent); }).join('\n'),
      });
      i = end;
    }
    return out;
  }

  function mathNorm(t) { return String(t).replace(/\s+/g, ' ').replace(/^ | $/g, ''); }

  /* The transcript block whose displayed form is this screen body, or null. */
  function matchClaudeMath(body, blocks) {
    var want = mathNorm(body);
    for (var i = 0; i < blocks.length; i++) {
      if (mathNorm(blocks[i].shown) === want) return blocks[i].tex;
    }
    return null;
  }

  var KATEX_DIR = '/static/vendor/katex/';
  var katexWaiting = null;
  var katexFailed = false;

  function loadKatex(cb) {
    if (window.katex) { cb(); return; }
    if (katexFailed) return;
    if (katexWaiting) { katexWaiting.push(cb); return; }
    katexWaiting = [cb];
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = KATEX_DIR + 'katex.min.css';
    document.head.appendChild(link);
    var script = document.createElement('script');
    script.src = KATEX_DIR + 'katex.min.js';
    script.onload = function () {
      var waiting = katexWaiting || [];
      katexWaiting = null;
      waiting.forEach(function (f) { f(); });
    };
    script.onerror = function () { katexFailed = true; katexWaiting = null; };
    document.head.appendChild(script);
  }

  var MATH_REFETCH_MS = 15000;
  var mathCache = { session: null, sig: '', blocks: [], at: 0, busy: false };

  /* Transcript blocks for this session. Fetched when the candidates change;
   * a candidate that matched nothing is retried now and then, since the
   * transcript can lag the screen by a moment. */
  function claudeMathBlocks(name, cands) {
    var sig = cands.map(function (c) { return mathNorm(c.body); }).join('\u0001');
    var c = mathCache;
    var same = c.session === name && c.sig === sig;
    var unmatched = cands.some(function (k) { return matchClaudeMath(k.body, c.blocks) === null; });
    var stale = unmatched && Date.now() - c.at > MATH_REFETCH_MS;
    if ((!same || stale) && !c.busy) {
      c.busy = true;
      getJSON('/api/sessions/' + encodeURIComponent(name) + '/math').then(function (data) {
        mathCache = {
          session: name, sig: sig, at: Date.now(), busy: false,
          blocks: data && Array.isArray(data.blocks) ? data.blocks : [],
        };
        if (state.session === name) paintMath();
      }, function () {
        mathCache = { session: name, sig: sig, blocks: [], at: Date.now(), busy: false };
      });
    }
    return c.session === name ? c.blocks : [];
  }

  function mathItems() {
    var name = state.session;
    var codex = isCodexSession(name);
    var cands = findMathBlocks(state.lines || [], codex, state.cols);
    if (!cands.length) return [];
    if (codex) return cands.map(function (b) { return { start: b.start, end: b.end, tex: b.body }; });
    var blocks = claudeMathBlocks(name, cands);
    var items = [];
    cands.forEach(function (b) {
      var tex = matchClaudeMath(b.body, blocks);
      if (tex !== null) items.push({ start: b.start, end: b.end, tex: tex });
    });
    return items;
  }

  function paintMath() {
    if (!el.tail) return;
    var old = el.tail.querySelectorAll('[data-math]');
    for (var k = 0; k < old.length; k++) old[k].parentNode.removeChild(old[k]);
    var src = el.tail.querySelectorAll('[data-math-src]');
    for (var s = 0; s < src.length; s++) {
      src[s].removeAttribute('data-math-src');
      src[s].style.display = '';
    }
    var items = mathItems();
    if (!items.length) return;
    if (!window.katex) { loadKatex(paintMath); return; }
    var nodes = el.tail.querySelectorAll('[data-line]');
    var added = false;
    items.forEach(function (it) {
      var host = nodes[it.end];
      if (!host) return;
      var d = document.createElement('div');
      d.setAttribute('data-math', '');
      d.style.cssText = 'text-align:center;overflow-x:auto;margin:4px 0;padding:2px 3px;color:inherit;';
      var ok = true;
      try {
        window.katex.render(it.tex, d, { displayMode: true, throwOnError: false, output: 'html' });
        if (d.querySelector('.katex-error')) ok = false;
      } catch (e) { ok = false; }
      if (!ok) return;
      host.parentNode.insertBefore(d, host.nextSibling);
      var source = [];
      for (var n = it.start; n <= it.end; n++) if (nodes[n]) source.push(nodes[n]);
      /* While find is open its hits may sit in the source, and a hit on a
       * hidden line is one the reader cannot see. */
      var hide = !findOpen();
      source.forEach(function (line) {
        line.setAttribute('data-math-src', '');
        line.style.display = hide ? 'none' : '';
      });
      d.title = '\ud0ed\ud558\uba74 \uc218\uc2dd \uc6d0\ubb38 \ubcf4\uae30/\uc228\uae30\uae30';
      d.style.cursor = 'pointer';
      d.addEventListener('click', function () {
        if (window.getSelection && String(window.getSelection())) return;
        hide = !hide;
        source.forEach(function (line) { line.style.display = hide ? 'none' : ''; });
      });
      added = true;
    });
    if (added && state.pinned) el.tail.scrollTop = el.tail.scrollHeight;
  }

  /* --- Codex visualizations ------------------------------------------------ */

  /* Codex's `visualize` plugin has the model name an HTML fragment in its
   * answer; the TUI cannot draw it and prints a placeholder line instead. The
   * refs survive in the rollout (/visualizations), so each placeholder becomes
   * a button that opens the rendered page in a sandboxed iframe. The Nth
   * placeholder from the END of the visible text is the Nth ref from the end:
   * the screen shows only the tail of a conversation the rollout holds whole.
   * The placeholder line is hidden, not removed, like a typeset formula's
   * source -- line numbers, find and copy still have it. */
  var VIS_PLACEHOLDER = 'Visualization unavailable on this device.';
  var VIS_REFETCH_MS = 15000;
  var VIS_NEW_MS = 3000;
  var visCache = { session: null, refs: [], n: 0, at: 0, busy: false };
  var visSheet = null;

  function visPlaceholders(lines) {
    var out = [];
    for (var i = 0; i < lines.length; i++) {
      if (lines[i].replace(/^\s+|\s+$/g, '') === VIS_PLACEHOLDER) out.push(i);
    }
    return out;
  }

  function visRefs(name, n) {
    var c = visCache;
    var now = Date.now();
    var fetchIt = c.session !== name
      || (c.refs.length < n && now - c.at > VIS_REFETCH_MS)
      || (n > c.n && now - c.at > VIS_NEW_MS);
    if (fetchIt && !c.busy) {
      c.busy = true;
      var sameSession = c.session === name;
      getJSON('/api/sessions/' + encodeURIComponent(name) + '/visualizations').then(function (data) {
        visCache = { session: name, refs: Array.isArray(data) ? data : [], n: n, at: Date.now(), busy: false };
        if (state.session === name) paintVisuals();
      }, function () {
        visCache = { session: name, refs: [], n: n, at: Date.now(), busy: false };
      });
      if (!sameSession) return [];
    }
    return c.session === name ? c.refs : [];
  }

  function paintVisuals() {
    if (!el.tail || typeof el.tail.querySelectorAll !== 'function') return;
    var name = state.session;
    var old = el.tail.querySelectorAll('[data-vis-wrap]');
    for (var k = 0; k < old.length; k++) old[k].parentNode.removeChild(old[k]);
    var src = el.tail.querySelectorAll('[data-vis-src]');
    for (var s = 0; s < src.length; s++) {
      src[s].removeAttribute('data-vis-src');
      src[s].style.display = '';
    }
    if (!name || !isCodexSession(name)) return;
    var idx = visPlaceholders(state.lines || []);
    if (!idx.length) return;
    var refs = visRefs(name, idx.length);
    var nodes = el.tail.querySelectorAll('[data-line]');
    var hide = !findOpen();
    idx.forEach(function (lineNo, k) {
      var ref = refs[refs.length - (idx.length - k)];
      var host = nodes[lineNo];
      if (!ref || !host) return;
      var wrap = document.createElement('div');
      wrap.setAttribute('data-vis-wrap', '');
      wrap.style.cssText = 'margin:6px 0;padding:0 3px;';
      var b = document.createElement('button');
      b.type = 'button';
      b.setAttribute('data-vis', ref.id);
      b.textContent = '📊 시각화 열기';
      b.title = ref.title || ref.path;
      styleBtn(b, '');
      b.style.minHeight = '44px';
      b.style.padding = '0 16px';
      b.addEventListener('click', function () { openVisual(name, ref); });
      wrap.appendChild(b);
      host.parentNode.insertBefore(wrap, host.nextSibling);
      host.setAttribute('data-vis-src', '');
      host.style.display = hide ? 'none' : '';
    });
  }

  function visOpen() { return !!(visSheet && visSheet.parentNode); }

  function closeVisual() {
    if (visSheet && visSheet.parentNode) visSheet.parentNode.removeChild(visSheet);
    visSheet = null;
  }

  /* The page is rendered by the server from a path the rollout names; the
   * iframe has no allow-same-origin, so it cannot reach this page's storage,
   * token or DOM. */
  function openVisual(name, ref) {
    if (!el.root) return;
    closeVisual();
    var sheet = document.createElement('div');
    sheet.setAttribute('data-vis-sheet', '');
    sheet.style.cssText = [
      'position:absolute', 'left:0', 'right:0', 'top:0', 'bottom:0', 'z-index:90',
      'display:flex', 'flex-direction:column',
      'padding-top:env(safe-area-inset-top)', 'padding-bottom:env(safe-area-inset-bottom)',
      'background:var(--con-sheet)', 'color:var(--con-text)',
    ].join(';');
    var head = document.createElement('div');
    head.style.cssText = 'display:flex;align-items:center;gap:8px;padding:6px 12px;flex-shrink:0;';
    var title = document.createElement('div');
    title.textContent = ref.title || '시각화';
    title.style.cssText = 'flex:1;min-width:0;font:600 14px/1.2 ui-sans-serif,system-ui,sans-serif;'
      + 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;';
    var close = document.createElement('button');
    close.type = 'button';
    close.setAttribute('data-vis-close', '');
    close.setAttribute('aria-label', '닫기');
    close.textContent = '✕ 닫기';
    styleBtn(close, '');
    close.style.minWidth = '44px';
    close.style.minHeight = '44px';
    close.style.padding = '0 14px';
    close.addEventListener('click', closeVisual);
    head.appendChild(title);
    head.appendChild(close);
    var frame = document.createElement('iframe');
    frame.setAttribute('data-vis-frame', '');
    frame.setAttribute('sandbox', 'allow-scripts');
    frame.setAttribute('title', ref.title || '시각화');
    frame.setAttribute('src', '/api/sessions/' + encodeURIComponent(name)
      + '/visualizations/' + encodeURIComponent(ref.id));
    frame.style.cssText = 'flex:1;min-height:0;width:100%;border:0;background:#fff;';
    sheet.appendChild(head);
    sheet.appendChild(frame);
    el.root.appendChild(sheet);
    visSheet = sheet;
  }

  /* Class names for each palette entry, once per paint. Inside a link the
   * colour (and the dimming that is a colour) is left to the link. */
  function styleClasses(palette) {
    var all = [], inLink = [];
    (palette || []).forEach(function (p) {
      var base = [];
      if (p.b) base.push('ca-b');
      if (p.i) base.push('ca-i');
      if (p.u) base.push('ca-u');
      if (p.s) base.push('ca-s');
      inLink.push(base.join(' '));
      var all1 = base.slice();
      if (p.d) all1.unshift('ca-d');
      if (p.fg) all1.push('ca-' + p.fg);
      if (p.bg) all1.push('ca-' + p.bg);
      if (p.rev) all1.push('ca-rev');
      all.push(all1.join(' '));
    });
    return { all: all, link: inLink };
  }

  /* Fill `host` with one line's text, cut at every link and every style
   * boundary. The nodes still concatenate to exactly `line`, which is what
   * markRange and the selection copy rely on. A link is one <a> holding
   * its styled pieces; a plain stretch is text or a <span class=ca-...>. */
  function paintParts(host, line, parts, runs, cls) {
    var ri = 0, base = 0;
    parts.forEach(function (part) {
      var end = base + part.text.length;
      var box = host, names = cls.all;
      if (part.url) {
        box = document.createElement('a');
        box.href = part.url;
        box.target = '_blank';
        box.rel = 'noopener noreferrer';
        box.setAttribute('data-tail-link', '');
        box.style.cssText =
          'color:var(--con-link);text-decoration:underline;text-underline-offset:2px;' +
          'cursor:pointer;word-break:break-all;';
        names = cls.link;
      }
      var cur = base;
      while (cur < end) {
        while (ri < runs.length && runs[ri][1] <= cur) ri++;
        var styled = ri < runs.length && runs[ri][0] <= cur;
        var stop = styled ? Math.min(end, runs[ri][1])
          : Math.min(end, ri < runs.length ? runs[ri][0] : end);
        var chunk = line.slice(cur, stop);
        var name = styled ? names[runs[ri][2]] : '';
        if (name) {
          var span = document.createElement('span');
          span.className = name;
          span.textContent = chunk;
          box.appendChild(span);
        } else {
          box.appendChild(document.createTextNode(chunk));
        }
        cur = stop;
      }
      if (part.url) host.appendChild(box);
      base = end;
    });
  }

  /* sty: the log response's {styles, palette}, when the server sent them.
   * Absent (an older server, the cached last-seen pane), the pane is plain. */
  function renderTail(text, sty) {
    var lines = text.split('\n');
    state.lines = lines;
    paintQBar();
    state.pending = findPendingInput(lines);
    el.tail.textContent = '';
    var frag = document.createDocumentFragment();
    var segments = linkifyLines(lines, state.cols);
    var styles = (sty && sty.styles) || {};
    var cls = styleClasses(sty && sty.palette);
    var pend = state.pending;
    lines.forEach(function (line, i) {
      var div = document.createElement('div');
      div.setAttribute('data-line', String(i));
      div.style.cssText = 'padding:1px 3px;border-radius:3px;min-height:1.45em;';
      /* Input-box lines carry their text in a span, so the marking can sit on
       * the words alone rather than a full-width bar. */
      var host = div;
      if (pend && i >= pend.index && i <= pend.end) {
        host = document.createElement('span');
        host.setAttribute('data-pending-text', '');
        host.style.cssText = 'border-radius:3px;padding:0 2px;margin:0 -2px;' +
          '-webkit-box-decoration-break:clone;box-decoration-break:clone;';
        div.appendChild(host);
      }
      var parts = segments[i];
      var runs = styles[i];
      if (!runs && parts.length === 1 && !parts[0].url) {
        host.textContent = line;
      } else {
        paintParts(host, line, parts, runs || [], cls);
      }
      frag.appendChild(div);
    });
    el.tail.appendChild(frag);
    if (el.results) el.results.mapLines();
    paintMath();
    paintVisuals();
    paintPending();
    paintLanded();
    if (findOpen()) runFind(fnd.q, fnd.at);
    updateEndPill();
  }

  /* What the console can honestly say about text it finds in the box. It knows
   * one thing for certain -- whether it put it there itself -- and that is the
   * question being asked. Anything else is unattributable: Claude Code's own
   * prefill and a line typed at the terminal look identical from here, so the
   * wording does not pretend to tell them apart. */
  function pendingHint(text) {
    var sent = state.sent;
    var mine = sent && sent.session === state.session
      && sent.text.trim() === String(text).trim();
    return mine
      ? '\ubbf8\uc804\uc1a1 \u2014 \ubc29\uae08 \uc774 \ub300\uc2dc\ubcf4\ub4dc\uc5d0\uc11c \ubcf4\ub0b8 \ub0b4\uc6a9\uc785\ub2c8\ub2e4.'
      : '\ubbf8\uc804\uc1a1 \u2014 \uc774 \ub300\uc2dc\ubcf4\ub4dc\uc5d0\uc11c \ubcf4\ub0b8 \uac83\uc774 \uc544\ub2d9\ub2c8\ub2e4.\n'
        + 'Claude Code\uac00 \ubbf8\ub9ac \ucc44\uc6cc\ub454 \uba85\ub839\uc77c \uc218 \uc788\uc73c\ub2c8 '
        + 'Enter \uc804\uc5d0 \ud655\uc778\ud558\uc138\uc694.';
  }

  function paintPending() {
    var pending = state.pending;
    var nodes = el.tail.querySelectorAll('[data-line]');
    for (var i = 0; i < nodes.length; i++) {
      /* Blue: text is sitting in the box, unsent. Green: the last key
       * changed what sits there (a Tab took the prefill, a key cleared it),
       * held until the box changes again -- so before and after a key look
       * different, not just "something is there" both times. Amber is the
       * board's waiting colour and had nothing to do with either. */
      if (pending && i >= pending.index && i <= pending.end) {
        var touched = state.boxTouched !== null && state.boxTouched === pending.text;
        /* Grey, dashed edge: a ghost suggestion, not yet anyone's -- a Tab
         * would take it. Blue: real text waiting to be sent. Green: the
         * last key changed the box. The server reads the dim attribute the
         * plain capture drops, so ghost and typed no longer look the same.
         * The colour goes on the text span, every line of the box; the row
         * keeps only the thin edge. */
        var ghost = !touched && state.ghost;
        var span = nodes[i].querySelector('[data-pending-text]');
        var wash = touched ? 'rgba(16,185,129,0.18)'
          : ghost ? 'rgba(107,114,128,0.14)' : 'rgba(37,99,235,0.14)';
        if (span) span.style.background = wash;
        nodes[i].style.background = '';
        nodes[i].style.boxShadow = touched ? 'inset 3px 0 0 var(--con-ok)'
          : ghost ? 'inset 3px 0 0 var(--con-dim)' : 'inset 3px 0 0 var(--con-accent)';
        nodes[i].style.opacity = ghost ? '0.7' : '';
        nodes[i].title = ghost ? '제안된 입력 — Tab(⇥)으로 확정' : pendingHint(pending.text);
        continue;
      }
      nodes[i].style.background = '';
      nodes[i].style.opacity = '';
      nodes[i].style.boxShadow = '';
      nodes[i].title = '';
    }
  }

  /* The pane stops updating for more than one reason -- the reader holding
   * it to copy from, a find in progress -- and each has to be able to end
   * without thawing the other. */
  function held() { return !!state.held; }

  function frozen() { return held() || findOpen(); }

  /* Copying from a pane that repaints under the cursor is the problem; a pane
   * that stands still is trivially selectable with the ordinary drag the
   * platform already gives you. So the tap does the one thing the browser
   * cannot do for itself -- stop the repaints -- and the copy is the reader's
   * own. That is why there is no line-range bar here any more: it existed only
   * to work around the motion. */
  var HOLD_MSG = '\uac31\uc2e0 \uc815\uc9c0\ub428 \u2014 \ub4dc\ub798\uadf8\ud574\uc11c \ubcf5\uc0ac\ud558\uc138\uc694. \ub2e4\uc2dc \ud0ed\ud558\uba74 \uc7ac\uac1c';

  function toggleHold() {
    if (!state.session) return;
    if (state.held) { unhold(); return; }
    state.held = true;
    stopPolling();
    setFrozen(true);
    setStatus(HOLD_MSG, 'var(--con-warn)');
  }

  /* Called from every path that ends the hold -- a second tap, a send, a
   * switch, closing the sheet -- so none of them can leave the console
   * looking frozen while it is in fact live. */
  function setFrozen(on) {
    on = !!on && frozen();   /* one reason ending does not thaw the other */
    if (el.frozen) el.frozen.style.display = on ? 'inline-flex' : 'none';
    /* The well has no border; the freeze shows as an amber ring in the
     * shadow channel, on top of the well's own edge. */
    if (el.tail) el.tail.style.boxShadow = on
      ? 'var(--con-well-edge), inset 0 0 0 2px rgba(245,158,11,0.55)' : '';
    /* A freeze changes what the walk can do -- a held pane cannot fetch older
     * history -- and every path that freezes or thaws comes through here. */
    updatePrevPill();
  }

  function unhold() {
    if (!state.held) return;
    state.held = false;
    /* The line that said "다시 탭하면 재개" goes with the hold it was
     * describing. Left up, it told a live pane to do what it had already done,
     * and the next tap -- which is the hold coming back -- then read as the
     * message having been ignored.
     *
     * Unconditional: a thaw on the way to somewhere else -- a key, a prompt --
     * is followed by that somewhere else putting its own line up, so there is
     * nothing here worth keeping. */
    setStatus('', '');
    setFrozen(frozen());
    /* The hold was what paused the tail; resume now -- unless a find is
     * still holding it. */
    if (state.session && !state.timer && !frozen()) startPolling();
  }

  /* How many columns of this font fit across the tail. The server uses it to
   * widen a detached pane so tmux stops wrapping lines far short of the screen
   * -- on a desktop the console is roughly twice the 80 columns a session
   * nobody attached to sits at. */
  function tailCols() {
    if (!el.tail) return 0;
    var probe = document.createElement('span');
    probe.style.cssText =
      'position:absolute;visibility:hidden;white-space:pre;font:inherit;';
    probe.textContent = new Array(101).join('0');
    el.tail.appendChild(probe);
    var per = probe.getBoundingClientRect().width / 100;
    probe.remove();
    var inner = el.tail.clientWidth - 16;   /* the pre's own 8px padding */
    if (!per || inner <= 0) return 0;
    return Math.floor(inner / per);
  }

  /* Sent once per session, not on every tick: a resize is a repaint for the
   * program in the pane, and the width does not change between polls. */
  function fitParam() {
    if (state.fitted) return '';
    var cols = tailCols();
    if (!cols) return '';
    state.fitted = true;
    return '&fit=' + cols;
  }

  /* A poll that never comes back is worse than one that fails: fetch has no
   * timeout of its own, so a request left hanging -- the phone changed network,
   * a keep-alive connection died under Tailscale, the server restarted
   * mid-flight -- never settles and never retries. The tick keeps opening more,
   * and once ~6 of them are stuck the browser's per-host connection pool is
   * full and every later request queues behind them. That is what a console
   * sitting on '불러오는 중…' for minutes actually is, and why it looks like it
   * picked on one session: the one you opened after the pool jammed.
   *
   * Cut them loose, and say so. */
  var FETCH_TIMEOUT_MS = 8000;

  function getJSON(path) {
    var ctl = typeof AbortController === 'function' ? new AbortController() : null;
    var timer = ctl ? setTimeout(function () { ctl.abort(); }, FETCH_TIMEOUT_MS) : null;
    var opts = { headers: { 'Accept': 'application/json' } };
    if (ctl) opts.signal = ctl.signal;
    function done(v) { if (timer) clearTimeout(timer); return v; }
    return fetch(api(path), opts).then(
      function (r) {
        done();
        /* The status matters, not just the failure: 404 from these routes is
         * the server saying this session does not exist, which is a fact and
         * not a blip. Everything else stays a blip. */
        if (!r.ok) return { __status: r.status };
        return r.json();
      },
      function (e) { done(); throw e; }
    );
  }

  /* Silence used to be the only report: the catch was empty and a bad status
   * returned early, so a console that could not load looked exactly like one
   * that was still loading -- forever. */
  function pollFailed() {
    state.fails += 1;
    if (state.fails < 3) return;        /* one blip is not an outage */
    state.warned = true;
    if (!state.lines) {
      el.tail.textContent = '불러오지 못했습니다 — 다시 시도하는 중…';
    } else {
      setStatus('연결 끊김 — 다시 시도하는 중…', 'var(--con-warn)');
    }
  }

  /* Retrying a session that has ended is not patience, it is a lie: the tail
   * said "다시 시도하는 중…" forever over a pane that will never answer, and the
   * poll kept a capture-pane request going out every two seconds for it. Say
   * what happened and stop; the strip is still there to switch away with. */
  function sessionGone() {
    startingShells.delete(state.session);
    stopPolling();
    closeFind();
    /* The pane is replaced by a sentence; hits into it point at nothing. */
    state.lines = null;
    state.exhausted = true;
    el.tail.textContent = '이 세션은 더 이상 없습니다 — 종료되었거나 이름이 바뀌었습니다.';
    setStatus('세션 없음', 'var(--con-err)');
    renderStrip();
  }

  function pollOk() {
    state.fails = 0;
    if (!state.warned) return;
    state.warned = false;
    setStatus('');
  }

  /* `force`: repaint even when the reader is up in history or mid-fling --
   * used once, after a key changed the box, so the colour change is seen
   * wherever the view sits. The view is held by its distance from the
   * bottom, the way growTail holds it. */
  function pollTail(force) {
    if (!state.session) return;
    var name = state.session;
    getJSON('/api/sessions/' + encodeURIComponent(name) + '/log?lines=' + state.depth
            + fitParam() + (state.hash && !force ? '&since=' + state.hash : ''))
      .then(function (data) {
        if (state.session !== name) return;
        if (data && data.__status === 404) { sessionGone(); return; }
        if (!data || data.__status) { pollFailed(); return; }
        pollOk();
        /* Same pane as last time: nothing to paint. */
        if (data.unchanged) return;
        /* A frozen pane wins over a refresh: repainting would move the lines
         * out from under whoever is copying from or searching them.
         *
         * The hash is deliberately NOT banked here. It used to be, one line
         * above this check, and the server then answered `unchanged` for a
         * pane this console had never painted: a thaw showed the stale text
         * until something else happened to change the screen. */
        if (frozen()) { state.hash = ''; return; }
        state.hash = data.hash || '';
        state.cols = data.cols || 0;
        state.ghost = data.ghost === true;
        /* Within two lines of the bottom counts as at the bottom: the
         * keyboard, a status line, a rotated phone all move the geometry by
         * a little, and a reader who never scrolled up must not be unpinned
         * by any of them. */
        var atBottom = state.pinned
          || el.tail.scrollTop + el.tail.clientHeight >= el.tail.scrollHeight - 48;
        /* Scrolled up into history: leave the view alone. The window is a
         * fixed number of lines off the end of the pane, so a repaint with
         * fresh output shifts everything above the bottom, and a repaint
         * mid-fling on iOS throws the view (see whenSettled). The reader gets
         * the live tail back the moment they return to the bottom -- the
         * next poll sees atBottom and paints. */
        /* A safety net under all of the above: whatever the reason, three
         * skipped repaints in a row is a frozen screen, and the fourth paints
         * -- holding the view by its distance from the bottom if the reader
         * is up in history. */
        if (!force && (!atBottom || scrollInFlight()) && state.skipped < 3) {
          state.skipped += 1;
          /* Not painted now, so the next poll must bring it again. */
          state.hash = '';
          return;
        }
        state.skipped = 0;
        var fromBottom = el.tail.scrollHeight - el.tail.scrollTop;
        renderTail(data.log || '', data);
        el.tail.scrollTop = atBottom ? el.tail.scrollHeight : el.tail.scrollHeight - fromBottom;
        if (atBottom) state.pinned = true;
        updateEndPill();
        rememberTail(name, data);
      })
      .catch(function () {
        if (state.session === name) pollFailed();
      });
  }

  /* Is the tail still moving? iOS keeps a fling going for a second or more
   * after the finger lifts, and it drives that animation from the geometry it
   * captured at lift-off. Rebuild the tail underneath it -- 400 lines landing
   * on top, scrollTop reassigned -- and the animation carries on toward its
   * old target in the new coordinate space, which is the throw hundreds of
   * lines up that a reader on a phone kept hitting. So nothing is redrawn
   * while a scroll is in flight: work that arrives mid-fling waits for the
   * tail to come to rest. A scroll event every frame while moving, then
   * silence; SETTLE_MS of silence with no finger down is "at rest". */
  var SETTLE_MS = 120;
  /* Long enough that a finger resting on the glass mid-drag -- no touchmove,
   * no scroll events -- still counts as a scroll in progress: landing 400
   * lines under a resting finger is what threw the view when the drag
   * resumed. Short enough that a lost touchend clears in a second and a bit. */
  var TOUCH_LEASE_MS = 1200;
  var touchUntil = 0;
  var settleTimer = null;
  var onSettled = null;

  function touchLease() { touchUntil = Date.now() + TOUCH_LEASE_MS; }
  function touching() { return Date.now() < touchUntil; }

  function noteScrolling() {
    if (settleTimer) clearTimeout(settleTimer);
    settleTimer = setTimeout(function () {
      settleTimer = null;
      if (!onSettled) return;
      /* Still not at rest (finger resting, or bouncing): look again. */
      if (scrollInFlight()) { noteScrolling(); return; }
      var fn = onSettled;
      onSettled = null;
      fn();
    }, SETTLE_MS);
  }

  function scrollInFlight() {
    /* The rubber band at the top: scrollTop goes negative and springs back
     * with no scroll events on the way, so silence there is not rest. */
    var bouncing = el.tail && el.tail.scrollTop < 0;
    return touching() || settleTimer !== null || bouncing;
  }

  /* Run now if the tail is at rest, otherwise once it is. Only the latest
   * caller is kept: two redraws queued behind one fling would fight. */
  function whenSettled(fn) {
    if (!scrollInFlight()) { fn(); return; }
    onSettled = fn;
    /* A lease or a bounce that ends with no further scroll event would
     * otherwise leave the work queued for good: look again shortly. */
    if (!settleTimer) noteScrolling();
  }

  /* Deepen the window and redraw, keeping the line the user is looking at
   * where it was: the new lines arrive ABOVE, so anchoring to the distance
   * from the bottom is what holds the view still. */
  /* `deliberate` is a request the reader made in so many words -- the find
   * bar's "더 불러오기" -- as opposed to the automatic deepening that scrolling
   * up performs. Only the deliberate kind runs while the pane is frozen.
   *
   * `after` runs once the deeper pane is on screen -- the walk back uses it to
   * continue past the oldest loaded turn. It does not run when the grow was
   * refused or brought nothing back: there is nothing new to walk into. */
  function growTail(deliberate, after) {
    if (!state.session || state.growing || state.exhausted) return;
    /* A frozen pane stays frozen -- including the automatic deepening that
     * scrolling up asks for. Find does its own deepening, on request. */
    /* A hold is never overridden -- the reader is copying off the pane.
     * A find freeze is, but only by the find bar's own button. */
    if (held()) return;
    if (findOpen() && !deliberate) return;
    if (state.depth >= MAX_TAIL_LINES) return;

    var name = state.session;
    var was = state.depth;
    state.depth = Math.min(MAX_TAIL_LINES, state.depth + TAIL_STEP);
    state.growing = true;
    setStatus('이전 내용 불러오는 중…', 'var(--con-muted)');

    getJSON('/api/sessions/' + encodeURIComponent(name) + '/log?lines=' + state.depth)
      .then(function (data) {
        if (!data || state.session !== name) { state.growing = false; return; }
        if (data.__status) { state.growing = false; updatePrevPill(); setStatus('불러오기 실패', 'var(--con-err)'); return; }
        /* Fetched at once so the lines are ready early, applied only once the
         * fling has stopped (see whenSettled). `growing` stays up until then:
         * a second request behind a fling still in flight would only queue a
         * redraw that displaces this one. */
        whenSettled(function () {
          state.growing = false;
          /* The freeze may have arrived while this was in flight: a find
           * opened after an automatic grow started must not have the pane
           * rebuilt underneath its matches. */
          if (state.session !== name) return;
          if (held()) { updatePrevPill(); return; }
          if (findOpen() && !deliberate) return;
          state.cols = data.cols || 0;
          state.hash = data.hash || '';
          var before = state.lines ? state.lines.length : 0;
          var fromBottom = el.tail.scrollHeight - el.tail.scrollTop;
          /* NOT named `held`: `var held` hoists over the held() predicate
           * used above in this same callback, and calling it then threw
           * "held is not a function" -- every scroll-up grow died there. */
          var hit = findOpen() && fnd.hits[fnd.at] ? fnd.hits[fnd.at] : null;
          renderTail(data.log || '', data);
          rememberTail(name, data);
          el.tail.scrollTop = el.tail.scrollHeight - fromBottom;
          updateEndPill();
          var gained = (state.lines ? state.lines.length : 0) - before;
          /* Older lines arrive above, so every match moved down by `gained`.
           * Re-point at the same one rather than jumping back to the first. */
          if (hit && gained > 0) {
            for (var h = 0; h < fnd.hits.length; h++) {
              if (fnd.hits[h].line === hit.line + gained
                  && fnd.hits[h].start === hit.start) {
                fnd.at = h;
                paintCurrent(false);
                renderFindCount();
                break;
              }
            }
          }
          if (gained <= 0) {
            /* The pane has no more history: stop asking on every scroll. */
            state.exhausted = true;
            state.depth = was;
            /* The pill was last decided while a deepening was still possible.
             * Nothing else repaints on a zero-gain answer, so it would have
             * sat there enabled with nowhere to go. */
            updatePrevPill();
            setStatus('더 이상 이전 내용이 없습니다', 'var(--con-muted)');
          } else {
            setStatus('이전 ' + gained + '줄 불러옴', 'var(--con-ok)');
            if (after) after(gained);
          }
        });
      })
      .catch(function () { state.growing = false; updatePrevPill(); setStatus('불러오기 실패', 'var(--con-err)'); });
  }

  function startPolling() {
    stopPolling();
    pollTail();
    state.timer = setInterval(pollTail, POLL_MS);
  }

  function stopPolling() {
    if (state.timer) clearInterval(state.timer);
    state.timer = null;
  }

  /* --- back to live ------------------------------------------------------ */

  /* Everything that can leave the console looking dead, undone in one call:
   * a hold freezing the pane, a find holding it, a fling whose
   * lease never expired, a reader parked in history, a poll timer lost to a
   * backgrounded tab. The pill presses it; so does Enter.
   *
   * Exactly one request goes out, whichever path got here: unhold()
   * restarts the poll (which polls immediately) when it is the thing that
   * stopped it, and the branches below cover the cases where it was not. */
  var recoveredEnter = false;

  function resumeLive(focusInput) {
    if (!state.session) return;
    if (el.results) el.results.showLog();
    closeFind();
    /* Whether anything was polling BEFORE the thaw: unhold() restarts
     * the timer only when it was the hold that stopped it, and a timer
     * that was already running has to be given its own poll below. Getting
     * this wrong is silent -- the console comes back and then sits on the
     * same stale pane until the next tick. */
    var hadTimer = !!state.timer;
    unhold();
    state.skipped = 0;
    /* A lost touchend, or a queued repaint waiting on a fling that ended
     * without a final scroll event: both hold repaints off on their own. */
    touchUntil = 0;
    if (settleTimer) { clearTimeout(settleTimer); settleTimer = null; }
    /* Dropping the queued repaint drops the callback that would have cleared
     * this, and a growTail() that never finishes blocks every later one. */
    onSettled = null;
    state.growing = false;
    state.pinned = true;
    endWalk();                      /* back at the end: the walk is over */
    if (el.tail) el.tail.scrollTop = el.tail.scrollHeight;
    updateEndPill();
    if (!state.timer) {
      startPolling();              /* polls at once */
    } else if (hadTimer) {
      /* The timer never stopped, so nothing above has asked for anything.
       * What is on screen may be a pane the poll skipped: ask for the whole
       * thing rather than for the difference. */
      state.hash = '';
      pollTail(true);
    }
    /* else: unhold() restarted the timer, which polled on the way in. */
    if (focusInput !== false && el.input) {
      el.input.focus();
      var end = el.input.value.length;
      try { el.input.setSelectionRange(end, end); } catch (err) { /* not yet focusable */ }
    }
  }

  /* Enter anywhere over the console that is not a control means "get me back
   * to work". Deliberately NOT taken in the prompt box: an empty Enter there
   * already sends a bare newline to tmux, which is how a Claude Code prompt
   * gets confirmed, and stealing it because the screen happened to be frozen
   * would swallow the one key the reader needed most. Buttons and links keep
   * their Enter too -- there it is the press. */
  function interactiveTarget(node) {
    if (!node || !node.tagName) return false;
    var t = node.tagName;
    return t === 'INPUT' || t === 'TEXTAREA' || t === 'BUTTON' || t === 'A'
        || t === 'SELECT' || node.isContentEditable;
  }

  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Enter' || e.defaultPrevented || e.repeat) return;
    if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
    if (e.isComposing || e.keyCode === 229) return;
    if (!state.session || keysTaken() || quadMenuOpen()) return;
    if (interactiveTarget(e.target)) return;
    e.preventDefault();
    recoveredEnter = true;
    resumeLive();
    setStatus('\uc785\ub825\ucc3d\uc73c\ub85c \ub3cc\uc544\uc654\uc2b5\ub2c8\ub2e4 \u00b7 \uc790\ub3d9 \ub530\ub77c\uac00\uae30', 'var(--con-muted)');
  });

  /* --- jump to the end --------------------------------------------------- */

  /* A phone reopens the console where it was left, which after a day is
   * hundreds of lines up with no sign of how far. The pill appears once the
   * bottom is more than a screenful away and says how to get back in one tap.
   * Half a screen, floor 240px: anything closer is a scroll, not a journey. */
  function endDistance() {
    if (!el.tail) return 0;
    return el.tail.scrollHeight - el.tail.scrollTop - el.tail.clientHeight;
  }

  /* One full pane, not half of one. At half a screen the pill sat over lines
   * the reader could still see the bottom of -- it covered the output to
   * offer a trip you had not left for yet. A page is the point where the
   * bottom is genuinely off-screen and getting back is worth a button. */
  function updateEndPill() {
    if (!el.endPill) return;
    var far = !!state.session && endDistance() > el.tail.clientHeight * 2;
    el.endPill.style.display = far ? 'inline-flex' : 'none';
    updatePrevPill();
  }

  /* --- back to the previous request -------------------------------------- */

  /* Where the walk stands, counted from the NEWEST submitted request: 1 is the
   * last thing the reader sent, 2 the one before it.
   *
   * Not a line number: the pane is a fixed window on a growing transcript, and
   * older history arrives 400 lines at a time ABOVE what is drawn, so an index
   * names a different line a moment later. Not the text either -- the same
   * request sent twice makes two identical lines, and "the nearest occurrence"
   * then handed the walk back the turn it had just left.
   *
   * Counted from the end, neither the window sliding nor a prepend can move it,
   * because both only ever change what is above. A newly SENT request would --
   * so sending clears the walk, which is what going back to work means anyway.
   *
   *   -> the line the walk stands on, or -1 when there is no walk.
   */
  function walkLine() {
    if (!state.walk || !state.lines) return -1;
    var at = submittedLines(state.lines);
    var i = at.length - state.walk;
    return i >= 0 && i < at.length ? at[i] : -1;
  }

  /* Is the walk still the reader's position, or have they moved on?
   *
   * It stays theirs while the landing is anywhere from one pane above the view
   * down to the bottom of it. Above that band, live output has pushed it out of
   * sight over many repaints; below it, the reader has scrolled up past it by
   * hand. Either way their eyes are the mark now, not the last press.
   *
   * Asked only when the reader presses, never while painting: a repaint that
   * prepends history has the new rows in the DOM before the scroll position is
   * restored, and judged in that instant every landing looks hundreds of rows
   * below the view. Answering there deleted walks that were perfectly alive. */
  function walkOwnsView() {
    var line = walkLine();
    if (line < 0) return false;
    var node = el.tail.querySelector('[data-line="' + line + '"]');
    if (!node) return true;             /* not drawn yet; trust the count */
    var box = el.tail.getBoundingClientRect();
    var top = node.getBoundingClientRect().top;
    return top >= box.top - el.tail.clientHeight && top <= box.bottom;
  }

  /* The turn to jump to, or -1.
   *
   * Mid-walk it is simply the turn before the one we stand on -- counted in the
   * transcript, not measured on screen. Geometry cannot do this job: two
   * requests three lines apart both sit inside the pane after a jump, and
   * "above the top edge" then skips the nearer one.
   *
   * Cold, with no walk in progress, geometry is all there is: the nearest turn
   * whose FIRST row is above the top edge. First row, not last -- a long
   * request rejoined by capture-pane -J wraps to most of the pane, and judged
   * by its last row it was unreachable with its opening words already gone. */
  function prevPromptLine() {
    if (!el.tail || !state.lines) return -1;
    var at = submittedLines(state.lines);
    if (!at.length) return -1;
    var k;
    var line = walkLine();
    if (line >= 0) {
      k = at.length - state.walk;
      return k > 0 ? at[k - 1] : -1;
    }
    var nodes = el.tail.querySelectorAll('[data-line]');
    var top = el.tail.getBoundingClientRect().top;
    for (k = at.length - 1; k >= 0; k--) {
      var node = nodes[at[k]];
      if (node && node.getBoundingClientRect().top < top - 2) return at[k];
    }
    return -1;
  }

  /* Older history is fetched a page at a time, so the oldest turn in the window
   * is usually not the oldest turn there is. A reader mid-walk is offered the
   * next page rather than a button that vanishes -- and so is a pane holding no
   * turn at all: that is a long answer that has pushed its request out of the
   * window, not a session with nothing to walk back to.
   *
   * The grow's own refusals are part of the test: a held pane cannot be grown,
   * and a button that does nothing when pressed -- no movement, no fetch, no
   * word -- is worse than an absent one. */
  function canDeepenForWalk() {
    return !state.exhausted && !state.growing && !held()
      && state.depth < MAX_TAIL_LINES && !!state.lines;
  }

  function updatePrevPill() {
    if (!el.prevPill) return;
    var busy = seekBusy();
    /* The find bar owns the top of the pane while it is open, full width.
     * A seek in flight keeps the pill up: canDeepenForWalk says no while a
     * grow is running, and the button vanishing mid-search read as failure. */
    var show = !!state.session && !findOpen()
      && (busy || prevPromptLine() >= 0 || canDeepenForWalk());
    el.prevPill.style.display = show ? 'inline-flex' : 'none';
    var label = busy ? PREV_LABEL_BUSY : PREV_LABEL;
    if (el.prevLabel.nodeValue !== label) el.prevLabel.nodeValue = label;
    if (busy) {
      el.prevPill.setAttribute('data-seeking', '');
      el.prevPill.setAttribute('aria-busy', 'true');
    } else {
      el.prevPill.removeAttribute('data-seeking');
      el.prevPill.removeAttribute('aria-busy');
    }
  }

  /* Clear of the pill itself. Landing the prompt flush at the top edge puts it
   * under the button that was just pressed -- the one line the press was for,
   * hidden by the press. So it lands just below, and what follows it -- the
   * answer to that request -- fills the rest of the pane. */
  var PROMPT_HEAD = 56;

  /* The glow on the request just landed on. Kept by ordinal from the end, like
   * the walk, because a page of history prepended mid-glow renumbers every
   * row; and by start time, so a repaint -- which rebuilds the rows -- picks
   * the fade up where it was instead of dropping it or starting it over. */
  var landed = null;

  function flashLanded(ordinal) {
    landed = { ordinal: ordinal, t0: Date.now() };
    paintLanded();
  }

  function paintLanded() {
    if (!el.tail) return;
    var old = el.tail.querySelectorAll('.con-landed');
    for (var k = 0; k < old.length; k++) {
      old[k].classList.remove('con-landed');
      old[k].style.animationDelay = '';
    }
    if (!landed || !state.lines) return;
    var age = Date.now() - landed.t0;
    if (age >= LANDED_MS) { landed = null; return; }
    var at = submittedLines(state.lines);
    var line = at[at.length - landed.ordinal];
    if (line === undefined) return;
    /* The request plus the rows it wrapped onto -- the same rule
     * findLastSubmitted uses to rejoin it. */
    var end = line;
    while (end + 1 < state.lines.length && /^[\s\u00a0]{2,}\S/.test(state.lines[end + 1])) end++;
    for (var i = line; i <= end; i++) {
      var node = el.tail.querySelector('[data-line="' + i + '"]');
      if (!node) continue;
      node.style.animationDelay = age ? -age + 'ms' : '';
      node.classList.add('con-landed');
    }
    /* Taken off when it ends, so the class means "glowing now". */
    clearTimeout(paintLanded.timer);
    paintLanded.timer = setTimeout(paintLanded, LANDED_MS - age + 20);
  }

  /* scrollIntoView is not used: it walks up the ancestors and has scrolled the
   * sheet itself out of place. */
  function landOnPrompt(line) {
    var node = el.tail.querySelector('[data-line="' + line + '"]');
    if (!node) return false;
    var at = submittedLines(state.lines);
    var ordinal = at.length - at.indexOf(line);
    if (ordinal <= 0) return false;
    var box = el.tail.getBoundingClientRect();
    /* A pane shorter than the offset would put the prompt below the fold. */
    var head = Math.min(PROMPT_HEAD, Math.max(0, el.tail.clientHeight - 24));
    el.tail.scrollTop += node.getBoundingClientRect().top - box.top - head;
    state.walk = ordinal;
    /* The reader has left the end: the poll must stop dragging them back. */
    state.pinned = false;
    updateEndPill();
    flashLanded(ordinal);
    return true;
  }

  /* Bumped by everyone who takes the pane over from the walk. A deferred
   * landing compares it and gives up: the fetch behind a press to deepen is
   * still in flight when Enter takes the reader back to live, and landing then
   * undid that -- scrolled them away, and set pinned back to false. */
  var walkAsk = 0;

  /* One call for "the walk is over": forget where it stood, and refuse the
   * landing of any press still in flight. */
  function endWalk() {
    state.walk = null;
    walkAsk += 1;
  }

  /* A press with no turn in the window loads page after page until one
   * appears, then lands on it. `seekAsk` is the press that started it; the
   * seek is live while that press is still the latest (walkAsk -- anything
   * that takes the pane over bumps it) and a page is on its way. */
  var seekAsk = 0;

  function seekBusy() {
    return seekAsk !== 0 && seekAsk === walkAsk && state.growing;
  }

  function seekPrompt(ask, name) {
    growTail(true, function () {
      if (ask !== walkAsk || state.session !== name || findOpen() || held()) {
        seekAsk = 0;
        updatePrevPill();
        return;
      }
      var line = prevPromptLine();
      if (line >= 0) {
        seekAsk = 0;
        if (landOnPrompt(line)) setStatus(PREV_LANDED, 'var(--con-muted)');
        updatePrevPill();
        return;
      }
      if (canDeepenForWalk()) { seekPrompt(ask, name); return; }
      seekAsk = 0;
      updatePrevPill();
      setStatus('\uc774\uc804 \uc694\uccad\uc744 \ucc3e\uc9c0 \ubabb\ud588\uc2b5\ub2c8\ub2e4', 'var(--con-muted)');
    });
    /* After the call, not before: canDeepenForWalk is false once the grow is
     * running, and only seekBusy keeps the pill up through it. A grow that
     * refused to start leaves growing down, and the pill goes back to normal. */
    updatePrevPill();
  }

  function gotoPrevPrompt() {
    if (el.results && el.results.stepAnswer(-1)) return;
    if (!state.session || !state.lines) return;
    /* Already loading towards one. A second press would bump walkAsk and
     * cancel the search it is waiting on. */
    if (seekBusy()) return;
    /* Asked here, where the layout has settled, and nowhere else. */
    if (state.walk && !walkOwnsView()) state.walk = null;
    var ask = ++walkAsk;
    var name = state.session;
    var line = prevPromptLine();
    if (line >= 0) {
      if (landOnPrompt(line)) setStatus(PREV_LANDED, 'var(--con-muted)');
      return;
    }
    if (!canDeepenForWalk()) return;
    if (!submittedLines(state.lines).length) {
      /* No turn in the window to land on: from the top of what is loaded,
       * load the pages above until one shows up, and land there. */
      el.tail.scrollTop = 0;
      state.pinned = false;
      updateEndPill();
      seekAsk = ask;
      seekPrompt(ask, name);
      return;
    }
    /* Past the oldest loaded turn: fetch a page and carry the walk into it.
     * Deliberate, because this is a press, not a scroll. */
    growTail(true, function () {
      if (ask !== walkAsk || state.session !== name) return;
      if (findOpen() || held()) return;
      var deeper = prevPromptLine();
      if (deeper >= 0) landOnPrompt(deeper);
      updatePrevPill();
    });
  }

  /* --- find in the output ------------------------------------------------ */

  /* The session palette on Ctrl+F answers "which session"; this answers "where
   * in this one". Ctrl/Cmd+Shift+F rather than plain Ctrl+F so the palette
   * keeps the key every hand here already knows, and the header carries a
   * button for the phone, which has no chord at all.
   *
   * The pane freezes while the bar is open -- the same freeze a selection
   * uses, by a different reason -- because a match on line 12 is worth nothing
   * if the next poll shifts line 12 somewhere else. */
  var fnd = { root: null, input: null, count: null, more: null,
              open: false, q: '', hits: [], at: 0 };

  function findOpen() { return fnd.open; }

  function buildFindBar() {
    var bar = document.createElement('div');
    bar.id = 'con-find';
    bar.setAttribute('role', 'search');
    bar.style.cssText = [
      'display:none', 'position:absolute', 'left:8px', 'right:8px', 'top:8px',
      'z-index:4', 'align-items:center', 'gap:6px',
      'padding:6px', 'border-radius:12px',
      'background:var(--con-sheet)', 'box-shadow:0 8px 24px rgba(16,24,40,0.28)',
    ].join(';');

    var input = document.createElement('input');
    input.type = 'text';
    input.id = 'con-find-input';
    input.placeholder = '출력 내용 검색';
    input.setAttribute('aria-label', '출력 내용 검색');
    input.autocomplete = 'off';
    input.autocapitalize = 'off';
    input.spellcheck = false;
    input.style.cssText = [
      /* 16px or iOS zooms the whole sheet in on focus and stays there. */
      'flex:1', 'min-width:0', 'font-size:16px', 'padding:7px 10px',
      'border-radius:9px', 'background:var(--con-well)', 'color:var(--con-text)',
      'border:1px solid var(--con-edge,rgba(128,128,128,0.25))', 'outline:none',
    ].join(';');
    input.addEventListener('input', function () { runFind(input.value, 0); });
    input.addEventListener('keydown', onFindKey);

    var count = document.createElement('span');
    /* aria-live, not role="status": the console already has one status line
     * and the page selects it as `[role=status]`. A second one here shadowed
     * it -- everything the console said went to an element that was not on
     * screen, and the reader was told nothing. */
    count.setAttribute('aria-live', 'polite');
    count.style.cssText = 'flex-shrink:0;font-size:11px;color:var(--con-muted);'
      + 'min-width:52px;text-align:center;';

    var prev = document.createElement('button');
    prev.type = 'button';
    prev.appendChild(icon('up', 15));
    prev.setAttribute('aria-label', '이전 결과');
    styleBtn(prev, 'icon');
    prev.addEventListener('click', function () { stepFind(-1); });

    var next = document.createElement('button');
    next.type = 'button';
    next.appendChild(icon('down', 15));
    next.setAttribute('aria-label', '다음 결과');
    styleBtn(next, 'icon');
    next.addEventListener('click', function () { stepFind(1); });

    /* The pane holds a window off the end of the session, 40 lines to start
     * with. A search that finds nothing there has usually found nothing YET,
     * and saying "0" without offering the rest is a lie by omission. */
    var more = document.createElement('button');
    more.type = 'button';
    more.textContent = '더 불러오기';
    styleBtn(more, '');
    more.style.cssText = 'display:none;min-height:34px;padding:0 10px;font-size:12px;';
    more.addEventListener('click', function () { growTail(true); });

    var close = document.createElement('button');
    close.type = 'button';
    close.appendChild(icon('close', 15));
    close.setAttribute('aria-label', '검색 닫기');
    styleBtn(close, 'icon');
    close.addEventListener('click', function () { closeFind(true); });

    bar.appendChild(input);
    bar.appendChild(count);
    bar.appendChild(prev);
    bar.appendChild(next);
    bar.appendChild(more);
    bar.appendChild(close);

    fnd.root = bar;
    fnd.input = input;
    fnd.count = count;
    fnd.more = more;
    return bar;
  }

  function openFind() {
    build();
    if (!state.session) return;
    if (el.results) el.results.showLog();
    /* The palette owns the keyboard when it is up, and two overlays claiming
     * Escape is how one press closed both. */
    closeSearch();
    closeQuadMenu();
    /* Two freeze reasons at once is a state nobody can reason about: the
     * hold and the find bar would each be waiting for the other to let
     * go of the pane. A search replaces a hold. */
    unhold();
    fnd.open = true;
    fnd.root.style.display = 'flex';
    endWalk();                           /* a landing in flight is not wanted */
    updatePrevPill();                    /* the bar covers the pill's slot */
    setFrozen(true);
    stopPolling();
    fnd.input.focus();
    fnd.input.select();
    runFind(fnd.input.value, 0);
  }

  /* `live` is a close the reader asked for: it hands the caret back to the
   * prompt box and lets the pane run again. A close on the way out of the
   * session (hide/show) must not touch either. */
  function closeFind(live) {
    if (!fnd.open) return;
    fnd.open = false;
    fnd.root.style.display = 'none';
    updatePrevPill();
    fnd.hits = [];
    fnd.at = 0;
    fnd.q = '';
    clearMatches();
    setFrozen(held());
    if (!live) return;
    if (el.input && state.session) el.input.focus();
    /* A hold made before the find still owns the freeze. */
    if (state.session && !state.timer && !frozen()) startPolling();
  }

  function onFindKey(e) {
    /* Chords keep going: Ctrl+F is still the session palette and Ctrl+Shift+F
     * still re-selects the query, and swallowing them here made both dead
     * keys whenever the caret sat in this box. What the bar stops is the
     * plain keys the console spends on the session -- Shift+Tab, the digits
     * -- which are letters while a search is being typed. keysTaken() stands
     * the chorded ones down separately. */
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    e.stopPropagation();
    if (e.isComposing || e.keyCode === 229) return;   /* the IME's key */
    if (e.key === 'Enter') {
      e.preventDefault();
      stepFind(e.shiftKey ? -1 : 1);
      return;
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      stepFind(e.key === 'ArrowDown' ? 1 : -1);
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      closeFind(true);
    }
  }

  /* Plain case-insensitive substring, not a regex: what is being searched is
   * a terminal's output, where brackets and dots are text. */
  /* Case-folded one character at a time, keeping the string the same length.
   * String.toLowerCase() does not: 'İ' lowercases to two code units, which
   * slid every offset after it and produced hits that pointed at nothing --
   * counted in the bar, impossible to paint. */
  function fold(text) {
    var out = '';
    for (var i = 0; i < text.length; i++) {
      var c = text.charAt(i).toLowerCase();
      out += c.length === 1 ? c : c.charAt(0);
    }
    return out;
  }

  function findMatches(lines, query) {
    var hits = [];
    var q = fold(String(query || ''));
    if (!q || !lines) return hits;
    for (var i = 0; i < lines.length; i++) {
      var hay = fold(lines[i]);
      var from = 0;
      for (;;) {
        var at = hay.indexOf(q, from);
        if (at === -1) break;
        hits.push({ line: i, start: at, end: at + q.length });
        from = at + q.length;   /* no overlapping matches */
        if (hits.length > 2000) return hits;   /* a pane is not a corpus */
      }
    }
    return hits;
  }

  function runFind(query, at) {
    fnd.q = query;
    fnd.hits = findMatches(state.lines, query);
    fnd.at = Math.min(Math.max(0, at || 0), Math.max(0, fnd.hits.length - 1));
    clearMatches();
    paintMatches();
    renderFindCount();
  }

  function stepFind(dir) {
    if (!fnd.hits.length) return;
    fnd.at = (fnd.at + dir + fnd.hits.length) % fnd.hits.length;
    paintCurrent(true);
    renderFindCount();
  }

  function renderFindCount() {
    var n = fnd.hits.length;
    var loaded = state.lines ? state.lines.length : 0;
    fnd.count.textContent = !fnd.q ? String(loaded) + '줄'
                          : n ? (fnd.at + 1) + '/' + n
                          : '없음';
    /* Offered whenever there is more to load, not only at zero results: the
     * match you want may be older than the window as easily as absent. */
    var canGrow = !state.exhausted && state.depth < MAX_TAIL_LINES;
    fnd.more.style.display = (fnd.q && canGrow) ? 'inline-flex' : 'none';
  }

  function clearMatches() {
    if (!el.tail) return;
    var marks = el.tail.querySelectorAll('[data-find-hit]');
    for (var i = 0; i < marks.length; i++) {
      var m = marks[i];
      var parent = m.parentNode;
      if (!parent) continue;
      while (m.firstChild) parent.insertBefore(m.firstChild, m);
      parent.removeChild(m);
      /* Splitting left the line as several text nodes; rejoin them so the
       * next search walks the same offsets it computed against the string. */
      parent.normalize();
    }
  }

  /* Wrap one character range of a rendered line. The line's text nodes
   * concatenate to exactly state.lines[i] -- linkifyLines splits the same
   * string -- so a character offset into the string is a walk over them. */
  function markRange(div, start, end) {
    var walker = document.createTreeWalker(div, NodeFilter.SHOW_TEXT, null, false);
    var pos = 0, node, startNode = null, startOff = 0, endNode = null, endOff = 0;
    while ((node = walker.nextNode())) {
      var len = node.nodeValue.length;
      if (startNode === null && pos + len > start) {
        startNode = node;
        startOff = start - pos;
      }
      if (startNode !== null && pos + len >= end) {
        endNode = node;
        endOff = end - pos;
        break;
      }
      pos += len;
    }
    if (startNode === null || endNode === null) return null;
    var range = document.createRange();
    range.setStart(startNode, startOff);
    range.setEnd(endNode, endOff);
    var mark = document.createElement('mark');
    mark.setAttribute('data-find-hit', '');
    mark.style.cssText = 'background:rgba(250,204,21,0.35);color:inherit;'
      + 'border-radius:2px;';
    try {
      range.surroundContents(mark);
    } catch (err) {
      /* The match runs across a link boundary: surroundContents refuses a
       * range that only half-contains an element, so move the contents in. */
      try {
        mark.appendChild(range.extractContents());
        range.insertNode(mark);
      } catch (err2) {
        return null;
      }
    }
    return mark;
  }

  function paintMatches() {
    if (!el.tail || !fnd.hits.length) return;
    var rows = el.tail.querySelectorAll('[data-line]');
    for (var i = 0; i < fnd.hits.length; i++) {
      var hit = fnd.hits[i];
      var row = rows[hit.line];
      if (!row) continue;
      var mark = markRange(row, hit.start, hit.end);
      if (mark) mark.setAttribute('data-find-index', String(i));
    }
    paintCurrent(true);
  }

  function paintCurrent(scroll) {
    if (!el.tail) return;
    var marks = el.tail.querySelectorAll('[data-find-hit]');
    for (var i = 0; i < marks.length; i++) {
      var on = marks[i].getAttribute('data-find-index') === String(fnd.at);
      marks[i].style.background = on ? 'rgba(250,204,21,0.85)' : 'rgba(250,204,21,0.35)';
      marks[i].style.color = on ? '#1f2937' : 'inherit';
      if (on && scroll && marks[i].scrollIntoView) {
        marks[i].scrollIntoView({ block: 'center' });
      }
    }
    updateEndPill();
  }

  document.addEventListener('keydown', function (e) {
    if (!state.session) return;
    if (e.key !== 'f' && e.key !== 'F') return;
    if (!(IS_MAC ? e.metaKey : e.ctrlKey) || !e.shiftKey || e.altKey) return;
    if (el.results && el.results.ownsKeys()) return;
    if (sheetOpen() || helpOpen() || e.defaultPrevented) return;
    if (e.isComposing || e.keyCode === 229) return;
    e.preventDefault();
    if (findOpen()) { fnd.input.focus(); fnd.input.select(); return; }
    hideHints();
    openFind();
  });

  /* --- speech to text ---------------------------------------------------- */

  /* Hold the key and talk; let go and the clip goes to /api/stt. A short tap
   * (under 350ms) starts a recording that the next tap stops -- a long
   * sentence with the finger off the glass. Either way the words land in the
   * input box as a draft, appended at the caret, and nothing is sent: the
   * transcript can be wrong, and Enter is the check. */
  var stt = { rec: null, stream: null, chunks: [], startedAt: 0, holding: false,
              enabled: false, busy: false, tick: null, target: null,
              audio: null, raf: 0, level: 0, quiet: false,
              peak: 0, metered: false,
              cap: null, wake: null, wakePending: false,
              pressAt: 0, micOpenMs: 0, recAt: 0, releaseAt: 0,
              hidden: false, firstGrant: null };

  /* The key shows the phase: red and pulsing while listening, amber with a
   * turning icon while the clip is being transcribed, plain otherwise. */
  /* A live meter off the local stream: the ring around the key grows with
   * what the mic actually hears. It costs nothing -- no server, no API --
   * and it is the honest answer to "is my voice going in", which a canned
   * pulse cannot give. A mic that is connected but dead (a bad earbud) shows
   * a flat ring, and after a second of that the status line says so. */
  function activeMic() { return stt.target ? stt.target.button : el.mic; }

  function micStatus(text, color) {
    if (!stt.target || !stt.target.question) return setStatus(text, color);
    var notice = el.root.querySelector('[data-mic-status]');
    notice.hidden = !text;
    notice.style.color = color || 'var(--con-muted)';
    notice.textContent = text;
  }

  function micLevelStart(stream) {
    var button = activeMic();
    micLevelStop();
    stt.metered = false;
    var Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx || !button) return;
    var ctx;
    try { ctx = new Ctx(); } catch (e) { return; }
    if (ctx.resume) { try { ctx.resume(); } catch (e) { /* already running */ } }
    var analyser = ctx.createAnalyser();
    analyser.fftSize = 256;
    analyser.smoothingTimeConstant = 0.5;
    try { ctx.createMediaStreamSource(stream).connect(analyser); }
    catch (e) { try { ctx.close(); } catch (e2) { /* gone */ } return; }

    stt.audio = ctx;
    stt.quiet = false;
    stt.peak = 0;
    button.setAttribute('data-level', '');   /* stands down the canned pulse */

    var buf = new Uint8Array(analyser.fftSize);
    var loudAt = Date.now();
    var frame = function () {
      analyser.getByteTimeDomainData(buf);
      var sum = 0;
      for (var i = 0; i < buf.length; i++) {
        var v = (buf[i] - 128) / 128;
        sum += v * v;
      }
      /* RMS is small for speech; the root spreads the quiet end where the
       * eye needs the resolution. */
      var level = Math.min(1, Math.sqrt(Math.sqrt(sum / buf.length) * 3));
      stt.level = level;
      if (level > stt.peak) stt.peak = level;
      if (level > 0.12) loudAt = Date.now();
      // The recorder can already hold speech while a cold Web Audio graph
      // still returns zeros. Require samples for at least half the clip
      // before using a flat meter as evidence of silence.
      stt.metered = ctx.currentTime * 1000 >= (performance.now() - stt.recAt) / 2;
      stt.quiet = stt.metered && Date.now() - loudAt > 1500;
      button.style.boxShadow = '0 0 0 ' + (2 + level * 12).toFixed(1) + 'px rgba(239,68,68,' +
        (0.15 + level * 0.35).toFixed(2) + ')';
      stt.raf = requestAnimationFrame(frame);
    };
    stt.raf = requestAnimationFrame(frame);
  }

  function micLevelStop() {
    if (stt.raf) { cancelAnimationFrame(stt.raf); stt.raf = 0; }
    if (stt.audio) { try { stt.audio.close(); } catch (e) { /* already */ } stt.audio = null; }
    stt.level = 0; stt.quiet = false;
    var button = activeMic();
    if (button) { button.style.boxShadow = ''; button.removeAttribute('data-level'); }
  }

  /* Neither recording nor transcribing showed the clock running, so a long
   * upload was indistinguishable from a frozen one. The count ticks in the
   * status line for both. */
  function micTick(label, color, since) {
    micTickStop();
    var paintMicTick = function () {
      var secs = ((Date.now() - since) / 1000).toFixed(1);
      if (stt.quiet) { micStatus('소리가 안 들어옵니다 · 마이크 확인 · ' + secs + '초', 'var(--con-warn)'); return; }
      micStatus(label + ' · ' + secs + '초', color);
    };
    paintMicTick();
    stt.tick = setInterval(paintMicTick, 100);
  }

  function micTickStop() {
    if (stt.tick) { clearInterval(stt.tick); stt.tick = null; }
  }

  function micPhase(phase) {
    if (!phase) { micTickStop(); stt.busy = false; }
    if (phase !== 'recording') micLevelStop();
    var button = activeMic();
    if (!button) return;
    button.removeAttribute('data-listening');
    button.removeAttribute('data-transcribing');
    if (phase === 'recording') button.setAttribute('data-listening', '');
    if (phase === 'transcribing') button.setAttribute('data-transcribing', '');
  }

  function sttAvailable() {
    return stt.enabled && !IS_VSCODE && !!(navigator.mediaDevices
      && navigator.mediaDevices.getUserMedia) && typeof MediaRecorder !== 'undefined';
  }

  function sttInit() {
    fetch(api('/api/stt/config'), { headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (cfg) {
        stt.enabled = !!(cfg && cfg.enabled);
        if (el.mic) el.mic.style.display = sttAvailable() ? '' : 'none';
        if (el.questionMic) el.questionMic.hidden = !sttAvailable();
      })
      .catch(function () { /* no mic, no harm */ });
  }

  function sttMime() {
    var picks = ['audio/mp4', 'audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus'];
    for (var i = 0; i < picks.length; i++) {
      if (MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(picks[i])) return picks[i];
    }
    return '';
  }

  /* Two minutes is longer than any prompt anyone dictates, and short enough
   * that a mic left on by accident costs a rounding error rather than an
   * hour of billed audio. The recording is stopped, not thrown away: what
   * was said up to the wall still gets transcribed. */
  var STT_MAX_MS = 120000;

  /* A screen that sleeps mid-sentence backgrounds the page, and a backgrounded
   * page stops feeding MediaRecorder -- the recording appears to hang with
   * the key still red. Holding the screen awake for the length of a clip is
   * the fix; where the API is missing (older iOS, a non-secure origin) the
   * hard stop below is still the floor. */
  function wakeDrop(lock) {
    /* release() returns a promise and REJECTS when the lock is already gone,
     * which the browser does on its own every time the page is hidden -- the
     * common path here. A try/catch cannot see an async rejection. */
    if (lock && lock.release) { try { lock.release().catch(function () {}); } catch (e) { /* gone */ } }
  }

  function wakeAcquire() {
    /* wakePending, not just stt.wake: the request takes a moment to resolve,
     * and without this a stop-and-start inside that window issued a second
     * request whose lock overwrote the first -- which was then never
     * released, and the screen never slept again. */
    if (!navigator.wakeLock || stt.wake || stt.wakePending) return;
    stt.wakePending = true;
    try {
      navigator.wakeLock.request('screen').then(function (lock) {
        stt.wakePending = false;
        /* The clip ended, or another lock won, while this was in flight. */
        if (!stt.rec || stt.wake) { wakeDrop(lock); return; }
        stt.wake = lock;
      }).catch(function () { stt.wakePending = false; });
    } catch (e) { stt.wakePending = false; }
  }

  function wakeRelease() {
    var lock = stt.wake;
    stt.wake = null;
    stt.wakePending = false;
    wakeDrop(lock);
  }

  function sttStart(button) {
    if (stt.rec || stt.busy || !state.session) return;
    cancelBrief();
    if (el.results) el.results.pauseSpeech();
    var target = stt.target = {button:button, question:button === el.questionMic};
    if (target.question) noteDraft();
    stt.busy = true;
    /* Monotonic stamps for the per-phase breakdown: on a phone it is not
     * obvious whether the wait is the mic opening, the recorder closing, the
     * upload or the transcriber, so each is measured. */
    stt.pressAt = performance.now(); stt.releaseAt = 0;
    stt.hidden = false; stt.firstGrant = null;
    /* Whether this press is the one that raises the permission prompt: its
     * wait is the user deciding, not the mic opening. Left out where the
     * browser cannot say. */
    try {
      navigator.permissions.query({ name: 'microphone' }).then(function (p) {
        if (target === stt.target) stt.firstGrant = p.state !== 'granted';
      }).catch(function () { /* unsupported name */ });
    } catch (e) { /* no permissions API */ }
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      if (target !== stt.target) {
        stream.getTracks().forEach(function (track) { track.stop(); });
        return;
      }
      stt.busy = false;
      stt.stream = stream;
      stt.micOpenMs = performance.now() - stt.pressAt;
      var mime = sttMime();
      var rec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
      stt.rec = rec; stt.chunks = []; stt.startedAt = Date.now();
      rec.addEventListener('dataavailable', function (e) {
        if (stt.rec === rec && e.data && e.data.size) stt.chunks.push(e.data);
      });
      rec.addEventListener('stop', sttFinish);
      rec.start();
      stt.recAt = performance.now();
      micPhase('recording');
      micLevelStart(stream);
      wakeAcquire();
      stt.cap = setTimeout(function () {
        stt.cap = null;
        if (!stt.rec) return;
        setStatus('2\ubd84 \uc81c\ud55c \u00b7 \uc5ec\uae30\uae4c\uc9c0 \uc804\uc0ac\ud569\ub2c8\ub2e4', 'var(--con-warn)');
        stt.holding = false;
        sttStop();
      }, STT_MAX_MS);
      if (navigator.vibrate) { try { navigator.vibrate(15); } catch (e) { /* no haptics */ } }
      micTick('듣는 중', 'var(--con-err)', stt.startedAt);
    }).catch(function (err) {
      if (stt.target !== target) return;
      sttRelease();
      micPhase('');
      var denied = err && (err.name === 'NotAllowedError' || err.name === 'SecurityError');
      micStatus(denied ? '마이크 권한이 거부됨' : '마이크를 열 수 없음', 'var(--con-err)');
    });
  }

  function sttStop() {
    var rec = stt.rec;
    if (!rec) return;
    /* One stop per clip: a second one before the recorder's 'stop' event
     * would finish with the last chunk still on its way. */
    if (stt.releaseAt) return;
    stt.releaseAt = performance.now();
    if (rec.state !== 'inactive') rec.stop(); else sttFinish();
  }

  /* Closing or switching mid-recording: drop the clip, it was for a session
   * that is no longer in front of the user. */
  function sttAbort() {
    var rec = stt.rec;
    if (!stt.target) return;
    micPhase('');
    if (stt.target.question) micStatus('');
    stt.target = null;
    stt.holding = false;
    if (!rec) return;
    rec.removeEventListener('stop', sttFinish);
    if (rec.state !== 'inactive') { try { rec.stop(); } catch (e) { /* already */ } }
    sttRelease();
  }

  function sttRelease() {
    if (stt.cap) { clearTimeout(stt.cap); stt.cap = null; }
    wakeRelease();
    if (stt.stream) stt.stream.getTracks().forEach(function (t) { t.stop(); });
    stt.stream = null; stt.rec = null; stt.chunks = [];
  }

  function sttFinish() {
    var rec = stt.rec;
    if (!rec) return;
    var target = stt.target;
    var mime = rec.mimeType || sttMime() || 'audio/webm';
    var blob = new Blob(stt.chunks, { type: mime });
    var held = Date.now() - stt.startedAt;
    var forSession = state.session;
    var now = performance.now();
    var timing = {
      mic_open_ms: stt.micOpenMs,
      speak_ms: (stt.releaseAt || now) - stt.recAt,
      finalize_ms: stt.releaseAt ? now - stt.releaseAt : 0,
      bytes: blob.size, mime: mime,
      hidden: stt.hidden,
      standalone: !!(navigator.standalone
        || (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches)),
    };
    if (typeof stt.firstGrant === 'boolean') timing.first_grant = stt.firstGrant;
    sttRelease();
    /* A brush of the key, or a clip too short to hold a word. */
    if (held < 400 || blob.size < 1200) { micPhase(''); micStatus('', ''); return; }
    /* Silence still costs a full round trip to the transcriber -- ten seconds
     * of waiting, and the money, to be told nothing was said. The meter
     * already knows: if it ran and never saw a peak worth a syllable, answer
     * here. The threshold sits below speech and above room noise, and the
     * clip is only dropped when the meter actually ran. */
    if (stt.metered && stt.peak < 0.10) {
      micPhase('');
      micStatus('소리가 안 들어왔습니다 · 전송 안 함', 'var(--con-warn)');
      return;
    }
    stt.busy = true;
    micPhase('transcribing');
    micTick('전사 중', 'var(--con-warn)', Date.now());
    var sentAt = performance.now();
    // A side conversation has its own context. Do not use live terminal
    // terms as transcription hints for the question about an older result.
    window.ctbControl.send('/api/stt?session=' + encodeURIComponent(forSession) + (target.question ? '&hints=0' : ''), {
      method: 'POST', body: blob, headers: { 'Content-Type': mime },
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (body) {
        timing.request_ms = performance.now() - sentAt;
        return { status: res.status, body: body };
      });
    }).then(function (r) {
      if (stt.target !== target) return;
      micPhase('');
      if (state.session !== forSession) return;   /* switched away meanwhile */
      if (r.status !== 200) {
        sttReportTiming(timing, null, null, 'http_' + r.status);
        micStatus('전사 실패 (' + r.status + ')' + (r.body.detail ? ' · ' + String(r.body.detail).slice(0, 80) : ''), 'var(--con-err)');
        return;
      }
      var text = (r.body.text || '').trim();
      if (!text) {
        sttReportTiming(timing, r.body.server_ms, null, 'empty');
        micStatus('들리는 말이 없음', 'var(--con-warn)');
        return;
      }
      if (target.question) {
        var box = el.root.querySelector('#ctb-questions textarea');
        if (box.disabled || box.readOnly) return;
        if (!sttDraft(text, box)) { micStatus('질문 길이 제한을 초과했습니다.', 'var(--con-warn)'); return; }
        micStatus('질문 초안에 추가했습니다. 확인 후 보내세요.', 'var(--con-ok)');
        sttReportTiming(timing, r.body.server_ms, null, 'ok');
        return;
      }
      sttDraft(text);
      /* The budget only matters as it runs out, so it is shown from the last
       * quarter on rather than kept as a number nobody reads. */
      var left = (typeof r.body.daily_limit === 'number' && typeof r.body.spent_today === 'number')
        ? r.body.daily_limit - r.body.spent_today : null;
      var draftMsg = '초안 삽입됨 · 확인 후 Enter'
        + (left !== null && left < r.body.daily_limit * 0.25
           ? ' · 오늘 남은 음성 ' + Math.max(0, Math.round(left)) + '초' : '');
      setStatus(draftMsg, 'var(--con-ok)');
      sttReportTiming(timing, r.body.server_ms, draftMsg, 'ok');
    }).catch(function () {
      if (stt.target !== target) return;
      micPhase('');
      if (timing.request_ms === undefined) timing.request_ms = performance.now() - sentAt;
      sttReportTiming(timing, null, null, 'network');
      if (state.session === forSession) micStatus('전사 실패 · 네트워크', 'var(--con-err)');
    });
  }

  /* The phases of one clip, shown for a few seconds in place of the draft
   * notice and then appended to the server's log. Diagnostic only: nothing
   * here may change what the user sees of the transcription, so every failure
   * is swallowed. */
  function sttReportTiming(t, srv, draftMsg, outcome) {
    try {
      var sec = function (ms) { return (ms / 1000).toFixed(1) + 's'; };
      srv = srv || {};
      /* What the user waited on after letting go, apart from the transcriber:
       * the upload (the server's own 'body' clock includes it, so it cannot be
       * taken off the total) plus the reply. Whatever the server spent
       * probing, hinting and transcribing is subtracted; the rest is wire. */
      var inServer = (srv.probe || 0) + (srv.hints || 0) + (srv.transcribe || 0);
      var haveSrv = typeof srv.transcribe === 'number';
      if (haveSrv && typeof t.request_ms === 'number') t.upload_ms = Math.max(0, t.request_ms - inServer);
      if (draftMsg) {
        var line = '마이크 ' + sec(t.mic_open_ms) + ' · 마무리 ' + sec(t.finalize_ms)
          + (typeof t.upload_ms === 'number' ? ' · 전송 ' + sec(t.upload_ms) : '')
          + (haveSrv ? ' · 받아쓰기 ' + sec(srv.transcribe) : '');
        setStatus(line, 'var(--con-muted)');
        setTimeout(function () {
          /* Only put the notice back if nothing else has taken the line. */
          if (el.status && el.status.textContent === line) setStatus(draftMsg, 'var(--con-ok)');
        }, 6000);
      }
      var rec = {};
      Object.keys(t).forEach(function (k) { rec[k] = t[k]; });
      rec.outcome = outcome;
      ['body', 'probe', 'hints', 'transcribe', 'total'].forEach(function (k) {
        if (typeof srv[k] === 'number') rec['srv_' + k + '_ms'] = srv[k];
      });
      window.ctbControl.send('/api/stt/timing', {
        method: 'POST', body: JSON.stringify(rec), headers: { 'Content-Type': 'application/json' },
      }).catch(function () { /* diagnostic */ });
    } catch (e) { /* diagnostic */ }
  }

  /* Into the box at the caret, with a space where two pieces of text meet,
   * saved as the session's draft like typed text, and flashed so the eye
   * finds it. Never submitted. */
  function sttDraft(text, box) {
    box = box || el.input;
    if (!box) return;
    var v = box.value;
    var a = typeof box.selectionStart === 'number' ? box.selectionStart : v.length;
    var b = typeof box.selectionEnd === 'number' ? box.selectionEnd : a;
    var before = v.slice(0, a), after = v.slice(b);
    if (before && !/\s$/.test(before)) text = ' ' + text;
    if (after && !/^\s/.test(after)) text = text + ' ';
    if (box.maxLength > 0 && before.length + text.length + after.length > box.maxLength) return false;
    box.value = before + text + after;
    var caret = before.length + text.length;
    try { box.setSelectionRange(caret, caret); } catch (e) { /* not focusable yet */ }
    if (box !== el.input) {
      box.dispatchEvent(new Event('input', {bubbles:true}));
      box.focus({preventScroll:true});
      return true;
    }
    if (state.session) { state.drafts[state.session] = box.value; saveDrafts(); }
    box.classList.remove('con-flash');
    void box.offsetWidth;
    box.classList.add('con-flash');
    /* A clip recorded before the new-session sheet went up can land after it:
     * focusing here would take the caret out of the sheet and put it in a
     * prompt box nobody can see, where the next Enter sends to a session. The
     * text still lands; the caret stays where the eyes are. */
    if (!sheetOpen()) box.focus();
  }

  function bindMic(btn) {
    var pressedAt = 0;
    btn.addEventListener('pointerdown', function (e) {
      if (e.button && e.button !== 0) return;
      e.preventDefault();
      pressedAt = Date.now();
      if (stt.rec) { sttStop(); pressedAt = 0; return; }   /* tap-toggle: second tap stops */
      if (stt.busy) return;
      stt.holding = true;
      /* The release must reach us even if the thumb drifts off the key while
       * talking; capture makes pointerup ours wherever it lands. */
      if (btn.setPointerCapture && e.pointerId != null) {
        try { btn.setPointerCapture(e.pointerId); } catch (err) { /* mouse without capture */ }
      }
      sttStart(btn);
    });
    /* Keep the caret -- and the soft keyboard -- in the box. A button press
     * blurs the textarea on iOS unless the touch is claimed here, and the
     * keyboard folding away made the whole sheet jump on every recording. */
    btn.addEventListener('touchstart', function (e) { e.preventDefault(); }, { passive: false });
    btn.addEventListener('mousedown', function (e) { e.preventDefault(); });
    var up = function () {
      if (!stt.holding || activeMic() !== btn) return;
      stt.holding = false;
      /* A short press is a toggle: leave it recording until the next tap. */
      if (Date.now() - pressedAt < 350) {
        micStatus('녹음 중 · 탭하면 정지', 'var(--con-err)');
        return;
      }
      sttStop();
    };
    btn.addEventListener('pointerup', up);
    btn.addEventListener('pointercancel', up);
    btn.addEventListener('click', function (e) {
      if (e.detail !== 0) return;
      if (stt.rec) sttStop(); else sttStart(btn);
    });
    btn.addEventListener('contextmenu', function (e) { e.preventDefault(); });
  }

  /* --- listen: the session's state, read aloud --------------------------- */

  /* seq marks the request that may still answer: a tap while busy, or a
   * newer request, bumps it, and whatever the old one brings back is dropped. */
  var listenState = { busy: false, speaking: false, seq: 0, ctl: null };

  function listenPhase(btn, phase) {
    btn.removeAttribute('data-busy');
    btn.removeAttribute('data-speaking');
    if (phase === 'busy') btn.setAttribute('data-busy', '');
    if (phase === 'speaking') btn.setAttribute('data-speaking', '');
  }

  function koreanVoices() {
    try {
      return (window.speechSynthesis.getVoices() || []).filter(function (voice) {
        return /^ko(?:[-_]|$)/i.test(voice.lang || ''); // kok is Konkani
      });
    } catch (_) { return []; }
  }

  /* Best Korean voice: premium, then enhanced, then whatever comes first.
   * iOS lists the compact Yuna ahead of the downloaded ones. */
  function koVoice(voices) {
    voices = voices || koreanVoices();
    var best = null, bestRank = -1;
    for (var i = 0; i < voices.length; i++) {
      var v = voices[i];
      var id = String(v.voiceURI || ''), name = String(v.name || '');
      var rank = (/\.premium\./.test(id) || /premium|프리미엄/i.test(name)) ? 2
        : (/\.enhanced\./.test(id) || /enhanced|향상/i.test(name)) ? 1 : 0;
      if (rank > bestRank) { best = v; bestRank = rank; }
    }
    return best;
  }

  function cancelBrief() {
    if (!listenState.busy && !listenState.speaking) return;
    listenState.seq++;
    if (listenState.ctl) listenState.ctl.abort();
    listenState.ctl = null;
    if (listenState.speaking) window.speechSynthesis.cancel();
    listenState.busy = listenState.speaking = false;
    listenPhase(el.listen, '');
  }

  function listenToggle(btn) {
    if (stt.busy || stt.rec) { micStatus('녹음을 마친 뒤 들을 수 있습니다.', 'var(--con-warn)'); return; }
    if (el.results && el.tail.inert) {
      el.results.listen();
      return;
    }
    if (el.results) el.results.pauseSpeech();
    var synth = window.speechSynthesis;
    if (listenState.speaking || listenState.busy) {
      if (listenState.busy) setStatus('요약 취소', 'var(--con-warn)');
      cancelBrief();
      return;
    }
    if (!state.session) return;
    /* iOS Safari only lets speak() through inside the tap itself; after the
     * fetch below it is silently dropped. A zero-volume utterance spoken
     * now unlocks the engine for the real one. It says '.', not nothing:
     * an empty or whitespace-only utterance can be discarded before the
     * engine has woken, which unlocks nothing. */
    try {
      var prime = new SpeechSynthesisUtterance('.');
      prime.volume = 0;
      synth.speak(prime);
    } catch (e) { /* no engine; the real speak will fail the same way */ }
    var forSession = state.session;
    var mine = ++listenState.seq;
    var ctl = window.AbortController ? new AbortController() : null;
    listenState.ctl = ctl;
    listenState.busy = true;
    listenPhase(btn, 'busy');
    setStatus('요약 중…', 'var(--con-warn)');
    var opts = { method: 'POST' };
    if (ctl) opts.signal = ctl.signal;
    window.ctbControl.send('/api/sessions/' + encodeURIComponent(forSession) + '/brief', opts)
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (body) {
          return { status: res.status, body: body };
        });
      }).then(function (r) {
        if (mine !== listenState.seq) return;
        listenState.busy = false;
        listenState.ctl = null;
        /* The answer is about a session the user has since left: speaking it
         * would pass it off as the one now on screen. */
        if (state.session !== forSession) { listenPhase(btn, ''); return; }
        if (r.status !== 200 || !r.body.text) {
          listenPhase(btn, '');
          setStatus('요약 실패 (' + r.status + ')' + (r.body.detail ? ' · ' + String(r.body.detail).slice(0, 80) : ''), 'var(--con-err)');
          return;
        }
        var text = String(r.body.text);
        setStatus(text, 'var(--con-ok)');
        try {
          var u = new SpeechSynthesisUtterance(text);
          u.lang = 'ko-KR';
          var v = koVoice();
          if (v) u.voice = v;
          var done = function () {
            if (listenState.seq !== mine) return;
            listenState.speaking = false;
            listenPhase(btn, '');
          };
          u.onend = done;
          u.onerror = done;
          listenState.speaking = true;
          listenPhase(btn, 'speaking');
          synth.speak(u);
        } catch (e) {
          listenState.speaking = false;
          listenPhase(btn, '');
          setStatus('요약 재생 실패 · 음성 엔진', 'var(--con-err)');
        }
      }, function () {
        if (mine !== listenState.seq) return;   /* aborted by a second tap */
        listenState.busy = false;
        listenState.ctl = null;
        listenPhase(btn, '');
        setStatus('요약 실패 · 네트워크', 'var(--con-err)');
      });
  }

  function bindListen(btn) {
    /* Keep the caret -- and the soft keyboard -- in the box (see bindMic). */
    btn.addEventListener('touchstart', function (e) { e.preventDefault(); }, { passive: false });
    btn.addEventListener('mousedown', function (e) { e.preventDefault(); });
    /* Cancelling touchstart means a touch never becomes a click, so the key
     * acts on pointerup, like the mic. A press has to begin on the key, or a
     * drag that merely ends over it would speak. */
    var armed = false;
    btn.addEventListener('pointerdown', function (e) {
      if (e.button) return;
      armed = true;
    });
    btn.addEventListener('pointercancel', function () { armed = false; });
    btn.addEventListener('pointerup', function (e) {
      if (!armed || e.button) return;
      armed = false;
      listenToggle(btn);
    });
    /* Keyboard activation (Enter/Space) arrives as a click with no pointer. */
    btn.addEventListener('click', function (e) {
      if (e.detail === 0) listenToggle(btn);
    });
  }

  /* --- files: something for the session to work on ---------------------- */

  /* One request per file, raw body, filename in the query.
   *
   * Not FormData: the server takes the body by hand so that the control token
   * is checked before a byte is read, and ctbControl.send cannot carry it
   * anyway -- it hard-codes Content-Type: application/json, which would
   * destroy a multipart boundary. The token is attached here instead, with
   * the same 403 re-prompt ctbControl performs.
   *
   * The session is passed in, never read from state: the picker takes a beat
   * on a phone, and a switch while it is open would otherwise drop another
   * project's path into the box in front of you.
   */
  function uploadOne(session, file, onProgress) {
    var url = window.ctbControl.api(
      '/api/sessions/' + encodeURIComponent(session) +
      '/upload?filename=' + encodeURIComponent(file.name || 'upload'));
    /* Scaled to the file, at ~250 KB/s, between 2 and 15 minutes: a flat 2
     * minutes aborted a large zip that was still arriving. 15 minutes is the
     * server's own receive deadline (CTB_UPLOAD_TIMEOUT in this deployment).
     * One deadline for the file, a 403 retry included. It also bounds a
     * request iOS suspended in a backgrounded PWA, which never answers. */
    var deadline = Date.now() + Math.max(120000, Math.min(900000, (file.size || 0) / 250));

    /* XHR, not fetch: fetch says nothing until the response arrives, so a
     * phone sending a long video showed the same "업로드 중…" for minutes.
     * Only XHR reports how much of the body has gone. */
    function attempt() {
      return new Promise(function (resolve, reject) {
        var xhr = new XMLHttpRequest();
        xhr.open('POST', url);
        xhr.setRequestHeader('X-CTB-Secret', window.ctbControl.token() || '');
        xhr.timeout = Math.max(1, deadline - Date.now());
        if (onProgress && xhr.upload) {
          xhr.upload.onprogress = function (e) { onProgress(e.loaded); };
        }
        xhr.onload = function () {
          var body = {};
          try { body = JSON.parse(xhr.responseText) || {}; } catch (e) { /* not JSON */ }
          resolve({ status: xhr.status, body: body });
        };
        /* A browser can abort it itself (a suspended PWA on resume); that
         * is a failed send too, not a promise left hanging. */
        xhr.onerror = xhr.onabort = function () { reject(new TypeError('network')); };
        xhr.ontimeout = function () {
          var e = new Error('timeout');
          e.name = 'AbortError';
          reject(e);
        };
        xhr.send(file);
      });
    }

    return attempt().then(function (r) {
      if (r.status === 403 || r.status === 503) {
        if (!window.ctbControl.recover(r)) return r;
        if (onProgress) onProgress(0, true);
        return attempt();
      }
      return r;
    });
  }

  /* The unit is picked after rounding, so 1023.9KB reads 1.0MB, not 1024KB. */
  function fmtBytes(n) {
    var kb = Math.round(n / 1024);
    if (kb < 1024) return kb + 'KB';
    var mb = n / (1024 * 1024);
    if (mb < 9.95) return mb.toFixed(1) + 'MB';
    if (Math.round(mb) < 1024) return Math.round(mb) + 'MB';
    return (mb / 1024).toFixed(1) + 'GB';
  }

  function fmtLeft(ms) {
    var sec = Math.max(1, Math.round(ms / 1000));
    if (sec < 60) return sec + '초';
    var min = Math.ceil(sec / 60);
    if (min < 60) return min + '분';
    /* Whole hours: at this scale the minutes are noise, and "11시간 18분"
     * pushed the line onto a second row on a phone. */
    return Math.round(sec / 3600) + '시간';
  }

  /* The status line while files go: which file of how many and how far it
   * is, how far the whole batch is, and -- once there is a second of data
   * to go on -- how long the rest should take at the rate so far.
   *   업로드 2/5 · 43% · 전체 31% 12/40MB · 2분 남음
   * Short enough for one line on an iPhone 12: the status line holds its
   * height so the pane above it does not move, and a second line would --
   * which is also why the file's name is not in it; its number is.
   * Pure, so the words are tested without a network. */
  function uploadProgressText(i, n, loaded, size, sentBefore, total, elapsedMs) {
    var mine = Math.min(loaded, size);
    var filePct = size ? Math.floor(mine * 100 / size) : 0;
    var sent = sentBefore + mine;
    var parts = ['업로드 ' + (i + 1) + '/' + n + ' · ' + filePct + '%'];
    var a = fmtBytes(sent), b = fmtBytes(total);
    if (a.slice(-2) === b.slice(-2)) a = a.slice(0, -2);    /* 12/40MB */
    var bytes = a + '/' + b;
    parts.push(n > 1
      ? '전체 ' + (total ? Math.floor(sent * 100 / total) : 0) + '% ' + bytes
      : bytes);
    if (elapsedMs >= 1000 && sent > 0 && sent < total) {
      parts.push(fmtLeft((total - sent) / (sent / elapsedMs)) + ' 남음');
    }
    return parts.join(' · ');
  }

  /* Files go in one at a time rather than all at once: a phone on a hotel
   * network uploading eight photos in parallel is how you get eight timeouts
   * instead of three files. */
  function uploadFiles(session, files) {
    var list = Array.prototype.slice.call(files || []);
    if (!list.length || !session) return;
    var done = [], failed = [];
    var say = function (text, color) {
      if (state.session === session) setStatus(text, color);
    };
    var total = 0;
    list.forEach(function (f) { total += f.size || 0; });
    var sentBefore = 0;       /* bytes of the files already through, failed or not */
    var t0 = Date.now();
    var paintedAt = 0;
    var progress = function (i, loaded, force) {
      var now = Date.now();
      /* Progress events come many times a second; the line is read, not
       * watched frame by frame. */
      if (!force && now - paintedAt < 250) return;
      paintedAt = now;
      var f = list[i];
      say(uploadProgressText(i, list.length, loaded, f.size || 0,
                             sentBefore, total, now - t0), 'var(--con-muted)');
    };

    /* Reason first, name clipped: recorder filenames run past 100 characters
     * and used to push the reason off the end of the status line. */
    function failure(file, reason) {
      var name = file.name || '파일';
      if (name.length > 40) name = name.slice(0, 24) + '…' + name.slice(-12);
      return reason + ' (' + name + ')';
    }

    var chain = Promise.resolve();
    list.forEach(function (file, i) {
      chain = chain.then(function () {
        progress(i, 0, true);
        return uploadOne(session, file, function (loaded, force) {
          progress(i, loaded, !!force);
        }).then(function (r) {
          if (r.status === 200 && r.body.path) done.push(r.body);
          /* A refusal mid-body comes back with the connection closed under
           * it, so the server's reason is often lost; the status still says
           * which ceiling it was. */
          else failed.push(failure(file, r.body.detail || (r.status === 413
                             ? '파일이 너무 큽니다 (서버 업로드 한도 초과)'
                             : r.status === 507
                             ? '업로드 폴더가 가득 찼습니다'
                             : 'HTTP ' + r.status)));
        }).catch(function (e) {
          failed.push(failure(file,
                      e && e.name === 'AbortError' ? '시간 초과' : '전송 실패'));
        }).then(function () {
          sentBefore += file.size || 0;
        });
      });
    });

    chain.then(function () {
      if (done.length) {
        /* The path is the point: the user tells the session what to do with
         * the file in words, so the name has to be in the box, not in a
         * notification that scrolls away. Draft only -- nothing is sent. */
        uploadDraft(session, done.map(function (d) { return d.path; }).join(' '));
      }
      if (failed.length) {
        say((done.length ? done.length + '개 업로드 · ' : '') +
            failed.length + '개 실패 · ' + failed[0], 'var(--con-err)');
      } else if (done.length) {
        say(done.length + '개 업로드됨 · 경로를 입력창에 넣었습니다', 'var(--con-ok)');
      }
    });
  }

  /* Same insertion the transcriber uses, minus the focus: a drop is a mouse
   * gesture and stealing the caret mid-drag is disorienting.
   *
   * Written to the session the upload was FOR, which is not always the one on
   * screen -- a phone upload takes seconds and the user reads something else
   * meanwhile. It used to check `state.session === session` and, when they
   * differed, drop the path on the floor: the file was on disk and its path
   * was nowhere, with no way to get it back but uploading again. The draft
   * store is the session's own, so writing it there is what makes the path
   * still be waiting when they come back. */
  function uploadDraft(session, text) {
    var open = state.session === session;
    var current = open && el.input ? el.input.value : (state.drafts[session] || '');
    if (current && !/\s$/.test(current)) text = ' ' + text;
    var value = current + text + ' ';
    state.drafts[session] = value;
    saveDrafts();
    if (!open || !el.input) return;
    var box = el.input;
    box.value = value;
    box.classList.remove('con-flash');
    void box.offsetWidth;
    box.classList.add('con-flash');
  }

  function buildFilePicker() {
    var input = document.createElement('input');
    input.type = 'file';
    input.multiple = true;
    /* No accept filter: on iOS that is what makes the sheet offer the camera,
     * the photo library AND Files rather than one of them. */
    input.style.cssText = 'position:absolute;width:1px;height:1px;opacity:0;pointer-events:none';
    input.addEventListener('change', function () {
      uploadFiles(input.getAttribute('data-for') || state.session, input.files);
      input.value = '';   /* so picking the same file twice fires again */
    });
    return input;
  }

  /* The whole sheet is the drop target, not a small zone: on a desktop the
   * gesture is "throw it at the console", and a 200px rectangle to aim at is
   * a worse version of the button. */
  /* A file dropped anywhere else replaces the page with that file -- the
   * dashboard simply disappears, and on a phone-sized PWA there is no back
   * button to bring it back. The console's own handlers run first and stop
   * propagation by preventing default themselves. */
  function guardStrayDrops() {
    var swallow = function (e) {
      var dt = e.dataTransfer;
      var types = (dt && dt.types) || [];
      for (var i = 0; i < types.length; i++) {
        if (types[i] === 'Files') { e.preventDefault(); return; }
      }
    };
    window.addEventListener('dragover', swallow);
    window.addEventListener('drop', swallow);
  }
  guardStrayDrops();

  function bindDrop(root) {
    var depth = 0;
    var overlay = document.createElement('div');
    overlay.style.cssText = [
      'position:absolute', 'inset:0', 'z-index:70', 'display:none',
      'align-items:center', 'justify-content:center', 'pointer-events:none',
      'font-size:15px', 'font-weight:700', 'letter-spacing:0.01em',
      'background:rgba(99,102,241,0.14)', 'color:var(--con-text)',
      'border:2px dashed rgba(129,140,248,0.9)', 'border-radius:12px',
      'backdrop-filter:blur(2px)', '-webkit-backdrop-filter:blur(2px)',
    ].join(';');
    overlay.textContent = '놓으면 업로드';
    root.appendChild(overlay);

    var hasFiles = function (e) {
      /* The side panel has no upload target. Dropping a document on a
       * separate question must not attach it to the main prompt. */
      if (e.target.closest && e.target.closest('#ctb-artifacts')) {
        depth = 0;
        overlay.style.display = 'none';
        return false;
      }
      var dt = e.dataTransfer;
      if (!dt) return false;
      var types = dt.types || [];
      for (var i = 0; i < types.length; i++) if (types[i] === 'Files') return true;
      return false;
    };
    /* dragenter/leave fire for every child element the cursor crosses, so a
     * plain leave-hides-it would flicker the overlay off over every button.
     * Counting the pairs is what makes it stable. */
    root.addEventListener('dragenter', function (e) {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth++;
      if (state.session) overlay.style.display = 'flex';
    });
    root.addEventListener('dragover', function (e) {
      if (!hasFiles(e)) return;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
    });
    root.addEventListener('dragleave', function (e) {
      if (!hasFiles(e)) return;
      depth = Math.max(0, depth - 1);
      if (!depth) overlay.style.display = 'none';
    });
    root.addEventListener('drop', function (e) {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth = 0;
      overlay.style.display = 'none';
      uploadFiles(state.session, e.dataTransfer.files);
    });
  }

  /* --- actions ---------------------------------------------------------- */

  /* Is the open session a bash-only one (no Claude at all)? Read from the
   * published catalogue rather than tracked locally: the console can be
   * opened straight onto a session it has never polled yet, and the
   * catalogue is the one place that already carries the server's answer
   * (session_entry["shell"] in server.py's _poll_sessions). */
  function isShellSession(name) {
    var all = sessionCatalog();
    for (var i = 0; i < all.length; i++) {
      if (all[i].name === name) return all[i].shell === true;
    }
    return false;
  }

  function post(path, body) {
    return window.ctbControl.send('/api/sessions/' +
      encodeURIComponent(state.session) + path, {
      method: 'POST',
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  }

  /* How long after a text send an Enter on an empty box is taken to be the
   * same gesture echoing, not a new one.
   *
   * The audit log shows the shape on both phone and desktop, every day since
   * at least 2026-09-20: a prompt, then within two seconds a bare Enter from
   * the same client -- 40 to 60 percent of sends. On the phone it arrives
   * without the user pressing anything. The box is empty by then because the
   * send cleared it, so the empty-box rule below turns the echo into an Enter
   * typed into the session.
   *
   * Which event carries the echo is not settled -- iOS's Hangul keyboard
   * commits and breaks lines in its own order, and it cannot be driven from
   * here. What IS settled is that an empty Enter this soon after a send has
   * nothing to do: its one use was pushing text that stuck in the session's
   * box, and the server now confirms the text left and re-sends the Enter
   * itself. `via` goes to the audit log so the source can be named next time
   * rather than guessed. */
  var ECHO_ENTER_MS = 1500;

  function submit(via, forceShell) {
    if (state.busy || !state.session) return;
    unhold();
    endWalk();
    var text = el.input.value;
    /* A bash-only session has no Claude prompt box to swallow the text, no
     * readiness gate to refuse it, and nothing worth saving as a draft --
     * the box can hold a password mid-typing. `forceShell` lets a refusal
     * on the ordinary path (Claude exited to bash -- see the 409 handling
     * below) resend through here even for a session not marked shell yet. */
    var shell = forceShell || isShellSession(state.session);
    /* An empty box means the gesture was not "send this text" but "press
     * Enter" -- answering a prompt, accepting a default, nudging a pane. It
     * used to do nothing at all.
     *
     * It also makes a swallowed send self-correcting: when a line break lands
     * as a newline instead of a send, the box holds only whitespace, so the
     * next Enter is a plain Enter into the session. The whitespace is cleared
     * with it so it cannot pile up or be saved as a draft. */
    if (!text.trim()) {
      if (text) {
        el.input.value = '';
        delete state.drafts[state.session];
        saveDrafts();
      }
      if (state.sentAt && Date.now() - state.sentAt < ECHO_ENTER_MS) {
        setStatus('빈 Enter 무시 · 방금 보낸 직후', 'var(--con-muted)');
        return;
      }
      sendKey('Enter', null, 'empty:' + (via || '?'));
      return;
    }
    /* The response can land after a switch; everything it touches is keyed to
     * the session the send was for, not to whatever is open when it returns. */
    var sent = state.session;
    var answering = !shell && answerViewOpen(state.lines);
    var receipt = !shell && !answering && el.results && el.results.beginPrompt(sent, text);
    /* Status belongs to the console it describes: if the user has switched
     * away by the time the answer lands, do not paint it over another
     * session's header. Alerts still fire -- a refusal is worth interrupting
     * for wherever you are. */
    var say = function (text, color) {
      if (state.session === sent) setStatus(text, color);
    };

    noteSend();
    state.busy = true;
    el.send.disabled = true;
    say(shell ? 'bash로 전송 중…' : '전송 중…', 'var(--con-muted)');
    /* Remembered so the pending-input marking can say "this one is yours".
     * Only the last: what is sitting in the box now can only be the last thing
     * that went in, and a longer history would let an old send claim a line
     * that is no longer the same text. */
    state.sent = { session: sent, text: text };
    markJustSent(sent);
    /* The box empties now, not when the answer lands: typing straight after
     * Enter used to land behind the sent text and be wiped with it when the
     * send returned (2026-11-26). The draft stays until the send is
     * confirmed, so a refusal can still put the text back. */
    el.input.value = '';
    /* A send that did not go in hands its text back -- ahead of anything
     * typed since, on its own line, in whichever session it was for. */
    var giveBack = function () {
      var cur = state.session === sent ? el.input.value
        : (state.drafts[sent] !== text ? state.drafts[sent] || '' : '');
      var back = cur ? text + '\n' + cur : text;
      if (state.session === sent) el.input.value = back;
      state.drafts[sent] = back;
      saveDrafts();
    };

    post('/prompt', shell ? { text: text, shell: true } : { text: text })
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (body) {
          return { status: res.status, body: body };
        });
      })
      .then(function (r) {
        /* Refused, whatever the reason: nothing went in, so the session is
         * as idle as it reads. A bash resend below marks it again. */
        if (receipt) receipt(r.status, r.body);
        if (r.status !== 200) {
          clearJustSent(sent);
          giveBack();
        }
        if (r.status === 200) {
          state.sentAt = Date.now();
          if ((answering || r.body.answer_field) && state.session === sent && el.results) {
            el.results.choiceSubmitted();
          }
          /* Only the sent text's draft: what was typed since is a new one.
           * Saved either way -- saveDrafts is also what purges a shell
           * session's stored draft, and a send is when that must happen. */
          if (state.drafts[sent] === text) delete state.drafts[sent];
          saveDrafts();
          // confirmed:false means tmux accepted it but the pane did not change.
          // Say so instead of implying it landed.
          /* The text reached the session's box but would not leave it. Said
           * plainly, with the way out: the dashboard's box is empty now, so
           * the next Enter here is a bare Enter into the session. */
          if (r.body.submitted === false) {
            say('입력창에 남음 · Enter 한 번 더', 'var(--con-warn)');
          } else if (r.body.queued) {
            say('대기열에 추가됨', 'var(--con-muted)');
          } else if (r.body.confirmed === false) {
            say('전송됨 · 화면 변화 없음', 'var(--con-warn)');
          } else {
            say(shell ? 'bash로 전송됨' : '전송됨', 'var(--con-ok)');
          }
          pollTail();
        } else if (r.status === 409) {
          if (!shell && r.body.reason === 'awaiting_choice' && state.session === sent && el.results) {
            el.results.choiceRefused();
            say('선택 대기 중 · 답할 질문 또는 전체 보기에서 선택하세요', 'var(--con-warn)');
            return;
          }
          /* A plain session refused for sitting at a shell (Claude exited,
           * crashed, or was never started) is not a dead end -- the text can
           * still go in as a shell command, the same way shell=True would
           * send it, if that is really what is wanted. Only that one reason
           * offers the resend; every other refusal (awaiting a choice, a
           * live shell session refusing because Claude is running there,
           * context limit, error) is not something retyping as bash fixes.
           *
           * Gated on state.session === sent: the request can land after a
           * switch, and a confirm dialog for a session no longer open --
           * resending into whatever IS open now, or into a session the user
           * has moved on from -- is worse than just reporting the refusal. */
          if (!shell && r.body.reason === 'shell' && state.session === sent) {
            var retry = window.confirm(
              '이 세션은 지금 bash에서 대기 중입니다. 셸 명령으로 실행할까요?\n\n' +
              '이 세션은 bash 전용(비밀값용) 세션이 아니라 화면이 모니터링(알림 ·' +
              ' 화면 캡처)에 그대로 노출됩니다. 비밀값 입력엔 bash 전용 세션을 쓰세요.');
            if (retry) {
              el.input.value = text;
              /* Not called inline: this handler still runs inside the send
               * that just finished, and the `busy` flag it is about to clear
               * (below, after this .then) would otherwise clear a moment
               * after the resend sets it again. A fresh macrotask runs after
               * that cleanup. */
              setTimeout(function () { submit(via, true); }, 0);
              return;
            }
          }
          say('거부: ' + (r.body.reason || ''), 'var(--con-warn)');
          if (r.body.message) window.alert(r.body.message);
        } else if (r.status === 413) {
          say('너무 깁니다', 'var(--con-err)');
          window.alert('텍스트가 너무 깁니다: ' + (r.body.detail || ''));
        } else {
          say('실패 (' + r.status + ')', 'var(--con-err)');
          if (r.body.detail) window.alert(String(r.body.detail));
        }
      })
      .catch(function () {
        clearJustSent(sent);
        giveBack();
        if (receipt) receipt(0);
        say('네트워크 오류', 'var(--con-err)');
      })
      .then(function () {
        state.busy = false;
        el.send.disabled = false;
      });
  }

  /* `label` is what the status line calls the send. A shortcut names the
   * chord that was pressed -- "Shift+Tab 전송됨" -- because a key that does
   * nothing visible in the pane leaves no other sign that it was taken. */
  function sendKey(key, label, via) {
    if (!state.session) return;
    /* A hold is for reading; sending is the end of reading. Leaving the pane
     * frozen would hide the very thing the key was pressed to cause. */
    unhold();
    endWalk();
    var name = state.session;
    noteSend();
    var what = label || ('키 ' + key);
    var answering = (key === 'Enter' || key === 'C-]' || /^[1-9]$/.test(key)) && answerViewOpen(state.lines);
    var before = { text: state.pending ? state.pending.text : '', ghost: state.ghost };
    setStatus(what + ' 전송…', 'var(--con-muted)');
    /* Answering a choice from the tray and moving on is the phone's other
     * send-then-next; the same mark keeps 다음 off the session just answered.
     * Only for keys that answer: an arrow, Backspace or Tab is the user still
     * at work in this session, and marking those for eight seconds pushed
     * Ctrl+\ and 다음 off a menu that was not answered yet. Escape stops
     * whatever a send started, so it takes the mark away instead. */
    if (ANSWER_KEY_RE.test(key)) markJustSent(name);
    else if (key === 'Escape') clearJustSent(name);
    post('/key', via ? { key: key, via: String(via).slice(0, 40) } : { key: key })
      .then(function (res) {
        if (!res.ok) {
          clearJustSent(name);
          setStatus(what + ' 전송 실패 (' + res.status + ')', 'var(--con-err)');
          return;
        }
        setStatus(what + ' 전송됨', 'var(--con-ok)');
        if (answering && state.session === name && el.results) el.results.choiceSubmitted();
        pollTail();
        keyEffect(name, what, before);
      })
      .catch(function () {
        clearJustSent(name);
        setStatus('네트워크 오류', 'var(--con-err)');
      });
  }

  /* What the key DID, not only that it went. "전송됨" says tmux took it; it
   * says nothing about the pane, and for Tab -- which accepts a prefill or
   * completes a path -- the pane is the whole point. The input box is read
   * before and after, and the line reports the difference: what the box
   * held, what it holds now. Read straight from the pane, not from the
   * rendered tail, so a reader scrolled up in history gets the same answer.
   * A few looks, spaced out: the pane redraws a beat after the key lands. */
  function keyEffect(name, what, before) {
    var looks = 0;
    function look() {
      if (state.session !== name) return;
      getJSON('/api/sessions/' + encodeURIComponent(name) + '/log?lines=' + TAIL_LINES)
        .then(function (data) {
          if (state.session !== name || !data || data.__status) return;
          var pending = findPendingInput((data.log || '').split('\n'));
          var after = { text: pending ? pending.text : '', ghost: data.ghost === true };
          /* A Tab that takes a ghost leaves the same characters in the box;
           * what changed is that they are now real. That counts. */
          var changed = after.text !== before.text
            || (before.ghost && !after.ghost && after.text);
          if (changed) {
            state.boxTouched = after.text || null;
            state.ghost = after.ghost;
            setStatus(what + ' 반영됨 · 입력창 ' + describeBox(before, after), 'var(--con-ok)');
            /* Repaint first -- forced, so it happens wherever the view sits
             * -- so the flashed line is the new one. */
            pollTail(true);
            setTimeout(flashPending, 400);
            return;
          }
          if (++looks < 3) { setTimeout(look, 500); return; }
          setStatus(what + ' 전송됨 · 입력창 변화 없음', 'var(--con-warn)');
        })
        .catch(function () { /* the status already says it was sent */ });
    }
    setTimeout(look, 350);
  }

  /* One short clause for the change: filled, cleared, or rewritten. The
   * text itself is on the screen a few lines up, so only its shape is named. */
  function describeBox(before, after) {
    if (typeof before === 'string') before = { text: before, ghost: false };
    if (typeof after === 'string') after = { text: after, ghost: false };
    if (!before.text && after.text) return '채워짐';
    if (before.text && !after.text) return '비워짐';
    if (before.text === after.text && before.ghost && !after.ghost) return '제안 확정됨';
    return '바뀜';
  }

  function flashPending() {
    if (!el.tail || !state.pending) return;
    /* data-line rows only: a typeset math block sits between them. */
    var rows = el.tail.querySelectorAll('[data-line]');
    for (var i = state.pending.index; i <= state.pending.end; i++) {
      var node = rows[i];
      if (!node) continue;
      node.classList.remove('con-flash');
      void node.offsetWidth;   /* restart the animation if it is still running */
      node.classList.add('con-flash');
    }
  }


  /* --- drafts ------------------------------------------------------------ */

  /* Drafts survived a session switch but not a reload: they lived only in
   * state.drafts. On a phone the console is closed by the OS as often as by
   * the user, so a half-typed instruction was routinely lost. Persisted per
   * session, written as it is typed rather than only on switch. */
  var DRAFT_KEY = 'ctb_console_drafts';

  function loadDrafts() {
    try {
      var raw = JSON.parse(localStorage.getItem(DRAFT_KEY));
      if (raw && typeof raw === 'object') {
        /* A draft stored before a session was marked shell -- or before this
         * guard existed -- must not come back. Dropped here too, not only on
         * the next save, so it is never even held in memory. */
        var kept = {};
        Object.keys(raw).forEach(function (k) {
          if (!isShellSession(k)) kept[k] = raw[k];
        });
        state.drafts = kept;
      }
    } catch (e) { /* unreadable or unavailable; start empty */ }
  }

  /* The one place that decides what reaches localStorage. Every call site
   * that touches state.drafts calls this and nothing else -- no call site
   * guards itself, because a shell session's text can arrive through any of
   * them (typed, recalled, pasted, an upload's path) and a guard missed at
   * even one of them is a leak. This also means a session that becomes a
   * shell session (or whose entry simply has not loaded into the catalogue
   * yet) still gets its draft purged on the very next write -- see
   * isShellSession's "unknown defaults to not-shell" note; the window is a
   * save or two until the catalogue catches up, no more. */
  function saveDrafts() {
    try {
      /* Empty entries are not drafts, and would otherwise accumulate one key
       * per session ever opened. A shell session's text never counts as a
       * draft at all -- its box can hold a password mid-typing. */
      var out = {};
      Object.keys(state.drafts).forEach(function (k) {
        if (state.drafts[k] && !isShellSession(k)) out[k] = state.drafts[k];
      });
      localStorage.setItem(DRAFT_KEY, JSON.stringify(out));
    } catch (e) { /* quota or private mode: the in-memory copy still works */ }
  }

  /* --- last-seen panes -------------------------------------------------- */

  /* What the console last painted, per session: in memory for the switch
   * back and forth, and in localStorage so a reopened PWA turns to the page
   * it was on. Text only, forty lines a session, capped at thirty sessions
   * (the oldest goes) -- a few hundred kilobytes at the most. */
  var TAIL_KEY = 'ctb_console_tails';
  var TAIL_KEEP = 30;

  /* Forty lines, whatever the console is currently showing.
   *
   * This used to keep the whole window, at whatever depth the reader had
   * scrolled it to -- which the comment above never said and nothing bounded.
   * Every repaint rewrote it, so twice a second the page parsed the entire
   * store, re-serialised all thirty sessions and wrote them back
   * synchronously: two megabytes of JSON per poll once a few sessions had
   * been scrolled through their history. Past the storage quota every one of
   * those writes threw, was swallowed, and kept happening -- all of the cost,
   * none of the effect, forever.
   *
   * Forty lines is what the store is for: painting something the instant a
   * session is switched to, until the poll replaces it a second later. */
  /* Lines are not a size: the pane is captured with `-J`, which joins a
   * wrapped line back together, so forty of them can still be enormous.
   * Both limits, and the length one last.
   *
   * Characters, not bytes -- UTF-16 code units, which is what String.length
   * counts and what browsers charge localStorage in, so it is the right unit
   * for bounding the store even though eight thousand Hangul syllables are
   * twenty-four thousand bytes of UTF-8. */
  var TAIL_MAX_CHARS = 8192;

  function trimTail(log) {
    var text = log || '';
    var lines = text.split('\n');
    if (lines.length > TAIL_LINES) text = lines.slice(-TAIL_LINES).join('\n');
    if (text.length > TAIL_MAX_CHARS) {
      text = text.slice(-TAIL_MAX_CHARS);
      /* Cut at a line boundary rather than mid-line: slice() counts UTF-16
       * units, so it can land inside a surrogate pair and paint a replacement
       * character, and half a first line looks like a rendering fault rather
       * than a trim. If there is no newline to cut at, the whole thing is one
       * joined line and there is nothing to preserve. */
      var nl = text.indexOf('\n');
      text = nl >= 0 ? text.slice(nl + 1) : '';
    }
    return text;
  }

  /* Every entry, not just the one being written.
   *
   * Trimming only the session in hand would have left the store exactly as
   * heavy as it already was for anyone who had used the console before this:
   * the other twenty-nine entries keep their full windows, are parsed and
   * re-serialised on every poll just the same, and paint untrimmed when
   * recalled. The store has to be normalised on the way through, once, by
   * whoever touches it next. */
  function normalise(entry) {
    if (!entry || typeof entry.log !== 'string') return null;
    return { log: trimTail(entry.log), cols: entry.cols || 0,
             ghost: entry.ghost === true, at: entry.at || 0 };
  }

  function rememberTail(name, data) {
    var entry = { log: trimTail(data.log), cols: data.cols || 0,
                  ghost: data.ghost === true, at: Date.now() };
    state.cache[name] = entry;
    try {
      var raw = JSON.parse(localStorage.getItem(TAIL_KEY)) || {};
      var all = {};
      Object.keys(raw).forEach(function (n) {
        // A shell session's pane can hold a password or an API key. Painting
        // it on the next open is fine (the poll already fetched it, and
        // state.cache above still gets it); writing it to localStorage,
        // where it would outlive the tab and this device's own security
        // model, is not. A name stored before it was marked shell -- or
        // before this guard existed -- is purged here too, not just skipped
        // going forward.
        if (isShellSession(n)) return;
        var kept = normalise(raw[n]);
        if (kept) all[n] = kept;
      });
      if (!isShellSession(name)) all[name] = entry;
      var names = Object.keys(all).sort(function (a, b) { return all[b].at - all[a].at; });
      names.slice(TAIL_KEEP).forEach(function (n) { delete all[n]; });
      localStorage.setItem(TAIL_KEY, JSON.stringify(all));
    } catch (e) { /* quota or private mode: memory still works */ }
  }

  function recallTail(name) {
    if (state.cache[name]) return state.cache[name];
    try {
      var all = JSON.parse(localStorage.getItem(TAIL_KEY)) || {};
      /* Normalised on the way out too: an entry written before this existed
       * is a full window, and painting it would put the deep pane back on
       * screen even though nothing will poll for it again. */
      return normalise(all[name]);
    } catch (e) { /* unreadable */ }
    return null;
  }

  /* --- open / close ----------------------------------------------------- */

  /* focusInput: a session switch the user drove -- a chip click, a number
   * shortcut -- should leave them able to type immediately. Opening the
   * console does NOT pass it: on iOS the keyboard would cover the pane before
   * it has been read, which is why there is no autofocus on open. */
/* The sheet is fixed and full-bleed, but a fixed overlay does not stop the
   * document behind it from scrolling: a touch that lands anywhere the sheet
   * does not itself scroll, or that runs past the end of the tail, moves the
   * dashboard instead. Nothing behind the console is meant to be reachable
   * while it is open, so the page is parked -- position:fixed at its current
   * offset, which is the one lock iOS honours -- and put back exactly where
   * it was on close. overscroll-behavior handles the chaining case; this
   * handles the rest. */
  var LOCK_PROPS = ['position', 'top', 'left', 'right', 'width', 'overflow'];
  var pageLock = { active: false, x: 0, y: 0, prev: null };

  function lockPage() {
    if (pageLock.active) return;
    pageLock.x = window.pageXOffset || document.documentElement.scrollLeft || 0;
    pageLock.y = window.pageYOffset || document.documentElement.scrollTop || 0;
    /* Property by property, not the whole style attribute: the board writes
     * its theme colours inline on body, and restoring a snapshot would undo
     * anything set while the console was open. An empty string is a faithful
     * "this was not set". */
    pageLock.prev = {};
    LOCK_PROPS.forEach(function (prop) { pageLock.prev[prop] = document.body.style[prop]; });
    document.body.style.position = 'fixed';
    document.body.style.top = (-pageLock.y) + 'px';
    document.body.style.left = (-pageLock.x) + 'px';
    document.body.style.right = '0';
    document.body.style.width = '100%';
    document.body.style.overflow = 'hidden';
    pageLock.active = true;
  }

  function unlockPage() {
    if (!pageLock.active) return;
    pageLock.active = false;
    var prev = pageLock.prev || {};
    LOCK_PROPS.forEach(function (prop) { document.body.style[prop] = prev[prop] || ''; });
    window.scrollTo(pageLock.x, pageLock.y);
  }

  var draftPositions = new Map();

  function show(name, focusInput, hit) {
    openingPeer = null;
    build();
    clearCloseArm();
    if (el.peerSlot) el.peerSlot.textContent = '';
    loadDrafts();
    /* A half-typed prompt belongs to the session it was written for. Switching
     * used to leave it in the box, so the next 전송 would deliver it to whoever
     * was open now -- a prompt meant for one session landing in another. Park
     * the draft under its own session and restore that session's draft. */
    if (el.input) {
      if (state.session && state.session !== name) {
        state.drafts[state.session] = el.input.value;
        if (el.input.value) draftPositions.set(state.session, {
          start: el.input.selectionStart, end: el.input.selectionEnd,
          direction: el.input.selectionDirection, scroll: el.input.scrollTop
        });
      }
      if (state.session !== name) {
        el.input.value = state.drafts[name] || '';
      }
      saveDrafts();
    }
    /* Remember where we came from so Ctrl+Tab can bounce back -- the pair you
     * are actually working in is almost always two sessions, not nine. */
    if (state.session && state.session !== name) { state.prev = state.session; sttAbort(); cancelBrief(); }
    if (state.session !== name) { endVisit(name); startVisit(name); }
    if (state.session !== name) closeVisual();
    if (state.session !== name) tenLeft();
    state.boxTouched = null;   /* the mark belongs to the box it was made in */
    /* The menu names one session; it must not survive a switch to another. */
    if (state.session !== name) closeQuadMenu();
    /* The glow names a line by ordinal in THIS session's tail; a switch
     * leaves `landed` pointing at an ordinal that means something else (or
     * nothing) in the new one, and paintLanded() would light up whatever
     * line happened to sit at that position instead. */
    if (state.session !== name) landed = null;
    state.session = name;
    paintPlans();
    try { localStorage.setItem(LAST_KEY, name); } catch (e) { /* not remembered */ }
    closeFind();
    paintQBar();
    /* The armed key was meant for the session that was open when it was
     * armed, not for whatever is open by the time it is pressed. */
    disarmSend(true);
    state.held = false;
    endWalk();
    state.lines = null;
    /* Another session, another pane width -- and the console is about to
     * resize this one. Nothing is joined until the next poll says how wide. */
    state.cols = 0;
    state.depth = TAIL_LINES;
    state.fitted = false;
    state.fails = 0;
    state.warned = false;
    state.growing = false;
    state.exhausted = false;
    state.hash = '';
    state.pinned = true;
    setFrozen(false);
    el.title.textContent = name.replace(/^(?:claude|codex)[_-]/, '').replace('_wt_', ' ⎇ ');
    el.title.title = name;
    /* Folded again for each session: opened, the tools are what cut the name. */
    state.headOpen = false;
    fitHead();
    /* The last pane this console painted for the session, if there is one,
     * goes up at once -- a switch between two sessions should feel like
     * turning a page, not like a first load. The poll that starts below
     * replaces it within a couple of seconds; until then it is marked. */
    var kept = recallTail(name);
    if (kept) {
      state.cols = kept.cols || 0;
      state.ghost = kept.ghost === true;
      /* The depth deliberately does NOT come back with the pane. Scrolling up
       * for history raised it by four hundred lines a step, to five thousand,
       * and restoring it here made that permanent: every later visit to the
       * session polled and repainted the deep window for as long as the
       * browser kept its storage, whether or not anyone was reading history.
       * It is a property of the reading, not of the session, so it starts
       * over -- set to TAIL_LINES above -- and scrolling up raises it again. */
      renderTail(kept.log || '');
      el.tail.scrollTop = el.tail.scrollHeight;
      setStatus('마지막으로 본 화면 · 갱신 중…', 'var(--con-muted)');
    } else {
      el.tail.textContent = '불러오는 중…';
    }
    setStatus('');
    el.root.style.display = 'flex';
    finishLanding();
    var focusQuestion = el.results && el.results.bind(name, catalogMap()[name], hit);
    gazeStart();
    lockPage();
    renderStrip();
    /* renderStrip paints the jump keys only when it draws a rail; 다음 is
     * on screen either way, and "already here" just changed. */
    paintJumpKeys();
    fetchOrder();
    fitViewport();
    fitKeys();
    startPolling();
    if (kept) pollTail(true);
    // Do not autofocus on open: on iOS that pops the keyboard before the pane
    // is read. A deliberate switch is different -- see focusInput.
    if (focusInput && el.input && !focusQuestion) el.input.focus();
    var place = draftPositions.get(name);
    draftPositions.delete(name);
    if (el.input && place) {
      el.input.setSelectionRange(place.start, place.end, place.direction);
      el.input.scrollTop = place.scroll;
    } else if (focusInput && el.input && !focusQuestion) {
      var end = el.input.value.length;
      try { el.input.setSelectionRange(end, end); } catch (e) { /* not focusable yet */ }
    }
  }

  /* --- 멍 게이지 (how long I have been just looking, without sending) -----
   *
   * One clock per browser, not per session. It only adds time while the
   * console is open, the tab is visible, the reader touched the page within
   * GAZE_AWAY_MS (past that they are away, not looking) and has not typed
   * within GAZE_TYPING_MS (typing is work in progress, not staring). A send
   * or a key puts it back to zero; typing only pauses it and a session
   * switch leaves it alone. Kept in this browser (ctb_gaze) so a reload does
   * not zero it.
   *
   * Display only: an eye whose iris fills with liquid, and m:ss beside it.
   * Nothing here suggests, prompts or offers anything. */
  var GAZE_FULL_MS = 5 * 60 * 1000;
  var GAZE_WARN_MS = 3 * 60 * 1000;
  var GAZE_AWAY_MS = 60000;
  var GAZE_TYPING_MS = 15000;
  var GAZE_KEY = 'ctb_gaze';
  var gaze = { ms: 0, last: 0, interactAt: 0, typedAt: 0, started: false, loaded: false, ticking: false, wired: false };
  var gazeSeq = 0;

  function gazeLoad() {
    if (gaze.loaded) return;
    gaze.loaded = true;
    try {
      var saved = JSON.parse(localStorage.getItem(GAZE_KEY) || 'null');
      if (saved && typeof saved.ms === 'number' && saved.ms > 0) {
        gaze.ms = saved.ms;
        gaze.started = true;
      }
    } catch (e) { /* in memory only */ }
  }

  function gazeSave() {
    try { localStorage.setItem(GAZE_KEY, JSON.stringify({ ms: gaze.ms, at: Date.now() })); } catch (e) { /* in memory only */ }
  }

  function gazeLevel() { return gaze.ms >= GAZE_FULL_MS ? 2 : gaze.ms >= GAZE_WARN_MS ? 1 : 0; }

  function gazeText() {
    var s = Math.floor(gaze.ms / 1000);
    if (s >= 3600) {
      var m = Math.floor((s % 3600) / 60);
      return Math.floor(s / 3600) + 'h ' + (m < 10 ? '0' : '') + m + 'm';
    }
    var r = s % 60;
    return Math.floor(s / 60) + ':' + (r < 10 ? '0' : '') + r;
  }

  function injectGazeStyle() {
    if (!document.head || document.getElementById('ctb-gaze-style')) return;
    var style = document.createElement('style');
    style.id = 'ctb-gaze-style';
    style.textContent = [
      /* Dressed like its neighbours rather than shouting beside them: in the
       * console a key-sized chip (same height, radius and surface as the
       * buttons), on the board the same pill as the session count. The text
       * stays the surface's own colour; how long it has been is carried by
       * the liquid in the eye and, from 3 minutes, a faint tint of the chip. */
      '.ctb-gaze{display:inline-flex;align-items:center;justify-content:center;gap:5px;flex-shrink:0;',
      'white-space:nowrap;box-sizing:border-box;--gz:#9ca3af;',
      'font:600 12px/1 ui-sans-serif,system-ui,sans-serif;font-variant-numeric:tabular-nums;',
      'transition:background-color .3s ease,box-shadow .3s ease}',
      '.ctb-gaze svg{width:20px;height:12px;flex-shrink:0;overflow:visible;opacity:.85}',
      '.ctb-gaze[data-gaze-level="1"]{--gz:#f59e0b}',
      '.ctb-gaze[data-gaze-level="2"]{--gz:#ef4444}',
      '#ctb-console .ctb-gaze{min-height:44px;padding:0 8px;border-radius:12px;',
      'background:var(--con-btn);color:var(--con-text);cursor:default}',
      '#ctb-console .ctb-gaze[data-gaze-level="1"]{background:color-mix(in srgb,var(--con-btn) 82%,#f59e0b)}',
      '#ctb-console .ctb-gaze[data-gaze-level="2"]{background:color-mix(in srgb,var(--con-btn) 78%,#ef4444)}',
      /* Phone: the gauge wraps to a row of its own under the tools, so a
       * key-height chip there would take 44px from the log. A slim pill of
       * the same surface keeps that row as thin as it was. */
      '@media(max-width:480px){#ctb-console .ctb-gaze{min-height:18px;height:18px;border-radius:999px;padding:0 8px;font-size:11px}#ctb-console .ctb-gaze svg{width:18px;height:11px}}',
      'body .ctb-gaze:not(#ctb-console *){height:22px;padding:0 10px;border-radius:999px;font-size:12px;',
      'background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.1);color:inherit}',
      'body .ctb-gaze[data-gaze-level="1"]:not(#ctb-console *){border-color:rgba(245,158,11,.45)}',
      'body .ctb-gaze[data-gaze-level="2"]:not(#ctb-console *){border-color:rgba(239,68,68,.55);background:rgba(239,68,68,.12)}',
    ].join('');
    document.head.appendChild(style);
  }

  function gazePaintNode(node) {
    if (!node._gz) {
      var id = 'ctb-gaze-clip-' + (++gazeSeq);
      node.innerHTML = '<svg viewBox="0 0 24 14" aria-hidden="true">'
        + '<defs><clipPath id="' + id + '"><circle cx="12" cy="7" r="4.5"></circle></clipPath></defs>'
        + '<path d="M1 7Q12 -3 23 7Q12 17 1 7Z" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"></path>'
        + '<circle cx="12" cy="7" r="4.5" fill="none" stroke="currentColor" stroke-width="1.2"></circle>'
        + '<rect x="7" y="11.5" width="10" height="0" style="fill:var(--gz)" clip-path="url(#' + id + ')"></rect>'
        + '</svg><span></span>';
      node._gz = { rect: node.querySelector('rect'), text: node.querySelector('span') };
      node.title = '마지막 전송 이후 보고만 있던 시간';
    }
    var fill = Math.min(1, gaze.ms / GAZE_FULL_MS);
    var h = 9 * fill;
    node._gz.rect.setAttribute('y', String(11.5 - h));
    node._gz.rect.setAttribute('height', String(h));
    node._gz.text.textContent = gazeText();
    node.setAttribute('data-gaze-level', String(gazeLevel()));
    node.setAttribute('data-gaze-fill', fill.toFixed(2));
    node.style.display = gaze.started ? '' : 'none';
  }

  function paintGaze() {
    if (typeof document.querySelectorAll !== 'function') return;
    gazeLoad();
    injectGazeStyle();
    var nodes = document.querySelectorAll('.ctb-gaze');
    for (var i = 0; i < nodes.length; i++) gazePaintNode(nodes[i]);
  }
  window.ctbPaintGaze = paintGaze;

  function gazeCounting(now) {
    return !!(el.root && el.root.style.display === 'flex')
      && document.visibilityState === 'visible'
      && now - gaze.interactAt < GAZE_AWAY_MS
      && !(stt.target && stt.target.question && (stt.rec || stt.busy))
      && !(el.results && el.results.questionPending())
      && now - gaze.typedAt >= GAZE_TYPING_MS;
  }

  function gazeTick() {
    var now = Date.now();
    var dt = Math.min(now - gaze.last, 2500);
    gaze.last = now;
    if (gazeCounting(now)) {
      gaze.ms += dt;
      gazeSave();
    }
    paintGaze();
  }

  function gazeTouched() { gaze.interactAt = Date.now(); }

  /* Started by the first time the console is shown: the scripted tests load
   * this file into a stub document with no timers or listeners. */
  function gazeStart() {
    gazeLoad();
    gaze.started = true;
    gaze.interactAt = Date.now();
    if (!gaze.wired && typeof document.addEventListener === 'function') {
      gaze.wired = true;
      /* No 'scroll': the console scrolls its own pane on every repaint, and
       * that is not the reader. Their scrolling arrives as wheel, touch or
       * pointer (scrollbar drag) events. */
      ['pointerdown', 'touchstart', 'wheel', 'keydown'].forEach(function (t) {
        document.addEventListener(t, gazeTouched, { capture: true, passive: true });
      });
    }
    if (!gaze.ticking && typeof window.setInterval === 'function') {
      gaze.ticking = true;
      gaze.last = Date.now();
      window.setInterval(gazeTick, 1000);
    }
    paintGaze();
  }

  function gazeReset() {
    gaze.ms = 0;
    gazeSave();
    paintGaze();
  }

  /* --- 10초만 (do it for ten seconds, then you may stop) ------------------
   *
   * Started only by pressing the button; nothing here ever offers it. For ten
   * seconds the console has to stay open on the session it was started in,
   * with the tab visible. Making it is a success and gets a loud, warm
   * celebration. Leaving earlier -- a switch, a close, the tab going away, the
   * stop key -- ends it and records how many seconds it lasted, said plainly
   * ("7초 기록됨"), with no verdict. Each run is written to the server when it
   * ends, and again if a note is saved afterwards under the same run id.
   * The note is private and never shown anywhere but the 기록 list. */
  var TEN_MS = 10000;
  var TEN_PRAISE = [
    '10초 해냈다. 그 10초를 시작한 게 제일 어려운 일이었어.',
    '하기 싫었는데 했다. 그거면 충분해.',
    '10초. 여기서 멈춰도 돼.',
    '시작했다는 사실은 이제 지워지지 않아. 오늘은 이걸로 충분해.',
    '하기 싫은 마음을 데리고 10초를 해냈어. 쉬어도 돼.',
    '10초 동안 거기 있었어. 그걸로 오늘 몫은 한 거야.',
    '해냈어. 여기서 멈춰도 아무 문제 없어.',
    '싫은 마음이 있어도 시작할 수 있다는 걸 방금 보여줬어. 이제 편하게 있어.',
  ];
  var ten = {
    running: false, run: null, session: null, elapsed: 0, last: 0, timer: null,
    lasted: 0, completed: false, saved: false, ended: false,
    panel: null, cele: null, celeTimer: null,
  };

  function tenReduced() {
    return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  }

  function injectTenStyle() {
    if (!document.head || document.getElementById('ctb-ten-style')) return;
    var st = document.createElement('style');
    st.id = 'ctb-ten-style';
    st.textContent = [
      '@keyframes ctb-ten-fall{0%{transform:translate3d(0,-12vh,0) rotate(0)}100%{transform:translate3d(var(--dx,0),112vh,0) rotate(var(--rot,720deg))}}',
      '@keyframes ctb-ten-pop{0%{transform:scale(.4);opacity:0}60%{transform:scale(1.12);opacity:1}100%{transform:scale(1)}}',
      '[data-ten-confetti]{position:absolute;top:0;width:10px;height:16px;border-radius:2px;will-change:transform;',
      'animation:ctb-ten-fall var(--dur,2.4s) cubic-bezier(.25,.6,.4,1) var(--delay,0s) both}',
      '[data-ten-big]{animation:ctb-ten-pop .6s cubic-bezier(.2,1.4,.4,1) both}',
      '@media(prefers-reduced-motion:reduce){[data-ten-big]{animation:none}}',
    ].join('');
    document.head.appendChild(st);
  }

  function tenRemaining() { return Math.max(0, Math.ceil((TEN_MS - ten.elapsed) / 1000)); }

  function tenNoteValue() { return ten.note ? ten.note.value : ''; }

  function tenPost(note) {
    if (!ten.run || !window.ctbControl) return Promise.resolve(false);
    var rec = {
      run: ten.run, session: ten.session, lasted_s: ten.lasted,
      completed: ten.completed, note: note,
    };
    return window.ctbControl.send('/api/ten-seconds', { method: 'POST', body: JSON.stringify(rec) })
      .then(function (r) { return r.ok; }, function () { return false; });
  }

  function tenPaint() {
    if (!ten.panel) return;
    var ring = ten.ring;
    var frac = ten.ended ? (ten.completed ? 1 : Math.min(1, ten.lasted / 10)) : Math.min(1, ten.elapsed / TEN_MS);
    ring.setAttribute('stroke-dashoffset', String(163.4 * (1 - frac)));
    ten.num.textContent = ten.ended ? String(ten.lasted) : String(tenRemaining());
    ten.panel.setAttribute('data-ten-remaining', String(ten.ended ? 0 : tenRemaining()));
    ten.status.textContent = ten.ended
      ? ten.lasted + '초 기록됨'
      : '10초만 해봐요. 멈춰도 괜찮아요.';
    ten.stop.style.display = ten.ended ? 'none' : '';
    ten.close.style.display = ten.ended ? '' : 'none';
    ten.saveMsg.textContent = ten.saved ? '저장됨' : '';
    ten.tog.style.display = ten.ended ? 'none' : '';
    ten.more.style.display = ten.ended || ten.expanded ? 'flex' : 'none';
    tenPlace();
  }

  /* Sits on top of the composer's top edge, over the pane and never over the
   * input row or its keys. Re-measured on every paint: the box grows with its
   * text and the soft keyboard moves the whole thing. */
  function tenPlace() {
    var row = el.input && el.input.parentElement;
    if (!ten.panel || !row || typeof row.getBoundingClientRect !== 'function') return;
    var r = row.getBoundingClientRect();
    if (!r.width) return;
    /* The quick-key tray (y n 1 2 ...) sits above the input row; clear that too. */
    var top = r.top;
    if (el.keys && typeof el.keys.getBoundingClientRect === 'function') {
      var k = el.keys.getBoundingClientRect();
      if (k.height > 0 && k.top < top) top = k.top;
    }
    ten.panel.style.left = Math.max(8, r.left) + 'px';
    ten.panel.style.width = Math.min(r.width, 560) + 'px';
    ten.panel.style.bottom = Math.max(8, window.innerHeight - top + 6) + 'px';
  }

  function tenOpenPanel() {
    if (ten.panel && ten.panel.parentNode) ten.panel.parentNode.removeChild(ten.panel);
    injectTenStyle();
    var P = document.createElement('div');
    P.setAttribute('data-ten-panel', '');
    P.setAttribute('role', 'dialog');
    P.setAttribute('aria-label', '10초만');
    P.style.cssText = [
      'position:fixed', 'z-index:100001', 'left:8px', 'width:calc(100vw - 16px)', 'bottom:40vh',
      'max-width:560px', 'box-sizing:border-box',
      'padding:8px 10px', 'border-radius:14px', 'display:flex', 'flex-direction:column', 'gap:8px',
      'background:var(--con-sheet,#fff)', 'color:var(--con-text,#111)',
      'box-shadow:0 8px 32px rgba(0,0,0,.35),0 0 0 1px rgba(128,128,128,.3)',
      "font:500 14px/1.4 ui-sans-serif,system-ui,sans-serif",
    ].join(';');
    /* Console shortcuts (Escape, Ctrl+[ ...) must not fire while writing a note
     * here -- leaving would end the run the reader is in the middle of. */
    P.addEventListener('keydown', function (e) { e.stopPropagation(); });

    var top = document.createElement('div');
    top.style.cssText = 'display:flex;align-items:center;gap:12px;';
    var svgNS = 'http://www.w3.org/2000/svg';
    var wrap = document.createElement('div');
    wrap.style.cssText = 'position:relative;width:48px;height:48px;flex-shrink:0;';
    var svg = document.createElementNS(svgNS, 'svg');
    svg.setAttribute('viewBox', '0 0 64 64');
    svg.setAttribute('width', '48');
    svg.setAttribute('height', '48');
    svg.setAttribute('aria-hidden', 'true');
    var track = document.createElementNS(svgNS, 'circle');
    ['cx', 'cy'].forEach(function (a) { track.setAttribute(a, '32'); });
    track.setAttribute('r', '26'); track.setAttribute('fill', 'none');
    track.setAttribute('stroke', 'currentColor'); track.setAttribute('stroke-opacity', '.15');
    track.setAttribute('stroke-width', '6');
    var ring = document.createElementNS(svgNS, 'circle');
    ['cx', 'cy'].forEach(function (a) { ring.setAttribute(a, '32'); });
    ring.setAttribute('r', '26'); ring.setAttribute('fill', 'none');
    ring.setAttribute('stroke', 'var(--con-accent,#6366f1)'); ring.setAttribute('stroke-width', '6');
    ring.setAttribute('stroke-linecap', 'round');
    ring.setAttribute('stroke-dasharray', '163.4');
    ring.setAttribute('transform', 'rotate(-90 32 32)');
    svg.appendChild(track); svg.appendChild(ring);
    var num = document.createElement('div');
    num.style.cssText = "position:absolute;inset:0;display:flex;align-items:center;justify-content:center;"
      + "font:800 18px/1 'JetBrains Mono',monospace;font-variant-numeric:tabular-nums;";
    wrap.appendChild(svg); wrap.appendChild(num);
    var status = document.createElement('div');
    status.style.cssText = 'flex:1;min-width:0;font-weight:600;font-size:13px;';
    var stop = document.createElement('button');
    stop.type = 'button'; stop.setAttribute('data-ten-stop', ''); stop.textContent = '그만';
    styleBtn(stop, ''); stop.style.minHeight = '40px'; stop.style.padding = '0 12px';
    var close = document.createElement('button');
    close.type = 'button'; close.setAttribute('data-ten-close', '');
    close.setAttribute('aria-label', '닫기'); close.textContent = '✕';
    styleBtn(close, ''); close.style.minHeight = '40px'; close.style.minWidth = '40px';
    /* The note stays folded while the clock runs: the point of the ten seconds
     * is the work, and the composer underneath has to stay free for it. */
    var tog = document.createElement('button');
    tog.type = 'button'; tog.setAttribute('data-ten-note-toggle', ''); tog.textContent = '기분 적기';
    styleBtn(tog, ''); tog.style.minHeight = '40px'; tog.style.padding = '0 10px'; tog.style.fontSize = '12px';
    tog.style.whiteSpace = 'nowrap';
    top.appendChild(wrap); top.appendChild(status); top.appendChild(tog); top.appendChild(stop); top.appendChild(close);

    var label = document.createElement('label');
    label.style.cssText = 'display:flex;flex-direction:column;gap:4px;font-size:12px;color:var(--con-muted,#666);';
    label.appendChild(document.createTextNode('지금 기분 (나만 봄)'));
    var note = document.createElement('textarea');
    note.setAttribute('data-ten-note', ''); note.rows = 2; note.maxLength = 2000;
    note.style.cssText = 'width:100%;box-sizing:border-box;resize:none;border-radius:10px;padding:8px;'
      + 'font:400 16px/1.4 ui-sans-serif,system-ui,sans-serif;background:var(--con-btn,#f3f4f6);color:var(--con-text,#111);'
      + 'border:1px solid rgba(128,128,128,.35);';
    label.appendChild(note);
    var row = document.createElement('div');
    row.style.cssText = 'display:flex;align-items:center;gap:8px;';
    var save = document.createElement('button');
    save.type = 'button'; save.setAttribute('data-ten-save', ''); save.textContent = '저장';
    styleBtn(save, ''); save.style.minHeight = '40px'; save.style.padding = '0 14px';
    var saveMsg = document.createElement('span');
    saveMsg.style.cssText = 'flex:1;font-size:12px;color:var(--con-muted,#666);';
    var hist = document.createElement('button');
    hist.type = 'button'; hist.setAttribute('data-ten-history', ''); hist.textContent = '기록';
    styleBtn(hist, ''); hist.style.minHeight = '40px'; hist.style.padding = '0 14px';
    row.appendChild(save); row.appendChild(saveMsg); row.appendChild(hist);
    var list = document.createElement('div');
    list.setAttribute('data-ten-list', '');
    list.style.cssText = 'display:none;max-height:30vh;overflow-y:auto;font-size:13px;';

    var more = document.createElement('div');
    more.setAttribute('data-ten-more', '');
    more.style.cssText = 'display:none;flex-direction:column;gap:8px;';
    more.appendChild(label); more.appendChild(row); more.appendChild(list);
    P.appendChild(top); P.appendChild(more);
    document.body.appendChild(P);

    ten.panel = P; ten.ring = ring; ten.num = num; ten.status = status; ten.stop = stop;
    ten.close = close; ten.tog = tog; ten.more = more; ten.expanded = false; ten.note = note; ten.saveMsg = saveMsg; ten.list = list;
    stop.addEventListener('click', function () { tenFinish(false); });
    tog.addEventListener('click', function () { ten.expanded = !ten.expanded; tenPaint(); });
    close.addEventListener('click', tenClosePanel);
    note.addEventListener('input', function () { ten.saved = false; tenPaint(); });
    save.addEventListener('click', function () {
      tenPost(note.value).then(function (ok) {
        ten.saved = ok;
        ten.saveMsg.textContent = ok ? '저장됨' : '저장하지 못했어요';
      });
    });
    hist.addEventListener('click', function () { tenToggleHistory(); });
  }

  function tenClosePanel() {
    if (ten.panel && ten.panel.parentNode) ten.panel.parentNode.removeChild(ten.panel);
    ten.panel = null;
  }

  function tenFmt(ts) {
    var m = /^(\d{4})-(\d\d)-(\d\d)T(\d\d:\d\d)/.exec(ts || '');
    return m ? m[2] + '/' + m[3] + ' ' + m[4] : '';
  }

  function tenToggleHistory() {
    var list = ten.list;
    if (list.style.display !== 'none') { list.style.display = 'none'; return; }
    list.style.display = '';
    list.textContent = '불러오는 중…';
    window.ctbControl.send('/api/ten-seconds?limit=50').then(function (r) {
      return r.ok ? r.json() : [];
    }).then(function (rows) {
      list.textContent = '';
      if (!rows.length) list.textContent = '아직 기록이 없어요';
      rows.forEach(function (rec) {
        var d = document.createElement('div');
        d.setAttribute('data-ten-row', '');
        d.style.cssText = 'padding:6px 0;border-top:1px solid rgba(128,128,128,.25);';
        d.textContent = tenFmt(rec.ts) + ' · ' + rec.session + ' · ' + rec.lasted_s + '초'
          + (rec.note ? ' · ' + rec.note : '');
        list.appendChild(d);
      });
    }, function () { list.textContent = '불러오지 못했어요'; });
  }

  function tenCelebrate() {
    injectTenStyle();
    if (ten.cele && ten.cele.parentNode) ten.cele.parentNode.removeChild(ten.cele);
    if (ten.celeTimer) clearTimeout(ten.celeTimer);
    var C = document.createElement('div');
    C.setAttribute('data-ten-cele', '');
    C.style.cssText = 'position:fixed;inset:0;z-index:100002;overflow:hidden;display:flex;'
      + 'align-items:center;justify-content:center;padding:16px;box-sizing:border-box;cursor:pointer;'
      + 'background:radial-gradient(circle at 50% 45%,rgba(255,255,255,.92),rgba(255,236,179,.88));color:#1f2937;';
    if (!tenReduced()) {
      var colors = ['#ef4444', '#f59e0b', '#10b981', '#3b82f6', '#8b5cf6', '#ec4899', '#facc15'];
      for (var i = 0; i < 64; i++) {
        var p = document.createElement('i');
        p.setAttribute('data-ten-confetti', '');
        p.style.left = (Math.random() * 100).toFixed(1) + '%';
        p.style.background = colors[i % colors.length];
        p.style.setProperty('--dx', ((Math.random() - 0.5) * 160).toFixed(0) + 'px');
        p.style.setProperty('--rot', (360 + Math.random() * 720).toFixed(0) + 'deg');
        p.style.setProperty('--dur', (1.8 + Math.random() * 1.6).toFixed(2) + 's');
        p.style.setProperty('--delay', (Math.random() * 0.7).toFixed(2) + 's');
        C.appendChild(p);
      }
    }
    var box = document.createElement('div');
    box.setAttribute('data-ten-big', '');
    box.style.cssText = 'position:relative;text-align:center;max-width:100%;';
    var big = document.createElement('div');
    big.textContent = '10초 해냈다!';
    big.style.cssText = 'font:900 clamp(34px,11vw,72px)/1.1 ui-sans-serif,system-ui,sans-serif;';
    var line = document.createElement('div');
    line.textContent = TEN_PRAISE[Math.floor(Math.random() * TEN_PRAISE.length)];
    line.style.cssText = 'margin-top:14px;font:600 clamp(16px,4.6vw,24px)/1.5 ui-sans-serif,system-ui,sans-serif;';
    box.appendChild(big); box.appendChild(line);
    C.appendChild(box);
    function done() {
      if (ten.celeTimer) { clearTimeout(ten.celeTimer); ten.celeTimer = null; }
      if (C.parentNode) C.parentNode.removeChild(C);
      if (ten.cele === C) ten.cele = null;
    }
    C.addEventListener('click', done);
    document.body.appendChild(C);
    ten.cele = C;
    ten.celeTimer = setTimeout(done, 4000);
  }

  /* completed=true only from the clock reaching ten seconds; every other way
   * out is a plain early end whose seconds are whatever had passed. */
  function tenFinish(completed) {
    if (!ten.running) return;
    ten.running = false;
    if (ten.timer) { clearInterval(ten.timer); ten.timer = null; }
    ten.ended = true;
    ten.completed = completed;
    ten.lasted = completed ? 10 : Math.min(9, Math.floor(ten.elapsed / 1000));
    ten.saved = false;
    var note = tenNoteValue();
    tenPaint();
    tenPost(note);
    if (completed) tenCelebrate();
  }

  function tenCheck() {
    if (ten.running && ten.elapsed >= TEN_MS) tenFinish(true);
    else tenPaint();
  }

  function tenTick() {
    var now = Date.now();
    var dt = Math.min(now - ten.last, 1000);
    ten.last = now;
    if (!ten.running) return;
    if (document.visibilityState === 'hidden') { tenFinish(false); return; }
    ten.elapsed += dt;
    tenCheck();
  }

  /* Console left (switch or close) while a run is live. */
  function tenLeft() { if (ten.running) tenFinish(false); }

  function tenStart() {
    if (!state.session || ten.running) return;
    if (ten.cele && ten.cele.parentNode) ten.cele.parentNode.removeChild(ten.cele);
    ten.run = Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
    ten.session = state.session;
    ten.elapsed = 0;
    ten.last = Date.now();
    ten.running = true;
    ten.ended = false;
    ten.completed = false;
    ten.lasted = 0;
    ten.saved = false;
    tenOpenPanel();
    tenPaint();
    ten.timer = setInterval(tenTick, 100);
    window.addEventListener('resize', tenPlace);
  }

  document.addEventListener('visibilitychange', function () {
    if (ten.running && (document.hidden || document.visibilityState === 'hidden')) tenFinish(false);
  });

  /* --- 👀 그냥 지나친 횟수 (opened, and left without doing anything) ------
   *
   * The habit: an answer is hard to follow, so the reader scrolls through it,
   * says nothing, and moves on -- leaving the session that needed them as it
   * was. Done half-consciously, it repeats without being noticed.
   *
   * This only makes it visible; what to do about it is the reader's call, so
   * nothing here suggests, interrupts or offers. Every visit of at least
   * PASS_MIN_MS to a session that ends -- by a
   * switch or by closing the console -- without a keystroke in the box, a
   * send or a key is a pass. The session wears its passes (chip and card,
   * 👀 N), grey once, amber twice, red from the third time. It counts the
   * passes since the session last changed state, so it starts over by itself
   * once the session moves on. Shorter stops -- walking along the rail -- are
   * not passes. Kept in this browser: it is about this reader.
   *
   * Only an escape toward LOWER priority counts. Leaving for a session that
   * ranks strictly higher in 처리 순서 is not a pass: moving up the queue
   * mid-answer is intended. Un-queued ranks as Infinity, so queued -> un-queued
   * counts, un-queued -> queued does not, and two un-queued sessions count.
   * Closing the console has no destination and always counts. */
  var PASS_MIN_MS = 8000;
  var PASS_KEEP_MS = 7 * 86400000;
  var PASS_KEY = 'ctb_passes';
  var visit = null;

  function startVisit(name) { visit = { name: name, at: Date.now(), acted: false }; }
  function noteDraft() {
    if (visit) visit.acted = true;
    gaze.typedAt = Date.now();
  }
  function noteSend() {
    if (visit) visit.acted = true;
    gazeReset();
  }

  function loadPasses() {
    var list = [];
    try { list = JSON.parse(localStorage.getItem(PASS_KEY) || '[]'); } catch (e) { list = []; }
    if (!Array.isArray(list)) list = [];
    var since = Date.now() - PASS_KEEP_MS;
    return list.filter(function (x) { return x && x.at > since; });
  }

  /* Passes over `name` since it last changed state (`since`, seconds). */
  function passesFor(name, since, list) {
    var from = typeof since === 'number' ? since * 1000 : 0;
    var n = 0;
    list.forEach(function (x) { if (x.name === name && x.at > from) n++; });
    return n;
  }

  function paintSkips() {
    if (typeof document.querySelectorAll !== 'function') return;
    var nodes = document.querySelectorAll('.ctb-skip[data-skip-name]');
    if (!nodes.length) return;
    var list = loadPasses();
    var map = catalogMap();
    for (var i = 0; i < nodes.length; i++) {
      var b = nodes[i];
      var name = b.getAttribute('data-skip-name');
      var item = map[name];
      var n = item && !isBusyState(item.state) ? passesFor(name, item.since, list) : 0;
      if (!n) { b.style.display = 'none'; b.removeAttribute('data-skip'); continue; }
      b.style.display = '';
      b.setAttribute('data-skip', String(Math.min(n, 3)));
      b.textContent = '👀 ' + n;
      b.title = n + '번 열어보고 아무것도 안 하고 나감';
    }
  }
  window.ctbPaintSkips = paintSkips;

  function paintQuestions() {
    if (typeof document.querySelectorAll !== 'function') return;
    var nodes = document.querySelectorAll('.ctb-q[data-q-name]');
    if (!nodes.length) return;
    var map = catalogMap();
    for (var i = 0; i < nodes.length; i++) {
      var b = nodes[i];
      var item = map[b.getAttribute('data-q-name')];
      var n = item && item.questions > 0 ? item.questions : 0;
      if (!n) { b.style.display = 'none'; b.textContent = ''; continue; }
      b.style.display = '';
      b.textContent = '❓ ' + n;
      b.title = 'Codex가 답을 기다리는 질문 ' + n + '개';
    }
  }

  /* 'planning': a plan was asked for and is being written. 'ready': it is
   * done and nobody has said go -- the wait that costs the most. */
  function planLabel(item) {
    var plan = item && !item.shell && item.plan;
    if (!plan) return '';
    if (plan.state !== 'ready') return '기획 중';
    var waited = plan.since ? Date.now() / 1000 - plan.since : 0;
    return '수행 대기' + (waited >= 60 ? ' · ' + waitWord(waited) : '');
  }

  /* Oldest first. */
  function waitingPlans() {
    return sessionCatalog().filter(function (s) { return !s.shell && s.plan && s.plan.state === 'ready'; })
      .sort(function (a, b) { return (a.plan.since || 0) - (b.plan.since || 0); });
  }

  function paintPlans() {
    var map = catalogMap();
    var nodes = document.querySelectorAll('.ctb-plan');
    for (var i = 0; i < nodes.length; i++) {
      var b = nodes[i];
      var item = map[b.hasAttribute('data-plan-open') ? state.session : b.getAttribute('data-plan-name')];
      var label = planLabel(item);
      if (b.textContent !== label) b.textContent = label;
      b.hidden = !label;
      if (!label) continue;
      b.setAttribute('data-plan-state', item.plan.state);
      b.title = item.plan.state === 'ready' ? '기획서가 나왔고 수행 지시를 기다립니다' : '기획서를 쓰고 있습니다';
    }
    var button = document.getElementById('btn-plan');
    if (!button) return;
    var waiting = waitingPlans();
    button.hidden = !waiting.length;
    button.textContent = '📋 수행 대기 ' + waiting.length;
    if (waiting.length) button.title = '가장 오래 기다린 기획서 열기 · ' + waiting[0].label + ' · ' + planLabel(waiting[0]);
  }

  function rankOf(name) {
    var n = (window.ctbQueueOf || {})[name];
    return typeof n === 'number' ? n : Infinity;
  }

  function endVisit(dest) {
    var v = visit;
    visit = null;
    if (!v || v.acted || Date.now() - v.at < PASS_MIN_MS) return;
    if (dest && rankOf(dest) < rankOf(v.name)) return;
    /* Recorded even for a busy session: it is never shown while busy, and
     * its state clock moves when it goes idle, which leaves this behind. */
    var list = loadPasses();
    list.push({ name: v.name, at: Date.now() });
    try { localStorage.setItem(PASS_KEY, JSON.stringify(list)); } catch (e) { /* this visit only */ }
    paintSkips();
  }

  function hide() {
    clearCloseArm();
    cancelBrief();
    closeVisual();
    tenLeft();
    endVisit();
    stopPolling();
    sttAbort();
    if (el.input && state.session) {
      state.drafts[state.session] = el.input.value;
      saveDrafts();
    }
    state.session = null;
    openingPeer = null;
    if (el.peerSlot) el.peerSlot.textContent = '';
    if (el.results) el.results.bind(null);
    /* The palette's lifetime is inside the console's. Left behind it covers the
     * whole grid at z-index 80 with no way out: Escape is gated on an open
     * console, and the ✕ is underneath it. */
    closeSearch();
    closeFind();
    disarmSend(true);
    state.held = false;
    endWalk();
    state.lines = null;
    setFrozen(false);
    hideHints();
    if (el.endPill) el.endPill.style.display = 'none';
    if (el.prevPill) el.prevPill.style.display = 'none';
    if (el.root) el.root.style.display = 'none';
    /* After the sheet is hidden, so it does not hand focus to a button that
     * is no longer on screen. */
    closeQuadMenu();
    unlockPage();
  }

  /* Stop polling when the tab is hidden -- a backgrounded phone should not keep
   * spawning capture-pane on the server. */
  document.addEventListener('visibilitychange', function () {
    /* A recording outlives the page going away, but nothing feeds it there:
     * the key stayed red and the clip never finished. Close it off instead --
     * what was said is transcribed rather than lost, and the mic is handed
     * back. Checked before the session guard: a clip is running or it is not. */
    if (document.hidden && stt.rec) {
      setStatus('\ud654\uba74\uc774 \uaebc\uc838 \ub179\uc74c\uc744 \ub9c8\uac10\ud569\ub2c8\ub2e4', 'var(--con-warn)');
      stt.holding = false;
      stt.hidden = true;
      sttStop();
    }
    if (!state.session) return;
    if (document.hidden) stopPolling();
    else startPolling();
  });

  document.addEventListener('click', function (e) {
    var trigger = e.target.closest && e.target.closest('[data-console-session]');
    if (!trigger) return;
    e.preventDefault();
    e.stopPropagation();
    show(trigger.getAttribute('data-console-session'));
  });

  /* Strip taps switch the console in place -- same sheet, new session. */
  /* click carries no pointer type, so record it from the press that precedes. */
  var lastPointerType = '';
  document.addEventListener('pointerdown', function (e) {
    lastPointerType = e.pointerType || '';
  }, true);

  document.addEventListener('click', function (e) {
    var chip = e.target.closest && e.target.closest('[data-switch-session]');
    if (!chip) return;
    e.preventDefault();
    e.stopPropagation();
    var name = chip.getAttribute('data-switch-session');
    if (name && name !== state.session) show(name, lastPointerType !== 'touch');
  });

  /* --- deep link -------------------------------------------------------- */

  /* Mirrors server.py _SESSION_NAME_RE. A name outside this set would be
   * rejected by every session route anyway, so opening a console for it would
   * only produce errors. */
  var SESSION_NAME_RE = /^[a-zA-Z0-9_\-:.]{1,64}$/;

  function openFromQuery() {
    var name;
    try {
      name = new URLSearchParams(window.location.search).get('session');
    } catch (e) {
      return;
    }
    if (!name || !SESSION_NAME_RE.test(name)) return;
    show(name);
    /* Drop the parameter so a reload (or a later share of the URL) does not
     * reopen the sheet unexpectedly. */
    if (window.history && window.history.replaceState) {
      window.history.replaceState({}, '', window.location.pathname);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', openFromQuery);
  } else {
    openFromQuery();
  }

  /* --- landing ---------------------------------------------------------- */

  /* The board is a data hub; the console is where the work is. Once, when the
   * board first publishes sessions: the explicit deep link has already opened
   * itself (state.session set), else queue #1, else the session last open,
   * else the first. `?board` keeps the grid. The queue arrives with /api/pinned,
   * which can land after the first publication, so wait for it -- but not
   * forever, a server with no pins must still land. */
  var LAST_KEY = 'ctb_last_session';
  var landDone = false;
  var landTimer = null;

  function finishLanding() {
    landDone = true;
    clearTimeout(landTimer);
    document.documentElement?.classList?.remove('ctb-starting');
  }

  function landNow() {
    if (landDone) return;
    clearTimeout(landTimer);
    landTimer = null;
    if (state.session) return finishLanding();
    var names = sessionCatalog().map(function (s) { return s.name; });
    if (!names.length) return;
    // A reload while asking a question returns to that tab's session. A
    // fresh visit still opens queue #1, then the last active session.
    var resume = window.ctbArtifacts && window.ctbArtifacts.questionSession && window.ctbArtifacts.questionSession();
    if (resume && names.indexOf(resume) !== -1) { show(resume); return; }
    var pick = null;
    var q = window.ctbQueueOf || {};
    for (var i = 0; i < names.length; i++) if (q[names[i]] === 1) pick = names[i];
    if (!pick) {
      var last = null;
      try { last = localStorage.getItem(LAST_KEY); } catch (e) { /* none */ }
      if (last && names.indexOf(last) !== -1) pick = last;
    }
    show(pick || names[0]);
  }

  function onSessionsForLanding() {
    if (landDone || !Array.isArray(window.ctbSessionAll)) return;
    try {
      if (new URLSearchParams(window.location.search).has('board')) return finishLanding();
    } catch (e) { /* no query API: land */ }
    if (state.session) return finishLanding();
    if (!window.ctbSessionAll.length) {
      // Allow creating a first session, and still land if one appears later.
      document.documentElement.classList.remove('ctb-starting');
      return;
    }
    if (window.ctbPinsLoaded) landNow();
    else if (!landTimer) landTimer = setTimeout(landNow, 2500);
  }
  window.addEventListener('ctb:sessions', onSessionsForLanding);

  window.ctbConsole = {
    open: show,
    openShell: openShell,
    agentLabel: agentLabel,
    cxaLabel: cxaLabel,
    waitingPlans: waitingPlans,
    currentAgent: currentAgent,
    close: hide,
    /* The board's F / Ctrl+F: the palette is the board's search too. */
    openPalette: function (initial) {
      if (searchOpen()) { search.input.focus(); search.input.select(); return; }
      hideHints();
      fetchOrder();
      openSearch(initial);
    },
    paletteOpen: searchOpen,
    /* The dashboard's own shortcuts sit behind this sheet; they ask. */
    isOpen: function () { return !!state.session; },
    /* exposed for tests / debugging */
    _state: state,
    _backdateVisit: function (ms) { if (visit) visit.at -= ms; },
    _gaze: gaze,
    _gazeMs: function () { gazeLoad(); return gaze.ms; },
    _advanceGaze: function (ms) { gaze.ms += ms; gazeSave(); paintGaze(); },
    _ten: ten,
    _TEN_PRAISE: TEN_PRAISE,
    _advanceTen: function (ms) { if (ten.running) { ten.elapsed += ms; tenCheck(); } },
    _sendKey: sendKey,
    _openFromQuery: openFromQuery,
    _cleanLines: cleanLines,
    _copyAnswer: copyAnswer,
    _answerCache: function () { return answerCache; },
    _paintAnswerBtn: paintAnswerBtn,
    _uploadProgressText: uploadProgressText,
    _splitLinks: splitLinks,
    _findPendingInput: findPendingInput,
    _findLastSubmitted: findLastSubmitted,
    _submittedLines: submittedLines,
    _pageTail: pageTail,
    _rowsNeeded: rowsNeeded,
    _planKeys: planKeys,
    /* build() reassigns el, so hand back the live object, not the one that
     * happened to be current when this table was built. */
    _els: function () { return el; },
    _lockPage: lockPage,
    _unlockPage: unlockPage,
    _stepSession: stepSession,
    _neighbourAfterClose: neighbourAfterClose,
    _closeStep: closeStep,
    _linkifyLines: linkifyLines,
    _findMathBlocks: findMathBlocks,
    _matchClaudeMath: matchClaudeMath,
    _renderTail: renderTail,
    _themes: THEMES,
    _whenSettled: whenSettled,
    _renderStrip: renderStrip,
    _syncSurfaces: syncSurfaces,
    _markChipGone: markChipGone,
    _isShellSession: isShellSession,
    _submit: submit,
    _saveDrafts: saveDrafts,
    _loadDrafts: loadDrafts,
    _rememberTail: rememberTail,
    _paintRunDividers: paintRunDividers,
    _renderTail: renderTail,
    _railHome: function () { return el.railHome; },
    _trimTail: trimTail,
    _growTail: growTail,
    _sessionGone: sessionGone,
    _sendKeyName: sendKeyName,
    _sendArmed: sendArmed,
    _landed: function () { return landed; },
    _findMatches: findMatches,
    _openFind: openFind,
    _sttDraft: sttDraft,
    _setStatus: setStatus,
    _setJustSentMs: function (ms) { JUST_SENT_MS = ms; },
    /* Two pieces of in-flight state busy() reads, reachable so a test can put
     * the console in that state without a microphone or a live tmux. */
    _stt: function () { return stt; },
    _setClosing: function (v) { closing = !!v; },
    /* Whether something here is already holding the keyboard, the mic, or a
     * request that is going to move the console when it lands: the session
     * palette, the importance menu, a clip being recorded or a mic still
     * being acquired, a close or restore in flight (both call show() on
     * success, which switches session and takes the caret), or the "?" help
     * panel. Ctrl+N asks before drawing the new-session sheet over the top
     * of any of them. */
    busy: function () {
      return searchOpen() || quadMenuOpen() || findOpen() || helpOpen()
        || !!stt.rec || stt.busy || closing;
    },
    _toggleQuadMenu: toggleQuadMenu,
    _closeQuadMenu: closeQuadMenu,
    _paintQuadBtn: paintQuadBtn,
    _el: function () { return el; },
    _describeBox: describeBox,
    _THEMES: THEMES,
    _noteScrolling: noteScrolling,
    _scrollInFlight: scrollInFlight,
    _setTouching: function (v) { touchUntil = v ? Date.now() + 60000 : 0; },
    _displayWidth: displayWidth,
    _matchSessions: matchSessions,
    SESSION_NAME_RE: SESSION_NAME_RE,
    POLL_MS: POLL_MS,
  };
})();
