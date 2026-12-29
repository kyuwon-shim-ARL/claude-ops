/* Authenticated controls for the open terminal. No automatic POSTs,
 * retries or conversation text in browser storage. */
(function () {
  'use strict';
  const control = window.ctbControl;
  const number = v => v.toLocaleString('ko-KR');
  function node(tag, text, cls) {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  }
  function stamp(date) {
    const d = new Date(date);
    const pad = n => String(n).padStart(2,'0');
    return isNaN(d) ? '' : (d.getFullYear() === new Date().getFullYear() ? '' : d.getFullYear()+'.')
      + pad(d.getMonth()+1) + '.' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  }
  function windowLabel(minutes) {
    if (minutes%1440 === 0) return (minutes/1440)+'일';
    return minutes%60 === 0 ? (minutes/60)+'시간' : minutes+'분';
  }
  function limits(usage) {
    return (usage.limits || []).map(w => windowLabel(w.minutes)+' '+w.remaining+'%').join(' · ');
  }
  function resetLabel(seconds) {
    if (seconds < 60) return '1분 내 갱신';
    const minutes = Math.floor(seconds / 60);
    const hours = Math.floor(minutes / 60);
    const parts = hours >= 24
      ? [Math.floor(hours / 24) + '일', hours % 24 && hours % 24 + '시간']
      : [hours && hours + '시간', minutes % 60 && minutes % 60 + '분'];
    return parts.filter(Boolean).join(' ') + ' 후 갱신';
  }

  function liveLimits(windows) {
    const now = Date.now() / 1000;
    return windows.map(w => {
      const multiple = windows.length > 1;
      const label = w.minutes === 10080 ? '주간' : windowLabel(w.minutes);
      const known = Number.isFinite(w.reset) && w.reset > 0;
      if (known && w.reset <= now) return (multiple ? label + ' ' : '') + '갱신 확인 중';
      const reset = known ? resetLabel(w.reset - now) : '갱신 시각 미확인';
      return (multiple ? label : '잔여') + ' ' + w.remaining + '% · ' + reset;
    }).join('\n');
  }

  function meter(usage, historical, partial, compact=false) {
    const view = node(historical ? 'details' : 'div', undefined, 'su-usage');
    const known = Number.isFinite(usage.total);
    const windows = usage.limits || [];
    if (historical) {
      const parts = [];
      if (known) parts.push(number(usage.total)+' 토큰');
      if (windows.length) parts.push('당시 잔여 ' + limits(usage));
      view.append(node('summary', parts.join(' · ')));
      if (usage.model) view.append(node('p', usage.model));
    }
    if (windows.length || !historical) {
      const top = node('div', undefined, 'su-sub');
      top.append(node('b', historical ? '응답 당시 잔여 한도' : '잔여 한도'));
      if (usage.as_of && windows.length) top.append(node('small',
        (usage.quota_source === 'terminal' ? '터미널 표시 · ' : '') + stamp(usage.as_of) + ' 기준'));
      view.append(top);
      if (!historical && usage.account_slot) view.append(node('p', '로컬 계정 · ' + usage.account_slot));
      if (!windows.length) view.append(node('p', usage.quota_source === 'restart'
        ? '이 세션은 계정 전환 전에 시작했습니다. 작업을 마친 뒤 재시작해 주세요.'
        : usage.quota_source === 'login' ? '로그인 정보가 갱신되어 새 한도를 기다리고 있습니다. /usage에서 세션 계정을 확인하세요.'
        : usage.quota_source === 'waiting' ? '계정 전환 후 새 한도 기록을 기다리고 있습니다.'
        : '현재 유효한 한도 기록이 없습니다.'));
      windows.forEach(w => {
        const line = node('div', undefined, 'su-window');
        const bar = node('progress');
        bar.max = 100;
        bar.value = w.remaining;
        bar.setAttribute('aria-label', windowLabel(w.minutes) + ' 잔여 한도');
        if (w.remaining <= 15) bar.className = 'su-low';
        line.append(node('span',windowLabel(w.minutes)), bar, node('b', w.remaining+'%'));
        if (w.reset) line.append(node('small', stamp(w.reset*1000) + ' 초기화'));
        view.append(line);
      });
    }
    if (compact) return view;
    if (known) {
      const top = node('div', undefined, 'su-sub');
      top.append(node('b', historical ? '이 답변의 사용량' : partial ? '읽은 구간 사용량' : '이 세션의 사용량'),
                 node('b', number(usage.total)+' 토큰'));
      view.append(top);
      const row = node('div', undefined, 'su-tokens');
      for (const [k, label] of [['input','입력'], ['output','출력']]) {
        if (Number.isFinite(usage[k])) {
          const value = node('span', label);
          value.append(node('b', number(usage[k])));
          row.append(value);
        }
      }
      view.append(row);
      const parts = [['cache_read','캐시 읽기'], ['cache_write','캐시 쓰기'], ['reasoning','추론']]
        .filter(([k]) => usage[k] > 0).map(([k, label]) => label+' '+number(usage[k]));
      if (parts.length) view.append(node('p', parts.join(' · ') + ' 포함'));
    } else if (!historical) view.append(node('p','세션에 토큰 사용량이 기록되면 여기에 표시됩니다.'));
    if (Number.isFinite(usage.context_remaining)) view.append(node('p', '대화 컨텍스트 잔여 '+usage.context_remaining+'%'));
    return view;
  }
  window.ctbAnswerUsage = function (parent, usage) {
    if (usage && (Number.isFinite(usage.total) || usage.limits?.length)) parent.append(meter(usage, true));
  };

  window.ctbSessionTools = function (workspace, panel, sidebar) {
    const fragment = panel.querySelector('#ctb-session-tools-template').content.cloneNode(true);
    const dialog = fragment.querySelector('#ctb-model-dialog');
    const opener = fragment.querySelector('#ctb-session-model');
    const choices = panel.querySelector('#ctb-choices');
    const badge = panel.querySelector('#ctb-tab-choices b');
    const get = name => dialog.querySelector(name) || choices.querySelector(name);
    const model = get('[data-main-model]'), effort = get('[data-main-effort]');
    const apply = get('[data-model-apply]'), send = get('[data-choice-send]');
    const list = get('[data-choice-list]'), restore = get('[data-choice-restore]');
    const approval = get('[data-choice-approval]');
    const decisions = get('[data-approval-actions]');
    let submittedApproval, submittedPrompt;
    get('[data-review-command]').onclick = () => {
      if (data?.command_approval) sidebar.visitTerminal();
    };
    get('[data-review-choice]').onclick = () => {
      if (data?.choice_notice || waitingText() || data?.prompt) sidebar.visitTerminal();
    };
    const menuPanel = get('[data-choice-menu]'), menuOptions = get('[data-menu-options]');
    const menuPick = get('[data-menu-pick]'), menuBack = get('[data-menu-back]');
    const usagePanel = get('[data-usage-panel]'), usageOpen = get('[data-usage-open]');
    const usageReport = get('[data-usage-report]'), usageTabs = get('[data-usage-tabs]');
    const usageRefresh = get('[data-usage-refresh]');
    get('[data-review-menu]').onclick = () => { if (data?.menu || data?.pending) sidebar.visitTerminal(); };
    const choiceMessage = get('[data-choice-message]'), modelMessage = get('[data-model-message]');
    const root = workspace.parentNode;
    root.querySelector('.con-agents').after(opener);
    root.append(dialog);
    let name, status, queued, data, timer, loading, sending, version = 0;
    let modelKey = '', choiceKey = '', menuKey = '';
    let checking, watching, reportStarted;
    const unconfirmed = '반영 여부를 확인하지 못했습니다. 다시 보내기 전에 터미널을 확인하세요.';
    const hidden = new Set();
    const sent = new Set();
    let announced = new Set();
    let available = [];

    function message(where, text, error=false) {
      where.textContent = text;
      where.hidden = !text;
      where.classList.toggle('su-error', !!error);
    }
    function currentLabel(id) {
      return data?.models.find(m => m.id === id)?.label || id || '모델 미확인';
    }
    function header() {
      opener.hidden = !name;
      const text = data?.current ? data.current_label || currentLabel(data.current) : '모델';
      const level = data?.effort ? ' · ' + data.effort : '';
      const caption = data?.pending ? '변경 확인 필요' : data?.usage?.quota_source === 'restart' ? '계정 전환 · 재시작 필요'
        : data?.usage?.quota_source === 'login' ? '로그인 갱신 · 한도 확인 중'
        : data?.usage?.quota_source === 'waiting' ? '전환 후 한도 확인 중' : data?.usage?.limits?.length
        ? liveLimits(data.usage.limits) : '사용량 보기';
      opener.querySelector('b').replaceChildren(text, node('i',level));
      opener.querySelector('small').textContent = caption;
      opener.classList.toggle('su-multiple', caption.includes('\n'));
      opener.title = text + level + ' · ' + caption.replaceAll('\n', ' · ') + ' · 이 세션의 모델과 사용량';
      opener.setAttribute('aria-label', opener.title);
      get('[data-model-session]').textContent = name || '';
      get('[data-choice-session]').textContent = name || '';
    }
    function efforts() {
      const selected = data?.models.find(m => m.id === model.value);
      const options = selected?.efforts || [];
      effort.parentElement.hidden = !options.length;
      effort.replaceChildren(...options.map(e => new Option(e,e)));
      const initial = selected?.id === data?.current ? data?.effort : null;
      if (options.length) effort.value = options.includes(initial) ? initial : selected.default || options[0];
    }
    function modelState() {
      const wait = status && status !== 'idle';
      const warn = data?.pending;
      get('[data-model-warning]').hidden = !warn;
      get('[data-model-controls]').hidden = !data || !!warn;
      get('[data-model-warning] strong').textContent = warn ? '모델 변경 확인 · '+currentLabel(warn) : '';
      let note = '';
      if (data && !warn) {
        if (!data.models.length) note = '사용할 모델 목록을 읽지 못했습니다. CLI의 모델 목록을 확인하세요.';
        else if (wait) note = '작업 또는 선택·승인이 끝나면 변경할 수 있습니다.';
        else if (!data.empty) note = '터미널의 입력칸을 비우고 기본 화면으로 돌아오세요.';
        else note = '다른 세션과 새 세션의 기본값은 유지됩니다.';
        if (data.source === 'record' && data.current) note = '마지막 기록 · '+(data.current_label || currentLabel(data.current))+' · '+note;
      }
      get('[data-model-hint]').textContent = note;
      const same = model.value === data?.current && (!effort.value || effort.value === data?.effort);
      apply.disabled = !!(sending || !model.value || same || wait || !data?.empty || warn);
      model.disabled = effort.disabled = !!sending || !data?.models.length;
      get('[data-model-confirm]').disabled = get('[data-model-cancel]').disabled = !!sending;
    }
    function drawModel() {
      const fingerprint = JSON.stringify([data?.target, data?.models, data?.current, data?.effort, data?.pending]);
      if (modelKey !== fingerprint) {
        modelKey = fingerprint;
        model.replaceChildren();
        if (data) {
          if (!data.models.some(m => m.id === data.current)) model.add(new Option('모델 선택', ''));
          data.models.forEach(m => model.add(new Option(m.label, m.id)));
          if (data.models.some(m => m.id === data.current)) model.value = data.current;
        }
        efforts();
      }
      get('[data-model-usage]').replaceChildren(...(data ? [meter(data.usage || {}, false, data.partial)] : []));
      get('[data-usage-meter]').replaceChildren(...(data?.menu?.kind?.startsWith('usage')
        ? [meter(data.usage || {}, false, false, true)] : []));
      modelState();
    }
    model.onchange = () => { efforts(); modelState(); message(modelMessage,''); };
    effort.onchange = modelState;
    opener.onclick = () => {
      if (!name) return;
      dialog.showModal();
      if (!data) retry();
      else refresh();
    };
    get('[data-model-close]').onclick = () => dialog.close();
    dialog.onclick = e => {
      if (e.target !== dialog) return;
      const r = dialog.getBoundingClientRect();
      if (e.clientX < r.left || e.clientY < r.top || e.clientX > r.right || e.clientY > r.bottom) dialog.close();
    };
    get('[data-model-refresh]').onclick = () => retry();
    function change(resolve, where=modelMessage) {
      if (!data || sending) return;
      const body = {model:resolve ? data.pending : model.value};
      if (resolve) body.resolve = resolve;
      else if (effort.value) body.effort = effort.value;
      action('model', body, where);
    }
    apply.onclick = () => change();
    get('[data-model-confirm]').onclick = () => change('confirm');
    get('[data-model-cancel]').onclick = () => change('cancel');
    get('[data-menu-confirm]').onclick = () => change('confirm', choiceMessage);
    get('[data-menu-cancel]').onclick = () => change('cancel', choiceMessage);

    function questionText(q) {
      const body = node('span', undefined, 'su-prompt');
      if (q.header) body.append(node('small', q.header));
      // Keep markup in text nodes, even inside code examples.
      for (const part of q.title_parts || [{text:q.title}]) {
        if (!part.code) { body.append(part.text); continue; }
        const block = node('span', undefined, 'su-code');
        const copy = node('button', '코드 복사');
        copy.type = 'button';
        copy.setAttribute('aria-live', 'polite');
        let reset;
        copy.onclick = async () => {
          const ok = await sidebar.writePlain(part.text, () => list.contains(copy) && !choices.hidden);
          clearTimeout(reset);
          copy.textContent = ok ? '복사됨' : '복사 실패';
          reset = setTimeout(() => { copy.textContent = '코드 복사'; }, 1800);
        };
        block.append(copy, node('code', part.text));
        body.append(block);
      }
      return body;
    }
    function selection() {
      const answers = [];
      let incomplete = false;
      for (const field of list.children) {
        const options = [...field.querySelectorAll('input:checked:not([data-choice-other])')].map(v => Number(v.value));
        const note = field.querySelector('textarea');
        const other = !!(field.querySelector('[data-choice-other]')?.checked ?? note.value.trim());
        if (!options.length && !other) continue;
        const answer = {id:field.dataset.id};
        if (options.length) answer.options = options;
        if (other) {
          answer.text = note.value.trim();
          if (!answer.text) incomplete = true;
        }
        answers.push(answer);
      }
      return {answers,incomplete};
    }
    function pickMenu(pick) {
      if (data?.menu?.id) action('model-menu', {menu:data.menu.id, pick}, choiceMessage);
    }
    menuBack.onclick = () => pickMenu('back');
    usageOpen.onclick = () => pickMenu(0);
    usageRefresh.onclick = () => pickMenu('refresh');
    get('[data-menu-previous]').onclick = () => pickMenu('previous');
    get('[data-menu-next]').onclick = () => pickMenu('next');
    menuPick.onclick = () => {
      const selected = menuOptions.querySelector(':checked');
      if (selected) pickMenu(Number(selected.value));
    };
    function drawMenu() {
      const confirm = data?.pending;
      const menu = confirm ? null : data?.menu;
      const key = confirm ? data.target + confirm : menu ? data.target + (menu.id || menu.kind) : '';
      const heading = get('#ctb-menu-title');
      if (key === menuKey) return heading.textContent;
      menuKey = key;
      menuPanel.hidden = !menu && !confirm;
      get('[data-menu-confirmation]').hidden = !confirm;
      const usage = menu?.kind === 'usage', report = menu?.kind === 'usage_report';
      menuPick.parentNode.hidden = !menu?.id;
      menuPick.hidden = menuOptions.hidden = !menu?.options;
      menuOptions.replaceChildren();
      usagePanel.hidden = !usage && !report;
      usageOpen.hidden = get('[data-usage-reset]').hidden = !usage;
      usageRefresh.hidden = !report || menu.loading;
      usageRefresh.textContent = menu?.retry ? '다시 시도' : '내역 새로고침';
      get('[data-usage-heading]').textContent = menu?.heading || '';
      usageReport.hidden = !report;
      usageReport.textContent = menu?.loading ? '사용 내역을 불러오는 중…' : menu?.report || '';
      usageReport.scrollLeft = 0;
      usageTabs.replaceChildren();
      if (report && !menu.retry && !menu.loading) {
        const tabs = menu.numbered ? ['개요', '크레딧', '토큰', '플러그인', '스킬'] : ['다음 보고서'];
        tabs.forEach((title,i) => {
          const button = node('button', title);
          button.type = 'button';
          button.onclick = () => {
            if (button.isConnected && data?.menu?.id === menu.id) pickMenu(menu.numbered ? i : 'tab');
          };
          usageTabs.append(button);
        });
      }
      heading.textContent = confirm ? '모델 변경 확인 · ' + currentLabel(confirm)
        : !menu ? '' : menu.kind === 'model' ? '모델 선택'
        : menu.kind === 'effort' ? menu.model + ' · 추론 강도 선택'
        : usage ? 'Codex 사용량' : report ? 'Codex 사용 내역'
        : menu.kind === 'advanced' ? '고급 추론 강도 선택' : 'Codex 선택 대기';
      get('[data-menu-warning]').hidden = menu?.kind !== 'advanced';
      get('[data-review-menu]').textContent = report || confirm ? '전체 보기' : '전체 보기에서 선택';
      const previous = get('[data-menu-previous]'), next = get('[data-menu-next]');
      previous.hidden = report ? !menu.move || menu.retry : !menu?.previous;
      next.hidden = report ? previous.hidden : !menu?.next;
      previous.textContent = !report ? '이전 목록' : menu.move === '←/→ day' ? '이전 날' : '위로';
      next.textContent = !report ? '다음 목록' : menu.move === '←/→ day' ? '다음 날' : '아래로';
      menuBack.textContent = usage || report ? '사용량 닫기' : menu?.kind === 'model' ? '선택창 닫기' : '뒤로';
      if (menu?.options) {
        menu.options.forEach((option, i) => {
          const label = node('label'), input = node('input');
          input.type = 'radio';
          input.name = 'session-menu';
          input.value = i;
          const text = node('span', option.label.replace(' (current)', ' (현재)').replace(' (default)', ' (기본값)')
            .replace('Default (recommended)', '기본 모델 (권장)'));
          if (option.description) text.append(node('small', option.description));
          label.append(input, text);
          menuOptions.append(label);
        });
      }
      if ((menu || confirm) && !list.contains(document.activeElement)) menuPanel.parentNode.scrollTop = 0;
      return heading.textContent;
    }
    menuOptions.onchange = () => { message(choiceMessage, ''); drawButtons(); };
    function drawButtons() {
      get('[data-menu-confirm]').disabled = get('[data-menu-cancel]').disabled = !!sending || !data?.pending;
      for (const button of decisions.children) {
        button.disabled = !!sending || submittedApproval === data?.command_approval?.id;
      }
      for (const button of promptOptions.children) {
        button.disabled = !!sending || submittedPrompt === data?.prompt?.id;
      }
      for (const button of keys.children) button.disabled = !!sending || !data?.keys;
      if (data?.menu?.id) {
        const selected = menuOptions.querySelector(':checked');
        menuPick.textContent = data.menu.kind === 'model' && data.provider === 'codex' ? '추론 강도 선택'
          : selected && data.menu.options[selected.value].more ? '고급 강도 보기' : '이 세션에 적용';
        menuPick.disabled = !!sending || !selected;
        for (const input of menuPanel.querySelectorAll('input, [data-usage-tabs] button')) input.disabled = !!sending;
        usageRefresh.disabled = usageOpen.disabled = !!sending;
        menuBack.disabled = !!sending;
        get('[data-menu-previous]').disabled = get('[data-menu-next]').disabled = !!sending;
      }
      const {answers,incomplete} = selection();
      const n = answers.length;
      const all = data?.provider === 'claude';
      send.disabled = !n || !data || !!data.command_approval || !!data.prompt || !!data.menu || !!data.pending || !!sending || incomplete || !!checking || (all && n !== available.length);
      send.textContent = data?.command_approval || data?.prompt ? '실행 승인 처리 후 전송 가능'
        : data?.menu || data?.pending ? '선택창을 닫은 후 전송 가능'
        : checking ? '제출 확인 중…' : incomplete ? '직접 답변을 입력하세요'
        : n ? (all ? n+' / '+available.length+'개 답변 보내기' : '선택한 '+n+'개 보내기') : '답변 보내기';
      const clear = get('[data-choice-clear]');
      clear.disabled = !n || !!sending;
      get('.su-foot').hidden = !available.length && !data?.menu?.id && choiceMessage.hidden;
      send.parentNode.hidden = !available.length;
      for (const field of list.children) {
        if (field.disabled !== !!sending) field.disabled = !!sending;
      }
    }
    function drawApproval() {
      const pending = data?.command_approval;
      const mcp = pending?.kind === 'mcp';
      approval.hidden = !pending;
      get('#ctb-approval-title').textContent = mcp ? 'MCP 도구 실행 승인 대기' : '명령 실행 승인 대기';
      get('[data-approval-shortened]').hidden = !pending?.shortened;
      for (const key of ['command', 'reason']) {
        const field = get('[data-approval-'+key+']');
        const text = pending?.[key] || '';
        if (field.textContent !== text) field.textContent = text;
        field.hidden = !text;
      }
      const id = pending?.command ? pending.id || '' : '';
      get('[data-approval-manual]').hidden = !!id;
      if (decisions.dataset.id === id) return;
      // Replace the actual buttons when a new prompt appears. A click that
      // started on the previous command must never confirm its successor.
      decisions.dataset.id = id;
      decisions.replaceChildren();
      if (!id) return;
      const target = data.target;
      for (const [decision, label] of [['approve_once',mcp ? '이번만 허용' : '이번만 승인'], ['deny','거절']]) {
        const button = node('button', label);
        button.type = 'button';
        button.dataset.decision = decision;
        button.onclick = () => {
          if (button.disabled || !button.isConnected || sending ||
              data?.target !== target || data.command_approval?.id !== id) return;
          submittedApproval = id;
          action('command-approval', {approval:id, decision}, choiceMessage);
        };
        decisions.append(button);
      }
      if (!list.contains(document.activeElement)) approval.parentNode.scrollTop = 0;
    }
    // A prompt no other part of this panel can describe.
    const waitingText = () => typeof data?.waiting === 'string';
    const promptOptions = get('[data-prompt-options]'), keys = get('[data-terminal-keys]');
    // For a dialog nothing here can read. Each press counts only for the
    // screen above it, so a dialog that changed meanwhile gets nothing.
    for (const button of keys.children) {
      button.onclick = () => {
        if (button.disabled || sending || !data?.keys) return;
        action('terminal-key', {screen:data.keys.id, key:button.dataset.key}, choiceMessage);
      };
    }
    function drawPrompt() {
      const prompt = data?.prompt, id = prompt?.id || '';
      const preview = get('[data-choice-waiting]');
      const text = prompt?.text || data?.keys?.text || data?.waiting || '';
      keys.hidden = !data?.keys || !!id;
      preview.hidden = !text;
      if (preview.textContent !== text) preview.textContent = text;
      get('[data-prompt-partial]').hidden = !prompt?.partial;
      const limit = get('[data-prompt-deadline]');
      limit.hidden = !prompt?.deadline;
      limit.textContent = prompt?.deadline ? '확인 시점 기준 ' + prompt.deadline + ' 뒤 Claude가 자동으로 차단합니다.' : '';
      promptOptions.hidden = !id;
      if (promptOptions.dataset.id === id) return;
      // New buttons for a new prompt, so a late click cannot answer its successor.
      promptOptions.dataset.id = id;
      promptOptions.replaceChildren();
      if (!id) return;
      const target = data.target;
      for (const option of prompt.options) {
        const button = node('button', option.number + '. ' + option.label);
        button.type = 'button';
        button.onclick = () => {
          if (button.disabled || !button.isConnected || sending ||
              data?.target !== target || data.prompt?.id !== id) return;
          submittedPrompt = id;
          action('terminal-choice', {prompt:id, pick:option.number}, choiceMessage);
        };
        promptOptions.append(button);
      }
    }
    function drawChoices() {
      const batch = (data?.choices || []).filter(q => !sent.has(q.id));
      available = batch.filter(q => !hidden.has(q.id));
      drawApproval();
      const dialogTitle = drawMenu() || (data?.command_approval ? get('#ctb-approval-title').textContent : '')
        || (data?.choice_notice ? 'Claude 질문 확인' : data?.prompt ? data.prompt.title || '터미널 선택 대기'
        : waitingText() ? '터미널 입력 대기' : '');
      const total = available.length + (dialogTitle ? 1 : 0);
      badge.hidden = !total;
      badge.textContent = total || '';
      const count = batch.length - available.length;
      restore.hidden = !count;
      restore.textContent = '숨긴 질문 '+count+'개 다시 표시';
      const blank = get('[data-choice-empty]');
      blank.hidden = !!total && !data?.choice_notice && !waitingText() && !data?.prompt;
      get('[data-review-choice]').hidden = !data?.choice_notice && !waitingText() && !data?.prompt;
      drawPrompt();
      blank.textContent = !control.token({silent:true}) ? '인증 후 질문을 볼 수 있습니다.'
        : !data ? '질문을 확인하고 있습니다.' : count ? '표시 중인 질문이 없습니다.'
        : data.choice_notice ? data.choice_notice
        : data.provider === 'codex' && (data.terminal_questions ?? queued) ? 'Codex에 대기 중인 질문이 있습니다. 전체 보기에서 확인하세요.'
        : data.prompt ? (data.prompt.id ? '진행할 항목을 선택하세요.' : '이미 선택을 보냈습니다. 반영되지 않으면 아래 화면에서 확인하세요.')
        : data.keys ? '아래 화면을 보고 키로 답하세요. 누를 때마다 화면이 갱신됩니다.'
        : waitingText() || status === 'waiting' ? '터미널에서 입력을 기다립니다. 전체 보기에서 내용을 확인하세요.'
        : '지금 답할 질문이 없습니다.';
      const key = JSON.stringify([dialogTitle, ...available.map(q => q.id)]);
      if (key !== choiceKey) {
        choiceKey = key;
        sidebar.choicesChanged(available, dialogTitle);
        // Keep live controls (including the IME and text selection) on a
        // partial acknowledgement. The question id also covers its options.
        const kept = new Map([...list.children].map(field => [field.dataset.id, field]));
        for (const [id,field] of kept) if (!available.some(q => q.id === id)) field.remove();
        available.forEach((q,i) => {
          if (kept.has(q.id)) {
            const field = kept.get(q.id);
            if (list.children[i] !== field) list.insertBefore(field, list.children[i] || null);
            field.querySelector('legend span').textContent = String(i+1);
            return;
          }
          const field = node('fieldset');
          field.dataset.id = q.id;
          const legend = node('legend');
          legend.append(node('span', String(i+1)), questionText(q));
          field.append(legend);
          const caption = node('div', undefined, 'su-instruction');
          caption.append(node('span', !q.options.length ? '직접 입력' : q.multi
            ? '복수 선택 · 다시 누르면 해제' : '하나 선택 · 재선택 시 전송'));
          if (data.provider === 'codex') {
            const hide = node('button', '숨기기');
            hide.dataset.choiceHide = '';
            hide.title = '이미 답한 질문을 목록에서 숨기기';
            hide.onclick = () => { hidden.add(q.id); drawChoices(); };
            caption.append(hide);
          }
          field.append(caption);
          const note = node('textarea');
          note.dataset.choiceText = '';
          note.id = 'choice-text-'+q.id;
          note.rows = 2;
          note.maxLength = 3000;
          note.autocomplete = 'off';
          note.placeholder = '답변 입력 · Enter 전송 · Shift+Enter 줄바꿈';
          note.title = 'Enter 전송 · Shift+Enter 줄바꿈';
          note.enterKeyHint = 'send';
          note.setAttribute('aria-label', q.title+' 직접 입력');
          note.hidden = !!q.options.length;
          function edited() {
            sidebar.noteDraft();
            message(choiceMessage, '');
            drawButtons();
          }
          note.oninput = edited;
          // Use the button's existing validation and in-flight lock. An empty
          // text-only field must not send another field's checked answers.
          let shiftEnter = false;
          const submit = () => {
            if (!note.hidden && note.value.trim() && !choices.hidden && list.contains(note)) send.click();
          };
          note.onkeydown = e => {
            shiftEnter = e.key === 'Enter' && e.shiftKey;
            if (e.key !== 'Enter' || shiftEnter || e.isComposing || e.keyCode === 229 || e.defaultPrevented) return;
            e.preventDefault();
            if (!e.repeat) submit();
          };
          note.onkeyup = note.onblur = () => { shiftEnter = false; };
          // Mobile keyboards may request a line break without a named key.
          note.onbeforeinput = e => {
            const newline = e.inputType === 'insertLineBreak' || e.inputType === 'insertParagraph'
              || (e.inputType === 'insertText' && e.data === '\n');
            const held = shiftEnter;
            shiftEnter = false;
            if (!newline || held || e.isComposing || !e.cancelable || e.defaultPrevented) return;
            e.preventDefault();
            submit();
          };
          const rows = q.options.length ? [...(q.display_options || q.options), '기타 · 직접 입력 (Other)'] : [];
          let picked;
          rows.forEach((option,j) => {
            const other = j === q.options.length;
            const label = node('label');
            const input = node('input');
            input.type = q.multi ? 'checkbox' : 'radio';
            input.name = 'choice-'+q.id;
            input.value = other ? 'other' : j;
            if (other) {
              input.dataset.choiceOther = '';
              input.setAttribute('aria-controls', note.id);
            }
            // A label also dispatches a click to its input. Listen on the
            // radio once and compare with the last completed change.
            if (!q.multi) input.onclick = () => {
              if (picked !== input) return;
              if (other && !note.value.trim()) note.focus();
              else send.click();
            };
            input.onchange = () => {
              picked = input;
              note.hidden = !field.querySelector('[data-choice-other]').checked;
              if (other && input.checked) note.focus();
              edited();
            };
            const text = node('span', option);
            if (q.descriptions?.[j]) text.append(node('small', q.descriptions[j]));
            label.append(input, text);
            field.append(label);
          });
          field.append(note);
          list.insertBefore(field, list.children[i] || null);
        });
      }
      drawButtons();
    }
    get('[data-choice-refresh]').onclick = () => retry();
    restore.onclick = () => { hidden.clear(); drawChoices(); };
    get('[data-choice-clear]').onclick = () => { list.replaceChildren(); choiceKey = ''; drawChoices(); };
    send.onclick = () => {
      if (!data || sending || send.disabled) return;
      const {answers} = selection();
      action('answer-choice', {answers}, choiceMessage);
    };

    function wipe() {
      if (loading) loading.abort();
      clearTimeout(timer);
      timer = loading = sending = data = null;
      sidebar.mainModel(name, null, !!name);
      version++;
      checking = watching = reportStarted = null;
      submittedApproval = submittedPrompt = null;
      list.replaceChildren();
      hidden.clear();
      sent.clear();
      announced.clear();
      modelKey = choiceKey = '';
      message(modelMessage, '');
      message(choiceMessage, '');
      header();
      drawModel();
      drawChoices();
    }
    function error(text) {
      message(modelMessage, text, true);
      message(choiceMessage, text, true);
      drawButtons();
    }
    function lock() {
      wipe();
      error('제어 토큰이 필요합니다. 새로고침을 눌러 인증하세요.');
    }
    async function api(session, endpoint, job, body) {
      const token = control.token({silent:true});
      if (!token) throw new Error('제어 토큰이 필요합니다.');
      const path = '/api/sessions/'+encodeURIComponent(session)+'/'+endpoint;
      const options = {headers:{'X-CTB-Secret':token}, cache:'no-store', signal:job.signal};
      if (body) {
        options.method = 'POST';
        options.headers['Content-Type'] = 'application/json';
        options.body = JSON.stringify(body);
      }
      const timeout = setTimeout(() => job.abort(), body ? 30000 : 12000);
      try {
        const r = await fetch(control.api(path),options);
        const result = await r.json().catch(() => ({}));
        if (r.ok) return result;
        if (r.status === 403 && !job.signal.aborted && name === session && control.token({silent:true}) === token) {
          control.clear();
          sidebar.lock();
        }
        const error = new Error(typeof result.detail === 'string' ? result.detail : '세션을 확인하지 못했습니다.');
        error.status = r.status;
        throw error;
      } finally { clearTimeout(timeout); }
    }
    function schedule() {
      clearTimeout(timer);
      if (name && !document.hidden && control.token({silent:true})) {
        const fast = checking || watching?.until > Date.now() || (reportStarted && Date.now()-reportStarted < 5000);
        timer = setTimeout(refresh, fast ? 300 : !data ? 12000 : !choices.hidden || dialog.open ? 4500 : 8000);
      }
    }
    function watchMenu(command) {
      watching = {command, until:Date.now()+3500};
      refresh(true);
    }
    async function refresh(force=false) {
      if (force && loading) { loading.abort(); loading = null; }
      if (!name || sending || loading || document.hidden) return;
      if (!control.token({silent:true})) return lock();
      clearTimeout(timer);
      const job = loading = new AbortController();
      try {
        const result = await api(name, 'controls', job);
        if (loading !== job) return;
        if (!Array.isArray(result.models) || !Array.isArray(result.choices) || !result.target ||
            !name.startsWith(result.provider+'_')) throw new Error('세션을 확인하지 못했습니다.');
        if (data && data.target !== result.target) {
          checking = watching = null;
          list.replaceChildren(); hidden.clear(); sent.clear();
          announced.clear();
          choiceKey = '';
          message(modelMessage, '');
          message(choiceMessage, '');
        }
        if (!data) {
          message(modelMessage,'');
          message(choiceMessage,'');
        }
        if (checking) {
          const gone = checking.ids.filter(id => !result.choices.some(q => q.id === id));
          const done = checking.sidebar ? gone.length === checking.ids.length : gone.length > 0;
          if (done) {
            if (checking.sidebar) {
              message(choiceMessage, '제출한 질문 '+gone.length+'개가 대기 목록에서 사라졌습니다.');
              sidebar.afterAnswer();
            } else message(choiceMessage, '메인에서 처리한 질문 '+gone.length+'개를 반영했습니다.');
            checking = null;
          } else if (Date.now() >= checking.until) {
            if (checking.sidebar) message(choiceMessage, unconfirmed, true);
            checking = null;
          }
        }
        const pending = result.command_approval;
        const newApproval = pending && (!data?.command_approval || (pending.id && pending.id !== data.command_approval.id));
        if (newApproval && submittedApproval && pending.id !== submittedApproval) {
          submittedApproval = null;
          if (!choiceMessage.classList.contains('su-error')) message(choiceMessage, '');
        }
        const newPrompt = result.prompt && result.prompt.id !== data?.prompt?.id;
        if (newPrompt && result.prompt.id && submittedPrompt) {
          submittedPrompt = null;
          if (!choiceMessage.classList.contains('su-error')) message(choiceMessage, '');
        }
        const requested = result.menu && watching?.until > Date.now() && watching.command;
        if (requested) sidebar.menuReceived(requested);
        if (result.menu || watching?.until <= Date.now()) watching = null;
        const newDialog = newApproval || (newPrompt && (!data?.prompt || result.prompt.id)) || (result.menu && (!data?.menu || requested))
          || (result.choice_notice && !data?.choice_notice)
          || (typeof result.waiting === 'string' && !waitingText())
          || (result.pending && result.pending !== data?.pending);
        reportStarted = result.menu?.loading ? reportStarted || Date.now() : null;
        data = result;
        sidebar.mainModel(name, data);
        header();
        drawModel();
        drawChoices();
        // The transcript can outlive the terminal prompt. Only a live wait
        // should interrupt the default results view, once per new question.
        const liveAsk = result.provider === 'claude' && result.terminal_questions;
        if (status === 'waiting' || queued || liveAsk || newDialog) {
          const fresh = newDialog || available.some(q => !announced.has(q.id));
          announced = new Set(result.choices.map(q => q.id));
          if (fresh && choices.hidden) sidebar.offerChoices(
            (requested === '/usage' && result.menu.kind === 'usage') ||
            (requested === '/model' && result.provider === 'claude' && result.menu.kind === 'model'));
        }
      } catch (err) {
        if (loading !== job) return;
        if (!data) sidebar.mainModel(name, null);
        if (data) {
          // Do not keep a prior login or percentage on screen during a restart.
          reportStarted = null;
          data = {...data, usage:{}, menu:null, pending:'', command_approval:null, prompt:null, waiting:undefined};
          header();
          drawModel();
          drawChoices();
        }
        checking = null;
        // A failed poll has no authority to discard text being composed.
        error(job.signal.aborted ? '응답이 지연되고 있습니다.' : err.message);
      } finally {
        if (loading === job) { loading = null; schedule(); }
      }
    }
    async function action(endpoint, body, where) {
      if (!name || !data || sending) return;
      const session = name, ticket = version;
      const job = sending = new AbortController();
      if (loading) loading.abort();
      loading = null;
      clearTimeout(timer);
      modelState();
      message(where, body.approval ? '승인 요청 처리 중…' : body.prompt ? '선택 보내는 중…' : body.key ? '키 보내는 중…' : body.answers ? '답변 보내는 중…'
        : body.menu ? '선택 확인 중…' : '모델 변경 확인 중…');
      drawButtons();
      try {
        const result = await api(session, endpoint, job, {...body, target:data.target});
        if (ticket !== version) return;
        let text;
        if (body.approval) {
          const mcp = data.command_approval?.kind === 'mcp';
          if (result.status === 'approved') text = mcp ? '이번 도구 실행만 허용했습니다.' : '이번 명령만 승인했습니다.';
          else if (result.status === 'denied') text = mcp ? '도구 실행을 거절했습니다.' : '명령 실행을 거절했습니다.';
          else return message(where, unconfirmed, true);
        } else if (result.status === 'chosen') {
          text = '선택을 보냈습니다.';
          data.prompt = null;
        } else if (body.key) {
          text = result.status === 'pressed' ? '' : '키를 보냈지만 화면이 바뀌지 않았습니다.';
        } else if (result.status === 'sent') {
          body.answers.forEach(q => sent.add(q.id));
          text = '답변 '+body.answers.length+'개를 '+session+'에 보냈습니다.';
          sidebar.afterAnswer();
        } else if (result.status === 'unconfirmed' && body.answers && data.provider === 'codex') {
          // Codex may write the receipt after the terminal wait expires.
          // Only poll the original ids. Never retry the answer or the key.
          checking = {ids:body.answers.map(q => q.id), until:Date.now()+1600, sidebar:true};
          text = '보낸 답변을 확인하고 있습니다.';
        } else if (result.status === 'navigated') {
          text = '';
          if (body.pick === 'back' && data.menu?.kind?.startsWith('usage') && !available.length) {
            sidebar.finishUsage();
          }
        } else if (result.status === 'unchanged' && body.menu) {
          text = '표시된 사용 내역에 변화가 없습니다.';
        } else if (result.status === 'confirm') {
          data.pending = result.pending;
          text = '';
        } else if (result.status === 'cancelled') {
          data.pending = '';
          text = '모델 변경을 취소했습니다.';
        } else if (result.status === 'applied') {
          data.pending = '';
          text = '이 세션의 모델 설정을 변경했습니다.';
        } else {
          message(where, unconfirmed, true);
          return;
        }
        message(where, text);
      } catch (err) {
        if (ticket !== version) return;
        // A busy or stale request was refused. A timeout or lost receipt
        // can follow a delivered key, so leave those buttons disabled.
        if (body.approval && [409, 429].includes(err.status)) submittedApproval = null;
        if (body.prompt && [409, 429].includes(err.status)) submittedPrompt = null;
        message(where, job.signal.aborted
          ? '응답이 지연되고 있습니다. 다시 보내기 전에 터미널을 확인하세요.' : err.message, true);
      } finally {
        if (ticket === version) {
          sending = null;
          drawModel();
          drawChoices();
          refresh();
        }
      }
    }
    function retry() {
      if (sending || !control.token()) return;
      refresh(true);
    }
    function choiceSubmitted() {
      if (sending || !name || !control.token({silent:true})) return;
      // A successful key POST means the CLI received the key. Only a new
      // snapshot can tell us which question (if any) was answered.
      if (available.length) {
        checking = {ids:available.map(q => q.id), until:Date.now()+1600};
        drawButtons();
      }
      refresh(true);
    }
    function bind(next, item) {
      const count = item?.questions || 0;
      const changed = status !== item?.state || queued !== count;
      status = item?.state;
      queued = count;
      if (next === name) {
        if (changed) { modelState(); refresh(); }
        else if (name && !loading && !data && !timer && control.token({silent:true})) refresh();
        return;
      }
      if (dialog.open) dialog.close();
      name = next;
      wipe();
      if (name) refresh();
    }
    function view(mode) {
      choices.hidden = mode !== 'choices';
      drawChoices();
      if (!choices.hidden && name) refresh();
    }
    document.addEventListener('visibilitychange', () => {
      clearTimeout(timer);
      if (!document.hidden) refresh();
    });
    function escape() {
      if (!dialog.open) return false;
      dialog.close();
      return true;
    }
    return {bind, view, lock, escape, refresh, watchMenu, choiceSubmitted,
      ownsKeys:() => dialog.open};
  };
})();
