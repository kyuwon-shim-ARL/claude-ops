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

  function meter(usage, historical, partial) {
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
      if (usage.as_of && windows.length) top.append(node('small', stamp(usage.as_of) + ' 기준'));
      view.append(top);
      if (!windows.length) view.append(node('p','현재 유효한 한도 기록이 없습니다.'));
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
    get('[data-review-command]').onclick = () => {
      if (data?.command_approval) sidebar.reviewCommand();
    };
    const choiceMessage = get('[data-choice-message]'), modelMessage = get('[data-model-message]');
    const root = workspace.parentNode;
    root.querySelector('.con-agents').after(opener);
    root.append(dialog);
    let name, status, queued, data, timer, loading, sending, version = 0;
    let modelKey = '', choiceKey = '';
    let checking;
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
      const text = data?.current ? currentLabel(data.current) : '모델';
      const level = data?.effort ? ' · ' + data.effort : '';
      const caption = data?.pending ? '변경 확인 필요' : data?.usage?.limits?.length
        ? '잔여 ' + limits(data.usage).replaceAll('시간', 'h').replaceAll('일', 'd') : '사용량 보기';
      opener.querySelector('b').replaceChildren(text, node('i',level));
      opener.querySelector('small').textContent = caption;
      opener.title = text + level + ' · ' + caption + ' · 이 세션의 모델과 사용량';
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
        if (data.source === 'record' && data.current) note = '마지막 기록 · '+currentLabel(data.current)+' · '+note;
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
    function change(resolve) {
      if (!data || sending) return;
      const body = {model:resolve ? data.pending : model.value};
      if (resolve) body.resolve = resolve;
      else if (effort.value) body.effort = effort.value;
      action('model', body, modelMessage);
    }
    apply.onclick = () => change();
    get('[data-model-confirm]').onclick = () => change('confirm');
    get('[data-model-cancel]').onclick = () => change('cancel');

    function questionText(q) {
      const body = node('span', undefined, 'su-prompt');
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
    function drawButtons() {
      const {answers,incomplete} = selection();
      const n = answers.length;
      const all = data?.provider === 'claude';
      send.disabled = !n || !data || !!data.command_approval || !!sending || incomplete || !!checking || (all && n !== available.length);
      send.textContent = data?.command_approval ? '실행 승인 처리 후 전송 가능'
        : checking ? '제출 확인 중…' : incomplete ? '직접 답변을 입력하세요'
        : n ? (all ? n+' / '+available.length+'개 답변 보내기' : '선택한 '+n+'개 보내기') : '답변 보내기';
      const clear = get('[data-choice-clear]');
      clear.disabled = !n || !!sending;
      get('.su-foot').hidden = !available.length && choiceMessage.hidden;
      send.parentNode.hidden = !available.length;
      for (const field of list.children) {
        if (field.disabled !== !!sending) field.disabled = !!sending;
      }
    }
    function drawChoices() {
      const batch = (data?.choices || []).filter(q => !sent.has(q.id));
      available = batch.filter(q => !hidden.has(q.id));
      const pending = data?.command_approval;
      approval.hidden = !pending;
      for (const key of ['command', 'reason']) {
        const field = get('[data-approval-'+key+']');
        const text = pending?.[key] || '';
        if (field.textContent !== text) field.textContent = text;
        field.hidden = !text;
      }
      const total = available.length + (pending ? 1 : 0);
      badge.hidden = !total;
      badge.textContent = total || '';
      const count = batch.length - available.length;
      restore.hidden = !count;
      restore.textContent = '숨긴 질문 '+count+'개 다시 표시';
      const blank = get('[data-choice-empty]');
      blank.hidden = !!total;
      blank.textContent = !control.token({silent:true}) ? '인증 후 질문을 볼 수 있습니다.'
        : !data ? '질문을 확인하고 있습니다.' : count ? '표시 중인 질문이 없습니다.'
        : (data.terminal_questions ?? queued) ? 'Codex에 대기 중인 질문이 있습니다. 전체 보기에서 확인하세요.'
        : status === 'waiting' ? '터미널에서 입력을 기다립니다. 전체 보기에서 내용을 확인하세요.'
        : '지금 답할 질문이 없습니다.';
      const key = JSON.stringify([!!pending, ...available.map(q => q.id)]);
      if (key !== choiceKey) {
        choiceKey = key;
        sidebar.choicesChanged(available, !!pending);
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
      checking = null;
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
        throw new Error(typeof result.detail === 'string' ? result.detail : '세션을 확인하지 못했습니다.');
      } finally { clearTimeout(timeout); }
    }
    function schedule() {
      clearTimeout(timer);
      if (name && !document.hidden && control.token({silent:true})) {
        timer = setTimeout(refresh, checking ? 250 : !data ? 12000 : !choices.hidden || dialog.open ? 4500 : 8000);
      }
    }
    async function refresh() {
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
          checking = null;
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
        const newApproval = result.command_approval && !data?.command_approval;
        data = result;
        sidebar.mainModel(name, data);
        header();
        drawModel();
        drawChoices();
        // The transcript can outlive the terminal prompt. Only a live wait
        // should interrupt the default results view, once per new question.
        if (status === 'waiting' || queued || newApproval) {
          const fresh = newApproval || available.some(q => !announced.has(q.id));
          announced = new Set(result.choices.map(q => q.id));
          if (fresh && choices.hidden) sidebar.offerChoices();
        }
      } catch (err) {
        if (loading !== job) return;
        if (!data) sidebar.mainModel(name, null);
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
      drawButtons();
      message(where, body.answers ? '답변 보내는 중…' : '모델 변경 확인 중…');
      try {
        const result = await api(session, endpoint, job, {...body, target:data.target});
        if (ticket !== version) return;
        let text;
        if (result.status === 'sent') {
          body.answers.forEach(q => sent.add(q.id));
          text = '답변 '+body.answers.length+'개를 '+session+'에 보냈습니다.';
          sidebar.afterAnswer();
        } else if (result.status === 'unconfirmed' && body.answers && data.provider === 'codex') {
          // Codex may write the receipt after the terminal wait expires.
          // Only poll the original ids. Never retry the answer or the key.
          checking = {ids:body.answers.map(q => q.id), until:Date.now()+1600, sidebar:true};
          text = '보낸 답변을 확인하고 있습니다.';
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
        if (ticket === version) message(where, job.signal.aborted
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
      if (loading) loading.abort();
      loading = null;
      refresh();
    }
    function choiceSubmitted() {
      if (sending || !name || !control.token({silent:true})) return;
      // A successful key POST means the CLI received the key. Only a new
      // snapshot can tell us which question (if any) was answered.
      if (available.length) {
        checking = {ids:available.map(q => q.id), until:Date.now()+1600};
        drawButtons();
      }
      if (loading) loading.abort();
      loading = null;
      refresh();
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
    return {bind, view, lock, escape, refresh, choiceSubmitted,
      ownsKeys:() => dialog.open};
  };
})();
